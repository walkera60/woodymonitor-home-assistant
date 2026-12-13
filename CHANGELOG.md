# Changelog

## 1.2.0

- Publish the active HA integration's bounded API retry, stale-data handling, shared attribute recording policy and native statistics metadata.
- Add a configurable recovery package generator for the Silo Forecast, authoritative pellet totals, timer and cleaning outlook, alarms, utility meters and dashboard graphs.
- Add private export/import for forecast state and generated installation settings.
- Remove the installation-specific Woody URL default from the integration config flow.
- Document exact migration with Home Assistant backups, including Recorder history.

## 1.1.0

- Add an optional, read-only silo forecast model example using historical consumption cycles and a smoothed recent-use fallback.
- Allow Home Assistant entity IDs, database and state-file paths, and time zone to be supplied at runtime.
- Keep refill and cycle history in a local persistent JSON file; do not publish installation data.
