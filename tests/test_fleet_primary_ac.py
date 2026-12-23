"""Tests for Tier 1 AC, fleet, minimum on-time, and PM2.5 smoke-protection fixes."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.hvac_horizon.const import (
    CONF_CLIMATE,
    CONF_CONTROL,
    CONF_FLEET,
    CONF_MIN_OFF_MIN,
    CONF_MIN_ON_MIN,
    CONF_PM25,
    CONF_WHOLE_HOUSE_FAN,
    CONF_WINDOW,
    CONF_WINDOW_ACTUATOR,
    CONF_WINDOW_DELAY_MIN,
    PWM_WINDOW_MIN,
)
from custom_components.hvac_horizon.coordinator_ac import AcMixin
from custom_components.hvac_horizon.coordinator_fleet import FleetMixin
from custom_components.hvac_horizon.coordinator_safety import SafetyMixin
from custom_components.hvac_horizon.coordinator_user import UserMixin
from custom_components.hvac_horizon.engine.decide import Action, Mode, Settings
from custom_components.hvac_horizon.engine.fleet import HEAT, Device


class _FakeStates:
    def __init__(self, states: dict) -> None:
        self._states = states

    def get(self, entity_id: str | None):
        return None if entity_id is None else self._states.get(entity_id)


def _state(state: str, attributes: dict | None = None, changed_ts: float = 0.0) -> SimpleNamespace:
    return SimpleNamespace(
        state=state,
        attributes=attributes or {},
        last_changed=datetime.fromtimestamp(changed_ts, tz=timezone.utc),
    )


class _Harness(AcMixin, FleetMixin, SafetyMixin, UserMixin):
    """Minimal coordinator harness combining the AC, fleet, safety, and user mixins."""

    def __init__(self, states: dict, settings: dict, *, room_c: float = 26.0, outdoor_c: float = 30.0) -> None:
        self.hass = SimpleNamespace(states=_FakeStates(states), data={})
        self.entry = SimpleNamespace(entry_id="test_entry", title="Office")
        self.settings = settings
        self._ac_id = settings.get(CONF_CLIMATE, "climate.primary_ac")
        self.has_ac = bool(self._ac_id)
        self._room_c = room_c
        self._outdoor_c = outdoor_c

        self._ac_cooling_tick = False
        self._coil_dry_sent = False
        self._dry_floor_hold = False
        self._cool_above_c = 24.0
        self._cool_shown_c = 24.0
        self._dry_started_min = None
        self._heat_on_below_c = 19.5
        self._heat_target_c = 20.0
        self._inhibit_until_min = None
        self._inhibited_for_setpoint = None
        self._inputs_seen = True
        self._heater_stopped_min = None
        self._heater_was_on = False
        self._last_sent_min = None
        self._last_start_min = {}
        self._last_written_mode = None
        self._last_written_setpoint = None
        self._mode_before_off = None
        self._locked = False
        self._peer_setpoint_original = None
        self._pending_waits = []
        self._pending_stop_min = None
        self._recheck_cancel = None
        self._regulation_drop_k = 0.0
        self._regulation_mode = None
        self._regulation_offset_k = None
        self._regulation_offset_t = None
        self._regulation_last_sent_c = None
        self._regulation_sent_c = None
        self._regulation_smoothed_offset_k = None
        self._regulation_stepped_s = None
        self._precool_status = None
        self._second_ac_commanded_on = False
        self._second_changed_at = None
        self._settings = Settings(comfort_c=24.0, away_c=27.0)
        self._someone_home = True
        self._state_changed_at = None
        self._unconfirmed_seen = set()
        self._store = SimpleNamespace(async_delay_save=lambda *_a, **_kw: None)
        self._user_off = False
        self._user_mode = "auto"
        self._was_cooling = False
        self._window_open_since = None
        self._window_paused = False
        self._window_advice_open = True
        self._economizer_open = True
        self._minutes_in_open = 15.0
        self._actuator_opened_by_us = True
        self._free_cooling = SimpleNamespace(phase="idle")

        self._device_rates = {}
        self._fleet_changed_at = {}
        self._fleet_warned = False
        self._switches_on = set()
        self._stalled = False
        self._humidity_target_pct = None
        self._target_override_c = None
        self._heat_override_c = None
        self._heater_switch_driven = None
        self._heater_commanded_on = None
        self._pwm_cancel = []
        self._pwm_on_now = False
        self._pwm_window_start_s = None

        self.sent: list[tuple[str, str, dict]] = []
        self.actuator_calls: list[dict] = []
        self._send = AsyncMock(side_effect=self._record)

    async def _record(self, domain: str, service: str, data: dict, blocking: bool = True, context=None):
        self.sent.append((domain, service, data))
        entity_id = data.get("entity_id")
        st = self.hass.states.get(entity_id)
        if st is not None:
            if domain == "climate" and service == "set_hvac_mode":
                st.state = data["hvac_mode"]
            elif domain == "climate" and service == "set_temperature":
                st.attributes["temperature"] = data["temperature"]
            elif domain == "switch" and service == "turn_on":
                st.state = "on"
            elif domain == "switch" and service == "turn_off":
                st.state = "off"
        return True

    def _rooms(self) -> list[float]:
        return [self._room_c]

    def _outdoor_now(self) -> float | None:
        return self._outdoor_c

    def _optional(self, key: str):
        entity_id = self.settings.get(key)
        return self.hass.states.get(entity_id) if entity_id else None

    def _switch_on(self, entity_id: str | None) -> bool:
        st = self.hass.states.get(entity_id) if entity_id else None
        return st is not None and st.state == "on"

    def _stall_blocks(self, result: dict) -> bool:
        return self._stalled

    def _no_room_data_stop(self, now: float) -> bool:
        return False

    def _external_change(self) -> bool:
        return False

    def _device_setpoint(self):
        st = self.hass.states.get(self._ac_id)
        return None if st is None else st.attributes.get("temperature")

    def _manual_off(self, state) -> bool:
        return False

    def _check_mode(self, mode: str) -> None:
        pass

    def _precool_start(self, now: float, rooms: list[float]):
        return None

    def _notify_transition(self, *_args) -> None:
        pass

    def _update_free_cooling(self, _room_c) -> None:
        pass

    def _free_cooling_open(self) -> bool:
        return False

    @property
    def _free_cooling_gave_up(self) -> bool:
        return False

    def _peer_setpoint_requested(self) -> bool:
        return False

    def _ac_power_w(self):
        return None

    def _heater_switch(self):
        return None

    def _heater_gate_closed(self, result: dict) -> bool:
        return False

    def _heat_hold_text(self, result: dict):
        return None

    def _cancel_pwm_timers(self) -> None:
        self._pwm_cancel.clear()

    async def _drive_heater_switch(self) -> None:
        pass

    async def _drive_window_actuator(self, result: dict) -> None:
        self.actuator_calls.append({"window_advice": result.get("window_advice"), "economizer": result.get("economizer")})


HEAT_ONLY_FLEET = [
    {
        "device_id": "fan_heater",
        "kind": HEAT,
        "entity_id": "switch.fan_heater",
        "rated_w": 2000.0,
        "rate_k_per_h_per_kw": 0.8,
    }
]


@pytest.mark.asyncio
async def test_primary_ac_cools_with_fleet_fan_heater():
    """A heat-only fleet must never orphan CONF_CLIMATE in fan_only when cooling is needed."""
    states = {
        "climate.primary_ac": _state(
            "fan_only",
            {"hvac_modes": ["off", "cool", "dry", "fan_only"], "temperature": 25.0, "current_temperature": 26.0},
            changed_ts=0.0,
        ),
        "switch.fan_heater": _state("on", {}, changed_ts=0.0),
    }
    settings = {
        CONF_CLIMATE: "climate.primary_ac",
        CONF_CONTROL: True,
        CONF_FLEET: HEAT_ONLY_FLEET,
        CONF_MIN_OFF_MIN: 0,
    }
    h = _Harness(states, settings, room_c=26.0, outdoor_c=30.0)
    result: dict = {}

    await h._async_control_cycle(now=1800.0, result=result)

    assert ("switch", "turn_off", {"entity_id": "switch.fan_heater"}) in h.sent
    assert ("climate", "set_hvac_mode", {"entity_id": "climate.primary_ac", "hvac_mode": "cool"}) in h.sent
    assert states["climate.primary_ac"].state == "cool"
    assert states["switch.fan_heater"].state == "off"


def test_can_dry_and_can_fan_preserved_with_fleet():
    """can_dry and can_fan stay True when the primary AC supports them, even with CONF_FLEET set."""
    states = {
        "climate.primary_ac": _state("off", {"hvac_modes": ["off", "cool", "dry", "fan_only"]}),
        "switch.fan_heater": _state("off"),
    }
    settings = {
        CONF_CLIMATE: "climate.primary_ac",
        CONF_FLEET: HEAT_ONLY_FLEET,
    }
    h = _Harness(states, settings)
    assert h.can_dry is True
    assert h.can_fan is True


@pytest.mark.asyncio
async def test_fleet_switch_heater_pwm_modulation():
    """Fleet switch heaters modulate duty via PWM inside PWM_WINDOW_MIN instead of locking on for 1 h."""
    states = {
        "climate.primary_ac": _state("off", {"hvac_modes": ["off", "cool"]}),
        "switch.fan_heater": _state("off", {}, changed_ts=0.0),
    }
    settings = {
        CONF_CLIMATE: "climate.primary_ac",
        CONF_CONTROL: True,
        CONF_FLEET: HEAT_ONLY_FLEET,
        CONF_MIN_OFF_MIN: 0,
    }
    # Gap = 20.0 - 19.6 = 0.4 K; delivered = 0.8 * 2.0 = 1.6 K/h -> duty = 25% (2.5 min on in 10 min window).
    h = _Harness(states, settings, room_c=19.6, outdoor_c=12.0)
    h._heat_on_below_c = 19.8
    h._heat_target_c = 20.0
    result: dict = {}

    await h._drive_fleet(now=600.0, result=result, action=Action(Mode.OFF, None, "below target"), stalled=False)
    assert result["dispatch"]["devices"]["fan_heater"]["duty_pct"] == pytest.approx(25.0)
    assert states["switch.fan_heater"].state == "on"

    # Past 25% of the 10-minute window (at +180 s = 3 min), the switch turns off instead of staying locked on.
    await h._drive_fleet(now=780.0, result=result, action=Action(Mode.OFF, None, "below target"), stalled=False)
    assert states["switch.fan_heater"].state == "off"

    # Safety stop turns the switch off immediately even at the start of a new window.
    await h._drive_fleet(now=1200.0, result=result, action=Action(Mode.OFF, None, "below target"), stalled=False)
    assert states["switch.fan_heater"].state == "on"
    await h._drive_fleet(now=1210.0, result=result, action=Action(Mode.OFF, None, "safety"), stalled=False, safety_stop=True)
    assert states["switch.fan_heater"].state == "off"
    assert PWM_WINDOW_MIN == 10.0


@pytest.mark.asyncio
async def test_min_on_min_holds_normal_stop_but_not_safety_stops():
    """CONF_MIN_ON_MIN holds normal stops until elapsed, while stall/window/user_off stop immediately."""
    states = {
        "climate.primary_ac": _state("cool", {"hvac_modes": ["off", "cool"], "temperature": 24.0}, changed_ts=1000.0),
    }
    settings = {
        CONF_CLIMATE: "climate.primary_ac",
        CONF_CONTROL: True,
        CONF_MIN_ON_MIN: 15,
        CONF_MIN_OFF_MIN: 0,
    }
    h = _Harness(states, settings, room_c=22.0, outdoor_c=25.0)
    h._state_changed_at = 1000.0
    result: dict = {}

    # Normal stop after 5 min (< 15 min) is held.
    with patch("custom_components.hvac_horizon.coordinator_ac.async_call_later", return_value=lambda: None):
        await h._async_control(now=1300.0, result=result)
    assert states["climate.primary_ac"].state == "cool"
    assert result["action"] == "cool: holding for minimum on-time"
    assert result["pending"] == "stop in 10 min: minimum on-time"

    # Safety stop: stalled sensor stops immediately even at 6 min.
    h._stalled = True
    await h._async_control_cycle(now=1360.0, result=result)
    assert states["climate.primary_ac"].state == "off"

    # Reset to cooling and verify window_open_pause stops immediately.
    h._stalled = False
    states["climate.primary_ac"].state = "cool"
    states["window.living"] = _state("on", {}, changed_ts=0.0)
    h.settings[CONF_WINDOW] = "window.living"
    h.settings[CONF_WINDOW_DELAY_MIN] = 1
    h._window_open_since = 1000.0
    await h._async_control_cycle(now=1300.0, result=result)
    assert states["climate.primary_ac"].state == "off"

    # Reset to cooling and verify user_off stops immediately.
    h._window_open_since = None
    h.settings.pop(CONF_WINDOW)
    states["climate.primary_ac"].state = "cool"
    h._user_off = True
    await h._async_control_cycle(now=1300.0, result=result)
    assert states["climate.primary_ac"].state == "off"

    # Normal stop after 16 min (>= 15 min) proceeds.
    h._user_off = False
    h._state_changed_at = 1000.0
    states["climate.primary_ac"].state = "cool"
    await h._async_control_cycle(now=1960.0, result=result)
    assert states["climate.primary_ac"].state == "off"


@pytest.mark.asyncio
async def test_pm25_blocks_window_and_economizer_cooling():
    """PM2.5 >= pm25_on (25 ug/m3) blocks window advice, economizer, whole-house fan, and window actuator cooling."""
    states = {
        "climate.primary_ac": _state("off", {"hvac_modes": ["off", "cool"], "temperature": 24.0}),
        "sensor.pm25": _state("32.0"),
        "switch.whf": _state("on"),
        "cover.window": _state("open"),
    }
    settings = {
        CONF_CLIMATE: "climate.primary_ac",
        CONF_CONTROL: True,
        CONF_PM25: "sensor.pm25",
        CONF_WHOLE_HOUSE_FAN: "switch.whf",
        CONF_WINDOW_ACTUATOR: "cover.window",
    }
    h = _Harness(states, settings, room_c=26.0, outdoor_c=20.0)
    result: dict = {"window_advice": "open", "economizer": "fan_assist"}

    await h._async_control_cycle(now=1800.0, result=result)

    assert result["window_advice"] == "close"
    assert result["economizer"] == "off"
    assert result["whole_house_fan"] is False
    assert h._window_advice_open is False
    assert h._economizer_open is False
    assert h.actuator_calls == [{"window_advice": "close", "economizer": "off"}]
    assert ("switch", "turn_off", {"entity_id": "switch.whf"}) in h.sent
