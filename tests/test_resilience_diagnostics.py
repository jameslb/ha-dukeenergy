"""Tests for retry classification, diagnostics, and poll scheduling."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from aiodukeenergy import DukeEnergyAuthError, DukeEnergyBlockedError
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.duke_energy.api import DukeEnergyAuth
from custom_components.duke_energy.coordinator import DukeEnergyCoordinator
from custom_components.duke_energy.sensor import (
    DukeEnergyLastChangedSensor,
    DukeEnergyLastUpdatedSensor,
    DukeEnergyNextUpdateSensor,
    DukeEnergyStatusSensor,
)

EARLIEST_UPDATE_HOUR = 7
LATEST_UPDATE_HOUR = 22


@pytest.mark.asyncio
async def test_blocked_request_is_retryable_not_reauth() -> None:
    """An edge rejection must not invalidate otherwise valid credentials."""
    coordinator = DukeEnergyCoordinator.__new__(DukeEnergyCoordinator)
    coordinator.api = SimpleNamespace(
        get_meters=AsyncMock(side_effect=DukeEnergyBlockedError("blocked"))
    )

    with pytest.raises(UpdateFailed, match="will retry"):
        await coordinator._async_update_data_locked()


@pytest.mark.asyncio
async def test_real_auth_failure_requests_reauth() -> None:
    """A genuine authentication failure still initiates reauthentication."""
    coordinator = DukeEnergyCoordinator.__new__(DukeEnergyCoordinator)
    coordinator.api = SimpleNamespace(
        get_meters=AsyncMock(side_effect=DukeEnergyAuthError("invalid token"))
    )

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data_locked()


@pytest.mark.asyncio
async def test_poll_schedule_is_stable_distributed_and_daytime() -> None:
    """The same entry/day gets a stable future poll in a daytime window."""
    timezone = ZoneInfo("America/New_York")
    now = datetime(2026, 9, 25, 8, 0, tzinfo=timezone)
    coordinator = DukeEnergyCoordinator.__new__(DukeEnergyCoordinator)
    coordinator.config_entry = SimpleNamespace(entry_id="test-entry")
    coordinator._async_get_service_timezone = AsyncMock(return_value=timezone)

    with patch(
        "custom_components.duke_energy.coordinator.dt_util.now", return_value=now
    ):
        await coordinator._schedule_next_update()
        first = coordinator.next_update
        first_interval = coordinator.update_interval
        await coordinator._schedule_next_update()

    assert first == coordinator.next_update
    assert first_interval == coordinator.update_interval
    assert now + timedelta(minutes=1) < first
    assert EARLIEST_UPDATE_HOUR <= first.hour <= LATEST_UPDATE_HOUR


@pytest.mark.asyncio
async def test_failed_refresh_updates_diagnostic_status() -> None:
    """Failed refreshes remain observable through the status diagnostic."""
    coordinator = DukeEnergyCoordinator.__new__(DukeEnergyCoordinator)
    coordinator.async_update_listeners = MagicMock()
    coordinator._cost_update_lock = asyncio.Lock()
    coordinator.status = "idle"
    coordinator._schedule_next_update = AsyncMock()
    coordinator._async_update_data_locked = AsyncMock(
        side_effect=UpdateFailed("temporary")
    )

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    assert coordinator.status == "failed"


def test_diagnostic_entities_are_disabled_by_default() -> None:
    """Diagnostics are available without cluttering existing installations."""
    coordinator = MagicMock()
    coordinator.meters = {"sample": {"serviceType": "ELECTRIC"}}
    for sensor in (
        DukeEnergyLastUpdatedSensor,
        DukeEnergyLastChangedSensor,
        DukeEnergyNextUpdateSensor,
        DukeEnergyStatusSensor,
    ):
        entity = sensor(coordinator, "sample")
        assert entity.entity_registry_enabled_default is False
        if sensor is DukeEnergyStatusSensor:
            assert entity.device_class is SensorDeviceClass.ENUM
        else:
            assert entity.device_class is SensorDeviceClass.TIMESTAMP


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (ConfigEntryAuthFailed(), DukeEnergyAuthError),
        (ConfigEntryNotReady(), UpdateFailed),
        (ValueError(), DukeEnergyAuthError),
    ],
)
async def test_refresh_failure(failure: Exception, expected: type[Exception]) -> None:
    """Do not let an OAuth failure look like the end of meter history."""
    auth = DukeEnergyAuth.__new__(DukeEnergyAuth)
    auth._oauth_session = SimpleNamespace(
        async_ensure_token_valid=AsyncMock(side_effect=failure)
    )
    with pytest.raises(expected):
        await auth.async_get_id_token()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ("500 - Login is disabled at this time", UpdateFailed),
        ("500 - invalid id_token", ConfigEntryAuthFailed),
        ("401 - rejected", ConfigEntryAuthFailed),
        ("408 - timeout", UpdateFailed),
        ("429 - busy", UpdateFailed),
        ("502 - unavailable", UpdateFailed),
        ("503 - unavailable", UpdateFailed),
        ("504 - unavailable", UpdateFailed),
    ],
)
async def test_duke_exchange(response: str, expected: type[Exception]) -> None:
    """Only temporary exchange failures are retryable."""
    coordinator = DukeEnergyCoordinator.__new__(DukeEnergyCoordinator)
    error = DukeEnergyAuthError(f"Duke Energy token exchange failed: {response}")
    coordinator.api = SimpleNamespace(get_meters=AsyncMock(side_effect=error))
    with pytest.raises(expected):
        await coordinator._async_update_data_locked()


@pytest.mark.asyncio
async def test_fixed_last_poll() -> None:
    """The evening poll stays at 22:00 local service time."""
    zone = ZoneInfo("America/New_York")
    now = datetime(2026, 9, 25, 20, 0, tzinfo=zone)
    coordinator = DukeEnergyCoordinator.__new__(DukeEnergyCoordinator)
    coordinator.config_entry = SimpleNamespace(entry_id="test-entry")
    coordinator._async_get_service_timezone = AsyncMock(return_value=zone)
    with patch(
        "custom_components.duke_energy.coordinator.dt_util.now", return_value=now
    ):
        await coordinator._schedule_next_update()
    assert coordinator.next_update == now.replace(hour=22)


@pytest.mark.asyncio
async def test_interrupted_backfill() -> None:
    """A second failed window must not return only the first window."""
    zone = ZoneInfo("America/New_York")
    coordinator = DukeEnergyCoordinator.__new__(DukeEnergyCoordinator)
    coordinator._async_get_service_timezone = AsyncMock(return_value=zone)
    coordinator.api = SimpleNamespace(
        get_energy_usage=AsyncMock(
            side_effect=[{"data": {}, "missing": []}, TimeoutError()]
        )
    )
    meter = {
        "serialNum": "example",
        "serviceType": "ELECTRIC",
        "agreementActiveDate": "2020-01-01T00:00:00",
    }
    with pytest.raises(UpdateFailed, match="will retry"):
        await coordinator._async_get_energy_usage(meter)
