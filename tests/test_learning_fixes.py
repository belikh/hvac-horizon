"""Focused tests for learning, backfill, power-tracking, diagnostics and runtime-state persistence fixes."""

from __future__ import annotations

import asyncio
import json
import math
from collections import deque
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.hvac_horizon.const import (
    CONF_CLIMATE,
    CONF_OUTDOOR,
    CONF_POWER,
    CONF_ROOM_SENSORS,
    FIT_EVERY_N_SAMPLES,
)
from custom_components.hvac_horizon.coordinator_learning import LearningMixin
from custom_components.hvac_horizon.coordinator_store import StoreMixin
from custom_components.hvac_horizon.diagnostics import async_get_config_entry_diagnostics
from custom_components.hvac_horizon.room_model.collector import Entry
from custom_components.hvac_horizon.room_model.model import Fit
from custom_components.hvac_horizon.room_model.outdoor import OutdoorBias
from custom_components.hvac_horizon.room_model.tpi import TpiFit


class _FakeCoordinator(StoreMixin, LearningMixin):
    def __init__(self, settings: dict, *, has_ac: bool = True) -> None:
        self.settings = settings
        self.has_ac = has_ac
        self._ac_id = settings.get(CONF_CLIMATE, "climate.none")
        self.comfort_c = 24.0
        self.entry = SimpleNamespace(entry_id="test_entry", data=settings, options={}, async_on_unload=lambda cb: None)
        self._entries: list[Entry] = []
        self._fit: Fit | None = None
        self._tpi: TpiFit | None = None
        self._heat_rate: float | None = None
        self._ac_heat_fit = None
        self._ac_heat_kw = None
        self._dry_fit = None
        self._dry_kw = None
        self._corrections = None
        self._kept = {}
        self._kept_used = set()
        self._auto_tpi_gain = 1.0
        self._auto_heat_gain = 1.0
        self._fit_reason = ""
        self._backtest_runs = []
        self._forecast_error_min = None
        self._samples_since_fit = 0
        self._outdoor_bias = OutdoorBias()
        self._series_cache = None
        self._store_loaded = False
        self._saved_payload = None
        self._store = SimpleNamespace(
            async_load=self._async_load_store,
            async_delay_save=lambda fn, _delay: setattr(self, "_saved_payload", fn()),
            async_save=self._async_save_store,
        )
        self._stored_data: dict = {}
        self._report = {"investigation_report": None, "investigation_report_source": None, "investigation_report_at": None}
        self._heater_gains = None
        self._target_override_c = None
        self._heat_override_c = None
        self._humidity_target_pct = None
        self._user_off = False
        self._user_mode = "auto"
        self._locked = False
        self._inhibit_until_min = None
        self._timed_preset = None
        self._timed_started_min = None
        self._timed_duration_min = 0.0
        self._shed_loads = set()
        self._shed_at = {}
        self._shed_context = {}
        self._actuator_opened_by_us = False
        self._device_rates = {}
        self._last_written_setpoint = None
        self._last_written_mode = None
        self._mode_written_at = math.inf
        self._heater_commanded_on = None
        self._heater_switch_driven = None
        self._switches_on = set()
        self._second_ac_commanded_on = False
        self._coil_dry_sent = False
        self._valve_driven = None
        self._valve_commanded_pct = 0.0
        self._saved_commanded = {}
        self._in_band_min = 0.0
        self._total_min = 0.0
        self._heater_stopped_min = None
        self._power_samples = deque()
        self._last_power_w = None
        self._last_t = 0.0
        self._ws_total = 0.0
        self._ws_at_sample = 0.0
        self._valid_s_total = 0.0
        self._valid_s_at_sample = 0.0
        self._t_at_sample = 0.0
        self._power_now: float | None = 1000.0
        self._state_callbacks = []
        self.hass = SimpleNamespace(data={}, states=SimpleNamespace(get=lambda _eid: None))
        self.data = {}

    async def _async_load_store(self):
        return self._stored_data

    async def _async_save_store(self, payload):
        self._saved_payload = payload

    def _ac_power_w(self):
        return self._power_now

    def _fleet(self):
        return []

    def _refit(self):
        self._refit_called = getattr(self, "_refit_called", 0) + 1


