#!/usr/bin/env python3
"""Generate a private, installation-specific HA package from the public template."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from datetime import datetime, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
ENTITY = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
NOTIFY_ACTION = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
DEFAULTS = {
    "recorder_db": "/config/home-assistant_v2.db",
    "model_state_path": "/config/pellet_weather_model.json",
    "pellet_total_entity": "sensor.woody_piller_total",
    "silo_level_entity": "sensor.woody_monitor_magazine_content",
    "connection_entity": "binary_sensor.woody_monitor_connection",
    "time_zone": "Europe/Copenhagen",
    "history_anchor_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    "history_anchor_kg": 0.0,
    "notify_action": "persistent_notification.create",
}
REQUIRED = (
    "woody_api_base", "weather_entity", "pellet_total_entity",
    "silo_level_entity", "temperature_entity", "wind_entity",
    "connection_entity", "time_zone", "silo_capacity_kg",
    "initial_baseline_kg_day", "history_anchor_utc", "history_anchor_kg",
)


def yaml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def checked_config(raw: dict) -> dict:
    cfg = dict(DEFAULTS)
    cfg.update(raw)
    missing = [key for key in REQUIRED if cfg.get(key) in (None, "")]
    if missing:
        raise ValueError("Missing settings: " + ", ".join(missing))
    parsed = urlparse(str(cfg["woody_api_base"]))
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("woody_api_base must be an http(s) URL without embedded credentials")
    cfg["woody_api_base"] = str(cfg["woody_api_base"]).rstrip("/")
    for key in ("weather_entity", "pellet_total_entity", "silo_level_entity",
                "temperature_entity", "wind_entity", "connection_entity"):
        if not ENTITY.fullmatch(str(cfg[key])):
            raise ValueError(f"{key} must be a Home Assistant entity ID")
    if not NOTIFY_ACTION.fullmatch(str(cfg["notify_action"])):
        raise ValueError("notify_action must be a Home Assistant action name")
    ZoneInfo(str(cfg["time_zone"]))
    anchor = datetime.fromisoformat(str(cfg["history_anchor_utc"]).replace("Z", "+00:00"))
    if anchor.tzinfo is None:
        raise ValueError("history_anchor_utc must include a timezone")
    cfg["history_anchor_utc"] = anchor.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    for key in ("history_anchor_kg", "silo_capacity_kg", "initial_baseline_kg_day"):
        try:
            number = float(cfg[key])
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be numeric") from None
        if not math.isfinite(number) or number < 0 or (key != "history_anchor_kg" and number <= 0):
            raise ValueError(f"{key} must be a finite positive value")
        cfg[key] = number
    if not str(cfg["recorder_db"]).startswith("/") or not str(cfg["model_state_path"]).startswith("/"):
        raise ValueError("recorder_db and model_state_path must be absolute Home Assistant paths")
    return cfg


def prompt_config() -> dict:
    raw = {}
    prompts = {
        "woody_api_base": "Woody Monitor API base URL (for example http://192.0.2.20:8080)",
        "weather_entity": "Home Assistant weather entity",
        "temperature_entity": "Outdoor temperature entity",
        "wind_entity": "Outdoor wind entity",
        "silo_capacity_kg": "Silo capacity in kg",
        "initial_baseline_kg_day": "Initial fallback pellet use in kg/day",
    }
    for key, label in prompts.items():
        while True:
            value = input(label + ": ").strip()
            if value:
                raw[key] = value
                break
    for key, default in DEFAULTS.items():
        label = {
            "pellet_total_entity": "Cumulative Woody pellet total entity",
            "silo_level_entity": "Silo level entity",
            "connection_entity": "Woody Monitor connection entity",
            "time_zone": "IANA time zone",
            "history_anchor_utc": "Historical consumption anchor UTC (ISO timestamp)",
            "history_anchor_kg": "Cumulative kg at that anchor",
            "notify_action": "Notification action",
        }.get(key, key)
        value = input(f"{label} [{default}]: ").strip()
        raw[key] = value if value else default
    raw["recorder_db"] = input(f"Recorder database path [{DEFAULTS['recorder_db']}]: ").strip() or DEFAULTS["recorder_db"]
    raw["model_state_path"] = input(f"Persistent model state path [{DEFAULTS['model_state_path']}]: ").strip() or DEFAULTS["model_state_path"]
    return raw


def package_yaml(cfg: dict) -> str:
    env = {
        "HA_RECORDER_DB": cfg["recorder_db"],
        "PELLET_MODEL_PATH": cfg["model_state_path"],
        "PELLET_TOTAL_ENTITY": cfg["pellet_total_entity"],
        "PELLET_TEMPERATURE_ENTITY": cfg["temperature_entity"],
        "PELLET_WIND_ENTITY": cfg["wind_entity"],
        "PELLET_WEATHER_ENTITY": cfg["weather_entity"],
        "PELLET_LEVEL_ENTITY": cfg["silo_level_entity"],
        "HA_TIME_ZONE": cfg["time_zone"],
        "PELLET_SILO_CAPACITY_KG": str(cfg["silo_capacity_kg"]),
        "PELLET_INITIAL_BASELINE_KG_DAY": str(cfg["initial_baseline_kg_day"]),
    }
    assignments = " ".join(f"{key}={shlex.quote(value)}" for key, value in env.items())
    weather_key = "weather." + cfg["weather_entity"].split(".", 1)[1]
    command = assignments + " python3 /config/www/pellet_weather_model.py --payload '{{ {"
    command += '"remaining_kg": states(' + yaml_string(cfg["silo_level_entity"]) + "), "
    command += '"level_stale": state_attr(' + yaml_string(cfg["silo_level_entity"]) + ', "data_stale") == true, '
    command += '"forecast": state_attr("sensor.pellet_weather_input", "forecast"), '
    command += '"daily_forecast": state_attr("sensor.pellet_weather_input", "daily_forecast"), '
    command += '"forecast_updated": states("sensor.pellet_weather_input"), '
    command += '"wind_unit": state_attr("sensor.pellet_weather_input", "wind_unit"), '
    command += '"temperature_unit": state_attr("sensor.pellet_weather_input", "temperature_unit") '
    command += "} | to_json | base64_encode }}'"
    lines = [
        "# Generated locally by tools/install_silo_forecast.py. Contains installation-specific entity IDs.",
        "rest:",
        "  - resource_template: " + yaml_string(cfg["woody_api_base"] + "/api/v1/consumption/pellets?start=" + cfg["history_anchor_utc"] + "&end={{ utcnow().strftime('%Y-%m-%dT%H:%M:%SZ') }}"),
        "    scan_interval: 3600",
        "    timeout: 15",
        "    sensor:",
        "      - name: Woody Pellet Authoritative Period",
        "        unique_id: woody_pellet_authoritative_period",
        "        value_template: \"{{ value_json.total_kg | float(0) | round(6) }}\"",
        "        unit_of_measurement: kg",
        "        device_class: weight",
        "        state_class: measurement",
        "        json_attributes: [start, end, count]",
        "  - resource: " + yaml_string(cfg["woody_api_base"] + "/api/v1/settings/advanced-timer"),
        "    scan_interval: 60",
        "    timeout: 5",
        "    sensor:",
        "      - name: Woody Monitor Next Timer Event",
        "        unique_id: woody_monitor_next_timer_event",
        "        icon: mdi:timer-outline",
        "        availability: >-",
        "          {% set d = value_json.get('decision') or {} if value_json is mapping else {} %}",
        "          {% set age = as_timestamp(now()) - as_timestamp(value_json.get('local_time'), 0) if value_json is mapping else 999999 %}",
        "          {% set da = as_timestamp(now()) - as_timestamp(d.get('evaluated_at'), 0) %}",
        "          {{ d.get('controller_fresh') is sameas true and not value_json.get('configuration_error') and -10 <= age <= 45 and -10 <= da <= 45 and is_state(" + yaml_string(cfg["connection_entity"]) + ", 'on') }}",
        "        value_template: >-",
        "          {% set d = value_json.get('decision') or {} if value_json is mapping else {} %}",
        "          {% set n = d.get('next_transition') or {} %}",
        "          {% set at = as_timestamp(n.get('at'), 0) %}",
        "          {% if value_json.get('enabled') is sameas true and d.get('enabled') is sameas true and n.get('on') is boolean and at > as_timestamp(now()) %}",
        "            Next {{ 'start' if n.on else 'stop' }}: {{ at | timestamp_custom('%H:%M', true) }}",
        "          {% else %}inactive{% endif %}",
        "        json_attributes: [enabled, local_time, timezone, configuration_error, decision]",
        "  - resource: " + yaml_string(cfg["woody_api_base"] + "/api/v1/cleaning/analysis"),
        "    scan_interval: 3600",
        "    timeout: 30",
        "    sensor:",
        "      - name: Woody Monitor Cleaning Analysis",
        "        unique_id: woody_monitor_cleaning_analysis",
        "        value_template: \"{{ value_json.as_of | default('unavailable') }}\"",
        "        json_attributes: [components, history, chute_warning, interval_days, last_cleaning]",
        "template:",
        "  - triggers:",
        "      - trigger: state",
        "        entity_id: " + yaml_string("sensor.woody_pellet_authoritative_period"),
        "      - trigger: homeassistant",
        "        event: start",
        "    conditions:",
        "      - condition: template",
        "        value_template: \"{{ is_number(states('sensor.woody_pellet_authoritative_period')) }}\"",
        "    sensor:",
        "      - name: Woody Pellet Total",
        "        unique_id: woody_piller_total",
        "        unit_of_measurement: kg",
        "        device_class: weight",
        "        state_class: total_increasing",
        "        icon: mdi:pellet",
        "        state: >-",
        "          {% set measured = " + str(cfg["history_anchor_kg"]) + " + states('sensor.woody_pellet_authoritative_period') | float(0) %}",
        "          {% set prior = this.state | float(measured) %}",
        "          {% if this.attributes.get('authoritative_source') == 'woody_monitor' %}",
        "            {{ [measured, prior] | max | round(6) }}",
        "          {% else %}{{ measured | round(6) }}{% endif %}",
        "        attributes:",
        "          authoritative_source: woody_monitor",
        "          history_anchor_utc: " + yaml_string(cfg["history_anchor_utc"]),
        "          history_anchor_kg: " + str(cfg["history_anchor_kg"]),
        "          source_sample_end: \"{{ state_attr('sensor.woody_pellet_authoritative_period', 'end') }}\"",
        "  - triggers:",
        "      - trigger: time_pattern",
        "        minutes: \"45\"",
        "      - trigger: homeassistant",
        "        event: start",
        "      - trigger: event",
        "        event_type: pellet_weather_refresh",
        "    actions:",
        "      - action: weather.get_forecasts",
        "        target:",
        "          entity_id: " + yaml_string(cfg["weather_entity"]),
        "        data: {type: hourly}",
        "        response_variable: pellet_forecast",
        "        continue_on_error: true",
        "      - action: weather.get_forecasts",
        "        target:",
        "          entity_id: " + yaml_string(cfg["weather_entity"]),
        "        data: {type: daily}",
        "        response_variable: pellet_daily",
        "        continue_on_error: true",
        "    sensor:",
        "      - name: Pellet Weather Input",
        "        unique_id: pellet_weather_input",
        "        icon: mdi:weather-partly-cloudy",
        "        state: >-",
        "          {% set response = pellet_forecast | default({}) %}",
        "          {{ as_timestamp(now()) if response.get(" + yaml_string(weather_key) + ", {}).get('forecast', []) | count > 0 else this.state }}",
        "        attributes:",
        "          forecast: >-",
        "            {% set response = pellet_forecast | default({}) %}",
        "            {{ response.get(" + yaml_string(weather_key) + ", {}).get('forecast') or this.attributes.get('forecast', []) }}",
        "          daily_forecast: >-",
        "            {% set response = pellet_daily | default({}) %}",
        "            {{ response.get(" + yaml_string(weather_key) + ", {}).get('forecast') or this.attributes.get('daily_forecast', []) }}",
        "          wind_unit: \"{{ state_attr('" + cfg["weather_entity"] + "', 'wind_speed_unit') }}\"",
        "          temperature_unit: \"{{ state_attr('" + cfg["weather_entity"] + "', 'temperature_unit') }}\"",
        "command_line:",
        "  - sensor:",
        "      - name: Pellet Weather Days Remaining",
        "        unique_id: pellet_weather_days_remaining",
        "        unit_of_measurement: d",
        "        icon: mdi:silo",
        "        scan_interval: 3600",
        "        command_timeout: 45",
        "        command: >-",
        "          " + command,
        "        value_template: \"{{ value_json.days | float(0) }}\"",
        "        json_attributes:",
        "          - status",
        "          - reason",
        "          - remaining_kg",
        "          - historical_base_kg_day",
        "          - last_reliable_cycle",
        "          - active_cycle",
        "          - active_cycle_rate_kg_day",
        "          - daily_kg",
        "          - weather_factor",
        "          - expected_empty_at",
        "          - remaining_days",
        "          - cycle_count",
        "          - recent_7d_kg_day",
        "          - recent_28d_kg_day",
        "automation:",
        "  - id: pellet_weather_hourly_calculation",
        "    alias: Pellet Weather hourly calculation",
        "    description: Recalculate after hourly weather retrieval.",
        "    triggers:",
        "      - trigger: time_pattern",
        "        minutes: \"46\"",
        "      - trigger: homeassistant",
        "        event: start",
        "    actions:",
        "      - delay: \"00:00:10\"",
        "      - action: homeassistant.update_entity",
        "        target:",
        "          entity_id: sensor.pellet_weather_days_remaining",
        "    mode: single",
        "  - id: woody_monitor_alarms",
        "    alias: Woody Monitor - Alarms",
        "    description: Burner fault, low-pellet and connection notifications.",
        "    mode: queued",
        "    triggers:",
        "      - trigger: state",
        "        entity_id: binary_sensor.woody_monitor_burner_fault",
        "        to: \"on\"",
        "        id: burner_fault",
        "      - trigger: state",
        "        entity_id: binary_sensor.woody_monitor_burner_fault",
        "        from: \"on\"",
        "        to: \"off\"",
        "        id: burner_recovered",
        "      - trigger: state",
        "        entity_id: binary_sensor.woody_monitor_low_pellet",
        "        to: \"on\"",
        "        id: low_pellet",
        "      - trigger: template",
        "        value_template: \"{{ states('" + cfg["connection_entity"] + "') in ['off', 'unavailable', 'unknown'] }}\"",
        "        for: \"00:03:00\"",
        "        id: connection_lost",
        "      - trigger: state",
        "        entity_id: " + yaml_string(cfg["connection_entity"]),
        "        to: \"on\"",
        "        id: connection_restored",
        "    actions:",
        "      - choose:",
        "          - conditions: [{condition: trigger, id: burner_fault}]",
        "            sequence:",
        "              - action: " + cfg["notify_action"],
        "                data:",
        "                  title: Woody Monitor - Burner fault",
        "                  message: \"Fault: {{ state_attr('binary_sensor.woody_monitor_burner_fault', 'alarm') }}; mode: {{ state_attr('binary_sensor.woody_monitor_burner_fault', 'mode') }}; power: {{ state_attr('binary_sensor.woody_monitor_burner_fault', 'power') }}%\"",
        "          - conditions: [{condition: trigger, id: burner_recovered}]",
        "            sequence:",
        "              - action: " + cfg["notify_action"],
        "                data: {title: Woody Monitor, message: Burner fault cleared.}",
        "          - conditions: [{condition: trigger, id: low_pellet}]",
        "            sequence:",
        "              - action: " + cfg["notify_action"],
        "                data:",
        "                  title: Woody Monitor - Low pellet",
        "                  message: \"Silo level: {{ state_attr('binary_sensor.woody_monitor_low_pellet', 'level_kg') }} kg; threshold: {{ state_attr('binary_sensor.woody_monitor_low_pellet', 'threshold_kg') }} kg\"",
        "          - conditions: [{condition: trigger, id: connection_lost}]",
        "            sequence:",
        "              - action: " + cfg["notify_action"],
        "                data: {title: Woody Monitor offline, message: Connection has been unavailable for at least 3 minutes.}",
        "          - conditions: [{condition: trigger, id: connection_restored}]",
        "            sequence:",
        "              - action: " + cfg["notify_action"],
        "                data: {title: Woody Monitor online, message: Connection restored.}",
        "utility_meter:",
        "  woody_pellet_use_hour:",
        "    source: sensor.woody_piller_total",
        "    cycle: hourly",
        "  woody_pellet_use_day:",
        "    source: sensor.woody_piller_total",
        "    cycle: daily",
        "  woody_pellet_use_week:",
        "    source: sensor.woody_piller_total",
        "    cycle: weekly",
        "  woody_pellet_use_month:",
        "    source: sensor.woody_piller_total",
        "    cycle: monthly",
        "  woody_pellet_use_year:",
        "    source: sensor.woody_piller_total",
        "    cycle: yearly",
        "",
    ]
    return "\n".join(lines)


def dashboard_yaml(cfg: dict) -> str:
    template = """title: Woody Monitor
