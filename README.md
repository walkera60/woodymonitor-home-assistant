# Woody Monitor for Home Assistant

Version **1.2.0** of the Home Assistant integration and recovery package for Woody Monitor pellet burner systems.

## Integration features

- Local connection to Woody Monitor through its REST API
- Live burner sensors and controller settings
- Burner fault, low-pellet and connection binary sensors
- Burner start/stop controls and editable controller parameters
- Local polling, with bounded request timeouts and retry of safe GET requests
- Stale-data indication; old values stop being available after the freshness window
- Optional read-only Silo Forecast, timer status, cleaning outlook and alarms package

The integration communicates with the Woody Monitor service, not directly with the burner serial port. No cloud account is required.

## Install the integration

### HACS

1. In Home Assistant, open **HACS → Integrations → Custom repositories**.
2. Add `walkera60/woodymonitor-home-assistant` with category **Integration**.
3. Install **Woody Monitor** and restart Home Assistant as requested by HACS.
4. Add the Woody Monitor integration under **Settings → Devices & services**.
5. Enter the Woody Monitor base URL, such as `http://<woody-monitor-host>:8080`.

### Manual

Copy `custom_components/woody_monitor` into `<HA-config>/custom_components/woody_monitor`, then restart Home Assistant and add the integration using the URL above.

The config flow asks for the URL; the repository contains no installation-specific host default.

## Generate a complete Woody Monitor package

The generator creates an installation-specific package locally. It does not write to a running Home Assistant instance and does not change `configuration.yaml`.

1. On a computer with Python 3.10 or later, download this repository or the release archive.
2. Run:

   ```sh
   python tools/install_silo_forecast.py --output /path/to/ha-config
   ```

   On Windows, use the Home Assistant Samba share as `--output`. The generator prompts for the Woody Monitor URL, weather entity, outdoor temperature and wind entities, silo capacity, initial daily-use fallback, timezone, historical counter anchor and notification action. It also suggests the stable entity IDs created by this integration.

3. Review the generated files:

   - `packages/woody_monitor_recovery.yaml`: authoritative pellet total, utility meters, hourly forecast, timer and cleaning REST sensors, hourly update and alarm automation.
   - `www/pellet_weather_model.py`: read-only SQLite statistics model; its persistent JSON state lives separately at the configured path.
   - `dashboards/woody_monitor.yaml`: core-card dashboard with silo level, the same Remaining Days sensor used by its forecast graph, timer, burner alarms and cleaning outlook.
   - `woody_monitor_forecast_settings.json`: private installation settings for reinstallation; keep it out of GitHub.

4. Make sure your existing `configuration.yaml` includes packages (merge this into an existing `homeassistant:` section; do not add a duplicate key):

   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```

5. Add the generated dashboard using Home Assistant's YAML dashboard setup, then validate the configuration in **Developer tools → YAML**. Reload the affected YAML integrations or restart Home Assistant during your planned installation window.

The package uses Home Assistant's built-in `rest`, `template`, `command_line`, `utility_meter` and automation features. It adds no Python dependencies. The forecast reads Recorder's SQLite database in read-only mode no more than hourly, writes only its small persistent model JSON, and sends no burner commands.

### Forecast behavior

- It records fills and partial top-ups, corrects for stock left at each refill, and calculates use between successive fills without requiring an empty silo.
- The latest reliable cycle is the primary baseline. Smoothed 7/28-day Recorder use is the fallback and updates the baseline gradually during the active cycle.
- Temperature and wind are learned from valid historical statistics and applied as a limited secondary correction over the cycle-based baseline.
- A configured initial kg/day value provides a numeric forecast before enough new history has accumulated. Replace it with a better estimate or restore the private model state.
- The sensor state remains numeric in days, including below one day. The dashboard displays decimal days from 24 hours upward and rounded-up whole hours below 24 hours.
- Fill and cycle details survive a restart in `pellet_weather_model.json`.

The Woody Monitor cleaning-analysis API may save its first adequate post-clean reference into Woody Monitor's local settings. It is advisory; it does not alter controller settings or issue cleaning/burner commands.

## Upgrade

1. Download the new release and review its changelog.
2. Back up the current HA configuration before replacing files.
3. Update the integration through HACS, or replace only `custom_components/woody_monitor` with the release copy.
4. Keep your generated package and private settings JSON. Update the model script/package only when the release notes require it.
5. Validate Home Assistant configuration and reload/restart during a planned window.

## Export and restore

### Exact Home Assistant migration

Before replacing the old HA Green, create a **full Home Assistant backup** in **Settings → System → Backups**, download it, and store its encryption password separately. Restore that backup during setup of the replacement Green. It preserves the Recorder database and long-term statistics used by the graphs, the integration, entity registry, dashboard, packages, secrets, and the model JSON. The old device is not needed once the backup file and password have been saved.

### Portable forecast state

The model JSON and generated settings contain refill dates, cycle rates, temperature/wind model values, entity IDs and the local Woody URL. They are private installation data, not source files.

Export on the old installation:

```sh
python tools/silo_forecast_backup.py export \
  --model /config/pellet_weather_model.json \
  --settings /config/woody_monitor_forecast_settings.json \
  --output woody-forecast-private.zip
```

On the replacement, import the archive into the HA config directory:

```sh
python tools/silo_forecast_backup.py import \
  --archive woody-forecast-private.zip \
  --output-dir /config
python tools/install_silo_forecast.py \
  --config /config/woody_monitor_forecast_settings.json \
  --output /config --force
```

Keep the archive encrypted and private. It does **not** contain Recorder history; without a full Home Assistant backup, old graphs and long-term-statistics rows cannot be reconstructed by this tool. A fresh Recorder starts collecting new history while the restored cycle model supplies its saved baseline.

The generator intentionally excludes room-specific heat-demand sensors, thermostat lists, personal notification targets, local IPs and consumption-derived anchors from the repository. Supply those local values to the generator instead.

## Related project

Woody Monitor's installer, serial protocol support, full web interface, cleaning predictor, local database backup and restore guide are in [walkera60/woodymonitor](https://github.com/walkera60/woodymonitor).

## License

See [LICENSE](LICENSE).
