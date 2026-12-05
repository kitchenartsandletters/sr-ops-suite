# Discount Tagger Cron Worker

This Railway worker runs `scripts/discount_tagger.py` on a schedule. It was added
in December 2026 for the Growave security incident.

## What it does

Every run looks at open orders from the last 3 days and adds tags:

- `discount`: the order used a discount code
- `reward-check`: the order used a Growave loyalty reward code. The shipping team
  checks the shipping address against the customer's history before printing the
  packing slip.

It only adds tags (never removes or overwrites them) and skips orders already
tagged, so it is safe to run often.

## Deployment

1. Merge to the branch Railway builds from.
2. In Railway, create a new service:
   - "Deploy from GitHub repo", pointing at this repo
   - Dockerfile path: `cron/discount_tagger/Dockerfile`
3. Add env vars (same as the other sr-ops-suite workers):
   - `SHOP_URL`
   - `SHOPIFY_CLIENT_ID`
   - `SHOPIFY_CLIENT_SECRET`
   - `SHOPIFY_API_VERSION`
4. Enable Cron: `*/15 * * * *` (every 15 minutes)

## Shopify app scopes

The app behind `SHOPIFY_CLIENT_ID` needs:

- `read_orders` (required)
- `write_orders` (required to add tags)
- `read_discounts` (optional; recognises reward codes by name instead of by code shape)

## Checking it

Logs: Railway → discount-tagger → Logs. Each run ends with a JSON summary;
`"ok": true` means every order was handled. A run with any tagging error exits
with status 1, so Railway shows it as failed.

Try it locally first: `python scripts/discount_tagger.py --dry-run`

Tests: `python -m pytest scripts/test_discount_tagger.py`

## Removing it

When the Growave incident is closed (plus 30 days), delete the Railway service.
The tags already on orders stay.