views:
  - title: Woody
    path: woody-monitor
    icon: mdi:fire
    cards:
      - type: entities
        title: Pellet system
        entities:
          - @@LEVEL@@
          - sensor.pellet_weather_days_remaining
          - sensor.woody_monitor_next_timer_event
          - @@CONNECTION@@
          - binary_sensor.woody_monitor_burner_fault
          - binary_sensor.woody_monitor_low_pellet
          - sensor.woody_monitor_cleaning_analysis
      - type: history-graph
        title: Silo content
        hours_to_show: 168
        entities:
          - @@LEVEL@@
      - type: history-graph
        title: Remaining-days forecast
        hours_to_show: 168
        entities:
          - sensor.pellet_weather_days_remaining
      - type: markdown
        title: Cleaning outlook
        content: >-
          {% set parts = state_attr('sensor.woody_monitor_cleaning_analysis', 'components') or {} %}
          {% for key in ['boiler', 'grate'] %}
          {% set item = parts.get(key, {}) %}
          **{{ key | title }}:** {{ item.get('status', 'learning') }} · index {{ item.get('percent', '—') }}% · forecast {{ item.get('forecast', 'not available') }}
          {% endfor %}
          {% set warning = state_attr('sensor.woody_monitor_cleaning_analysis', 'chute_warning') %}
          {% if warning %} **Chute warning:** {{ warning.get('message', warning) }}{% endif %}
