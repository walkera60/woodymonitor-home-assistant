# Woody Monitor for Home Assistant

Home Assistant integration for Woody Monitor pellet burner systems.

## Features

- Local connection to Woody Monitor
- Automatic discovery of live burner parameters
- Temperature sensors
- Burner power and operating data
- Controller connection status
- Controller settings exposed to Home Assistant
- Burner start and stop controls
- Local polling without cloud services

## Installation with HACS

1. Open HACS in Home Assistant.
2. Add this repository as a custom repository.
3. Select category `Integration`.
4. Install `Woody Monitor`.
5. Restart Home Assistant.
6. Go to Settings → Devices & services.
7. Select Add integration.
8. Search for `Woody Monitor`.
9. Enter the Woody Monitor URL.

Example:

```
http://<woody-monitor-host>:8080
```

## Requirements

A running Woody Monitor installation reachable from Home Assistant.

## Optional silo forecast model

The read-only example in [examples/pellet_weather_model.py](examples/pellet_weather_model.py) estimates daily pellet use from Home Assistant long-term statistics, detects refill events, compares complete between-refill cycles, smooths recent consumption, and applies weather as a secondary adjustment. Forecast state is written atomically to the configured model-state file so it survives restarts.

Configure these environment variables for the Home Assistant host before running it:

- `HA_RECORDER_DB`: recorder SQLite database path
- `PELLET_MODEL_PATH`: persistent JSON model-state path
- `PELLET_TOTAL_ENTITY`: cumulative pellet-feeder total (kg)
- `PELLET_TEMPERATURE_ENTITY`: local outdoor temperature
- `PELLET_WIND_ENTITY`: local wind speed
- `PELLET_WEATHER_ENTITY`: Home Assistant weather entity used to calibrate forecast wind
- `PELLET_LEVEL_ENTITY`: current silo-content entity (kg)
- `PELLET_SILO_CAPACITY_KG`: silo capacity (kg)
- `HA_TIME_ZONE`: IANA time-zone name

Pass the weather forecast JSON with `--payload`; use `--train` to force a model refit. The JSON state file contains the installation's refill history and consumption-derived statistics; keep it private and out of version control. The script opens Recorder in read-only mode and does not send controller commands.

## Safety

Controller changes and burner commands are sent through the Woody Monitor API.
The integration does not communicate directly with the pellet burner serial interface.
