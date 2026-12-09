"""Tests for GloBird coordinator scheduling helpers."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

COMPONENT_PATH = Path(__file__).parents[1] / "custom_components"
INTEGRATION_PATH = COMPONENT_PATH / "globird_ha"

custom_components = types.ModuleType("custom_components")
custom_components.__path__ = [str(COMPONENT_PATH)]  # type: ignore[attr-defined]
globird_package = types.ModuleType("custom_components.globird_ha")
globird_package.__path__ = [str(INTEGRATION_PATH)]  # type: ignore[attr-defined]
sys.modules.setdefault("custom_components", custom_components)
sys.modules.setdefault("custom_components.globird_ha", globird_package)

homeassistant = types.ModuleType("homeassistant")
config_entries = types.ModuleType("homeassistant.config_entries")
core = types.ModuleType("homeassistant.core")
helpers = types.ModuleType("homeassistant.helpers")
storage = types.ModuleType("homeassistant.helpers.storage")
update_coordinator = types.ModuleType("homeassistant.helpers.update_coordinator")
util = types.ModuleType("homeassistant.util")
dt = types.ModuleType("homeassistant.util.dt")


class DataUpdateCoordinator:
    """Minimal stand-in for Home Assistant's coordinator base."""

    def __class_getitem__(cls, _item: Any) -> type["DataUpdateCoordinator"]:
        return cls

    def __init__(
        self,
        *_args: Any,
        update_interval: timedelta | None = None,
        **_kwargs: Any,
    ) -> None:
        self.update_interval = update_interval


class Store:
    """Minimal stand-in for Home Assistant storage."""

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        pass


class UpdateFailed(Exception):
    """Minimal stand-in for Home Assistant's update failure."""


config_entries.ConfigEntry = object
core.HomeAssistant = object
storage.Store = Store
update_coordinator.DataUpdateCoordinator = DataUpdateCoordinator
update_coordinator.UpdateFailed = UpdateFailed
dt.now = lambda: datetime.now(timezone.utc)
util.dt = dt
helpers.storage = storage
helpers.update_coordinator = update_coordinator
homeassistant.config_entries = config_entries
homeassistant.core = core
homeassistant.helpers = helpers
homeassistant.util = util

sys.modules.setdefault("homeassistant", homeassistant)
sys.modules.setdefault("homeassistant.config_entries", config_entries)
sys.modules.setdefault("homeassistant.core", core)
sys.modules.setdefault("homeassistant.helpers", helpers)
sys.modules.setdefault("homeassistant.helpers.storage", storage)
sys.modules.setdefault("homeassistant.helpers.update_coordinator", update_coordinator)
sys.modules.setdefault("homeassistant.util", util)
sys.modules.setdefault("homeassistant.util.dt", dt)

coordinator = importlib.import_module("custom_components.globird_ha.coordinator")


def test_next_ready_poll_interval_targets_configured_daily_start() -> None:
    """Ready data should schedule the next automatic check for the next day."""
    now = datetime(2026, 6, 29, 10, 30, tzinfo=timezone.utc)

    assert coordinator._next_ready_poll_interval(now) == timedelta(
        hours=13,
        minutes=35,
    )
    assert coordinator._next_ready_poll_interval(
        now,
        coordinator._parse_daily_poll_start_time("03:00"),
    ) == timedelta(hours=16, minutes=30)


def test_invalid_daily_poll_start_time_falls_back_to_default() -> None:
    """Invalid stored options should keep the midnight-plus-default behavior."""
    now = datetime(2026, 6, 29, 10, 30, tzinfo=timezone.utc)

    assert coordinator._parse_daily_poll_start_time("25:99").isoformat() == "00:05:00"
    assert coordinator._next_ready_poll_interval(
        now,
        coordinator._parse_daily_poll_start_time("25:99"),
    ) == timedelta(hours=13, minutes=35)


