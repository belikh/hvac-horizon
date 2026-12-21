"""Numeric sensors carry state_class so Home Assistant records statistics and draws a graph.

A numeric sensor with no `state_class` produces no long-term statistics. `native_value` is a real float, not a
string. `ventilation_rate` is a float 0..1; string and JSON keys stay `state_class`-less.
"""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.components.sensor import SensorStateClass

from custom_components.hvac_horizon import sensor
from custom_components.hvac_horizon.sensor import HorizonSensor, HorizonStatusSensor, MEASURES, STATUS_KEYS

# Explicit partition of every STATUS_KEY so a new numeric key cannot slip in without state_class.
NUMERIC_STATUS_KEYS = frozenset(
    {
        "ventilation_rate", "compliance_pct", "fan_speed", "price_used_per_kwh", "target_c",
        "solar_gain_kw", "samples_heat", "samples_dry", "valve_opening_pct", "forecast_target",
        "fit_window_days", "watchdog_trips", "rooms_max_age_s", "safety_output_pct",
        "heater_pid_output", "heater_output_pct", "tpi_output_pct", "heat_up_min",
        "cool_on_above_c", "heat_on_below_c", "backtest_runs", "trv_offset_k",
        "ac_setpoint_sent_c", "ac_sensor_offset_k", "minutes_low", "minutes_high",
        "solar_factor", "solar_scale", "outdoor_bias_now_k", "outdoor_bias_pairs",
    }
)
NON_NUMERIC_STATUS_KEYS = frozenset(
    {
        "day_type", "night_plan", "precool_status", "daily_briefing", "window_advice",
        "ventilation", "humidity", "occupancy", "band_action", "preset", "heater_feedback",
        "cover_action", "second_ac", "learning_suggestion", "sensors_stalled",
        "commands_unconfirmed", "free_cooling", "forecast_mode", "fit_corrections",
        "kept_models", "heat_model", "dry_model", "economizer", "motion_preset", "shed",
        "restored", "mpc_plan", "mpc_status", "mpc_heat_steps", "heat_source", "preheat",
        "room_fit", "forecast_days", "dispatch", "pending", "outdoor_forecast_next_c",
        "outdoor_source",
    }
)


class _Coord:
    def __init__(self) -> None:
        self.hass = None
        self.data: dict = {}


class _Entry:
    entry_id = "x"
    title = "t"
    data: dict = {}


def _make(key: str, data: dict) -> HorizonStatusSensor:
    coord = _Coord()
    coord.data = data
    with patch.object(sensor, "room_device_info", lambda hass, entry: {}):
        return HorizonStatusSensor(coord, _Entry(), key)


def test_ventilation_rate_is_a_measurement_number():
    s = _make("ventilation_rate", {"ventilation_rate": 0.5})
    assert s.state_class == SensorStateClass.MEASUREMENT
    assert s.native_value == 0.5
    assert isinstance(s.native_value, float)


def test_ventilation_rate_zero_is_numeric_not_string():
    s = _make("ventilation_rate", {"ventilation_rate": 0.0})
    assert s.state_class == SensorStateClass.MEASUREMENT
    assert s.native_value == 0.0
    assert not isinstance(s.native_value, str)


def test_numeric_without_device_class_keeps_state_class():
    # compliance_pct has a unit but no device class; it must still be a measurement.
    s = _make("compliance_pct", {"compliance_pct": 87.5})
    assert s.device_class is None
    assert s.state_class == SensorStateClass.MEASUREMENT
    assert s.native_unit_of_measurement == "%"


def test_string_keys_have_no_state_class():
    # 'ventilation' is a reason string, 'humidity' is a humidity reason string; neither is numeric.
    for key, value in (("ventilation", "CO2 1100 ppm at or above 1000"), ("humidity", "humidify")):
        s = _make(key, {key: value})
        assert s.state_class is None, key
        assert isinstance(s.native_value, str)


def test_every_status_key_is_classified_and_all_numeric_keys_are_measurements():
    assert NUMERIC_STATUS_KEYS.isdisjoint(NON_NUMERIC_STATUS_KEYS)
    assert NUMERIC_STATUS_KEYS | NON_NUMERIC_STATUS_KEYS == set(STATUS_KEYS)
    for key in NUMERIC_STATUS_KEYS:
        assert key in MEASURES, f"{key} missing from MEASURES"
        s = _make(key, {key: 1})
        assert s.state_class == SensorStateClass.MEASUREMENT, key
    for key in NON_NUMERIC_STATUS_KEYS:
        assert key not in MEASURES, f"non-numeric {key} should not be in MEASURES"
        s = _make(key, {key: "text"})
        assert s.state_class is None, key


def test_forecast_target_has_no_device_class_or_unit():
    # forecast_target is deg C in cool/heat mode and % in dry mode.
    s = _make("forecast_target", {"forecast_target": 57.0})
    assert s.device_class is None
    assert s.native_unit_of_measurement is None
    assert s.state_class == SensorStateClass.MEASUREMENT


def test_energy_kwh_intentionally_has_no_state_class():
    coord = _Coord()
    coord.data = {"energy_kwh": 0.5}
    with patch.object(sensor, "room_device_info", lambda hass, entry: {}):
        energy = HorizonSensor(coord, _Entry(), "energy_kwh", None)
    assert energy.state_class is None
    assert energy.device_class == sensor.SensorDeviceClass.ENERGY
