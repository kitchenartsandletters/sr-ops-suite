# Growave incident - Shopify audit

- Run at: 20261201T170409Z
- Review window: since 2026-11-01 (UTC). Known incident activity: 2026-11-30 09:30 to 21:05 UTC on Nov 30.
- Store: https://castironbooks.myshopify.com

## Discount codes
- Code discounts total: 5163 (active: 2523)
- Created in window: 231 (during known incident hours: 7)
- Edited in window: 9
- Active + unlimited use: 56
- High value (>= 50% or >= $50): 220

## Gift cards
- Gift cards total: 0
- Enabled with balance: 0 (total $0.00)
- Created in window: 0 (not from an order: 0)
- Edited in window: 0
- Deactivated in window (maybe Growave cleanup): 0

## Orders since window start
- Orders: 0
- Paid with gift card: 0
- Heavy discount (>= 40%): 0
- Used a code created in window: 0
- Created by an unusual app: 0

## Live theme
- Files created/edited in window: 0 (scripts/layout/snippets to review: 0)

## Not covered by this script (check by hand in Shopify admin)
- Settings > Apps: Growave's permissions, and any app you don't recognise
- Online Store > Themes > Customize > App embeds: unexpected embeds
- Settings > Notifications > Webhooks, and the store's activity log
- Product/price edits (too noisy to flag automatically here)

## Sections that failed

- gift_cards: Shopify GraphQL error: [{'message': 'Access denied for customer field. Required access: `read_customers` access scope.', 'locations': [{'line': 8, 'column': 7}], 'extensions': {'code': 'ACCESS_DENIED', 'documentation': 'https://shopify.dev/api/usage/access-scopes', 'requiredAccess': '`read_customers

A 403 / access-denied error usually means the app lacks that read_* scope.
