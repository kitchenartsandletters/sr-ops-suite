"""Offline tests for scripts/discount_tagger.py (no Shopify calls).

Run from the repo root:  python -m pytest scripts/test_discount_tagger.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ on path

import discount_tagger as dt  # noqa: E402


class FakeShopify:
    """Answers the tagger's three GraphQL documents from in-memory data."""

    def __init__(self, orders, titles=None, deny_lookup=False):
        self.orders = orders
        self.titles = titles or {}
        self.deny_lookup = deny_lookup
        self.tag_calls = []
        self.lookups = []

    def graphql(self, query, variables=None):
        variables = variables or {}
        if "FetchDiscountedOrders" in query:
            return {"orders": {"nodes": self.orders,
                               "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        if "DiscountByCode" in query:
            self.lookups.append(variables["code"])
            if self.deny_lookup:
                raise RuntimeError(
                    "Shopify GraphQL error: Access denied for codeDiscountNodeByCode "
                    "field. Required access: `read_discounts` access scope. ACCESS_DENIED")
            title = self.titles.get(variables["code"].upper())
            if title is None:
                return {"codeDiscountNodeByCode": None}
            return {"codeDiscountNodeByCode": {"id": "x", "codeDiscount": {"title": title}}}
        if "TagsAdd" in query:
            self.tag_calls.append((variables["id"], variables["tags"]))
            return {"tagsAdd": {"node": {"id": variables["id"]}, "userErrors": []}}
        raise AssertionError("unexpected query")


def order(n, codes, tags=None):
    return {"id": f"gid://shopify/Order/{n}", "name": f"#{n}",
            "tags": tags or [], "discountCodes": codes}


REWARD = {"X1WQ2C3X6M5C": "$20 Off Reward - X1WQ2C3X6M5C"}


def test_tags_reward_and_plain_discounts_by_title():
    sc = FakeShopify([order(1, ["X1WQ2C3X6M5C"]), order(2, ["WELCOME10"]), order(3, [])],
                     titles={**REWARD, "WELCOME10": "Welcome10"})
    out = dt.run(sc)
    assert dict(sc.tag_calls) == {
        "gid://shopify/Order/1": ["discount", "reward-check"],
        "gid://shopify/Order/2": ["discount"],
    }
    assert out["reward_check_count"] == 1 and out["detection"] == "lookup"


def test_skips_orders_already_tagged():
    sc = FakeShopify([order(1, ["X1WQ2C3X6M5C"], tags=["Discount", "reward-check"])],
                     titles=REWARD)
    out = dt.run(sc)
    assert sc.tag_calls == [] and out["already_tagged"] == 1


def test_adds_only_missing_tag():
    sc = FakeShopify([order(1, ["X1WQ2C3X6M5C"], tags=["discount", "preorder"])],
                     titles=REWARD)
    dt.run(sc)
    assert sc.tag_calls == [("gid://shopify/Order/1", ["reward-check"])]


def test_falls_back_to_pattern_without_read_discounts():
    sc = FakeShopify([order(1, ["X1WQ2C3X6M5C"]), order(2, ["Staff40"]),
                      order(3, ["Custom discount"])], deny_lookup=True)
    out = dt.run(sc)
    assert out["detection"] == "pattern"
    assert len(sc.lookups) == 1  # stops looking up after the first denial
    calls = dict(sc.tag_calls)
    assert calls["gid://shopify/Order/1"] == ["discount", "reward-check"]
    assert calls["gid://shopify/Order/2"] == ["discount"]
    assert calls["gid://shopify/Order/3"] == ["discount"]


def test_klaviyo_code_is_not_a_reward():
    sc = FakeShopify([order(1, ["6JHSQ8PS"])],
                     titles={"6JHSQ8PS": "WELCOME10 (2026-11-30 19:52)"})
    dt.run(sc)
    assert sc.tag_calls == [("gid://shopify/Order/1", ["discount"])]


def test_dry_run_writes_nothing():
    sc = FakeShopify([order(1, ["X1WQ2C3X6M5C"])], titles=REWARD)
    out = dt.run(sc, dry_run=True)
    assert sc.tag_calls == [] and out["orders_tagged"] == 1 and out["dry_run"] is True


def test_tag_failure_is_reported_not_raised():
    class FailingTags(FakeShopify):
        def graphql(self, query, variables=None):
            if "TagsAdd" in query:
                raise RuntimeError("Access denied for tagsAdd field. ACCESS_DENIED")
            return super().graphql(query, variables)

    sc = FailingTags([order(1, ["X1WQ2C3X6M5C"]), order(2, ["WELCOME10"])], titles=REWARD)
    out = dt.run(sc)
    assert out["error_count"] == 2 and out["orders_tagged"] == 0