BASE_SETTINGS = {
    CONF_ROOM_SENSORS: ["sensor.room"],
    CONF_OUTDOOR: "sensor.outdoor",
    CONF_POWER: "sensor.power",
    CONF_CLIMATE: "climate.ac",
}


def test_active_fit_never_masks_valid_fit_with_zero_or_worse_tpi():
    coord = _FakeCoordinator(BASE_SETTINGS)
    good_fit = Fit(k=0.28, c=1.25, g=0.67, samples=500, residual_k_per_h=0.79)
    coord._fit = good_fit
    coord._tpi = TpiFit(k=0.30, g=0.50, c=0.0, samples_off=100, samples_on=100, residual_k_per_h=0.70)
    assert coord._active_fit() is good_fit

    # Worse residual on _tpi (> 5% higher than _fit) falls back to _fit.
    coord._tpi = TpiFit(k=0.47, g=0.83, c=1.62, samples_off=100, samples_on=100, residual_k_per_h=0.85)
    assert coord._active_fit() is good_fit

    # Better/comparable _tpi is used with online gain.
    coord._auto_tpi_gain = 0.9
    coord._tpi = TpiFit(k=0.28, g=0.67, c=1.25, samples_off=100, samples_on=100, residual_k_per_h=0.80)
    active = coord._active_fit()
    assert active is not None and active.c == pytest.approx(1.25 * 0.9)


def test_learn_cool_gain_skips_when_tpi_inactive():
    coord = _FakeCoordinator(BASE_SETTINGS)
    coord._fit = Fit(k=0.28, c=1.25, g=0.67, samples=500, residual_k_per_h=0.70)
    coord._tpi = TpiFit(k=0.47, g=0.83, c=1.62, samples_off=100, samples_on=100, residual_k_per_h=0.95)
    coord._auto_tpi_gain = 0.8
    coord._entries = [
        Entry(t=0.0, room_c=26.0, outdoor_c=30.0, power_w=1000.0, mode="cool", setpoint_c=24.0),
        Entry(t=300.0, room_c=26.2, outdoor_c=30.0, power_w=1000.0, mode="cool", setpoint_c=24.0),
    ]
    coord._learn_cool_gain()
    assert coord._auto_tpi_gain == 0.8


@pytest.mark.asyncio
async def test_diagnostics_reports_active_fit():
    coord = _FakeCoordinator(BASE_SETTINGS)
    coord._fit = Fit(k=0.28, c=1.25, g=0.67, samples=500, residual_k_per_h=0.80)
    coord._tpi = TpiFit(k=0.30, g=0.65, c=1.30, samples_off=100, samples_on=100, residual_k_per_h=0.79)
    coord._auto_tpi_gain = 0.9
    entry = SimpleNamespace(runtime_data=coord, data={}, options={})
    diag = await async_get_config_entry_diagnostics(None, entry)
    assert diag["fit"]["c"] == pytest.approx(1.30 * 0.9)


