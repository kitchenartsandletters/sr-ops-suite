# Growave incident - Shopify audit

- Run at: 20261205T153017Z
- Review window: since 2026-11-01 (UTC). Known incident activity: 2026-11-30 09:30 to 21:05 UTC on Nov 30.
- Store: https://castironbooks.myshopify.com

## Discount codes
- Code discounts total: 5190 (active: 2529)
- Created in window: 258 (during known incident hours: 7)
- Edited in window: 11
- Active + unlimited use: 56 (open to any customer: 38)
- Active codes by eligibility: all customers 99, specific customers 2430
- High value (>= 50% or >= $50): 220

## Gift cards
- Gift cards total: 1538
- Enabled with balance: 883 (total $51,974.85)
- Created in window: 27 (not from an order: 1)
- Edited in window: 22
- Deactivated in window (maybe Growave cleanup): 2

## Orders since window start - SKIPPED

## Live theme - SKIPPED

## Customers created since window start - FAILED (see below)

## Not covered by this script (check by hand in Shopify admin)
- Settings > Apps: Growave's permissions, and any app you don't recognise
- Online Store > Themes > Customize > App embeds: unexpected embeds
- Settings > Notifications > Webhooks, and the store's activity log
- Product/price edits (too noisy to flag automatically here)

## Sections that failed

- customers: Shopify GraphQL error: [{'message': 'Access denied for customers field.', 'locations': [{'line': 3, 'column': 3}], 'extensions': {'code': 'ACCESS_DENIED', 'documentation': 'https://shopify.dev/api/usage/access-scopes'}, 'path': ['customers']}]

A 403 / access-denied error usually means the app lacks that read_* scope.
