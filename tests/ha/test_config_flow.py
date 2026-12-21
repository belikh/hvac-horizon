"""Config flow schema: suggested values, collapsible sections, schedule block validation and form labels.

These tests call the schema directly, so they need no running Home Assistant instance.
"""

import json
from pathlib import Path

import pytest
import voluptuous as vol
from homeassistant import data_entry_flow
from homeassistant.helpers import selector

from custom_components.hvac_horizon import config_flow
from custom_components.hvac_horizon.const import (
    CONF_COMFORT_C,
    CONF_CONTROL,
    CONF_HEATER_INVERTED,
    CONF_LOCK_PIN,
    CONF_OUTPUT_MIN,
    CONF_SCHEDULE_BLOCKS,
    CONF_SETPOINT_REGULATION,
    CONF_STALL_WINDOW_S,
    DEFAULT_COMFORT_C,
)

VALID_BLOCKS = [
    {"start_h": 6, "end_h": 9, "preset": "eco"},
    {"start_h": 22, "end_h": 6, "preset": "comfort"},  # crosses midnight
]


@pytest.mark.parametrize("value", [VALID_BLOCKS, [], [{"start_h": 0, "end_h": 24, "preset": "boost"}]])
def test_schedule_blocks_accept_a_valid_list(value):
    assert config_flow._schedule_block_problem(value) is None


@pytest.mark.parametrize(
    "value",
    [
        {"start_h": 6, "end_h": 9, "preset": "eco"},  # not a list
        [{"start_h": 6, "end_h": 9}],  # no preset
        [{"start_h": 6, "end_h": 9, "preset": "eco", "days": "mon"}],  # extra key
        [{"start_h": 25, "end_h": 9, "preset": "eco"}],  # hour above 24
        [{"start_h": -1, "end_h": 9, "preset": "eco"}],  # hour below 0
        [{"start_h": "6", "end_h": 9, "preset": "eco"}],  # hour as text
        [{"start_h": True, "end_h": 9, "preset": "eco"}],  # bool is not an hour
        [{"start_h": 6, "end_h": 6, "preset": "eco"}],  # empty block
        [{"start_h": 6, "end_h": 9, "preset": "cooling"}],  # unknown preset
        ["06:00-09:00 eco"],  # text block
    ],
)
def test_schedule_blocks_reject_a_malformed_list(value):
    assert config_flow._schedule_block_problem(value) is not None


def _sample(validator):
    v = validator.validators[0] if isinstance(validator, vol.All) else validator
    if isinstance(v, selector.BooleanSelector):
        return True
    if isinstance(v, selector.NumberSelector):
        return 2.5
    if isinstance(v, selector.ObjectSelector):
        return VALID_BLOCKS
    if isinstance(v, selector.SelectSelector):
        opt = v.config["options"][-1]
        return opt["value"] if isinstance(opt, dict) else opt
    if isinstance(v, selector.AreaSelector):
        return "bedroom"
    if isinstance(v, selector.ConfigEntrySelector):
        return "entry_1"
    if isinstance(v, (selector.EntitySelector, selector.TextSelector)):
        return ["sensor.a"] if v.config.get("multiple") else "sensor.a"
    raise AssertionError(f"no sample for {v!r}")


def test_suggested_value_shows_for_every_field_with_a_stored_value():
    stored = {str(k): _sample(v) for k, v in config_flow._schema({}).schema.items()}
    schema = config_flow._schema(stored)
    checked = 0
    for marker in schema.schema:
        name = str(marker)
        if name == CONF_LOCK_PIN:
            # The PIN is a secret, so the form never shows it.
            assert not (marker.description or {}).get("suggested_value")
            continue
        assert marker.description == {"suggested_value": stored[name]}, name
        checked += 1
    assert checked == len(stored) - 1


def test_fields_with_a_default_keep_it_when_the_entry_lacks_them():
    schema = config_flow._schema({})
    defaults = {str(k): k.default() for k in schema.schema if k.default is not vol.UNDEFINED}
    assert defaults[CONF_COMFORT_C] == DEFAULT_COMFORT_C
    assert defaults[CONF_HEATER_INVERTED] is False
    assert defaults[CONF_CONTROL] is False


def test_heater_inverted_stored_value_is_suggested_and_missing_means_false():
    for stored, expected in ((True, True), (False, False)):
        marker = next(k for k in config_flow._schema({CONF_HEATER_INVERTED: stored}).schema if str(k) == CONF_HEATER_INVERTED)
        assert marker.description == {"suggested_value": expected}
        assert marker.default() is expected
    marker = next(k for k in config_flow._schema({}).schema if str(k) == CONF_HEATER_INVERTED)
    assert marker.description is None
    assert marker.default() is False


