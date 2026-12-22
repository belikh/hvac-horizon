"""Regression tests for v0.10.1: periodic store flush, fleet setpoint regulation, and active-fit mode refit."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.hvac_horizon.const import CONF_AUTO_FAN, CONF_SETPOINT_REGULATION
from custom_components.hvac_horizon.coordinator_fleet import FleetMixin
from custom_components.hvac_horizon.coordinator_learning import LearningMixin
from custom_components.hvac_horizon.coordinator_store import StoreMixin
from custom_components.hvac_horizon.engine.fleet import COOL, Device
from custom_components.hvac_horizon.room_model.model import Fit
from custom_components.hvac_horizon.room_model.tpi import TpiFit


class _PeriodicStoreHarness(StoreMixin):
    def __init__(self) -> None:
        self._last_periodic_save_s = None
        self.calls: list[float] = []
        self._store = SimpleNamespace(async_delay_save=lambda _fn, delay: self.calls.append(delay))

    def _save_payload(self) -> dict:
        return {}


def test_save_periodic_flushes_every_15_min_with_zero_delay():
    """Calling _save_periodic every 5 min must flush every 15 min with delay=0 instead of starving HA's debounce."""
    h = _PeriodicStoreHarness()
    h._save_periodic(1000.0)
    h._save_periodic(1300.0)  # +5 min: skipped
    h._save_periodic(1600.0)  # +10 min: skipped
    h._save_periodic(1900.0)  # +15 min: flushes
    h._save_periodic(2200.0)  # +20 min: skipped
    h._save_periodic(2800.0)  # +30 min: flushes
    assert h.calls == [0, 0, 0]


class _PrimaryFleetStates:
    def __init__(self, states: dict) -> None:
        self._states = states

    def get(self, entity_id: str):
        return self._states.get(entity_id)


class _PrimaryFleetHarness(FleetMixin):
    def __init__(self, states: dict, settings: dict | None = None, *, send_ok: bool = True) -> None:
        self.hass = SimpleNamespace(states=_PrimaryFleetStates(states))
        self.settings = settings or {}
        self._ac_id = "climate.primary_ac"
        self._cool_above_c = 24.0
        self._fleet_changed_at = {}
        self._last_written_mode = None
        self._last_sent_min = None
        self._reset_calls = 0
        self._regulated_calls: list[tuple] = []
        self._write_sp_calls: list[tuple] = []
        self._fan_calls: list[tuple] = []
        self._sent: list[tuple[str, str, dict]] = []
        self._send = AsyncMock(side_effect=self._record)
        self._send_ok = send_ok

    async def _record(self, domain: str, service: str, data: dict, blocking: bool = True):
        self._sent.append((domain, service, data))
        return self._send_ok

    def _group_start_ok(self, now: float) -> bool:
        return True

    def _record_group_start(self, now: float) -> None:
        pass

    def _rooms_median(self) -> float | None:
        return 25.5

    def _reset_regulation_state(self) -> None:
        self._reset_calls += 1

    def _regulated_setpoint(self, climate, target_c: float, room_c: float | None, now: float, *, heat: bool) -> float:
        self._regulated_calls.append((target_c, room_c, heat))
        return target_c - 1.5

    async def _write_setpoint(self, climate_id: str, climate, target_c: float, now: float, *, apply_deadband: bool = False):
        self._write_sp_calls.append((climate_id, target_c, apply_deadband))
        return target_c

    async def _write_fan_mode(self, climate_id: str, climate, gap_k: float) -> None:
        self._fan_calls.append((climate_id, gap_k))


@pytest.mark.asyncio
async def test_fleet_primary_ac_uses_setpoint_regulation_and_auto_fan():
    state = SimpleNamespace(
        state="cool",
        attributes={"temperature": 24.0, "current_temperature": 24.0, "target_temp_step": 1.0},
        last_changed=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
    )
    h = _PrimaryFleetHarness({"climate.primary_ac": state}, settings={CONF_SETPOINT_REGULATION: True, CONF_AUTO_FAN: True})
    dev = Device("ac", COOL, entity_id="climate.primary_ac", rated_w=1000.0)
    assert await h._drive_fleet_device(dev, True, 24.0, now=1800.0) is True
    assert h._regulated_calls == [(24.0, 25.5, False)]
    assert h._write_sp_calls == [("climate.primary_ac", 22.5, True)]
    assert h._fan_calls == [("climate.primary_ac", pytest.approx(1.5))]


@pytest.mark.asyncio
async def test_fleet_primary_ac_resets_regulation_on_off_and_guards_failed_send():
    state = SimpleNamespace(
        state="cool",
        attributes={"temperature": 23.0},
        last_changed=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
    )
    h_fail = _PrimaryFleetHarness({"climate.primary_ac": state}, send_ok=False)
    dev = Device("ac", COOL, entity_id="climate.primary_ac", rated_w=1000.0)
    await h_fail._drive_fleet_device(dev, False, None, now=1800.0)
    assert h_fail._last_written_mode is None
    assert "ac" not in h_fail._fleet_changed_at
    assert h_fail._reset_calls == 0

    h_ok = _PrimaryFleetHarness({"climate.primary_ac": state}, send_ok=True)
    await h_ok._drive_fleet_device(dev, False, None, now=1800.0)
    assert h_ok._last_written_mode == "off"
    assert h_ok._last_sent_min == pytest.approx(30.0)
    assert h_ok._fleet_changed_at["ac"] == 1800.0
    assert h_ok._reset_calls == 1


class _ActiveFitModesHarness(LearningMixin):
    has_ac = True

    def __init__(self) -> None:
        self._fit = Fit(k=0.26, c=1.20, g=0.65, samples=3000, residual_k_per_h=0.76)
        self._tpi = TpiFit(k=0.47, g=0.83, c=1.60, samples_off=1500, samples_on=2000, residual_k_per_h=0.84)
        self._auto_tpi_gain = 1.0
        self._entries = []
        self._kept = {}
        self._kept_used = set()
        self._ac_heat_fit = None
        self._dry_fit = None
        self._corrections = None
        self._ac_heat_kw = None
        self._dry_kw = None


def test_refit_modes_uses_active_fit_when_tpi_rejected(monkeypatch):
    seen: list[tuple[float, float]] = []

    def _fake_learn_ac_heat(_samples, k: float, g: float):
        seen.append((k, g))
        return None

    monkeypatch.setattr("custom_components.hvac_horizon.coordinator_learning.learn_ac_heat", _fake_learn_ac_heat)
    h = _ActiveFitModesHarness()
    assert h._active_fit() is h._fit
    h._refit_modes()
    assert seen == [(0.26, 0.65)]
