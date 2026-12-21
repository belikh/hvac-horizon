"""A device that fails must not take the rest of the room with it.

The AC and the heater plug are real entities from tests/fakes.py. One of them raises on every command, as a device
does when its integration has lost the connection. The tick still finishes, the other device is still driven, the
failure is reported, and the safety stop still reaches every other output.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from pytest_homeassistant.common import MockConfigEntry

from custom_components.hvac_horizon.const import DOMAIN
from tests.fakes import FakeAc, FakeSwitch, add_devices

AC = "climate.fault_ac"
HEATER = "switch.fault_heater"
FAN = "switch.fault_fan"
ROOM = "sensor.fault_room"
OUTDOOR = "sensor.fault_outdoor"
POWER = "sensor.fault_power"
TEMP = {"unit_of_measurement": "°C", "device_class": "temperature"}


async def _room(hass, freezer, *, room_c: float, outdoor_c: float, **settings):
    freezer.move_to("2026-11-20T10:00:00+00:00")
    ac, heater, fan = FakeAc(AC), FakeSwitch(HEATER), FakeSwitch(FAN)
    await add_devices(hass, ac, heater, fan)
    hass.states.async_set(ROOM, str(room_c), TEMP)
    hass.states.async_set(OUTDOOR, str(outdoor_c), TEMP)
    hass.states.async_set(POWER, "0", {"unit_of_measurement": "W", "device_class": "power"})
    data = {"climate": AC, "power": POWER, "room_sensors": [ROOM], "outdoor": OUTDOOR, "heater_switch": HEATER, "control": True, "min_off_min": 0, **settings}
    entry = MockConfigEntry(domain=DOMAIN, title="Fault room", data=data, unique_id=AC)
    entry.add_to_hass(hass)
    return entry, ac, heater, fan


async def _tick(hass, freezer, entry, minutes=5):
    freezer.tick(timedelta(minutes=minutes))
    for sensor in (ROOM, OUTDOOR):
        state = hass.states.get(sensor)
        hass.states.async_set(sensor, state.state, state.attributes, force_update=True)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def test_an_ac_that_raises_does_not_end_the_tick_and_is_reported_once(hass, enable_custom_integrations, freezer, caplog):
    entry, ac, _, _ = await _room(hass, freezer, room_c=28.0, outdoor_c=32.0)
    ac.fail_commands = True
    caplog.set_level(logging.WARNING)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    for _ in range(3):
        await _tick(hass, freezer, entry)
        assert coordinator.last_update_success
    assert hass.states.get(AC).state == "off" and ac.calls == []
    assert coordinator.data["commands_unconfirmed"] == [f"{AC}: climate.set_hvac_mode failed: {AC}: no response from the device"]
    assert sum("Command failed" in record.getMessage() for record in caplog.records) == 1
    ac.fail_commands = False
    await _tick(hass, freezer, entry)
    assert hass.states.get(AC).state == "cool"  # the next tick sends the command again
    await _tick(hass, freezer, entry)
    assert coordinator.data["commands_unconfirmed"] == []


async def test_the_heater_still_runs_while_the_ac_raises(hass, enable_custom_integrations, freezer):
    """A cold room in auto. The AC is in dry from its remote and refuses the off command. The heater is driven all the same."""
    entry, ac, heater, _ = await _room(hass, freezer, room_c=17.0, outdoor_c=5.0)
    ac.press_remote(mode="dry")
    ac.fail_commands = True
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _tick(hass, freezer, entry)
    assert entry.runtime_data.last_update_success
    assert any("climate.set_hvac_mode failed" in text for text in entry.runtime_data._command_failures)
    assert ("turn_on", None) in heater.calls


async def test_the_safety_stop_reaches_every_output_when_the_first_one_raises(hass, enable_custom_integrations, freezer):
    """The entry cools and ventilates. Unloading it with an AC that raises still turns the fan off."""
    hass.states.async_set("sensor.fault_co2", "1800", {"unit_of_measurement": "ppm"})
    entry, ac, _, fan = await _room(hass, freezer, room_c=28.0, outdoor_c=32.0, fan=FAN, co2="sensor.fault_co2")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _tick(hass, freezer, entry)
    assert hass.states.get(AC).state == "cool" and hass.states.get(FAN).state == "on"
    ac.fail_commands = True
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "off"
    assert hass.states.get(AC).state == "cool"  # the AC did not answer; nothing else was left on


async def test_current_temperature_chatter_damped_and_midpoint_hysteresis(hass, enable_custom_integrations, freezer):
    """Whole-degree AC sensor steps and .50 rounding crossings do not bounce the setpoint every 5 minutes."""
    from homeassistant.util import dt as dt_util

    entry, ac, _, _ = await _room(hass, freezer, room_c=26.55, outdoor_c=32.0, comfort_c=25.0)
    ac.room_c = 23.0
    ac.async_write_ha_state()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    first_sent = coordinator.data["ac_setpoint_sent_c"]
    assert first_sent == 21.0  # 25.0 - (26.55 - 23.0) = 21.45 -> 21.0

    # .50 crossing: room 26.55 -> 26.54 -> 26.50 -> 26.49 would previously flip 21 -> 22.
    sent = []
    for room in (26.54, 26.50, 26.49):
        hass.states.async_set(ROOM, str(room), TEMP)
        await _tick(hass, freezer, entry, minutes=5)
        sent.append(coordinator.data["ac_setpoint_sent_c"])
    assert sent == [21.0, 21.0, 21.0]

    # Whole-degree AC sensor bounce (23 -> 22 -> 23 -> 22) stays damped with zero flips.
    for ac_c in (22.0, 23.0, 22.0, 23.0):
        ac.room_c = ac_c
        ac.async_write_ha_state()
        await _tick(hass, freezer, entry, minutes=5)
        sent.append(coordinator.data["ac_setpoint_sent_c"])
    assert set(sent) == {21.0}

    # Rapid refresh (< 0.5 * SAMPLE_INTERVAL_S) does not double-step the EMA offset.
    smoothed_before = coordinator._regulation_smoothed_offset_k
    ac.room_c = 20.0
    ac.async_write_ha_state()
    freezer.tick(timedelta(seconds=30))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator._regulation_smoothed_offset_k == smoothed_before

    # Persistent shift eventually moves the setpoint down.
    for _ in range(6):
        await _tick(hass, freezer, entry, minutes=5)
    assert coordinator.data["ac_setpoint_sent_c"] < 21.0
    assert coordinator._regulation_offset_t == dt_util.utcnow().timestamp()


async def test_power_fallback_holds_offset_while_compressor_runs(hass, enable_custom_integrations, freezer):
    """Once the power fallback gets the compressor running while room is above threshold, it holds instead of cycling."""
    entry, ac, _, _ = await _room(hass, freezer, room_c=25.5, outdoor_c=32.0, comfort_c=23.9)
    ac.reports_temperature = False
    ac.async_write_ha_state()
    hass.states.async_set(POWER, "50", {"unit_of_measurement": "W", "device_class": "power"})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    assert coordinator.data["ac_setpoint_sent_c"] == 24.0

    # Fan-only power past the 10-min hold steps setpoint down.
    for expected in (24.0, 23.0, 22.0):
        hass.states.async_set(POWER, "50", {"unit_of_measurement": "W", "device_class": "power"}, force_update=True)
        await _tick(hass, freezer, entry, minutes=5)
        assert coordinator.data["ac_setpoint_sent_c"] == expected

    # Compressor starts while room is still above threshold: hold 22.0 instead of stepping back up immediately.
    for _ in range(4):
        hass.states.async_set(POWER, "1100", {"unit_of_measurement": "W", "device_class": "power"}, force_update=True)
        await _tick(hass, freezer, entry, minutes=5)
        assert coordinator.data["ac_setpoint_sent_c"] == 22.0
        assert coordinator.data["ac_sensor_offset_k"] == 2.0

    # Room drops below threshold (cooling still on via deadband or stepping on threshold): drop shrinks cleanly.
    hass.states.async_set(ROOM, "23.8", TEMP, force_update=True)
    hass.states.async_set(POWER, "1100", {"unit_of_measurement": "W", "device_class": "power"}, force_update=True)
    await _tick(hass, freezer, entry, minutes=5)
    assert coordinator.data["ac_sensor_offset_k"] == 1.0


async def test_keep_alive_only_in_active_modes_and_checks_send(hass, enable_custom_integrations, freezer):
    """keep_alive never sends set_temperature in off/dry/fan_only, and only updates bookkeeping when _send succeeds."""
    entry, ac, _, _ = await _room(hass, freezer, room_c=23.8, outdoor_c=20.0)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data

    # off / dry / fan_only: keep_alive sends no set_temperature and leaves _last_sent_min alone.
    for inactive in ("off", "dry", "fan_only"):
        ac.press_remote(mode=inactive, setpoint_c=24.0)
        coordinator._last_written_mode = inactive
        coordinator._user_mode = "auto" if inactive == "off" else inactive
        ac.calls.clear()
        coordinator._last_written_setpoint = 24.0
        coordinator._last_sent_min = 0.0
        await coordinator._async_control(31 * 60.0, {})
        assert not [c for c in ac.calls if c[0] == "set_temperature"], inactive
        assert coordinator._last_sent_min == 0.0, inactive

    # In active cool mode with a failing AC, keep_alive fails and _last_sent_min must not update.
    hass.states.async_set(ROOM, "28.0", TEMP, force_update=True)
    hass.states.async_set(OUTDOOR, "32.0", TEMP, force_update=True)
    coordinator._user_mode = "auto"
    ac.press_remote(mode="cool", setpoint_c=24.0)
    coordinator._last_written_mode = "cool"
    ac.calls.clear()
    ac.fail_commands = True
    coordinator._last_written_setpoint = 24.0
    coordinator._last_sent_min = 0.0
    failures_before = len(coordinator._command_failures)
    await coordinator._async_control(31 * 60.0, {})
    assert len(coordinator._command_failures) > failures_before
    assert coordinator._last_sent_min == 0.0

    # When the send succeeds in heat mode, _last_sent_min updates.
    ac.fail_commands = False
    ac.press_remote(mode="heat", setpoint_c=21.0)
    coordinator._last_written_mode = "heat"
    coordinator._last_written_setpoint = 21.0
    coordinator._last_sent_min = 0.0
    await coordinator._async_control(31 * 60.0, {})
    assert ("set_temperature", 21.0) in ac.calls
    assert coordinator._last_sent_min == 31.0


async def test_send_failure_leaves_bookkeeping_unchanged(hass, enable_custom_integrations, freezer):
    """When _send() returns False, AC and safety bookkeeping stays unchanged so commands are retried."""
    entry, ac, _, fan = await _room(hass, freezer, room_c=28.0, outdoor_c=32.0, fan=FAN, valve="number.test_valve")
    hass.states.async_set("number.test_valve", "50", {"min": 0, "max": 100})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    coordinator._unschedule_refresh()

    # _write_setpoint failure leaves _last_written_setpoint and _regulation_last_sent_c unchanged.
    ac.fail_commands = True
    prev_sp = coordinator._last_written_setpoint
    prev_sent_min = coordinator._last_sent_min
    assert await coordinator._write_setpoint(AC, hass.states.get(AC), 20.0, 600.0, apply_deadband=True) is None
    assert coordinator._last_written_setpoint == prev_sp
    assert coordinator._last_sent_min == prev_sent_min

    # _outputs_off failure keeps _last_written_mode, _second_ac_commanded_on and _valve_commanded_pct.
    coordinator._last_written_mode = "cool"
    coordinator._coil_dry_sent = True
    coordinator._valve_driven = "number.test_valve"
    coordinator._valve_commanded_pct = 50.0
    await coordinator._outputs_off()
    assert coordinator._last_written_mode == "cool"
    assert coordinator._coil_dry_sent is True
    assert coordinator._valve_commanded_pct == 50.0

    # _locked_safety_stop failure keeps _last_written_mode and _last_sent_min.
    coordinator._locked = True
    coordinator._last_room_data_s = 0.0
    result = {"sensors_stalled": [ROOM]}
    await coordinator._locked_safety_stop(1000.0, result, AC, hass.states.get(AC))
    assert coordinator._last_written_mode == "cool"
    assert coordinator._last_sent_min == prev_sent_min
    assert "action" not in result

    # _drive_switch failure restores prior _switches_on membership.
    fan.fail_commands = True
    coordinator._switches_on.clear()
    await coordinator._drive_switch(FAN, True, track=True)
    assert FAN not in coordinator._switches_on
    fan.fail_commands = False
    await coordinator._drive_switch(FAN, True, track=True)
    assert FAN in coordinator._switches_on
    fan.fail_commands = True
    await coordinator._drive_switch(FAN, False, track=True)
    assert FAN in coordinator._switches_on
    # Failed turn_off of an untracked manually-on switch must not add it to _switches_on.
    coordinator._switches_on.discard(FAN)
    await coordinator._drive_switch(FAN, False, track=True)
    assert FAN not in coordinator._switches_on
    # Failed turn_on of an already-tracked switch must not remove it from _switches_on.
    fan.fail_commands = False
    await coordinator._drive_switch(FAN, False, track=True)
    coordinator._switches_on.add(FAN)
    fan.fail_commands = True
    await coordinator._drive_switch(FAN, True, track=True)
    assert FAN in coordinator._switches_on


async def test_async_heater_off_respects_inverted_polarity(hass, enable_custom_integrations, freezer):
    """With heater_inverted=True, off is physical ON and running is physical OFF."""
    entry, _, heater, _ = await _room(hass, freezer, room_c=24.0, outdoor_c=20.0, heater_inverted=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    coordinator._unschedule_refresh()

    # Physically OFF means logically ON (running) -> async_heater_off must send turn_on.
    heater.flip_by_hand(False)
    heater.calls.clear()
    coordinator._heater_switch_driven = HEATER
    coordinator._heater_commanded_on = False
    await coordinator.async_heater_off()
    assert heater.calls == [("turn_on", None)]
    assert coordinator._heater_commanded_on is True
    assert hass.states.get(HEATER).state == "on"

    # Already physically ON (logically OFF) -> async_heater_off must send nothing.
    heater.calls.clear()
    await coordinator.async_heater_off()
    assert heater.calls == []

    # Normal polarity still sends turn_off when running and nothing when off.
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "heater_inverted": False})
    await hass.async_block_till_done()
    heater.flip_by_hand(True)
    heater.calls.clear()
    coordinator._heater_switch_driven = HEATER
    coordinator._heater_commanded_on = True
    await coordinator.async_heater_off()
    assert heater.calls == [("turn_off", None)]
    assert coordinator._heater_commanded_on is False
    heater.calls.clear()
    await coordinator.async_heater_off()
    assert heater.calls == []


async def test_ac_failure_gates_outage_hold_and_issue_reconciliation(hass, enable_custom_integrations, freezer):
    """ac_failure gates on control, inhibit, and AC setpoint; holds on brief power outages; reconciles orphaned issues."""
    from homeassistant.helpers import issue_registry as ir
    from homeassistant.util import dt as dt_util

    entry, ac, _, _ = await _room(hass, freezer, room_c=26.4, outdoor_c=30.0, comfort_c=25.0)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    now = dt_util.utcnow().timestamp()

    # AC setpoint at 26.0 with room 26.4 (within COOL_DEADBAND_C) must not trigger demand.
    ac.press_remote(mode="cool", setpoint_c=26.0)
    hass.states.async_set(ROOM, "26.4", TEMP, force_update=True)
    assert coordinator._ac_demand() is None
    assert coordinator._ac_failure(now) is False

    # Demand starts with setpoint below room.
    ac.press_remote(mode="cool", setpoint_c=24.0)
    hass.states.async_set(ROOM, "27.0", TEMP, force_update=True)
    assert coordinator._ac_demand() == "cool"
    coordinator._power_samples.clear()
    coordinator._power_samples.append((now, 50.0))
    assert coordinator._ac_failure(now) is False
    started = coordinator._ac_demand_since
    assert started is not None

    # Brief power sensor unavailable blip holds _ac_demand_since and keeps an active report.
    hass.states.async_set(POWER, "unavailable", {"unit_of_measurement": "W", "device_class": "power"})
    assert coordinator._ac_failure(now + 300.0) is False
    assert coordinator._ac_demand_since == started
    coordinator._ac_failure_reported = True
    assert coordinator._ac_failure(now + 360.0) is True
    assert coordinator._ac_demand_since == started

    # Manual inhibit window pauses/clears ac_failure.
    hass.states.async_set(POWER, "50", {"unit_of_measurement": "W", "device_class": "power"})
    coordinator._inhibit_until_min = (now + 1000.0) / 60.0
    assert coordinator._ac_failure(now + 400.0) is False
    assert coordinator._ac_demand_since is None
    coordinator._inhibit_until_min = None

    # Observe-only mode (control=False) never reports ac_failure.
    hass.config_entries.async_update_entry(entry, data={**entry.data, "control": False})
    assert coordinator._ac_failure(now + 500.0) is False

    # Orphaned repair issues from before a restart are deleted when the condition is clear.
    registry = ir.async_get(hass)
    for suffix, key in (("ac_failure", "ac_failure"), ("stalled", "sensors_stalled"), ("heating_failure", "heating_failure")):
        ir.async_create_issue(hass, DOMAIN, f"{entry.entry_id}_{suffix}", is_fixable=False, severity=ir.IssueSeverity.WARNING, translation_key=key)
    coordinator._ac_failure_reported = False
    coordinator._stall_reported = False
    coordinator._heating_fail_reported = False
    coordinator._report_ac_failure(False)
    coordinator._report_stalls([])
    coordinator._report_heating_failure(False)
    for suffix in ("ac_failure", "stalled", "heating_failure"):
        assert registry.async_get_issue(DOMAIN, f"{entry.entry_id}_{suffix}") is None


async def test_check_mode_tolerance_and_manual_off_inf(hass, enable_custom_integrations, freezer):
    """_check_mode tolerates off vs fan_only; _manual_off handles infinite _mode_written_at from older stores."""
    import math
    from homeassistant.helpers import issue_registry as ir

    entry, _, _, _ = await _room(hass, freezer, room_c=24.0, outdoor_c=24.0)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    issue_id = f"{entry.entry_id}_mode_mismatch"
    coordinator._last_written_mode = "off"
    coordinator._check_mode("fan_only")
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None

    # Older store default _mode_written_at = math.inf must never crash or fire false manual-off.
    coordinator._last_written_mode = "cool"
    coordinator._mode_written_at = math.inf
    coordinator._mode_confirmed = None
    hass.states.async_set(AC, "off", {"temperature": 24.0})
    assert coordinator._manual_off(hass.states.get(AC)) is False


async def test_mould_risk_and_non_numeric_setpoint_guards(hass, enable_custom_integrations, freezer):
    """Out-of-range humidity and non-numeric temperature attributes do not abort ticks."""
    rh_sensor = "sensor.fault_rh"
    hass.states.async_set(rh_sensor, "50", {"unit_of_measurement": "%"})
    entry, _, _, _ = await _room(hass, freezer, room_c=24.0, outdoor_c=10.0, room_humidity=rh_sensor)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data

    for bad_rh in ("-5", "105", "120"):
        hass.states.async_set(rh_sensor, bad_rh, {"unit_of_measurement": "%"})
        assert coordinator._mould_risk() is False

    hass.states.async_set(AC, "cool", {"temperature": "not-a-number"})
    assert coordinator._device_setpoint() is None
    reading = coordinator._read_inputs(1_700_000_000.0)
    assert reading is not None and reading.setpoint_c is None


async def test_heater_pid_uses_real_dt_h(hass, enable_custom_integrations, freezer):
    """Rapid async_refresh() calls integrate real elapsed dt_h instead of a full 5-min step."""
    entry, _, _, _ = await _room(hass, freezer, room_c=19.0, outdoor_c=5.0, comfort_c=22.0)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    pid = coordinator._heater_pid
    assert pid is not None
    integral_after_first = pid._integral

    # Rapid refresh 1 second later must add ~1/300 of a 5-min integral step, not a full 5-min step.
    freezer.tick(timedelta(seconds=1))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    step_1s = pid._integral - integral_after_first
    assert 0.0 <= step_1s < 0.05 * max(abs(integral_after_first), 1.0)

    # Same-timestamp refresh must not raise ValueError.
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success is True