def _translations():
    return json.loads((Path(config_flow.__file__).parent / "translations" / "en.json").read_text(encoding="utf-8"))


def _walk_schema_markers(schema: vol.Schema):
    """Yield every (marker, validator) from both top-level fields and collapsible sections."""
    for marker, validator in schema.schema.items():
        if isinstance(validator, data_entry_flow.section):
            yield from _walk_schema_markers(validator.schema)
        else:
            yield marker, validator


def test_sections_split_the_full_schema_with_no_overlap():
    fields = [str(k) for k in config_flow._schema({}).schema]
    in_sections = [name for names in config_flow.SECTIONS.values() for name in names]
    assert sorted(in_sections) == sorted(fields)  # every field is in a section, none twice


def test_only_the_room_section_has_required_fields():
    for name in config_flow.SECTIONS:
        required = [str(k) for k, _ in _walk_schema_markers(config_flow._section_schema(name, {})) if isinstance(k, vol.Required)]
        assert (required != []) == (name == "room"), name


def test_every_section_field_has_a_label_in_its_step():
    steps = _translations()["config"]["step"]
    for name, (top_keys, sub_sections) in config_flow.STEP_LAYOUT.items():
        step = steps[name]
        if name == "fleet":
            assert set(top_keys) <= set(step["data"]), name
        else:
            assert set(step["data"]) == set(top_keys), name
        step_sections = step.get("sections", {})
        assert set(step_sections) == set(sub_sections), name
        for sec_id, sec_keys in sub_sections.items():
            assert set(step_sections[sec_id]["data"]) == set(sec_keys), (name, sec_id)


def _assert_labels_and_helps(scope: str, labels: dict[str, str], helps: dict[str, str]) -> None:
    assert set(helps) == set(labels), (scope, set(helps) ^ set(labels))
    for key, label in labels.items():
        assert 3 <= len(label) <= 50, (scope, key, label, len(label))
        assert len(helps[key]) >= 20 and helps[key].endswith("."), (scope, key, helps[key])
        assert "_" not in label, (scope, key, label)  # the label is words, not a setting key


def test_every_form_field_has_a_short_label_and_a_help_text():
    """The label names the field in a few words. The help text below it says what it needs, what it does and its default."""
    steps = _translations()["config"]["step"]
    for name, step in steps.items():
        if labels := step.get("data"):
            _assert_labels_and_helps(name, labels, step.get("data_description", {}))
        for sec_id, sec in step.get("sections", {}).items():
            assert sec.get("name") and sec.get("description"), (name, sec_id)
            _assert_labels_and_helps(f"{name}.{sec_id}", sec.get("data", {}), sec.get("data_description", {}))


def _help_text(step: dict, key: str) -> str:
    if key in step.get("data_description", {}):
        return step["data_description"][key]
    for sec in step.get("sections", {}).values():
        if key in sec.get("data_description", {}):
            return sec["data_description"][key]
    raise KeyError(key)


def test_a_setting_that_needs_another_one_says_so_in_its_help_text():
    steps = _translations()["config"]["step"]
    needs = {
        ("heater", "heater_inverted"): "heater switch",
        ("heater", "trv_temperature"): "radiator valve",
        ("heater", "ac_heat"): "heat mode",
        ("comfort", "vacation_c"): "holiday mode switch",
        ("comfort", "comfort_energy_weight"): "eco temperature",
        ("comfort", "away_delay_min"): "presence",
        ("occupancy", "motion_away_min"): "motion sensor",
        ("occupancy", "window_delay_min"): "window sensor",
        ("weather_solar", "cover"): "window area",
        ("air_quality", "co2"): "room fan",
        ("air_quality", "dehumidifier"): "room humidity sensor",
        ("air_quality", "dry_for_humidity"): "dry mode",
        ("fleet", "power_2"): "second AC",
        ("energy", "shed_max_w"): "whole-house power",
        ("control", "ai_budget_per_day"): "conversation agent",
        ("control", "peer_setpoint_mode"): "peer room",
        ("heater", "tpi_coef_int"): "TPI",
        ("energy", "price_cheap"): "below the expensive price",
    }
    for (step, key), words in needs.items():
        assert words.lower() in _help_text(steps[step], key).lower(), (step, key)


