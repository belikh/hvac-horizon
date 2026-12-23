"""Regression and feature tests for v0.11.0: dry/fan_only target_temperature=None and fan_when_idle option."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.climate import HVACMode

from custom_components.hvac_horizon.climate import HorizonClimate
from custom_components.hvac_horizon.const import CONF_CONTROL, CONF_FAN_WHEN_IDLE
from custom_components.hvac_horizon.coordinator_fleet import FleetMixin
from custom_components.hvac_horizon.engine.fleet import COOL, Device


class _StubClimate(HorizonClimate):
    """Minimal HorizonClimate subclass to verify _target() across HVAC modes."""

    def __init__(self, mode: HVACMode, has_heat: bool = True, has_cool: bool = True) -> None:
        self.coordinator = SimpleNamespace(
            settings={CONF_CONTROL: True},
            user_off=mode == HVACMode.OFF,
            user_mode="auto" if mode in (HVACMode.HEAT_COOL, HVACMode.AUTO) else mode.value,
            has_heat=has_heat,
            has_cool=has_cool,
            effective_target_c=lambda heat: 20.0 if heat else 24.0,
        )


def test_climate_target_is_none_in_dry_and_fan_only_modes():
    assert _StubClimate(HVACMode.DRY)._target() is None
    assert _StubClimate(HVACMode.FAN_ONLY)._target() is None
    assert _StubClimate(HVACMode.HEAT_COOL)._target() is None
    assert _StubClimate(HVACMode.COOL)._target() == 24.0
    assert _StubClimate(HVACMode.HEAT)._target() == 20.0
    assert _StubClimate(HVACMode.OFF)._target() == 24.0


class _FleetStates:
    def __init__(self, states: dict) -> None:
        self._states = states

    def get(self, entity_id: str):
        return self._states.get(entity_id)


class _IdleFanFleetHarness(FleetMixin):
    def __init__(self, states: dict, settings: dict) -> None:
        self.hass = SimpleNamespace(states=_FleetStates(states))
        self.settings = settings
        self._ac_id = "climate.primary_ac"
        self._fleet_changed_at = {}
        self._last_written_mode = None
        self._last_sent_min = None
        self._sent: list[tuple[str, str, dict]] = []
        self._send = AsyncMock(side_effect=self._record)

    async def _record(self, domain: str, service: str, data: dict, blocking: bool = True):
        self._sent.append((domain, service, data))
        return True

    def _group_start_ok(self, now: float) -> bool:
        return True

    def _record_group_start(self, now: float) -> None:
        pass

    def _reset_regulation_state(self) -> None:
        pass


@pytest.mark.asyncio
async def test_fleet_fan_when_idle_switches_to_fan_only_and_safety_stops_to_off():
    state = SimpleNamespace(
        state="cool",
        attributes={"hvac_modes": ["off", "cool", "dry", "fan_only"], "temperature": 23.0},
        last_changed=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
    )
    h = _IdleFanFleetHarness({"climate.primary_ac": state}, settings={CONF_FAN_WHEN_IDLE: True})
    dev = Device("ac", COOL, entity_id="climate.primary_ac", rated_w=1000.0)

    # Normal target reached -> fan_only
    assert await h._drive_fleet_device(dev, False, None, now=1800.0, idle_fan_ok=True) is True
    assert h._sent == [("climate", "set_hvac_mode", {"entity_id": "climate.primary_ac", "hvac_mode": "fan_only"})]
    assert h._last_written_mode == "fan_only"

    # Safety stop / user_off (idle_fan_ok=False) -> off even when currently in fan_only
    state.state = "fan_only"
    h._sent.clear()
    h.settings["fleet"] = [{"device_id": "ac", "kind": COOL, "entity_id": "climate.primary_ac", "rated_w": 1000.0}]
    await h._fleet_all_off(now=2100.0)
    assert h._sent == [("climate", "set_hvac_mode", {"entity_id": "climate.primary_ac", "hvac_mode": "off"})]
    assert h._last_written_mode == "off"


@pytest.mark.asyncio
async def test_fleet_fan_when_idle_falls_back_to_off_without_fan_only_mode():
    state = SimpleNamespace(
        state="cool",
        attributes={"hvac_modes": ["off", "cool"], "temperature": 23.0},
        last_changed=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
    )
    h = _IdleFanFleetHarness({"climate.primary_ac": state}, settings={CONF_FAN_WHEN_IDLE: True})
    dev = Device("ac", COOL, entity_id="climate.primary_ac", rated_w=1000.0)

    assert await h._drive_fleet_device(dev, False, None, now=1800.0, idle_fan_ok=True) is True
    assert h._sent == [("climate", "set_hvac_mode", {"entity_id": "climate.primary_ac", "hvac_mode": "off"})]


def test_decide_names_hysteresis_deadband_accurately():
    from custom_components.hvac_horizon.engine.decide import Mode, Preset, RoomState, Settings, decide

    settings = Settings(comfort_c=24.0, away_c=27.0, preset=Preset.COMFORT)
    # Cooling inside lower deadband (23.9 <= 24.0, >= 23.5)
    act_finish = decide(
        RoomState(room_c=23.9, window_open_min=0.0, someone_home=True, precool_start_in_min=None),
        settings,
        ac_cooling=True,
    )
    assert act_finish.mode is Mode.COOL
    assert "finishing comfort cooling cycle" in act_finish.reason
    assert "23.5 C" in act_finish.reason

    # Idle inside upper deadband (24.4 > 24.0, <= 24.5)
    act_band = decide(
        RoomState(room_c=24.4, window_open_min=0.0, someone_home=True, precool_start_in_min=None),
        settings,
        ac_cooling=False,
    )
    assert act_band.mode is Mode.OFF
    assert act_band.reason.startswith("within comfort deadband")
    assert "24.5 C" in act_band.reason

    # Clearly above target + band
    act_above = decide(
        RoomState(room_c=24.6, window_open_min=0.0, someone_home=True, precool_start_in_min=None),
        settings,
        ac_cooling=False,
    )
    assert act_above.mode is Mode.COOL
    assert act_above.reason == "above comfort target"

    # Clearly at or below target while off
    act_below = decide(
        RoomState(room_c=23.4, window_open_min=0.0, someone_home=True, precool_start_in_min=None),
        settings,
        ac_cooling=False,
    )
    assert act_below.mode is Mode.OFF
    assert act_below.reason == "at or below comfort target"
