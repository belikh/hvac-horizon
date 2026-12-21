"""Focused tests for heatwave fallback, fleet attribute guards, and _active_fit publishing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.hvac_horizon.const import CONF_MIN_OFF_MIN, SAMPLE_INTERVAL_S
from custom_components.hvac_horizon.coordinator_fleet import FleetMixin
from custom_components.hvac_horizon.coordinator_forecast import (
    HEATWAVE_FALLBACK_HOURS,
    HEATWAVE_FALLBACK_TICKS,
    ForecastMixin,
)
from custom_components.hvac_horizon.engine.fleet import COOL, Device
from custom_components.hvac_horizon.room_model.model import Fit


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def utcnow(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class _HeatwaveHarness(ForecastMixin):
    def __init__(self, outdoor_c: float | None = 31.0, warning: str = "off") -> None:
        self._forecast_highs = []
        self._outdoor_history = []
        self._outdoor_c = outdoor_c
        self._warning = warning

    def _optional(self, key: str):
        return SimpleNamespace(state=self._warning) if self._warning is not None else None

    def _outdoor_now(self) -> float | None:
        return self._outdoor_c


def test_heatwave_fallback_ignores_short_spikes_and_rapid_refreshes():
    clock = _FakeClock(datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc))
    h = _HeatwaveHarness(31.0)
    with patch("custom_components.hvac_horizon.coordinator_forecast.dt_util.utcnow", clock.utcnow):
        # 3 ticks (15 min) must not trigger heatwave.
        for _ in range(3):
            assert h._heatwave() is False
            clock.advance(SAMPLE_INTERVAL_S)
        # 33 ticks total (2 h 45 min, matching the live Dec 18 spike) must not trigger heatwave.
        for _ in range(30):
            assert h._heatwave() is False
            clock.advance(SAMPLE_INTERVAL_S)
        # Rapid refreshes at the same timestamp must not advance the streak.
        h2 = _HeatwaveHarness(31.0)
        for _ in range(HEATWAVE_FALLBACK_TICKS + 10):
            assert h2._heatwave() is False


def test_heatwave_fallback_requires_sustained_hours_and_clears_immediately():
    clock = _FakeClock(datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc))
    h = _HeatwaveHarness(30.5)
    with patch("custom_components.hvac_horizon.coordinator_forecast.dt_util.utcnow", clock.utcnow):
        for tick in range(HEATWAVE_FALLBACK_TICKS):
            assert h._heatwave() is False, f"triggered early on tick {tick}"
            clock.advance(SAMPLE_INTERVAL_S)
        # At t = HEATWAVE_FALLBACK_HOURS the streak is sustained.
        assert HEATWAVE_FALLBACK_TICKS * SAMPLE_INTERVAL_S == HEATWAVE_FALLBACK_HOURS * 3600
        assert h._heatwave() is True
        # Dropping below 30 C clears immediately instead of staying latched.
        clock.advance(SAMPLE_INTERVAL_S)
        h._outdoor_c = 29.9
        assert h._heatwave() is False


def test_heatwave_fallback_resets_across_outage_gap():
    clock = _FakeClock(datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc))
    h = _HeatwaveHarness(31.0)
    with patch("custom_components.hvac_horizon.coordinator_forecast.dt_util.utcnow", clock.utcnow):
        assert h._heatwave() is False
        # Two hot readings 5 hours apart must not count as sustained heat.
        clock.advance(5 * 3600)
        assert h._heatwave() is False
        assert len(h._outdoor_history) == 1


def test_heatwave_warning_overrides_without_forecast():
    clock = _FakeClock(datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc))
    h = _HeatwaveHarness(20.0, warning="on")
    with patch("custom_components.hvac_horizon.coordinator_forecast.dt_util.utcnow", clock.utcnow):
        assert h._heatwave() is True


class _FleetStates:
    def __init__(self, states: dict) -> None:
        self._states = states

    def get(self, entity_id: str):
        return self._states.get(entity_id)


class _FleetHarness(FleetMixin):
    def __init__(self, states: dict, settings: dict | None = None) -> None:
        self.hass = SimpleNamespace(states=_FleetStates(states))
        self.settings = settings or {}
        self._fleet_changed_at = {}
        self._sent: list[tuple[str, str, dict]] = []
        self._send = AsyncMock(side_effect=self._record)

    async def _record(self, domain: str, service: str, data: dict, blocking: bool = True):
        self._sent.append((domain, service, data))
        return True

    def _group_start_ok(self, now: float) -> bool:
        return True

    def _record_group_start(self, now: float) -> None:
        pass


@pytest.mark.parametrize("bad_temp", ["unknown", "unavailable", "", "auto", True, float("nan")])
async def test_drive_fleet_device_handles_non_numeric_temperature_attr(bad_temp):
    state = SimpleNamespace(state="cool", attributes={"temperature": bad_temp}, last_changed=datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc))
    h = _FleetHarness({"climate.unit": state})
    dev = Device("ac", COOL, entity_id="climate.unit", rated_w=900.0)
    assert await h._drive_fleet_device(dev, True, 24.0, now=1000.0) is True
    assert h._sent == [("climate", "set_temperature", {"entity_id": "climate.unit", "temperature": 24.0})]


async def test_drive_fleet_device_handles_missing_state_after_mode_check():
    h = _FleetHarness({})
    dev = Device("ac", COOL, entity_id="climate.unit", rated_w=900.0)
    assert await h._drive_fleet_device(dev, True, 24.0, now=1000.0) is True
    assert ("climate", "set_hvac_mode", {"entity_id": "climate.unit", "hvac_mode": "cool"}) in h._sent
    assert ("climate", "set_temperature", {"entity_id": "climate.unit", "temperature": 24.0}) in h._sent


def test_fleet_restart_wait_handles_non_numeric_min_off_min():
    last = datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc)
    state = SimpleNamespace(state="off", attributes={}, last_changed=last)
    h = _FleetHarness({"climate.unit": state}, settings={CONF_MIN_OFF_MIN: "bad"})
    dev = Device("ac", COOL, entity_id="climate.unit", rated_w=900.0)
    # Falls back to 3.0 min delay: 1 min elapsed leaves 2 min wait.
    assert h._fleet_restart_wait(dev, running=False, now=last.timestamp() + 60.0) == pytest.approx(2.0)


class _ForecastHarness(ForecastMixin):
    def __init__(self, active: Fit) -> None:
        self._active = active
        self._entries = []
        self._fit_reason = ""
        self._forecast_error_min = None
        self._backtest_runs = []
        self._room_fit = None
        self._tpi = None
        self._mode_counts = {}
        self._auto_tpi_gain = 1.0
        self._auto_heat_gain = 1.0
        self._ac_id = "climate.test"
        self.comfort_c = 24.0
        self.settings = {"control": True}
        self.hass = SimpleNamespace(states=_FleetStates({}))

    def _active_fit(self) -> Fit | None:
        return self._active

    def _rooms(self) -> list[float]:
        return []

    def _outdoor_now(self) -> float | None:
        return None


def test_cool_forecast_publishes_active_fit_fields():
    active = Fit(
        k=0.25,
        c=1.2,
        g=0.6,
        samples=100,
        residual_k_per_h=0.41234,
        k_stderr=0.01111,
        c_stderr=0.02222,
        g_stderr=0.03333,
        outliers_dropped=7,
    )
    data = _ForecastHarness(active)._cool_forecast(now=1000.0)
    assert (data["k"], data["c"], data["g"]) == (0.25, 1.2, 0.6)
    assert data["fit_residual_k_per_h"] == 0.41234
    assert data["k_stderr"] == 0.01111
    assert data["c_stderr"] == 0.02222
    assert data["g_stderr"] == 0.03333
    assert data["fit_outliers_dropped"] == 7
    assert data["fit_confidence"] == "high"