def test_every_form_error_has_a_message():
    import re

    source = Path(config_flow.__file__).read_text(encoding="utf-8")
    used = set(re.findall(r'errors\[[^\]]+\] = "(\w+)"', source)) | set(re.findall(r'errors=\{"base": "(\w+)"\}', source))
    assert used and used <= set(_translations()["config"]["error"]), used - set(_translations()["config"]["error"])


def test_every_step_has_a_title_and_description_and_each_menu_option_a_label():
    steps = _translations()["config"]["step"]
    for name in [*config_flow.SECTIONS, *config_flow.LIST_STEPS, "area", "menu", "detected"]:
        assert steps[name]["title"] and steps[name]["description"], name
    assert set(config_flow.MENU_ORDER) == {*config_flow.OPTIONAL_SECTIONS, *config_flow.LIST_STEPS}
    assert set(steps["menu"]["menu_options"]) == {"finish", "detected", *config_flow.MENU_ORDER}
    init = _translations()["options"]["step"]["init"]
    assert init["title"] and init["description"]
    sched_schema = config_flow._schedule_schema([{"start_h": 1, "end_h": 2, "preset": "eco"}])
    assert {str(k) for k in sched_schema.schema} == set(steps["schedule"]["data"])
    fleet_schema = config_flow._fleet_schema([{"device_id": "a"}])
    fleet_top = {str(k) for k, v in fleet_schema.schema.items() if not isinstance(v, data_entry_flow.section)}
    fleet_secs = {str(k) for k, v in fleet_schema.schema.items() if isinstance(v, data_entry_flow.section)}
    assert fleet_top == set(steps["fleet"]["data"])
    assert fleet_secs == set(steps["fleet"]["sections"])


def _serialise_field(validator):
    """The form field for one schema value. Only selectors and sections have a serialised form; any other validator raises."""
    from homeassistant.helpers import config_validation as cv

    if isinstance(validator, data_entry_flow.section):
        out = cv.custom_serializer(validator)
        assert isinstance(out, dict) and out.get("type") == "expandable", f"{validator!r} serialised to {out!r}"
        for marker, sub_val in validator.schema.schema.items():
            _serialise_field(sub_val)
        return out
    if not isinstance(validator, selector.Selector):
        raise AssertionError(f"{type(validator).__name__} is not a selector, so the form cannot render it")
    out = cv.custom_serializer(validator)
    assert isinstance(out, dict) and "selector" in out, f"{validator!r} serialised to {out!r}"
    return out


# voluptuous_serialize.convert returns UNSUPPORTED for every schema under the probatio shim that
# Home Assistant installs in this venv, even for a plain str field. So this test serialises each
# selector and collapsible section with cv.custom_serializer instead of converting the whole schema.
@pytest.mark.parametrize(
    "stored",
    [{}, {"comfort_c": 22.0, "control": True, "heater_inverted": True, CONF_SCHEDULE_BLOCKS: VALID_BLOCKS}],
    ids=["user", "reconfigure"],
)
def test_every_form_field_serialises_for_the_form(stored):
    schema = config_flow._schema(stored)
    for marker, validator in schema.schema.items():
        try:
            _serialise_field(validator)
        except AssertionError as error:
            raise AssertionError(f"field {marker} cannot be serialised: {error}") from None
    for step in config_flow.SECTIONS:
        step_schema = config_flow._section_schema(step, stored)
        for marker, validator in step_schema.schema.items():
            try:
                _serialise_field(validator)
            except AssertionError as error:
                raise AssertionError(f"step {step} field {marker} cannot be serialised: {error}") from None
    for marker, validator in config_flow._fleet_schema([{"device_id": "a", "kind": "cool", "rated_w": 900}], stored).schema.items():
        _serialise_field(validator)
    for marker, validator in config_flow._schedule_schema(VALID_BLOCKS).schema.items():
        _serialise_field(validator)


def test_serialiser_check_rejects_a_plain_validator():
    # Negative control: the check above must fail on a field the form cannot render.
    with pytest.raises(AssertionError, match="not a selector"):
        _serialise_field(str)


def test_every_sensor_has_a_name_in_the_translations_and_no_name_is_left_over():
    """Sensor names are Home Assistant entity translations: entity.sensor.<key>.name. The entity sets the key and no name."""
    from custom_components.hvac_horizon import binary_sensor, sensor

    names = _translations()["entity"]["sensor"]
    main = {"minutes_to_setpoint", "energy_kwh", "cost", "status", "samples", "forecast_error_min"}
    assert set(names) == set(sensor.STATUS_KEYS) | main
    assert set(_translations()["entity"]["binary_sensor"]) == set(binary_sensor.BINARY_KEYS)
    assert all(entry["name"] and entry["name"][0].isupper() for entry in names.values())
    assert set(sensor.MEASURES) <= set(names)


