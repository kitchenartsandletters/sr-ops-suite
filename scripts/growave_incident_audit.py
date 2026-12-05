#!/usr/bin/env python3
"""
growave_incident_audit.py

READ-ONLY audit of the Shopify store in response to the Growave security
incident (unusual activity flagged 2026-11-30 09:30 UTC; Growave closed the
identified access paths 2026-11-30 21:05 UTC; start of attacker access NOT yet
established by Growave).

The attacker could act as the Growave app on merchant stores and also read
Growave's databases. This script looks for evidence of misuse in Shopify:

  1. Discount codes      - every code discount (all of them may be exposed via
                           price-rule read access); flags ones created/edited
                           in the window, high-value, or unlimited-use.
  2. Gift cards          - every gift card; flags ones created/edited in the
                           window and lists enabled cards with balance.
  3. Orders              - orders since --since; flags gift-card payments,
                           heavy discounts, codes created in the window, and
                           orders created by an unusual app.
  4. Theme files         - files in the live (MAIN) theme edited since --since
                           (skimmer / injected-script check).

Nothing here writes to Shopify: queries only, no mutations.

Output (default ./reports/growave_audit_<UTC timestamp>/):
  discounts.csv, gift_cards.csv, orders.csv, theme_files.csv, SUMMARY.md
discounts.csv contains plaintext discount codes - keep it internal.

Usage (from repo root, same .env as the other scripts):
  python scripts/growave_incident_audit.py
  python scripts/growave_incident_audit.py --since 2026-10-01
  python scripts/growave_incident_audit.py --skip theme
  python scripts/growave_incident_audit.py --env-file .env.incident

Needs the app's Admin API scopes: read_discounts, read_gift_cards,
read_orders, read_themes, and read_customers for the customers section. A section whose scope is missing is reported as
an error in SUMMARY.md; the other sections still run.
"""

import argparse
import csv
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from dotenv import load_dotenv

from shopify_client import ShopifyClient

env_path = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(env_path)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger("growave_audit")

INCIDENT_FLAGGED = datetime(2026, 11, 30, 9, 30, tzinfo=timezone.utc)
INCIDENT_CLOSED = datetime(2026, 11, 30, 21, 5, tzinfo=timezone.utc)

HIGH_PCT = 0.5          # >= 50% off
HIGH_AMOUNT = 50.0      # >= $50 off
HEAVY_ORDER_DISCOUNT = 0.4  # discounts >= 40% of subtotal
NORMAL_ORDER_APPS = {"online store", "point of sale", "shopify pos", "draft orders", "shop"}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def gql(client: ShopifyClient, query: str, variables: Optional[Dict[str, Any]] = None,
        attempts: int = 6) -> Dict[str, Any]:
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


