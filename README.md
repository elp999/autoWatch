# autoWatch
gives instant updates to new car listings

## Version 2
- Minimum price applies to provider queries and local filtering. Old profiles default to zero.
- Remove car suppresses its VIN per profile, including future alerts; reset removed cars allows rediscovery.
- Listing URLs are normalized with alternate provider links and a manual VIN search. Stale means availability unconfirmed, not sold.
- Set MARKETCHECK_API_KEY in your private .env to enable optional MarketCheck inventory alongside Auto.dev. Each has its own monthly request cap; external billing is separate.
- Cars.com, Facebook Marketplace, Carvana, CarGurus, AutoTrader, CarMax and AutoTempest are manual outbound links, not automated sources.
- Existing SQLite databases are migrated on startup. Back up before deploying.
- Test locally in demo mode: cd backend && ../.venv/bin/python -m unittest -v. Build frontend with npm run build in frontend.

## Operating modes
- MODE=demo: offline generated fixtures, demo.sqlite3, no Discord.
- MODE=sandbox: MarketCheck sample API using MARKETCHECK_API_DEMO, sandbox.sqlite3, no Auto.dev or Discord. New profiles are paused by default; use Scan now. The small sandbox dataset may not match narrow Golf R filters.
- MODE=live: production API keys AUTO_DEV_API_KEY and optional MARKETCHECK_API_KEY, live.sqlite3, Discord if configured.
- Restart after switching mode. Leave DB_PATH unset for automatic database separation; if overriding it, use different files for each mode.
- Sandbox documentation: https://docs.marketcheck.com/docs/get-started/api/sandbox

## Independent provider settings
Auto.dev defaults to 1000 calls per UTC calendar month, 120 minutes between scans per profile and two pages per scan. MarketCheck defaults to 500 calls, 360 minutes and two pages. Each provider has a separate persistent budget; all profiles and manual scans share that provider's allowance. Dashboard settings override environment defaults and are saved in the current mode's database. Legacy shared counts are conservatively reserved against each applicable provider once; the actual historical split cannot be reconstructed. Usage counts attempted outbound requests, not the provider's billing ledger. A provider stops requesting pages when its allowance is exhausted.
Optional environment defaults: AUTO_DEV_MONTHLY_LIMIT, AUTO_DEV_INTERVAL, AUTO_DEV_MAX_PAGES, MARKETCHECK_MONTHLY_LIMIT, MARKETCHECK_INTERVAL, MARKETCHECK_MAX_PAGES. Demo continues to use the profile interval. Live and sandbox use provider intervals.

## Search radius and provider quotes
- MARKETCHECK_MAX_RADIUS=100 and MARKETCHECK_SANDBOX_MAX_RADIUS=1000 are the default caps in miles. Set these to your subscription's permitted radius (1–1000). Restart after editing .env. Auto.dev retains the profile radius.
- A vehicle is stored once per profile and VIN, with separate provider observations, URLs, prices and observation timestamps. The displayed quote is the most recently observed matching quote; ties prefer the lower price. Historical observations and links are not proof of current availability.
- Price-drop alerts compare the same provider and dealer only. The first observation from an additional provider establishes its own baseline, not a price change. Legacy price history is preserved and labeled Legacy (unknown); previously overwritten quotes cannot be recovered without new scans.
- Back up SQLite before upgrading. The prices table gains a source column automatically and existing rows are retained.
