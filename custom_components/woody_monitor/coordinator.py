from __future__ import annotations
import logging
import time
from datetime import timedelta
from typing import Any
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from .api import WoodyMonitorApi, WoodyMonitorApiError
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, SETTINGS_REFRESH_INTERVAL
_LOGGER = logging.getLogger(__name__)
class WoodyMonitorCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass, api: WoodyMonitorApi) -> None:
        super().__init__(hass, logger=_LOGGER, name=DOMAIN, update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL), always_update=False)
        self.api = api
        self._last_live: dict[str, Any] | None = None
        self._last_live_success: float | None = None
        self._last_settings: Any = {}
        self._last_settings_attempt = 0.0
        self._live_stale = False
    async def _async_update_data(self) -> dict[str, Any]:
        try:
            live = await self.api.get_live()
        except WoodyMonitorApiError as exc:
            if self._last_live is None or self._last_live_success is None:
                raise UpdateFailed(str(exc)) from exc
            age = time.monotonic() - self._last_live_success
            self._live_stale = age > 30
            _LOGGER.warning("Live request failed; retaining last good data (age %.1fs, unavailable after %ss): %s", age, 30, exc)
        else:
            self._last_live = live
            self._last_live_success = time.monotonic()
            self._live_stale = False
        now = time.monotonic()
        if self._last_live is not None and now - self._last_settings_attempt >= SETTINGS_REFRESH_INTERVAL:
            self._last_settings_attempt = now
            try:
                self._last_settings = await self.api.get_controller_settings()
            except WoodyMonitorApiError as exc:
                _LOGGER.warning("Settings refresh failed; retaining prior settings: %s", exc)
        # Exclude poll timestamps: equal values do not notify every Woody entity.
        return {"live": self._last_live or {}, "settings": self._last_settings, "live_stale": self._live_stale}

