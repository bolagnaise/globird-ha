"""Data update coordinator for GloBird HA."""

from __future__ import annotations

import logging
import time
from datetime import datetime, time as dt_time, timedelta
from typing import Any, Awaitable, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    GloBirdClient,
    all_services_ready_for_day,
    build_cost_summary,
    build_gas_reading_summary,
    build_latest_data_status,
    build_usage_summary,
    build_weather_summary,
    extract_accounts_and_services,
    select_meters_for_service,
    service_id,
)
from .const import (
    ACCOUNT_UPDATE_INTERVAL,
    CONF_DAILY_POLL_START_TIME,
    CONF_EMAIL,
    CONF_PASSWORD,
    DEFAULT_DAILY_POLL_START_TIME,
    DEFAULT_USAGE_DAYS,
    DEFAULT_GAS_READING_DAYS,
    DOMAIN,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)


def _is_expected_optional_fetch_failure(key: str, err: Exception) -> bool:
    """Return whether an optional endpoint failure is expected and non-critical."""
    message = str(err)
    if key == "service_status" and "Unable to get AccountServiceStatus" in message:
        return True
    return False


def _merge_grouped_readings(
    grouped_rows: dict[str, list[dict[str, Any]]],
    groups: dict[str, Any],
) -> None:
    """Add grouped gas readings to grouped_rows and skip duplicates."""
    for source, readings in groups.items():
        if not isinstance(readings, list):
            continue
        source_rows = grouped_rows.setdefault(source, [])
        for reading in readings:
            if isinstance(reading, dict) and reading not in source_rows:
                source_rows.append(reading)


def _parse_daily_poll_start_time(value: Any) -> dt_time:
    """Return a configured local daily polling start time."""
    raw = str(value or DEFAULT_DAILY_POLL_START_TIME).strip()
    try:
        hour_raw, minute_raw = raw.split(":", 1)
        hour = int(hour_raw)
        minute = int(minute_raw)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return dt_time(hour=hour, minute=minute)
    except (TypeError, ValueError):
        pass
    return dt_time(hour=0, minute=5)


def _next_ready_poll_interval(
    now: datetime,
    poll_start_time: dt_time | None = None,
) -> timedelta:
    """Return the interval until the first readiness check for the next day."""
    next_day = now.date() + timedelta(days=1)
    next_poll = datetime.combine(
        next_day,
        poll_start_time or _parse_daily_poll_start_time(None),
        tzinfo=now.tzinfo,
    )
    return next_poll - now


class GloBirdCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator for fetching GloBird portal data."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=ACCOUNT_UPDATE_INTERVAL,
        )

        self.entry = entry
        self.email = entry.data[CONF_EMAIL]
        self.password = entry.data[CONF_PASSWORD]
        self.client = GloBirdClient()

        self._cache_store = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.cache.{entry.entry_id}"
        )
        self._cookie_store = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.cookies.{entry.entry_id}"
        )
        self._cache: dict[str, Any] | None = None
        self._initialized = False

    @property
    def _daily_poll_start_time(self) -> dt_time:
        """Return the configured local time for the next day's readiness polling."""
        options = getattr(self.entry, "options", {})
        configured = (
            options.get(CONF_DAILY_POLL_START_TIME)
            if isinstance(options, dict)
            else None
        )
        return _parse_daily_poll_start_time(configured)

    def _set_update_interval_for_data(self, data: dict[str, Any]) -> None:
        """Slow polling after all electricity services have the latest daily data."""
        now = dt_util.now()
        target_day = now.date() - timedelta(days=1)
        service_data = data.get("service_data")
        electricity_service_data = {
            sid: detail
            for sid, detail in (
                service_data.items() if isinstance(service_data, dict) else ()
            )
            if isinstance(detail, dict)
            and "gas"
            not in str(
                (detail.get("service") or {}).get("serviceType") or ""
            ).lower()
        }
        ready_for_today = (
            all_services_ready_for_day(electricity_service_data, target_day)
            if electricity_service_data
            else bool(service_data)
        )
        next_interval = (
            _next_ready_poll_interval(now, self._daily_poll_start_time)
            if ready_for_today
            else ACCOUNT_UPDATE_INTERVAL
        )

        if self.update_interval != next_interval:
            _LOGGER.debug(
                "GloBird update interval changed to %s; latest daily data ready=%s",
                next_interval,
                ready_for_today,
            )
        self.update_interval = next_interval

    async def async_shutdown(self) -> None:
        """Close resources."""
        await self.client.close()

    async def _async_initialize(self) -> None:
        """Load cached data and any persisted cookies."""
        if self._initialized:
            return

        loaded_cache = await self._cache_store.async_load()
        self._cache = loaded_cache if isinstance(loaded_cache, dict) else None
        cookie_state = await self._cookie_store.async_load()
        cookies = (
            cookie_state.get("cookies", []) if isinstance(cookie_state, dict) else []
        )
        if isinstance(cookies, list) and cookies:
            self.client.import_session_cookies(cookies)
            restored = await self.client.restore_session(self.email, self.password)
            if restored is not None:
                _LOGGER.info("GloBird session restored from persisted cookies")

        self._initialized = True

    async def _fetch_optional(
        self,
        key: str,
        callback: Callable[[], Awaitable[dict[str, Any]]],
        cache: dict[str, Any],
        *,
        _errors: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Fetch optional data, falling back to cache on endpoint failure."""
        try:
            return await callback()
        except Exception as err:  # noqa: BLE001 - optional portal endpoint.
            if _is_expected_optional_fetch_failure(key, err):
                _LOGGER.debug(
                    "GloBird optional fetch unavailable for %s: %s",
                    key,
                    err,
                )
            else:
                _LOGGER.warning("GloBird optional fetch failed for %s: %s", key, err)
            if _errors is not None:
                _errors[key] = str(err)
            cached_value = cache.get(key)
            return cached_value if isinstance(cached_value, dict) else None

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch GloBird data."""
        await self._async_initialize()
        cache = self._cache or {}

        try:
            if self.client.is_authenticated:
                # Session cookies are still valid — _request_json will automatically
                # re-authenticate (fresh_session=False) if a 403 is returned.
                current_user = await self.client.get_current_user()
            else:
                current_user = await self.client.authenticate(self.email, self.password)

            accounts, services = extract_accounts_and_services(current_user)

            # Extract primary identifiers for account-scoped endpoints
            primary_account_id = (
                services[0].get("accountId")
                if services
                else (accounts[0].get("accountId") if accounts else None)
            )
            primary_nmi = services[0].get("siteIdentifier") if services else None
            primary_account_service_id = (
                services[0].get("accountServiceId") if services else None
            )

            fetch_errors: dict[str, str] = {}
            self.client.disable_reauth()
            try:
                data: dict[str, Any] = {
                    "current_user": current_user,
                    "accounts": accounts,
                    "services": services,
                    "last_update": time.time(),
                }

                data["dashboard"] = await self._fetch_optional(
                    "dashboard",
                    lambda: self.client.get_dashboard(account_id=primary_account_id),
                    cache,
                    _errors=fetch_errors,
                )
                data["balance"] = await self._fetch_optional(
                    "balance",
                    lambda: self.client.get_balance(account_id=primary_account_id),
                    cache,
                    _errors=fetch_errors,
                )
                data["signup_info"] = await self._fetch_optional(
                    "signup_info",
                    lambda: self.client.get_signup_info(account_id=primary_account_id),
                    cache,
                    _errors=fetch_errors,
                )
                data["service_status"] = await self._fetch_optional(
                    "service_status",
                    self.client.get_account_service_status,
                    cache,
                    _errors=fetch_errors,
                )
                data["meter_types"] = await self._fetch_optional(
                    "meter_types",
                    lambda: self.client.get_power_meter_types(nmi=primary_nmi),
                    cache,
                    _errors=fetch_errors,
                )
                data["read_meters"] = await self._fetch_optional(
                    "read_meters",
                    lambda: self.client.get_read_meters(
                        account_service_id=primary_account_service_id
                    ),
                    cache,
                    _errors=fetch_errors,
                )
                data["weather_impacted_days"] = await self._fetch_optional(
                    "weather_impacted_days",
                    lambda: self.client.get_weather_impacted_days(
                        account_id=primary_account_id
                    ),
                    cache,
                    _errors=fetch_errors,
                )
                data["_fetch_errors"] = fetch_errors
            finally:
                self.client.enable_reauth()

            cached_service_data = cache.get("service_data", {})
            cached_service_data = (
                cached_service_data if isinstance(cached_service_data, dict) else {}
            )
            service_data = {}
            for service in services:
                sid = service_id(service)
                cached_detail = cached_service_data.get(sid)
                service_data[sid] = await self._fetch_service_detail(
                    service,
                    data.get("read_meters"),
                    data.get("service_status"),
                    cached_detail if isinstance(cached_detail, dict) else {},
                )

            data["service_data"] = service_data
            self._set_update_interval_for_data(data)

            self._cache = data
            await self._cache_store.async_save(data)
            await self._cookie_store.async_save(
                {
                    "cookies": self.client.export_session_cookies(),
                }
            )
            return data

        except Exception as err:  # noqa: BLE001 - coordinator should preserve cache.
            self.update_interval = ACCOUNT_UPDATE_INTERVAL
            if cache:
                stale = dict(cache)
                stale["refresh_error"] = str(err)
                stale["last_failed_update"] = time.time()
                return stale
            raise UpdateFailed(f"Unable to fetch GloBird data: {err}") from err

    async def _fetch_service_detail(
        self,
        service: dict[str, Any],
        meters_payload: dict[str, Any] | None,
        status_payload: dict[str, Any] | None,
        cache: dict[str, Any],
    ) -> dict[str, Any]:
        """Fetch heavier per-service detail."""
        sid = service_id(service)
        status_map = (
            status_payload.get("data", {}) if isinstance(status_payload, dict) else {}
        )
        service_status = status_map.get(sid) if isinstance(status_map, dict) else None

        service_type = str(service.get("serviceType") or "").lower()
        is_gas_service = "gas" in service_type
        identifier = service.get("siteIdentifier")
        account_service_id = service.get("accountServiceId")
        service_meters = await self._fetch_optional(
            "read_meters",
            lambda: self.client.get_read_meters(
                account_service_id=account_service_id
            ),
            cache,
        )
        if not isinstance(service_meters, dict):
            service_meters = meters_payload
        meters = select_meters_for_service(service, service_meters)
        meter = meters[0] if meters else None
        serial_number = meter.get("serialNumber") if meter else None
        meter_read_type = str(meter.get("meterReadType") or "" if meter else "")
        is_smart = not is_gas_service and meter_read_type.lower() != "basic"

        usage = None
        if identifier and meters:
            usage_payloads: list[dict[str, Any]] = []
            usage_fetch_failed = False
            for usage_meter in meters:
                usage_serial = usage_meter.get("serialNumber")
                if not usage_serial:
                    continue
                usage_is_smart = (
                    not is_gas_service
                    and str(usage_meter.get("meterReadType") or "").lower()
                    != "basic"
                )
                try:
                    payload = await self.client.get_usage(
                        identifier=str(identifier),
                        serial_number=str(usage_serial),
                        account_service_id=account_service_id,
                        is_smart=usage_is_smart,
                        days=(
                            DEFAULT_GAS_READING_DAYS
                            if is_gas_service
                            else DEFAULT_USAGE_DAYS
                        ),
                    )
                except Exception as err:  # noqa: BLE001 - optional portal endpoint.
                    _LOGGER.warning(
                        "GloBird optional fetch failed for usage meter %s: %s",
                        usage_serial,
                        err,
                    )
                    usage_fetch_failed = True
                    continue
                if isinstance(payload, dict):
                    usage_payloads.append(payload)
                else:
                    usage_fetch_failed = True

            if is_gas_service:
                # Basic gas reads are grouped by source, unlike electricity
                # interval rows. Keep those groups for the gas summary parser.
                grouped_rows: dict[str, list[dict[str, Any]]] = {}
                has_grouped_payload = False
                for payload in usage_payloads:
                    groups = payload.get("data")
                    if payload.get("success") is False or not isinstance(groups, dict):
                        usage_fetch_failed = True
                        continue
                    has_grouped_payload = True
                    _merge_grouped_readings(grouped_rows, groups)

                cached_usage = cache.get("usage")
                if has_grouped_payload:
                    # If a meter fails, keep its cached reads so the stored
                    # history does not shrink.
                    cached_groups = (
                        cached_usage.get("data")
                        if isinstance(cached_usage, dict)
                        else None
                    )
                    if usage_fetch_failed and isinstance(cached_groups, dict):
                        _merge_grouped_readings(grouped_rows, cached_groups)
                    usage = {
                        "data": grouped_rows,
                        "message": None,
                        "success": not usage_fetch_failed,
                    }
                elif isinstance(cached_usage, dict):
                    usage = cached_usage
            elif usage_payloads:
                rows = [
                    row
                    for payload in usage_payloads
                    for row in (payload.get("data", []) or [])
                    if isinstance(row, dict)
                ]
                usage = {
                    "data": rows,
                    "message": None,
                    "success": all(
                        payload.get("success", True) for payload in usage_payloads
                    ),
                }
            else:
                cached_usage = cache.get("usage")
                usage = cached_usage if isinstance(cached_usage, dict) else None

        cost = None
        if identifier and account_service_id:
            cost = await self._fetch_optional(
                "cost",
                lambda: self.client.get_cost_detail(
                    account_service_id=account_service_id,
                    identifier=str(identifier),
                    is_smart=is_smart,
                    days=DEFAULT_USAGE_DAYS,
                ),
                cache,
            )

        weather = None
        post_code = service.get("postCode")
        if post_code and account_service_id:
            weather = await self._fetch_optional(
                "weather",
                lambda: self.client.get_weather_data(
                    account_service_id=account_service_id,
                    post_code=str(post_code),
                    days=DEFAULT_USAGE_DAYS,
                ),
                cache,
            )

        usage_summary = build_usage_summary(usage) if not is_gas_service else {}
        gas_reading_summary = build_gas_reading_summary(usage) if is_gas_service else {}
        cost_summary = build_cost_summary(cost)

        return {
            "service": service,
            "status": service_status,
            "meter": meter,
            "read_meters": service_meters,
            "usage": usage,
            "usage_summary": usage_summary,
            "gas_reading_summary": gas_reading_summary,
            "cost": cost,
            "cost_summary": cost_summary,
            "latest_data_status": build_latest_data_status(usage_summary, cost_summary),
            "weather": weather,
            "weather_summary": build_weather_summary(weather),
        }