def test_update_interval_slows_only_when_daily_data_is_ready(monkeypatch: Any) -> None:
    """Coordinator returns to normal polling until the latest daily data is ready."""
    now = datetime(2026, 6, 29, 10, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(coordinator.dt_util, "now", lambda: now)

    instance = object.__new__(coordinator.GloBirdCoordinator)
    instance.update_interval = coordinator.ACCOUNT_UPDATE_INTERVAL
    instance.entry = types.SimpleNamespace(options={})

    instance._set_update_interval_for_data(
        {
            "service_data": {
                "svc-1": {
                    "latest_data_status": {
                        "status": "ready",
                        "latest_ready_day": "2026/06/28",
                    },
                },
            },
        }
    )

    assert instance.update_interval == timedelta(hours=13, minutes=35)

    instance._set_update_interval_for_data(
        {
            "service_data": {
                "svc-1": {
                    "latest_data_status": {
                        "status": "waiting_for_cost",
                        "latest_ready_day": "2026/06/27",
                    },
                },
            },
        }
    )

    assert instance.update_interval == coordinator.ACCOUNT_UPDATE_INTERVAL


def test_update_interval_ignores_gas_readiness(monkeypatch: Any) -> None:
    """Gas reads are not daily electricity data and must not prevent slow polling."""
    now = datetime(2026, 6, 29, 10, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(coordinator.dt_util, "now", lambda: now)

    instance = object.__new__(coordinator.GloBirdCoordinator)
    instance.update_interval = coordinator.ACCOUNT_UPDATE_INTERVAL
    instance.entry = types.SimpleNamespace(
        options={coordinator.CONF_DAILY_POLL_START_TIME: "03:00"}
    )
    instance._set_update_interval_for_data(
        {
            "service_data": {
                "power": {
                    "service": {"serviceType": "Power"},
                    "latest_data_status": {
                        "status": "ready",
                        "latest_ready_day": "2026/06/28",
                    },
                },
                "gas": {
                    "service": {"serviceType": "Gas"},
                    "latest_data_status": {
                        "status": "no_data",
                        "latest_ready_day": None,
                    },
                },
            }
        }
    )

    assert instance.update_interval == timedelta(hours=16, minutes=30)

    instance.update_interval = coordinator.ACCOUNT_UPDATE_INTERVAL
    instance._set_update_interval_for_data(
        {
            "service_data": {
                "gas": {
                    "service": {"serviceType": "Gas"},
                    "latest_data_status": {
                        "status": "no_data",
                        "latest_ready_day": None,
                    },
                }
            }
        }
    )

    assert instance.update_interval == timedelta(hours=16, minutes=30)


def test_gas_service_fetches_its_own_meter_and_forces_basic_endpoint() -> None:
    """Keep grouped basic reads and do not reuse an electricity meter."""

    class FakeClient:
        def __init__(self) -> None:
            self.read_meter_ids: list[int] = []
            self.usage_calls: list[dict[str, Any]] = []

        async def get_read_meters(
            self, *, account_service_id: int
        ) -> dict[str, Any]:
            self.read_meter_ids.append(account_service_id)
            return {
                "data": [
                    {
                        "siteIdentifier": "MIRN-GAS",
                        "serialNumber": "gas-meter",
                        "meterReadType": "BASIC",
                        "serialStatus": "Active",
                    },
                    {
                        "siteIdentifier": "MIRN-GAS",
                        "serialNumber": "gas-second",
                        "meterReadType": "BASIC",
                        "serialStatus": "Active",
                    },
                ]
            }

        async def get_usage(self, **kwargs: Any) -> dict[str, Any]:
            self.usage_calls.append(kwargs)
            fixture = Path(__file__).parent / "fixtures" / "globird_gas_responses.json"
            payload = json.loads(fixture.read_text())["gas_reading_summary_payload"]
            if kwargs["serial_number"] == "gas-second":
                payload["data"]["Distributor Read/Self Read Data"].append(
                    {
                        "readIndex": 12.5,
                        "readDate": "2026/07/14",
                        "serial": "gas-second",
                        "minQualityMethod": "A",
                    }
                )
            return payload

        async def get_cost_detail(self, **_kwargs: Any) -> dict[str, Any]:
            return {"data": [], "success": True}

    instance = object.__new__(coordinator.GloBirdCoordinator)
    instance.client = FakeClient()
    result = asyncio.run(
        instance._fetch_service_detail(
            {
                "accountServiceId": 11,
                "siteIdentifier": "MIRN-GAS",
                "serviceType": "Gas",
            },
            {
                "data": [
                    {
                        "siteIdentifier": "NMI-POWER",
                        "serialNumber": "power-meter",
                        "meterReadType": "SMART",
                        "serialStatus": "Active",
                    }
                ]
            },
            None,
            {},
        )
    )

    assert instance.client.read_meter_ids == [11]
    assert [call["serial_number"] for call in instance.client.usage_calls] == [
        "gas-meter",
        "gas-second",
    ]
    assert all(call["is_smart"] is False for call in instance.client.usage_calls)
    assert result["meter"]["serialNumber"] == "gas-meter"
    summary = result["gas_reading_summary"]
    assert summary["latest_reading"] == 12.5
    assert summary["latest_reading_date"] == "2026-07-14"
    assert summary["latest_reading_source"] == "Distributor Read/Self Read Data"
    assert summary["latest_reading_serial"] == "gas-second"
    assert summary["history_count"] == 4
    assert {row["source"] for row in summary["history"]} == {
        "Invoice Read Data",
        "Distributor Read/Self Read Data",
    }


GAS_SERVICE = {
    "accountServiceId": 11,
    "siteIdentifier": "MIRN-GAS",
    "serviceType": "Gas",
}


def _gas_reading(serial: str, read_date: str, read_index: float) -> dict[str, Any]:
    return {
        "readIndex": read_index,
        "readDate": read_date,
        "serial": serial,
        "minQualityMethod": "A",
    }


def _fetch_gas_detail(
    usage_by_serial: dict[str, Any],
    cache: dict[str, Any],
) -> dict[str, Any]:
    """Fetch a gas service with one meter per serial in usage_by_serial.

    If a value is an Exception, get_usage raises it.
    """

    class FakeClient:
        async def get_read_meters(self, *, account_service_id: int) -> dict[str, Any]:
            return {
                "data": [
                    {
                        "siteIdentifier": "MIRN-GAS",
                        "serialNumber": serial,
                        "meterReadType": "BASIC",
                        "serialStatus": "Active",
                    }
                    for serial in usage_by_serial
                ]
            }

        async def get_usage(self, **kwargs: Any) -> Any:
            result = usage_by_serial[kwargs["serial_number"]]
            if isinstance(result, Exception):
                raise result
            return result

        async def get_cost_detail(self, **_kwargs: Any) -> dict[str, Any]:
            return {"data": [], "success": True}

    instance = object.__new__(coordinator.GloBirdCoordinator)
    instance.client = FakeClient()
    return asyncio.run(instance._fetch_service_detail(GAS_SERVICE, {}, None, cache))


CACHED_GAS_USAGE = {
    "data": {
        "Distributor Read/Self Read Data": [
            _gas_reading("gas-meter", "2026/06/29", 3043.0),
            _gas_reading("gas-second", "2026/07/14", 3057.5),
        ],
        "Invoice Read Data": [
            _gas_reading("gas-second", "2026/01/05", 2936.0),
        ],
    },
    "message": None,
    "success": True,
}


def test_gas_partial_meter_failure_keeps_cached_readings_of_failed_meter() -> None:
    """One meter that raises must not truncate the stored gas history."""
    fresh_reading = _gas_reading("gas-meter", "2026/07/20", 3060.0)
    result = _fetch_gas_detail(
        {
            "gas-meter": {
                "data": {
                    "Distributor Read/Self Read Data": [
                        _gas_reading("gas-meter", "2026/06/29", 3043.0),
                        fresh_reading,
                    ]
                },
                "success": True,
            },
            "gas-second": RuntimeError("portal timeout"),
        },
        {"usage": CACHED_GAS_USAGE},
    )

    usage = result["usage"]
    assert usage["success"] is False
    assert usage["data"] == {
        "Distributor Read/Self Read Data": [
            _gas_reading("gas-meter", "2026/06/29", 3043.0),
            fresh_reading,
            _gas_reading("gas-second", "2026/07/14", 3057.5),
        ],
        "Invoice Read Data": [_gas_reading("gas-second", "2026/01/05", 2936.0)],
    }
    summary = result["gas_reading_summary"]
    assert summary["latest_reading"] == 3060.0
    assert summary["history_count"] == 4


def test_gas_partial_meter_failure_from_unsuccessful_response() -> None:
    """A success False response counts as a failed meter."""
    result = _fetch_gas_detail(
        {
            "gas-meter": {"data": {}, "success": True},
            "gas-second": {"data": None, "message": "error", "success": False},
        },
        {"usage": CACHED_GAS_USAGE},
    )

    assert result["usage"]["success"] is False
    assert result["usage"]["data"] == CACHED_GAS_USAGE["data"]
    summary = result["gas_reading_summary"]
    assert summary["latest_reading"] == 3057.5
    assert summary["latest_reading_serial"] == "gas-second"
    assert summary["history_count"] == 3


def test_gas_all_meters_failing_uses_cached_usage() -> None:
    """Fall back to the cached usage when no gas meter returns readings."""
    result = _fetch_gas_detail(
        {
            "gas-meter": RuntimeError("portal timeout"),
            "gas-second": {"data": None, "success": False},
        },
        {"usage": CACHED_GAS_USAGE},
    )

    assert result["usage"] is CACHED_GAS_USAGE
    assert result["gas_reading_summary"]["latest_reading"] == 3057.5


def test_gas_ignores_malformed_payloads() -> None:
    """Non-dict data and non-list groups are skipped, and cached reads stay."""
    fresh_reading = _gas_reading("gas-meter", "2026/07/20", 3060.0)
    result = _fetch_gas_detail(
        {
            "gas-meter": {
                "data": {
                    "Distributor Read/Self Read Data": [fresh_reading, "bad-row"],
                    "Invoice Read Data": None,
                },
                "success": True,
            },
            "gas-second": {"data": ["not", "grouped"], "success": True},
        },
        {"usage": CACHED_GAS_USAGE},
    )

    usage = result["usage"]
    assert usage["success"] is False
    assert usage["data"]["Distributor Read/Self Read Data"] == [
        fresh_reading,
        _gas_reading("gas-meter", "2026/06/29", 3043.0),
        _gas_reading("gas-second", "2026/07/14", 3057.5),
    ]
    assert usage["data"]["Invoice Read Data"] == [
        _gas_reading("gas-second", "2026/01/05", 2936.0)
    ]
    assert result["gas_reading_summary"]["history_count"] == 4


def test_gas_non_dict_usage_payload_counts_as_failed_meter() -> None:
    """A meter that returns no payload keeps its cached reads."""
    result = _fetch_gas_detail(
        {
            "gas-meter": {"data": {}, "success": True},
            "gas-second": None,
        },
        {"usage": CACHED_GAS_USAGE},
    )

    assert result["usage"]["success"] is False
    assert result["usage"]["data"] == CACHED_GAS_USAGE["data"]


def test_gas_partial_failure_without_cache_still_updates() -> None:
    """With no cache, readings from the working meter are still used."""
    fresh_reading = _gas_reading("gas-meter", "2026/07/20", 3060.0)
    result = _fetch_gas_detail(
        {
            "gas-meter": {
                "data": {"Distributor Read/Self Read Data": [fresh_reading]},
                "success": True,
            },
            "gas-second": RuntimeError("portal timeout"),
        },
        {},
    )

    assert result["usage"] == {
        "data": {"Distributor Read/Self Read Data": [fresh_reading]},
        "message": None,
        "success": False,
    }
    assert result["gas_reading_summary"]["latest_reading"] == 3060.0


def test_gas_single_meter_with_empty_grouped_payload() -> None:
    """An empty grouped payload is a valid response with no readings."""
    result = _fetch_gas_detail(
        {"gas-meter": {"data": {}, "success": True}},
        {},
    )

    assert result["usage"] == {"data": {}, "message": None, "success": True}
    assert result["gas_reading_summary"].get("history_count", 0) == 0
    assert result["gas_reading_summary"].get("latest_reading") is None


def test_power_service_combines_usage_from_all_usable_meters() -> None:
    """A TOU service must not discard usage because its first meter is empty."""

    class FakeClient:
        def __init__(self) -> None:
            self.usage_calls: list[dict[str, Any]] = []

        async def get_read_meters(self, *, account_service_id: int) -> dict[str, Any]:
            return {
                "data": [
                    {
                        "siteIdentifier": "NMI-POWER",
                        "serialNumber": "off-peak",
                        "meterReadType": "SMART",
                        "serialStatus": "Energized",
                    },
                    {
                        "siteIdentifier": "NMI-POWER",
                        "serialNumber": "tou",
                        "meterReadType": "SMART",
                        "serialStatus": "Energized",
                    },
                ]
            }

        async def get_usage(self, **kwargs: Any) -> dict[str, Any]:
            self.usage_calls.append(kwargs)
            return {
                "data": [
                    {
                        "readDate": "2026/11/11",
                        "usage": 0 if kwargs["serial_number"] == "off-peak" else 4.2,
                        "suffix": "E1",
                        "serial": kwargs["serial_number"],
                        "usageArray": [0, 0]
                        if kwargs["serial_number"] == "off-peak"
                        else [2.1, 2.1],
                    }
                ],
                "success": True,
            }

        async def get_cost_detail(self, **_kwargs: Any) -> dict[str, Any]:
            return {"data": [], "success": True}

    instance = object.__new__(coordinator.GloBirdCoordinator)
    instance.client = FakeClient()
    result = asyncio.run(
        instance._fetch_service_detail(
            {
                "accountServiceId": 11,
                "siteIdentifier": "NMI-POWER",
                "serviceType": "Power",
            },
            None,
            None,
            {},
        )
    )

    assert [call["serial_number"] for call in instance.client.usage_calls] == [
        "off-peak",
        "tou",
    ]
    assert result["usage_summary"]["latest_day_usage"] == 4.2


def test_expected_optional_fetch_failure_classification() -> None:
    """Known AccountServiceStatus endpoint failures should be treated as expected."""
    assert (
        coordinator._is_expected_optional_fetch_failure(
            "service_status",
            RuntimeError("Unable to get AccountServiceStatus."),
        )
        is True
    )

    assert (
        coordinator._is_expected_optional_fetch_failure(
            "service_status",
            RuntimeError("temporary timeout"),
        )
        is False
    )

    assert (
        coordinator._is_expected_optional_fetch_failure(
            "balance",
            RuntimeError("Unable to get AccountServiceStatus."),
        )
        is False
    )