"""
    return template.replace("@@LEVEL@@", cfg["silo_level_entity"]).replace(
        "@@CONNECTION@@", cfg["connection_entity"]
    )


def install(cfg: dict, output: Path, force: bool = False) -> list[Path]:
    cfg = checked_config(cfg)
    destinations = {
        output / "packages" / "woody_monitor_recovery.yaml": package_yaml(cfg),
        output / "dashboards" / "woody_monitor.yaml": dashboard_yaml(cfg),
        output / "woody_monitor_forecast_settings.json": json.dumps({"version": 1, **cfg}, indent=2, ensure_ascii=False) + "\n",
    }
    source_model = ROOT / "examples" / "pellet_weather_model.py"
    if not source_model.is_file():
        raise FileNotFoundError(f"Model source missing: {source_model}")
    destinations[output / "www" / "pellet_weather_model.py"] = source_model.read_text(encoding="utf-8")
    conflicts = [str(path) for path in destinations if path.exists() and not force]
    if conflicts:
        raise FileExistsError("Refusing to overwrite existing files; use --force after making a backup: " + ", ".join(conflicts))
    written = []
    for path, content in destinations.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".pending")
        temporary.write_text(content, encoding="utf-8")
        os.chmod(temporary, 0o600 if path.name.endswith("_settings.json") else 0o644)
        os.replace(temporary, path)
        written.append(path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Home Assistant configuration directory or mounted Samba share")
    parser.add_argument("--config", type=Path, help="Private JSON settings file created by this installer")
    parser.add_argument("--force", action="store_true", help="Replace the generated package, dashboard snippet and model code")
    args = parser.parse_args()
    try:
        raw = json.loads(args.config.read_text(encoding="utf-8")) if args.config else prompt_config()
        written = install(raw, args.output.expanduser().resolve(), args.force)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    print("Generated locally configured files:")
    for path in written:
        print(path)
    print("Keep woody_monitor_forecast_settings.json private. Add the package include to configuration.yaml if it is not already enabled; do not overwrite existing Home Assistant configuration.")
    print("Review and validate the package in Home Assistant before reloading or restarting.")


if __name__ == "__main__":
    main()