def test_the_configure_flow_has_the_same_texts_as_setup_for_every_section():
    """Home Assistant reads the texts of an options flow from options.step. Each section is one form in both flows."""
    texts = _translations()
    setup, configure = texts["config"]["step"], texts["options"]["step"]
    assert set(configure) == set(config_flow.MENU_ORDER) | {"init"}
    assert "detected" not in configure
    assert "detected" not in configure["init"]["menu_options"]
    for name in config_flow.MENU_ORDER:
        assert configure[name] == setup[name], name
    assert set(configure["init"]["menu_options"]) == set(config_flow.MENU_ORDER) | {"finish"}
    assert texts["options"]["error"] == texts["config"]["error"]
    assert "reconfigure" not in setup  # Reconfigure opens the Room form, with no menu


def test_the_room_is_the_data_and_every_other_setting_an_option():
    data, options = config_flow.split_settings({"climate": "climate.a", "area": "bedroom", "room_sensors": ["sensor.a"], "comfort_c": 23.0, "control": True, "fleet": []})
    assert data == {"climate": "climate.a", "area": "bedroom", "room_sensors": ["sensor.a"]}
    assert options == {"comfort_c": 23.0, "control": True, "fleet": []}
    assert config_flow.ROOM_KEYS == {"area", "climate", "power", "ac_rated_w", "heater_switch", "room_sensors", "outdoor"}


def _section_collapsed(schema: vol.Schema, section_key: str) -> bool:
    for marker, validator in schema.schema.items():
        if str(marker) == section_key and isinstance(validator, data_entry_flow.section):
            return bool(validator.options["collapsed"])
    raise KeyError(section_key)


def test_collapsible_sections_auto_expand_when_configured_or_errored():
    # Empty or default-only settings stay collapsed.
    assert _section_collapsed(config_flow._section_schema("control", {}), "safety_timing") is True
    assert _section_collapsed(
        config_flow._section_schema("control", {CONF_STALL_WINDOW_S: 900.0, CONF_SETPOINT_REGULATION: True}),
        "safety_timing",
    ) is True
    assert _section_collapsed(config_flow._section_schema("heater", {}), "heater_tuning") is True

    # Non-default stored value auto-expands only the affected section.
    assert _section_collapsed(config_flow._section_schema("control", {CONF_SETPOINT_REGULATION: False}), "safety_timing") is False
    assert _section_collapsed(config_flow._section_schema("control", {CONF_SETPOINT_REGULATION: False}), "peer_and_ai") is True
    assert _section_collapsed(config_flow._section_schema("heater", {CONF_OUTPUT_MIN: 15}), "heater_tuning") is False
    assert _section_collapsed(config_flow._section_schema("heater", {CONF_OUTPUT_MIN: 15}), "radiator_boiler") is True

    # Validation error inside a section forces it expanded even when empty.
    assert _section_collapsed(
        config_flow._section_schema("heater", {}, errors={CONF_OUTPUT_MIN: "output_order"}),
        "heater_tuning",
    ) is False
    assert _section_collapsed(
        config_flow._fleet_schema([], {}, errors={"climate_2": "own_thermostat"}),
        "paired_units",
    ) is False


def test_selector_translation_keys_match_translations():
    selectors_tr = _translations()["selector"]
    seen_keys: set[str] = set()
    schemas = [
        config_flow._schema({}),
        config_flow._schedule_schema(VALID_BLOCKS),
        config_flow._fleet_schema([{"device_id": "a", "kind": "cool", "rated_w": 900}]),
    ]
    for schema in schemas:
        for _marker, validator in _walk_schema_markers(schema):
            if isinstance(validator, selector.SelectSelector) and (tkey := validator.config.get("translation_key")):
                seen_keys.add(tkey)
                option_values = {
                    opt["value"] if isinstance(opt, dict) else opt
                    for opt in validator.config["options"]
                }
                assert tkey in selectors_tr, f"missing selector.{tkey} in translations/en.json"
                assert set(selectors_tr[tkey]["options"]) == option_values, tkey
    assert seen_keys == {"heater_algorithm", "dispatch_mode", "schedule_preset", "device_kind"}
    assert seen_keys <= set(selectors_tr)