def test_hourly_refit_decays_online_gains_only_when_loaded_and_due(monkeypatch):
    import custom_components.hvac_horizon.coordinator_learning as cl

    coord = _FakeCoordinator(BASE_SETTINGS)
    coord._auto_tpi_gain = 0.6
    coord._auto_heat_gain = 1.4
    coord._entries = [Entry(t=i * 300.0, room_c=25.0, outdoor_c=30.0, power_w=1000.0 if i % 2 else 0.0, mode="cool" if i % 2 else "off") for i in range(40)]
    monkeypatch.setattr(cl, "learn_room_rates", lambda _samples: TpiFit(k=0.3, g=0.1, c=1.2, samples_off=20, samples_on=20))
    monkeypatch.setattr(cl, "learn_heat_rate", lambda _pairs, _k, _g: 3.0)
    monkeypatch.setattr(cl, "has_enough_cycles", lambda _samples: False)

    # Not yet loaded -> preserves persisted gains exactly.
    coord._store_loaded = False
    coord._samples_since_fit = FIT_EVERY_N_SAMPLES
    coord._refit_cooling()
    assert coord._auto_tpi_gain == 0.6
    assert coord._auto_heat_gain == 1.4

    # Loaded but below FIT_EVERY_N_SAMPLES -> no decay (e.g. fit retry).
    coord._store_loaded = True
    coord._samples_since_fit = 3
    coord._refit_cooling()
    assert coord._auto_tpi_gain == 0.6
    assert coord._auto_heat_gain == 1.4

    # Scheduled hourly refit -> both gains decay toward 1.0.
    coord._samples_since_fit = FIT_EVERY_N_SAMPLES
    coord._refit_cooling()
    assert 0.6 < coord._auto_tpi_gain < 1.0
    assert 1.0 < coord._auto_heat_gain < 1.4


def test_power_tracking_pauses_during_unavailable_outage(monkeypatch):
    import custom_components.hvac_horizon.coordinator_store as cs

    clock = [1000.0]
    monkeypatch.setattr(cs.dt_util, "utcnow", lambda: SimpleNamespace(timestamp=lambda: clock[0]))
    captured = {}

    def fake_track(_hass, _entities, cb):
        captured["cb"] = cb
        return lambda: None

    monkeypatch.setattr(cs, "async_track_state_change_event", fake_track)
    coord = _FakeCoordinator(BASE_SETTINGS)
    coord._power_now = 1122.0
    coord.hass.states.get = lambda _eid: SimpleNamespace(state="1122.0")
    coord.start_power_tracking()

    # Valid for 60 s at 1122 W, then unavailable for 240 s.
    clock[0] = 1060.0
    captured["cb"](SimpleNamespace(data={"new_state": SimpleNamespace(state="unavailable")}))
    clock[0] = 1300.0
    assert coord._take_interval_mean(clock[0]) == pytest.approx(1122.0)

    # Full outage interval (still unavailable) -> None, never stale 1122 W.
    clock[0] = 1600.0
    assert coord._take_interval_mean(clock[0]) is None

    # Recovery after 150 s outage with 150 s at 500 W -> mean over valid 150 s is 500 W.
    clock[0] = 1750.0
    captured["cb"](SimpleNamespace(data={"new_state": SimpleNamespace(state="500.0")}))
    clock[0] = 1900.0
    assert coord._take_interval_mean(clock[0]) == pytest.approx(500.0)


@pytest.mark.asyncio
async def test_runtime_state_persistence_and_backward_compatibility():
    coord = _FakeCoordinator(BASE_SETTINGS)
    # Old 4.1 payload without new runtime keys loads cleanly with defaults.
    coord._stored_data = {"entries": [], "commanded": {"mode": "cool", "setpoint": 23.0}}
    await coord.async_load()
    assert coord._in_band_min == 0.0
    assert coord._total_min == 0.0
    assert coord._heater_stopped_min is None
    assert math.isinf(coord._mode_written_at)

    # Save with inf -> JSON-safe None.
    payload_inf = coord._save_payload()
    json.dumps(payload_inf, allow_nan=False)
    assert payload_inf["commanded"]["mode_written_at"] is None

    # Save with finite values -> survives reload intact.
    coord._in_band_min = 42.5
    coord._total_min = 60.0
    coord._heater_stopped_min = 12345.0
    coord._mode_written_at = 1700000123.0
    saved = coord._save_payload()
    json.dumps(saved, allow_nan=False)

    reloaded = _FakeCoordinator(BASE_SETTINGS)
    reloaded._stored_data = saved
    await reloaded.async_load()
    assert reloaded._in_band_min == 42.5
    assert reloaded._total_min == 60.0
    assert reloaded._heater_stopped_min == 12345.0
    assert reloaded._mode_written_at == 1700000123.0

    # Corrupt store where in_band_min > total_min is clamped so compliance_score() never raises.
    corrupt = _FakeCoordinator(BASE_SETTINGS)
    corrupt._stored_data = {"in_band_min": 90.0, "total_min": 60.0}
    await corrupt.async_load()
    assert corrupt._in_band_min == 60.0
    assert corrupt._total_min == 60.0


