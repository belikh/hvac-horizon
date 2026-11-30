"""Numeric sensors carry state_class so Home Assistant records statistics and draws a graph.

A numeric sensor with no `state_class` produces no long-term statistics. `native_value` is a real float, not a
string. `ventilation_rate` is a float 0..1; string and JSON keys stay `state_class`-less.
"""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.components.sensor import SensorStateClass

from custom_components.hvac_horizon import sensor
from custom_components.hvac_horizon.sensor import HorizonStatusSensor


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
