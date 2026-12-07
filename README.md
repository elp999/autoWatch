# autoWatch
gives instant updates to new car listings

## Version 2
- Minimum price applies to provider queries and local filtering. Old profiles default to zero.
- Remove car suppresses its VIN per profile, including future alerts; reset removed cars allows rediscovery.
- Listing URLs are normalized with alternate provider links and a manual VIN search. Stale means availability unconfirmed, not sold.
- Set MARKETCHECK_API_KEY in your private .env to enable optional MarketCheck inventory alongside Auto.dev. Both share the monthly request cap; external billing is separate.
- Cars.com, Facebook Marketplace, Carvana, CarGurus, AutoTrader, CarMax and AutoTempest are manual outbound links, not automated sources.
- Existing SQLite databases are migrated on startup. Back up before deploying.
- Test locally in demo mode: cd backend && ../.venv/bin/python -m unittest -v. Build frontend with npm run build in frontend.
