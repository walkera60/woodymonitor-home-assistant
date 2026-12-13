from __future__ import annotations
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfTemperature, UnitOfPower, PERCENTAGE, UnitOfTime, UnitOfMass
from .const import DOMAIN
from .entity import WoodyMonitorEntity
from .helpers import as_float, unit
def _native_unit(parameter: str):
    u = unit(parameter)
    if u == "°C": return UnitOfTemperature.CELSIUS
    if u == "kW": return UnitOfPower.KILO_WATT
    if u == "%": return PERCENTAGE
    if u == "s": return UnitOfTime.SECONDS
    if u == "kg": return UnitOfMass.KILOGRAMS
    return u
async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    values = coordinator.data.get("live", {}).get("values", {})
    async_add_entities(WoodyMonitorSensor(coordinator, entry, p) for p in sorted(values))
class WoodyMonitorSensor(WoodyMonitorEntity, SensorEntity):
    def __init__(self, coordinator, entry, parameter):
        super().__init__(coordinator, entry, parameter)
        self._attr_native_unit_of_measurement = _native_unit(parameter)
        if parameter in {
            "boiler_temp", "boiler_temp_set", "boiler_temp_min",
            "boiler_temp_diff_down", "boiler_temp_diff_up",
            "boiler_return_temp", "hotwater_temp", "hotwater_temp_set",
            "hotwater_temp_diff", "smoke_temp", "chute_temp",
            "chute_temp_max", "outside_temp", "indoor_temp",
        }:
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif parameter == "power_kW":
            self._attr_device_class = SensorDeviceClass.POWER
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif parameter in {"power", "oxygen"}:
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif parameter == "magazine_content":
            self._attr_device_class = SensorDeviceClass.WEIGHT
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif parameter == "feeder_time":
            self._attr_device_class = SensorDeviceClass.DURATION
            self._attr_state_class = SensorStateClass.TOTAL_INCREASING
    @property
    def native_value(self):
        value = self.live_values.get(self.parameter)
        numeric = as_float(value)
        return numeric if numeric is not None else value
    @property
    def extra_state_attributes(self):
        return {**(super().extra_state_attributes or {}), "parameter": self.parameter}