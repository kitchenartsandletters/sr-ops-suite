#!/usr/bin/env python3
"""
discount_tagger.py

Tags recent open orders that used a discount code, so the shipping team can
see them before printing packing slips. Growave incident response (Dec 2026).

  discount       any discount code was used on the order
  reward-check   a Growave loyalty reward code ("$NN Off Reward - XXXX") was
                 used. Reward codes are tied to a customer's email, and the
                 Growave breach exposed emails and codes together, so these
                 orders get an address check before they ship.

Usage (from repo root, same .env as the other scripts):
  python scripts/discount_tagger.py --dry-run
  python scripts/discount_tagger.py
  python scripts/discount_tagger.py --lookback-days 7

Runs as a Railway cron worker: cron/discount_tagger/.

Stateless and idempotent: orders that already carry the tags they need are
skipped, and tags are added with tagsAdd (other tags are never touched).

Shopify app scopes
------------------
  read_orders      required
  write_orders     required to add tags (not needed for --dry-run)
  read_discounts   optional. With it, reward codes are recognised by their
                   discount title ("Off Reward"). Without it, the script falls
                   back to the reward-code shape (12 capital letters and digits)
                   and reports detection=pattern. The shape also matches a few
                   hand-made credit codes; those deserve a check too.

Exit code: 0 when every order was handled, 1 if any order failed to tag or the
run failed, so Railway marks the run as failed.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

from shopify_client import ShopifyClient

env_path = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(env_path)

log = logging.getLogger("discount_tagger")

TAG_DISCOUNT = "discount"
TAG_REWARD_CHECK = "reward-check"
TAGGER_VERSION = "1.0.0"
LOOKBACK_DAYS = 3
PAGE_SIZE = 50

REWARD_TITLE_RE = re.compile(r"\bOff Reward\b", re.IGNORECASE)
REWARD_CODE_RE = re.compile(r"^[A-Z0-9]{12}$")

# ── GraphQL documents ─────────────────────────────────────────────────────────────────────────
ORDERS_QUERY = """
query FetchDiscountedOrders($query: String!, $first: Int!, $after: String) {
  orders(query: $query, first: $first, after: $after, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id
      name
      tags
      discountCodes
    }
  }
}
"""

CODE_LOOKUP_QUERY = """
query DiscountByCode($code: String!) {
  codeDiscountNodeByCode(code: $code) {
    id
    codeDiscount {
      ... on DiscountCodeBasic { title }
      ... on DiscountCodeBxgy { title }
      ... on DiscountCodeFreeShipping { title }
      ... on DiscountCodeApp { title }
    }
  }
}
"""

TAGS_ADD_MUTATION = """
mutation TagsAdd($id: ID!, $tags: [String!]!) {
  tagsAdd(id: $id, tags: $tags) {
    node { id }
    userErrors { field message }
  }
}
"""


def gql(client: ShopifyClient, query: str, variables: Optional[Dict[str, Any]] = None,
        attempts: int = 5) -> Dict[str, Any]:
    """client.graphql with backoff on THROTTLED (the base client raises on it)."""
    delay = 2.0
    for i in range(attempts):
        try:
            return client.graphql(query, variables or {})
        except RuntimeError as e:
            if "THROTTLED" in str(e) and i < attempts - 1:
                log.warning("Throttled; sleeping %.0fs", delay)
                time.sleep(delay)
                delay = min(delay * 2, 30)
                continue
            raise
    raise RuntimeError("unreachable")


class RewardClassifier:
    """Decides whether a discount code is a Growave reward code.

    Looks each code up once (cached). On the first access-denied error it
    switches to pattern matching for the rest of the run.
    """

    def __init__(self, client: ShopifyClient) -> None:
        self._client = client
        self._cache: Dict[str, bool] = {}
        self.mode = "lookup"

    def is_reward(self, code: str) -> bool:
        key = code.strip().upper()
        if key in self._cache:
            return self._cache[key]

        result: Optional[bool] = None
        if self.mode == "lookup":
            try:
                data = gql(self._client, CODE_LOOKUP_QUERY, {"code": code.strip()})
                node = data.get("codeDiscountNodeByCode") or {}
                title = ((node.get("codeDiscount") or {}).get("title")) or ""
                if node:
                    result = bool(REWARD_TITLE_RE.search(title))
            except RuntimeError as exc:
                if "ACCESS_DENIED" in str(exc) or "read_discounts" in str(exc):
                    log.warning("read_discounts scope missing; falling back to "
                                "reward-code pattern matching for this run")
                    self.mode = "pattern"
                else:
                    raise

        if result is None:  # pattern mode, or the code no longer exists
            result = bool(REWARD_CODE_RE.match(key))

        self._cache[key] = result
        return result


def needed_tags(existing: List[str], has_reward: bool) -> List[str]:
    current = {t.strip().lower() for t in existing}
    wanted = [TAG_DISCOUNT] + ([TAG_REWARD_CHECK] if has_reward else [])
    return [t for t in wanted if t not in current]


def add_tags(client: ShopifyClient, order_gid: str, tags: List[str]) -> None:
    data = gql(client, TAGS_ADD_MUTATION, {"id": order_gid, "tags": tags})
    user_errors = data["tagsAdd"]["userErrors"]
    if user_errors:
        raise RuntimeError(f"tagsAdd userErrors: {user_errors}")


def run(client: ShopifyClient, dry_run: bool = False,
        lookback_days: int = LOOKBACK_DAYS) -> Dict[str, Any]:
    classifier = RewardClassifier(client)
    stats = {
        "orders_fetched": 0,
        "orders_with_codes": 0,
        "orders_tagged": 0,
        "reward_check_count": 0,
        "already_tagged": 0,
    }
    errors: List[dict] = []
    tagged: List[dict] = []

    since = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    order_query = f"created_at:>={since} status:open"
    log.info("Discount tagger started (dry_run=%s, query=%r)", dry_run, order_query)

    cursor = None
    while True:
        variables: dict = {"query": order_query, "first": PAGE_SIZE}
        if cursor:
            variables["after"] = cursor
        page = gql(client, ORDERS_QUERY, variables)["orders"]
        stats["orders_fetched"] += len(page["nodes"])

        for order in page["nodes"]:
            codes = [c for c in (order.get("discountCodes") or []) if c and c.strip()]
            if not codes:
                continue
            stats["orders_with_codes"] += 1
            try:
                has_reward = any(classifier.is_reward(c) for c in codes)
                new_tags = needed_tags(order["tags"], has_reward)
                if not new_tags:
                    stats["already_tagged"] += 1
                    continue
                if not dry_run:
                    add_tags(client, order["id"], new_tags)
                stats["orders_tagged"] += 1
                if TAG_REWARD_CHECK in new_tags:
                    stats["reward_check_count"] += 1
                tagged.append({"order": order["name"], "tags": new_tags, "codes": codes})
                log.info("%s %s -> %s (codes: %s)",
                         "[dry_run] Would tag" if dry_run else "Tagged",
                         order["name"], new_tags, ", ".join(codes))
            except Exception as exc:
                errors.append({"order": order["name"], "error": str(exc)})
                log.error("Failed to tag %s: %s", order["name"], exc)

        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    log.info("Discount tagger done: fetched=%s with_codes=%s tagged=%s reward_check=%s "
             "errors=%s detection=%s", stats["orders_fetched"], stats["orders_with_codes"],
             stats["orders_tagged"], stats["reward_check_count"], len(errors), classifier.mode)
    return {
        "tagger_version": TAGGER_VERSION,
        "dry_run": dry_run,
        "detection": classifier.mode,
        **stats,
        "tagged": tagged,
        "error_count": len(errors),
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Tag recent orders that used discount codes.")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be tagged.")
    parser.add_argument("--lookback-days", type=int, default=LOOKBACK_DAYS,
                        help=f"How many days of open orders to check (default {LOOKBACK_DAYS}).")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s - %(levelname)s - %(message)s", stream=sys.stdout)
    started = datetime.now(timezone.utc).isoformat()
    try:
        summary = run(ShopifyClient(), dry_run=args.dry_run, lookback_days=args.lookback_days)
        ok = summary["error_count"] == 0
        print(json.dumps({"job": "discount_tagger", "ok": ok, "started_at": started,
                          "finished_at": datetime.now(timezone.utc).isoformat(),
                          "summary": summary}, indent=2, default=str))
        return 0 if ok else 1
    except Exception as exc:
        log.exception("Discount tagger failed")
        print(json.dumps({"job": "discount_tagger", "ok": False, "started_at": started,
                          "error": str(exc)}, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