def paginate(client: ShopifyClient, query: str, root: str,
             variables: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    after = None
    while True:
        data = gql(client, query, {**(variables or {}), "after": after})
        conn = data[root]
        out.extend(conn["nodes"])
        if not conn["pageInfo"]["hasNextPage"]:
            return out
        after = conn["pageInfo"]["endCursor"]


def ts(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def in_window(dt: Optional[datetime], since: datetime) -> bool:
    return dt is not None and dt >= since


def write_csv(path: Path, rows: List[Dict[str, Any]], header: List[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    log.info("Wrote %s (%d rows)", path, len(rows))


# --------------------------------------------------------------------------- #
# 1. Discounts
# --------------------------------------------------------------------------- #

_DISCOUNT_COMMON = """
  title status createdAt updatedAt startsAt endsAt usageLimit asyncUsageCount
  codesCount { count }
  codes(first: 3) { nodes { code } }
  customerSelection { __typename }
  combinesWith { orderDiscounts productDiscounts shippingDiscounts }
"""

DISCOUNTS_QUERY = f"""
query Discounts($after: String) {{
  codeDiscountNodes(first: 50, after: $after, sortKey: UPDATED_AT, reverse: true) {{
    nodes {{
      id
      codeDiscount {{
        __typename
        ... on DiscountCodeBasic {{
          {_DISCOUNT_COMMON}
          appliesOncePerCustomer
          minimumRequirement {{
            __typename
            ... on DiscountMinimumSubtotal {{ greaterThanOrEqualToSubtotal {{ amount }} }}
            ... on DiscountMinimumQuantity {{ greaterThanOrEqualToQuantity }}
          }}
          customerGets {{
            value {{
              __typename
              ... on DiscountPercentage {{ percentage }}
              ... on DiscountAmount {{ amount {{ amount }} appliesOnEachItem }}
            }}
          }}
        }}
        ... on DiscountCodeBxgy {{ {_DISCOUNT_COMMON} }}
        ... on DiscountCodeFreeShipping {{ {_DISCOUNT_COMMON} }}
        ... on DiscountCodeApp {{
          {_DISCOUNT_COMMON}
          appDiscountType {{ title app {{ title }} }}
        }}
      }}
    }}
    pageInfo {{ hasNextPage endCursor }}
  }}
}}
"""

DISCOUNT_HEADER = ["flags", "title", "type", "status", "codes_sample", "codes_count",
                   "value", "eligibility", "once_per_customer", "minimum", "combines_with",
                   "usage_limit", "times_used", "created_at", "updated_at",
                   "starts_at", "ends_at", "app", "id"]


def audit_discounts(client: ShopifyClient, since: datetime) -> List[Dict[str, Any]]:
    rows = []
    for n in paginate(client, DISCOUNTS_QUERY, "codeDiscountNodes"):
        d = n.get("codeDiscount") or {}
        value, high = "", False
        v = ((d.get("customerGets") or {}).get("value")) or {}
        if v.get("__typename") == "DiscountPercentage":
            pct = float(v["percentage"])
            value, high = f"{pct:.0%}", pct >= HIGH_PCT
        elif v.get("__typename") == "DiscountAmount":
            amt = float(v["amount"]["amount"])
            value, high = f"${amt:.2f}", amt >= HIGH_AMOUNT
        elif d.get("__typename") == "DiscountCodeFreeShipping":
            value = "free shipping"

        app = ((d.get("appDiscountType") or {}).get("app") or {}).get("title", "")
        elig = {"DiscountCustomerAll": "all customers",
                "DiscountCustomers": "specific customers",
                "DiscountCustomerSegments": "customer segments"}.get(
            (d.get("customerSelection") or {}).get("__typename", ""), "")
        mr = d.get("minimumRequirement") or {}
        if mr.get("__typename") == "DiscountMinimumSubtotal":
            minimum = f"${float(mr['greaterThanOrEqualToSubtotal']['amount']):.2f} subtotal"
        elif mr.get("__typename") == "DiscountMinimumQuantity":
            minimum = f"{mr['greaterThanOrEqualToQuantity']} items"
        else:
            minimum = ""
        cw = d.get("combinesWith") or {}
        combines = ", ".join(k.replace("Discounts", "") for k in
                             ("orderDiscounts", "productDiscounts", "shippingDiscounts") if cw.get(k))
        created, updated = ts(d.get("createdAt")), ts(d.get("updatedAt"))
        flags = []
        if in_window(created, since):
            flags.append("CREATED_IN_WINDOW")
        elif in_window(updated, since):
            flags.append("EDITED_IN_WINDOW")
        if high:
            flags.append("HIGH_VALUE")
        if d.get("status") == "ACTIVE" and d.get("usageLimit") is None:
            flags.append("UNLIMITED_USE")
            if elig == "all customers":
                flags.append("OPEN_TO_ANYONE")
        if created and INCIDENT_FLAGGED <= created <= INCIDENT_CLOSED:
            flags.append("DURING_KNOWN_INCIDENT")

        rows.append({
            "flags": " ".join(flags),
            "title": d.get("title", ""),
            "type": d.get("__typename", ""),
            "status": d.get("status", ""),
            "codes_sample": " ".join(c["code"] for c in (d.get("codes") or {}).get("nodes", [])),
            "codes_count": (d.get("codesCount") or {}).get("count", ""),
            "value": value,
            "eligibility": elig,
            "once_per_customer": d.get("appliesOncePerCustomer", ""),
            "minimum": minimum,
            "combines_with": combines,
            "usage_limit": d.get("usageLimit") if d.get("usageLimit") is not None else "none",
            "times_used": d.get("asyncUsageCount", ""),
            "created_at": d.get("createdAt", ""),
            "updated_at": d.get("updatedAt", ""),
            "starts_at": d.get("startsAt", ""),
            "ends_at": d.get("endsAt", ""),
            "app": app,
            "id": n["id"],
        })
    return rows


# --------------------------------------------------------------------------- #
# 2. Gift cards
# --------------------------------------------------------------------------- #

GIFT_CARDS_QUERY = """
query GiftCards($after: String) {
  giftCards(first: 100, after: $after, sortKey: UPDATED_AT, reverse: true) {
    nodes {
      id lastCharacters enabled createdAt updatedAt deactivatedAt expiresOn note
      balance { amount currencyCode }
      initialValue { amount }
      order { name }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""

GIFT_CARD_HEADER = ["flags", "last_chars", "enabled", "balance", "initial_value",
                    "order", "note", "created_at", "updated_at",
                    "deactivated_at", "expires_on", "id"]


def audit_gift_cards(client: ShopifyClient, since: datetime) -> List[Dict[str, Any]]:
    rows = []
    for g in paginate(client, GIFT_CARDS_QUERY, "giftCards"):
        created, updated = ts(g.get("createdAt")), ts(g.get("updatedAt"))
        bal = float((g.get("balance") or {}).get("amount") or 0)
        init = float((g.get("initialValue") or {}).get("amount") or 0)
        flags = []
        if in_window(created, since):
            flags.append("CREATED_IN_WINDOW")
            if not g.get("order"):
                flags.append("NOT_FROM_AN_ORDER")
        elif in_window(updated, since):
            flags.append("EDITED_IN_WINDOW")
        if g.get("deactivatedAt") and in_window(ts(g["deactivatedAt"]), since):
            flags.append("DEACTIVATED_IN_WINDOW")  # possibly Growave's cleanup
        if g.get("enabled") and bal > 0:
            flags.append("LIVE_BALANCE")
        rows.append({
            "flags": " ".join(flags),
            "last_chars": g.get("lastCharacters", ""),
            "enabled": g.get("enabled"),
            "balance": f"{bal:.2f}",
            "initial_value": f"{init:.2f}",
            "order": (g.get("order") or {}).get("name", ""),
            "note": g.get("note") or "",
            "created_at": g.get("createdAt", ""),
            "updated_at": g.get("updatedAt", ""),
            "deactivated_at": g.get("deactivatedAt") or "",
            "expires_on": g.get("expiresOn") or "",
            "id": g["id"],
        })
    return rows


# --------------------------------------------------------------------------- #
# 3. Orders
# --------------------------------------------------------------------------- #

ORDERS_QUERY = """
query Orders($after: String, $q: String!) {
  orders(first: 100, after: $after, query: $q, sortKey: CREATED_AT) {
    nodes {
      id name createdAt email displayFinancialStatus
      discountCodes
      paymentGatewayNames
      app { name }
      subtotalPriceSet { shopMoney { amount } }
      totalDiscountsSet { shopMoney { amount } }
      totalPriceSet { shopMoney { amount } }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""

ORDER_HEADER = ["flags", "order", "created_at", "email", "financial_status", "app",
                "gateways", "discount_codes", "subtotal", "discounts", "total", "id"]


def audit_orders(client: ShopifyClient, since: datetime,
                 window_codes: set) -> List[Dict[str, Any]]:
    q = f"created_at:>='{since.strftime('%Y-%m-%dT%H:%M:%SZ')}'"
    rows = []
    for o in paginate(client, ORDERS_QUERY, "orders", {"q": q}):
        sub = float(o["subtotalPriceSet"]["shopMoney"]["amount"] or 0)
        disc = float(o["totalDiscountsSet"]["shopMoney"]["amount"] or 0)
        gateways = [g.lower() for g in (o.get("paymentGatewayNames") or [])]
        codes = o.get("discountCodes") or []
        app = (o.get("app") or {}).get("name", "") or ""
        flags = []
        if any("gift" in g for g in gateways):
            flags.append("GIFT_CARD_PAYMENT")
        # subtotalPriceSet is after discounts, so pre-discount = sub + disc
        if disc > 0 and disc / (sub + disc) >= HEAVY_ORDER_DISCOUNT:
            flags.append("HEAVY_DISCOUNT")
        if any(c.upper() in window_codes for c in codes):
            flags.append("USED_CODE_CREATED_IN_WINDOW")
        if app and app.lower() not in NORMAL_ORDER_APPS:
            flags.append("UNUSUAL_APP")
        rows.append({
            "flags": " ".join(flags),
            "order": o["name"],
            "created_at": o["createdAt"],
            "email": o.get("email") or "",
            "financial_status": o.get("displayFinancialStatus", ""),
            "app": app,
            "gateways": ", ".join(o.get("paymentGatewayNames") or []),
            "discount_codes": ", ".join(codes),
            "subtotal": f"{sub:.2f}",
            "discounts": f"{disc:.2f}",
            "total": o["totalPriceSet"]["shopMoney"]["amount"],
            "id": o["id"],
        })
    return rows


# --------------------------------------------------------------------------- #
# 5. Customers (Growave Dec 4 update: customer records and account activation
#    links were created on some merchant stores, from about Nov 26-27)
# --------------------------------------------------------------------------- #

EARLIEST_ACTIVITY = datetime(2026, 11, 26, tzinfo=timezone.utc)

CUSTOMERS_QUERY = """
query Customers($after: String, $q: String!) {
  customers(first: 100, after: $after, query: $q, sortKey: CREATED_AT) {
    nodes {
      id createdAt updatedAt state verifiedEmail numberOfOrders tags note
      defaultEmailAddress { emailAddress marketingState }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""

CUSTOMER_HEADER = ["flags", "email", "state", "verified_email", "orders", "tags", "note",
                   "created_at", "updated_at", "id"]


def audit_customers(client: ShopifyClient, since: datetime) -> List[Dict[str, Any]]:
    q = f"created_at:>='{since.strftime('%Y-%m-%dT%H:%M:%SZ')}'"
    rows = []
    for c in paginate(client, CUSTOMERS_QUERY, "customers", {"q": q}):
        created = ts(c.get("createdAt"))
        orders = int(c.get("numberOfOrders") or 0)
        flags = ["CREATED_IN_WINDOW"]
        if created and created >= EARLIEST_ACTIVITY:
            flags.append("SINCE_EARLIEST_ACTIVITY")
        if created and EARLIEST_ACTIVITY <= created <= INCIDENT_CLOSED:
            flags.append("DURING_INCIDENT")
        if orders == 0:
            flags.append("NO_ORDERS")
        if c.get("state") in ("INVITED", "ENABLED") and orders == 0:
            flags.append("ACCOUNT_WITHOUT_ORDERS")
        rows.append({
            "flags": " ".join(flags),
            "email": ((c.get("defaultEmailAddress") or {}).get("emailAddress")) or "",
            "state": c.get("state", ""),
            "verified_email": c.get("verifiedEmail"),
            "orders": orders,
            "tags": ", ".join(c.get("tags") or []),
            "note": (c.get("note") or "").replace("\n", " ")[:200],
            "created_at": c.get("createdAt", ""),
            "updated_at": c.get("updatedAt", ""),
            "id": c["id"],
        })
    return rows


# --------------------------------------------------------------------------- #
# 4. Theme files
# --------------------------------------------------------------------------- #

THEMES_QUERY = """
{ themes(first: 50) { nodes { id name role updatedAt } } }
"""

THEME_FILES_QUERY = """
query ThemeFiles($id: ID!, $after: String) {
  theme(id: $id) {
    files(first: 250, after: $after) {
      nodes { filename updatedAt createdAt size }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

THEME_HEADER = ["flags", "theme", "filename", "updated_at", "created_at", "size"]


def audit_theme(client: ShopifyClient, since: datetime) -> List[Dict[str, Any]]:
    themes = gql(client, THEMES_QUERY)["themes"]["nodes"]
    main = next((t for t in themes if t["role"] == "MAIN"), None)
    if not main:
        raise RuntimeError("No MAIN theme found")
    rows, after = [], None
    while True:
        conn = gql(client, THEME_FILES_QUERY, {"id": main["id"], "after": after})["theme"]["files"]
        for f in conn["nodes"]:
            upd, crt = ts(f.get("updatedAt")), ts(f.get("createdAt"))
            if not (in_window(upd, since) or in_window(crt, since)):
                continue
            flags = ["CREATED_IN_WINDOW" if in_window(crt, since) else "EDITED_IN_WINDOW"]
            name = f["filename"]
            if name.endswith((".js", ".js.liquid")) or name.startswith(("layout/", "snippets/")):
                flags.append("REVIEW_FOR_INJECTED_SCRIPT")
            rows.append({"flags": " ".join(flags), "theme": main["name"], "filename": name,
                         "updated_at": f.get("updatedAt", ""), "created_at": f.get("createdAt", ""),
                         "size": f.get("size", "")})
        if not conn["pageInfo"]["hasNextPage"]:
            return rows
        after = conn["pageInfo"]["endCursor"]


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def count_flag(rows: List[Dict[str, Any]], flag: str) -> int:
    return sum(1 for r in rows if flag in r["flags"].split())


def main() -> None:
    p = argparse.ArgumentParser(description="Read-only Shopify audit for the Growave incident.")
    p.add_argument("--since", default="2026-11-01",
                   help="Start of the review window, YYYY-MM-DD (UTC). Default 2026-11-01.")
    p.add_argument("--out", default=None, help="Output directory.")
    p.add_argument("--skip", nargs="*", default=[],
                   choices=["discounts", "gift_cards", "orders", "theme", "customers"])
    p.add_argument("--env-file", default=None,
                   help="Extra env file whose values OVERRIDE .env, e.g. .env.incident "
                        "holding the read-only incident app's SHOPIFY_CLIENT_ID/SECRET.")
    args = p.parse_args()

    if args.env_file:
        ef = Path(args.env_file)
        if not ef.is_file():
            raise SystemExit(f"--env-file not found: {ef}")
        load_dotenv(ef, override=True)
        log.info("Loaded credentials override from %s", ef)

    since = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out or f"reports/growave_audit_{stamp}")
    out.mkdir(parents=True, exist_ok=True)

    client = ShopifyClient()
    client.validate_connection()

    results: Dict[str, Any] = {}
    errors: Dict[str, str] = {}

    def run(name: str, fn: Callable[[], List[Dict[str, Any]]], header: List[str],
            skip_key: Optional[str] = None) -> None:
        if (skip_key or name) in args.skip:
            return
        log.info("Auditing %s ...", name)
        try:
            rows = fn()
            rows.sort(key=lambda r: (r["flags"] == "", r.get("created_at", "")))  # flagged first
            write_csv(out / f"{name}.csv", rows, header)
            results[name] = rows
        except Exception as e:  # keep going; report the failure
            log.error("%s failed: %s", name, e)
            errors[name] = str(e)

    run("discounts", lambda: audit_discounts(client, since), DISCOUNT_HEADER)
    window_codes = {
        c.upper()
        for r in results.get("discounts", [])
        if "CREATED_IN_WINDOW" in r["flags"].split()
        for c in r["codes_sample"].split()
    }
    run("gift_cards", lambda: audit_gift_cards(client, since), GIFT_CARD_HEADER)
    run("orders", lambda: audit_orders(client, since, window_codes), ORDER_HEADER)
    run("theme_files", lambda: audit_theme(client, since), THEME_HEADER, skip_key="theme")
    run("customers", lambda: audit_customers(client, since), CUSTOMER_HEADER)

    d = results.get("discounts", [])
    g = results.get("gift_cards", [])
    o = results.get("orders", [])
    t = results.get("theme_files", [])
    cu = results.get("customers", [])
    from collections import Counter as _C
    live_gc_total = sum(float(r["balance"]) for r in g if "LIVE_BALANCE" in r["flags"].split())

    lines = [
        "# Growave incident - Shopify audit",
        "",
        f"- Run at: {stamp}",
        f"- Review window: since {since.date()} (UTC). Known incident activity: "
        f"{INCIDENT_FLAGGED:%Y-%m-%d %H:%M} to {INCIDENT_CLOSED:%H:%M} UTC on Nov 30.",
        f"- Store: {client.base_url.split('/admin')[0]}",
        "",
        "## Discount codes",
        f"- Code discounts total: {len(d)} (active: {sum(1 for r in d if r['status'] == 'ACTIVE')})",
        f"- Created in window: {count_flag(d, 'CREATED_IN_WINDOW')}"
        f" (during known incident hours: {count_flag(d, 'DURING_KNOWN_INCIDENT')})",
        f"- Edited in window: {count_flag(d, 'EDITED_IN_WINDOW')}",
        f"- Active + unlimited use: {count_flag(d, 'UNLIMITED_USE')}"
        f" (open to any customer: {count_flag(d, 'OPEN_TO_ANYONE')})",
        "- Active codes by eligibility: " + ", ".join(
            f"{k or 'unknown'} {v}" for k, v in sorted(
                __import__('collections').Counter(
                    r['eligibility'] for r in d if r['status'] == 'ACTIVE').items())),
        f"- High value (>= {HIGH_PCT:.0%} or >= ${HIGH_AMOUNT:.0f}): {count_flag(d, 'HIGH_VALUE')}",
        "",
        "## Gift cards",
        f"- Gift cards total: {len(g)}",
        f"- Enabled with balance: {count_flag(g, 'LIVE_BALANCE')} (total ${live_gc_total:,.2f})",
        f"- Created in window: {count_flag(g, 'CREATED_IN_WINDOW')}"
        f" (not from an order: {count_flag(g, 'NOT_FROM_AN_ORDER')})",
        f"- Edited in window: {count_flag(g, 'EDITED_IN_WINDOW')}",
        f"- Deactivated in window (maybe Growave cleanup): {count_flag(g, 'DEACTIVATED_IN_WINDOW')}",
        "",
        "## Orders since window start",
        f"- Orders: {len(o)}",
        f"- Paid with gift card: {count_flag(o, 'GIFT_CARD_PAYMENT')}",
        f"- Heavy discount (>= {HEAVY_ORDER_DISCOUNT:.0%}): {count_flag(o, 'HEAVY_DISCOUNT')}",
        f"- Used a code created in window: {count_flag(o, 'USED_CODE_CREATED_IN_WINDOW')}",
        f"- Created by an unusual app: {count_flag(o, 'UNUSUAL_APP')}",
        "",
        "## Live theme",
        f"- Files created/edited in window: {len(t)}"
        f" (scripts/layout/snippets to review: {count_flag(t, 'REVIEW_FOR_INJECTED_SCRIPT')})",
        "",
        "## Customers created since window start",
        f"- Customers created: {len(cu)}"
        f" (since Nov 26: {count_flag(cu, 'SINCE_EARLIEST_ACTIVITY')},"
        f" during Nov 26-30 incident: {count_flag(cu, 'DURING_INCIDENT')})",
        f"- With no orders: {count_flag(cu, 'NO_ORDERS')}"
        f" (invited or enabled accounts with no orders: {count_flag(cu, 'ACCOUNT_WITHOUT_ORDERS')})",
        "- Created per day: " + ", ".join(
            f"{k} {v}" for k, v in sorted(_C(r['created_at'][:10] for r in cu).items())),
        "",
        "## Not covered by this script (check by hand in Shopify admin)",
        "- Settings > Apps: Growave's permissions, and any app you don't recognise",
        "- Online Store > Themes > Customize > App embeds: unexpected embeds",
        "- Settings > Notifications > Webhooks, and the store's activity log",
        "- Product/price edits (too noisy to flag automatically here)",
    ]
    if errors:
        lines += ["", "## Sections that failed", ""]
        lines += [f"- {k}: {v[:300]}" for k, v in errors.items()]
        lines += ["", "A 403 / access-denied error usually means the app lacks that read_* scope."]
    def status(key: str, name: str) -> str:
        if name in errors:
            return "FAILED (see below)"
        if (key in args.skip) or name not in results:
            return "SKIPPED"
        return ""

    marks = {"## Discount codes": status("discounts", "discounts"),
             "## Gift cards": status("gift_cards", "gift_cards"),
             "## Orders since window start": status("orders", "orders"),
             "## Live theme": status("theme", "theme_files"),
             "## Customers created since window start": status("customers", "customers")}
    trimmed, drop = [], False
    for ln in lines:
        if ln in marks:
            drop = bool(marks[ln])
            trimmed.append(ln + (f" - {marks[ln]}" if marks[ln] else ""))
            continue
        if ln.startswith("## "):
            drop = False
        if not (drop and ln.startswith("- ")):
            trimmed.append(ln)
    lines = trimmed
    (out / "SUMMARY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nFiles in: {out.resolve()}")


if __name__ == "__main__":
    main()
