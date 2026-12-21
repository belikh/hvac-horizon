"""Unit tests for the Entity, Icon, Service & Copy UX overhaul."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from homeassistant.components.sensor import SensorDeviceClass

from custom_components.hvac_horizon import binary_sensor, coordinator_common, sensor
from custom_components.hvac_horizon.const import CONF_AREA, DOMAIN
from custom_components.hvac_horizon.engine.features import learning_suggestion

PKG = Path(sensor.__file__).parent
TRANSLATIONS = json.loads((PKG / "translations" / "en.json").read_text(encoding="utf-8"))
ICONS = json.loads((PKG / "icons.json").read_text(encoding="utf-8"))
SERVICES = yaml.safe_load((PKG / "services.yaml").read_text(encoding="utf-8"))

MAIN_SENSORS = {
    "minutes_to_setpoint",
    "energy_kwh",
    "cost",
    "status",
    "samples",
    "forecast_error_min",
}
ALL_SENSORS = set(sensor.STATUS_KEYS) | MAIN_SENSORS


# ---- 1. Device naming & HA 2026.12 DeviceInfo kwarg ---------------------------------------------------------


def _fake_area_registry(areas: dict[str, str]):
    registry = MagicMock()
    registry.async_get_area.side_effect = lambda area_id: (
        SimpleNamespace(id=area_id, name=areas[area_id]) if area_id in areas else None
    )
    return registry


def test_room_device_info_avoids_doubled_name_when_entry_matches_area():
    entry = SimpleNamespace(entry_id="e1", title="Robbie Bedroom", data={CONF_AREA: "robbie_bedroom"})
    with patch.object(coordinator_common.ar, "async_get", return_value=_fake_area_registry({"robbie_bedroom": "robbie bedroom"})):
        info = coordinator_common.room_device_info(MagicMock(), entry)
    assert info["name"] == "HVAC Horizon"
    assert info["suggested_area"] == "robbie bedroom"
    assert info["identifiers"] == {(DOMAIN, "e1")}


def test_room_device_info_keeps_entry_title_when_area_differs_or_absent():
    entry_diff = SimpleNamespace(entry_id="e2", title="Test AC", data={CONF_AREA: "first"})
    with patch.object(coordinator_common.ar, "async_get", return_value=_fake_area_registry({"first": "First"})):
        info_diff = coordinator_common.room_device_info(MagicMock(), entry_diff)
    assert info_diff["name"] == "HVAC Horizon Test AC"
    assert info_diff["suggested_area"] == "First"

    entry_none = SimpleNamespace(entry_id="e3", title="Test AC", data={})
    with patch.object(coordinator_common.ar, "async_get", return_value=_fake_area_registry({})):
        info_none = coordinator_common.room_device_info(MagicMock(), entry_none)
    assert info_none["name"] == "HVAC Horizon Test AC"
    assert "suggested_area" not in info_none


def test_room_device_info_uses_kwarg_instead_of_subscript_mutation():
    """HA 2026.12 deprecates DeviceInfo['suggested_area'] = ... subscript assignment."""
    tree = ast.parse((PKG / "coordinator_common.py").read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "room_device_info")
    subscripts = [
        n for n in ast.walk(fn)
        if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store)
    ]
    assert subscripts == [], "room_device_info must pass suggested_area as a DeviceInfo kwarg"


# ---- 2. Enum sensors & state translations -------------------------------------------------------------------


EXPECTED_ENUM_KEYS = {
    "forecast_mode",
    "window_advice",
    "day_type",
    "night_plan",
    "preset",
    "occupancy",
    "outdoor_source",
    "heat_source",
    "band_action",
    "cover_action",
    "economizer",
    "free_cooling",
    "heater_feedback",
    "motion_preset",
}


def test_enum_options_cover_exact_14_closed_set_sensors():
    assert set(sensor.ENUM_OPTIONS) == EXPECTED_ENUM_KEYS
    assert set(sensor.ENUM_OPTIONS).isdisjoint(sensor.MEASURES)
    assert set(sensor.ENUM_OPTIONS) <= set(sensor.STATUS_KEYS)
    assert "status" not in sensor.ENUM_OPTIONS
    assert "preheat" not in sensor.ENUM_OPTIONS


@pytest.mark.parametrize("key", sorted(EXPECTED_ENUM_KEYS))
def test_enum_sensor_sets_device_class_options_and_no_state_class(key):
    coord = SimpleNamespace(hass=None, data={key: sensor.ENUM_OPTIONS[key][0]})
    entry = SimpleNamespace(entry_id="e1", title="Room", data={})
    with patch.object(sensor, "room_device_info", lambda _hass, _entry: {}):
        ent = sensor.HorizonStatusSensor(coord, entry, key)
    assert ent.device_class == SensorDeviceClass.ENUM
    assert ent.options == sensor.ENUM_OPTIONS[key]
    assert ent.state_class is None
    assert ent.native_unit_of_measurement is None
    assert ent.native_value == sensor.ENUM_OPTIONS[key][0]
    assert ent.unique_id == f"e1_{key}"

    # Every option must have a translated Australian English label in translations/en.json.
    state_map = TRANSLATIONS["entity"]["sensor"][key].get("state")
    assert isinstance(state_map, dict), f"Missing state translations for enum sensor {key}"
    assert set(state_map) == set(sensor.ENUM_OPTIONS[key])
    assert all(isinstance(v, str) and v and v[0].isupper() for v in state_map.values())


# ---- 3. Entity names & Australian English polish ------------------------------------------------------------


def test_entity_names_preserve_test_locked_names_and_use_au_english():
    sensors_tr = TRANSLATIONS["entity"]["sensor"]
    binaries_tr = TRANSLATIONS["entity"]["binary_sensor"]
    assert set(sensors_tr) == ALL_SENSORS
    assert set(binaries_tr) == set(binary_sensor.BINARY_KEYS)

    # 6 names hardcoded as entity_ids in tests/ha/test_setup.py must remain exact.
    assert sensors_tr["forecast_error_min"]["name"] == "Forecast error"
    assert sensors_tr["mpc_plan"]["name"] == "MPC plan steps"
    assert sensors_tr["shed"]["name"] == "Loads shed"
    assert sensors_tr["sensors_stalled"]["name"] == "Stalled sensors"
    assert sensors_tr["rooms_max_age_s"]["name"] == "Room reading age"
    assert binaries_tr["ac_failure"]["name"] == "AC failure"

    # Key Australian English and clarity upgrades.
    assert sensors_tr["economizer"]["name"] == "Economiser stage"
    assert sensors_tr["minutes_to_setpoint"]["name"] == "Time to target"
    assert sensors_tr["night_plan"]["name"] == "Overnight plan"
    assert sensors_tr["learning_suggestion"]["name"] == "Model update suggestion"
    assert binaries_tr["vacation"]["name"] == "Holiday mode"
    assert binaries_tr["heater_pwm_on"]["name"] == "Heater cycling on"

    for key, entry in sensors_tr.items():
        assert entry["name"] and entry["name"][0].isupper(), key
        assert "economizer" not in entry["name"].lower(), f"US spelling in sensor {key}"
    for key, entry in binaries_tr.items():
        assert entry["name"] and entry["name"][0].isupper(), key


# ---- 4. icons.json 100% completeness ------------------------------------------------------------------------


def test_icons_json_covers_every_sensor_binary_sensor_and_service():
    icon_sensors = ICONS["entity"]["sensor"]
    icon_binaries = ICONS["entity"]["binary_sensor"]
    icon_services = ICONS["services"]

    assert set(icon_sensors) == ALL_SENSORS
    assert set(icon_binaries) == set(binary_sensor.BINARY_KEYS)
    assert set(icon_services) == set(SERVICES) == set(TRANSLATIONS["services"])

    for key, spec in icon_sensors.items():
        assert spec["default"].startswith("mdi:"), key
        for state_key, state_icon in spec.get("state", {}).items():
            assert state_icon.startswith("mdi:"), (key, state_key)

    # All 14 enum sensors plus status and preheat have complete state-specific icon maps.
    for key, options in sensor.ENUM_OPTIONS.items():
        assert set(icon_sensors[key].get("state", {})) == set(options), key
    assert set(icon_sensors["status"]["state"]) == {
        "learning", "reachable", "unreachable", "at setpoint", "no input", "no running power yet",
    }
    assert {"active", "waiting", "off", "no heat model", "cannot reach comfort", "no comfort block"} <= set(
        icon_sensors["preheat"]["state"]
    )

    for key, spec in icon_binaries.items():
        assert spec["default"].startswith("mdi:"), key
        assert set(spec.get("state", {})) == {"on", "off"}, key
        assert spec["state"]["on"].startswith("mdi:") and spec["state"]["off"].startswith("mdi:")

    for key, spec in icon_services.items():
        assert spec["service"].startswith("mdi:"), key


# ---- 5. services.yaml + translations/en.json parity & UX ----------------------------------------------------


def test_services_yaml_and_translations_are_synced_and_polished():
    tr_services = TRANSLATIONS["services"]
    assert set(SERVICES) == set(tr_services)

    for svc_key, svc_spec in SERVICES.items():
        tr_spec = tr_services[svc_key]
        assert svc_spec["name"] == tr_spec["name"], svc_key
        assert svc_spec["description"] == tr_spec["description"], svc_key
        assert "2 K" not in svc_spec["description"], svc_key
        assert "relay test" not in svc_spec["description"].lower(), svc_key

        svc_fields = svc_spec.get("fields", {})
        tr_fields = tr_spec.get("fields", {})
        assert set(svc_fields) == set(tr_fields), svc_key

        for field_key, field_spec in svc_fields.items():
            tr_field = tr_fields[field_key]
            assert field_spec["name"] == tr_field["name"], (svc_key, field_key)
            assert field_spec.get("description"), f"Missing description on {svc_key}.{field_key}"
            assert field_spec["description"] == tr_field.get("description"), (svc_key, field_key)
            if field_key == "entry_id":
                assert field_spec["name"] == "Room", f"{svc_key}.entry_id should be labelled 'Room'"
            sel = field_spec.get("selector", {})
            if "number" in sel:
                assert sel["number"].get("mode") == "box", (svc_key, field_key)
                assert "default" in field_spec and "example" in field_spec, (svc_key, field_key)
            if "select" in sel:
                tkey = sel["select"].get("translation_key")
                assert tkey, f"Missing translation_key on select {svc_key}.{field_key}"
                tr_opts = TRANSLATIONS["selector"][tkey]["options"]
                assert set(tr_opts) == set(sel["select"]["options"]), (svc_key, field_key)


# ---- 6. Repair issues & copy improvements -------------------------------------------------------------------


def test_repair_issues_have_clear_copy_and_preserve_placeholders():
    issues = TRANSLATIONS["issues"]
    assert set(issues) == {"sensors_stalled", "heating_failure", "ac_failure", "mode_mismatch"}
    for key, item in issues.items():
        assert item["title"] and item["description"], key
    assert "{sensors}" in issues["sensors_stalled"]["description"]
    assert "{mode}" in issues["ac_failure"]["description"]


def test_learning_suggestion_guides_next_step_and_preserves_percentage_phrase():
    msg_more = learning_suggestion(0.2, 0.3)
    assert msg_more is not None
    assert "50 % more" in msg_more
    assert "Respond to model update suggestion" in msg_more

    msg_less = learning_suggestion(0.3, 0.15)
    assert msg_less is not None
    assert "50 % less" in msg_less


def test_precool_status_unasserted_branches_are_plain_english():
    from custom_components.hvac_horizon.coordinator_forecast import ForecastMixin
    from custom_components.hvac_horizon.room_model.model import Fit

    class _DummyForecast(ForecastMixin):
        def __init__(self, schedule=None, fit=None, climate=None, outdoor=30.0):
            self._schedule = schedule
            self._fit_obj = fit
            self._precool_status = None
            self._precool_warned = None
            self._entries = []
            self._ac_id = "climate.ac"
            self.comfort_c = 24.0
            self.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _eid: climate))
            self._outdoor = outdoor

        def _optional(self, _key):
            return self._schedule

        def _active_fit(self):
            return self._fit_obj

        def _outdoor_now(self):
            return self._outdoor

        def _price_forecast(self, _now):
            return []

        def _outdoor_series(self):
            return None

    fit = Fit(k=0.1, c=3.0, g=0.0, samples=50)
    climate = SimpleNamespace(state="off", attributes={})

    d1 = _DummyForecast(schedule=None, fit=fit)
    assert d1._precool_start(1000.0, [26.0]) is None
    assert d1._precool_status == "No schedule configured"

    d2 = _DummyForecast(schedule=SimpleNamespace(attributes={}), fit=None)
    assert d2._precool_start(1000.0, [26.0]) is None
    assert d2._precool_status == "Waiting for room thermal model"

    d3 = _DummyForecast(schedule=SimpleNamespace(attributes={}), fit=fit)
    assert d3._precool_start(1000.0, [26.0]) is None
    assert d3._precool_status == "No upcoming event on schedule"

    d4 = _DummyForecast(schedule=SimpleNamespace(attributes={"next_event": 2000.0}), fit=fit, climate=None)
    assert d4._precool_start(1000.0, [26.0]) is None
    assert d4._precool_status == "Waiting for temperature sensors"

    d5 = _DummyForecast(schedule=SimpleNamespace(attributes={"next_event": 2000.0}), fit=fit, climate=climate)
    assert d5._precool_start(1000.0, [26.0]) is None
    assert d5._precool_status == "Waiting for first AC run to measure power"

    d6 = _DummyForecast(schedule=SimpleNamespace(attributes={"next_event": 500.0}), fit=fit, climate=climate)
    with patch("custom_components.hvac_horizon.coordinator_forecast.running_power_kw", return_value=1.0):
        assert d6._precool_start(1000.0, [26.0]) is None
    assert d6._precool_status == "Schedule event has already passed"

    d7 = _DummyForecast(schedule=SimpleNamespace(attributes={"next_event": 1000.0 + 300 * 60}), fit=fit, climate=climate)
    with (
        patch("custom_components.hvac_horizon.coordinator_forecast.running_power_kw", return_value=1.0),
        patch("custom_components.hvac_horizon.coordinator_forecast.precool_start_in_min", return_value=None),
    ):
        assert d7._precool_start(1000.0, [26.0]) is None
    assert d7._precool_status == "Cannot reach target within 300 min"


def test_persistent_notifications_include_room_name_and_preserve_water_tank_phrase():
    from custom_components.hvac_horizon.coordinator_aux import AuxMixin

    created = []
    dismissed = []

    class _DummyAux(AuxMixin):
        def __init__(self):
            self.hass = MagicMock()
            self.entry = SimpleNamespace(entry_id="e1", title="Master Bedroom")
            self._flag = False

    aux = _DummyAux()
    with (
        patch("custom_components.hvac_horizon.coordinator_aux.persistent_notification.async_create", side_effect=lambda *a, **kw: created.append((a, kw))),
        patch("custom_components.hvac_horizon.coordinator_aux.persistent_notification.async_dismiss", side_effect=lambda *a, **kw: dismissed.append((a, kw))),
    ):
        aux._notify_transition("window", "_flag", True, "Paused", "Resumed")
        aux._notify_transition("window", "_flag", False, "Paused", "Resumed")

    assert len(created) == 1
    assert created[0][1]["title"] == "HVAC Horizon — Master Bedroom"
    assert len(dismissed) == 1

    inputs_src = (PKG / "coordinator_inputs.py").read_text(encoding="utf-8")
    assert "check the water tank" in inputs_src
    assert 'title=f"HVAC Horizon — {self.entry.title}"' in inputs_src
