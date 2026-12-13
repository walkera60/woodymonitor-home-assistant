from __future__ import annotations
import asyncio
import logging
from typing import Any
from urllib.parse import quote
from aiohttp import ClientError, ClientResponseError, ClientSession, ClientTimeout
_LOGGER = logging.getLogger(__name__)
_REQUEST_TIMEOUT = ClientTimeout(total=4, connect=1.5, sock_connect=1.5, sock_read=3)
class WoodyMonitorApiError(Exception):
    """Woody Monitor API error."""
class WoodyMonitorApi:
    def __init__(self, session: ClientSession, base_url: str) -> None:
        self._session = session
        self.base_url = base_url.rstrip("/")
    async def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_data: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        attempts = 2 if method.upper() == "GET" else 1
        for attempt in range(1, attempts + 1):
            try:
                async with self._session.request(method, url, params=params, json=json_data, timeout=_REQUEST_TIMEOUT) as response:
                    response.raise_for_status()
                    if response.content_type == "application/json":
                        return await response.json()
                    return {"result": await response.text()}
            except (ClientError, asyncio.TimeoutError) as exc:
                status = exc.status if isinstance(exc, ClientResponseError) else None
                retryable = status is None or status >= 500 or status == 429
                retry = method.upper() == "GET" and attempt < attempts and retryable
                _LOGGER.warning("Woody API %s %s failed: %s (HTTP %s, attempt %s/%s)%s", method.upper(), path, type(exc).__name__, status, attempt, attempts, "; retrying" if retry else "", exc_info=(type(exc), exc, exc.__traceback__))
                if retry:
                    await asyncio.sleep(0.25 * attempt)
                    continue
                raise WoodyMonitorApiError(f"{method.upper()} {path}: {type(exc).__name__}" + (f" (HTTP {status})" if status is not None else "")) from exc
            except Exception as exc:
                _LOGGER.exception("Unexpected Woody API error for %s %s", method.upper(), path)
                raise WoodyMonitorApiError(f"{method.upper()} {path}: {type(exc).__name__}") from exc
        raise WoodyMonitorApiError(f"{method.upper()} {path}: attempts exhausted")
    async def get_status(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/status")
    async def get_live(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/live")
    async def get_controller_settings(self) -> Any:
        return await self._request("GET", "/api/v1/controller/settings")
    async def set_controller_setting(self, parameter: str, value: Any) -> Any:
        return await self._request("POST", f"/api/v1/controller/settings/{quote(parameter, safe='')}", params={"value": str(value)})
    async def burner_command(self, action: str) -> Any:
        if action not in {"start", "stop"}:
            raise WoodyMonitorApiError(f"Unsupported burner action: {action}")
        return await self._request("POST", f"/api/v1/controller/burner/{action}")