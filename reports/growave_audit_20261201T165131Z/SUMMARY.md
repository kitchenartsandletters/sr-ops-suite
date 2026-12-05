# Growave incident - Shopify audit

- Run at: 20261201T165131Z
- Review window: since 2026-11-01 (UTC). Known incident activity: 2026-11-30 09:30 to 21:05 UTC on Nov 30.
- Store: https://castironbooks.myshopify.com

## Discount codes
- Code discounts total: 0 (active: 0)
- Created in window: 0 (during known incident hours: 0)
- Edited in window: 0
- Active + unlimited use: 0
- High value (>= 50% or >= $50): 0

## Gift cards
- Gift cards total: 0
- Enabled with balance: 0 (total $0.00)
- Created in window: 0 (not from an order: 0)
- Edited in window: 0
- Deactivated in window (maybe Growave cleanup): 0

## Orders since window start
- Orders: 1802
- Paid with gift card: 23
- Heavy discount (>= 40%): 31
- Used a code created in window: 0
- Created by an unusual app: 54

## Live theme
- Files created/edited in window: 258 (scripts/layout/snippets to review: 121)

## Not covered by this script (check by hand in Shopify admin)
- Settings > Apps: Growave's permissions, and any app you don't recognise
- Online Store > Themes > Customize > App embeds: unexpected embeds
- Settings > Notifications > Webhooks, and the store's activity log
- Product/price edits (too noisy to flag automatically here)

## Sections that failed

- discounts: Shopify GraphQL error: [{'message': 'Access denied for codeDiscountNodes field. Required access: Apps must have `read_discounts` access scope.', 'locations': [{'line': 3, 'column': 3}], 'extensions': {'code': 'ACCESS_DENIED', 'documentation': 'https://shopify.dev/api/usage/access-scopes', 'requiredA
- gift_cards: Shopify GraphQL error: [{'message': 'Access denied for giftCards field. Required access: `read_gift_cards` access scope.', 'locations': [{'line': 3, 'column': 3}], 'extensions': {'code': 'ACCESS_DENIED', 'documentation': 'https://shopify.dev/api/usage/access-scopes', 'requiredAccess': '`read_gift_ca

A 403 / access-denied error usually means the app lacks that read_* scope.