@pytest.mark.asyncio
async def test_backfill_fetches_mode_aligns_grid_and_guards_reset(monkeypatch):
    import sys
    import types
    import custom_components.hvac_horizon.coordinator_store as cs

    base_dt = datetime(2026, 12, 20, 12, 0, 17, tzinfo=UTC)
    monkeypatch.setattr(cs.dt_util, "utcnow", lambda: base_dt)

    # Live entry anchors the grid at second :17.
    anchor = base_dt.timestamp()
    coord = _FakeCoordinator(BASE_SETTINGS)
    coord._entries = [Entry(t=anchor, room_c=25.0, outdoor_c=30.0, power_w=0.0, mode="off")]

    st_time = base_dt - timedelta(minutes=25)
    fake_states = {
        "sensor.room": [SimpleNamespace(last_changed=st_time, state="26.0")],
        "sensor.outdoor": [SimpleNamespace(last_changed=st_time, state="30.0")],
        "sensor.power": [
            SimpleNamespace(last_changed=st_time, state="1000.0"),
            SimpleNamespace(last_changed=base_dt - timedelta(minutes=10), state="unavailable"),
        ],
        "climate.ac": [
            SimpleNamespace(last_changed=st_time, state="heat"),
            SimpleNamespace(last_changed=base_dt - timedelta(minutes=15), state="cool"),
        ],
    }

    seen_entities = []
    rec_mod = types.ModuleType("homeassistant.components.recorder")
    rec_hist_mod = types.ModuleType("homeassistant.components.recorder.history")

    async def run_job(fn):
        return fn()

    rec_mod.get_instance = lambda _hass: SimpleNamespace(async_add_executor_job=run_job)

    def fake_get_sig(_hass, _start, _end, entity_ids, **_kwargs):
        seen_entities.extend(entity_ids)
        return fake_states

    rec_hist_mod.get_significant_states = fake_get_sig
    monkeypatch.setitem(sys.modules, "homeassistant.components.recorder", rec_mod)
    monkeypatch.setitem(sys.modules, "homeassistant.components.recorder.history", rec_hist_mod)

    added = await coord.async_backfill_from_recorder(days=0.02)
    assert "climate.ac" in seen_entities
    assert added > 0
    # Every backfilled entry aligns to the live grid phase (multiple of 300 s from anchor).
    for entry_item in coord._entries:
        assert abs(((entry_item.t - anchor) % 300.0)) < 1e-6 or abs(((entry_item.t - anchor) % 300.0) - 300.0) < 1e-6
    # Modes are preserved and unavailable power window is skipped.
    modes = {e.mode for e in coord._entries if e.t < anchor}
    assert "heat" in modes
    assert "cool" in modes
    assert all(e.mode not in (None, "unavailable", "unknown") for e in coord._entries)

    # Concurrent reset_learning() discards in-flight backfill result.
    gate = asyncio.Event()

    async def slow_job(fn):
        await gate.wait()
        return fn()

    rec_mod.get_instance = lambda _hass: SimpleNamespace(async_add_executor_job=slow_job)
    coord._entries = []
    task = asyncio.create_task(coord.async_backfill_from_recorder(days=0.02))
    await asyncio.sleep(0)
    coord.reset_learning()
    gate.set()
    assert await task == 0
    assert coord._entries == []
