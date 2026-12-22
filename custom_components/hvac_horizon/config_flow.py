"""Config and options flows for HVAC Horizon.

Setup starts with an optional Area step, confirms the Room essentials (devices and temperature sensors), then opens a
menu with a live status summary, a one-click opt-in step for any detected optional sensors, and nine category steps.
Reconfigure edits Room essentials only; Configure (options flow) opens the same nine categories over stored options
without silently pre-filling unselected area sensors.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import voluptuous as vol
from homeassistant import data_entry_flow
from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from .const import (
    CONF_AC_HEAT,
    CONF_AC_RATED_W,
    CONF_ACCURACY_PANEL,
    CONF_AI_BUDGET,
    CONF_AI_CONVERSATION,
    CONF_AREA,
    CONF_AUTO_FAN,
    CONF_FAN_WHEN_IDLE,
    CONF_AWAY_C,
    CONF_AWAY_DELAY_MIN,
    CONF_BOILER,
    CONF_BOOST_C,
    CONF_CLIMATE,
    CONF_CLIMATE_2,
    CONF_CO2,
    CONF_COIL_DRY,
    CONF_COMFORT_C,
    CONF_COMFORT_ENERGY_WEIGHT,
    CONF_COMPRESSOR_GROUP,
    CONF_CONTROL,
    CONF_COVER,
    CONF_DEHUMIDIFIER,
    CONF_DISPATCH_MODE,
    CONF_DRY_FOR_HUMIDITY,
    CONF_ECO_C,
    CONF_ECONOMIZER_FAN,
    CONF_ENERGY,
    CONF_FAN,
    CONF_FLEET,
    CONF_HEAT_BOOST_C,
    CONF_HEAT_ECO_C,
    CONF_HEATER_ALGORITHM,
    CONF_HEATER_INVERTED,
    CONF_HEATER_KD,
    CONF_HEATER_KI,
    CONF_HEATER_KP,
    CONF_HEATER_POWER_W,
    CONF_HEATER_SWITCH,
    CONF_HEATWAVE_WARNING,
    CONF_HOUSE_SEALED,
    CONF_HUMIDIFIER,
    CONF_HUMIDITY,
    CONF_IRRADIANCE,
    CONF_LOCK_PIN,
    CONF_MAX_ON_PERCENT,
    CONF_MIN_OFF_MIN,
    CONF_MIN_ON_MIN,
    CONF_MOTION,
    CONF_MOTION_AWAY_MIN,
    CONF_MPC_HEAT_PLAN,
    CONF_NIGHT_PLAN_ACT,
    CONF_OUTDOOR,
    CONF_OUTPUT_MAX,
    CONF_OUTPUT_MAX_ENTITY,
    CONF_OUTPUT_MIN,
    CONF_OUTPUT_MIN_ENTITY,
    CONF_PEER_ENTRY,
    CONF_PEER_SETPOINT_MODE,
    CONF_PM25,
    CONF_POWER,
    CONF_POWER_2,
    CONF_PRESENCE,
    CONF_PRICE,
    CONF_PRICE_CHEAP,
    CONF_PRICE_EXPENSIVE,
    CONF_RADIATORS,
    CONF_ROOM_HUMIDITY,
    CONF_ROOM_SENSORS,
    CONF_SCHEDULE,
    CONF_SCHEDULE_BLOCKS,
    CONF_SETPOINT_REGULATION,
    CONF_SHED_LOADS,
    CONF_SHED_MAX_W,
    CONF_STALL_WINDOW_S,
    CONF_TPI_COEF_EXT,
    CONF_TPI_COEF_INT,
    CONF_TPI_THRESHOLD_HIGH,
    CONF_TPI_THRESHOLD_LOW,
    CONF_TRV_TEMPERATURE,
    CONF_VACATION,
    CONF_VACATION_C,
    CONF_VALVE,
    CONF_WEATHER,
    CONF_WHOLE_HOUSE_FAN,
    CONF_WHOLE_HOUSE_POWER,
    CONF_WINDOW,
    CONF_WINDOW_ACTUATOR,
    CONF_WINDOW_AREA_M2,
    CONF_WINDOW_AZIMUTH,
    CONF_WINDOW_DELAY_MIN,
    DEFAULT_AWAY_C,
    DEFAULT_COMFORT_C,
    DEFAULT_MOTION_AWAY_MIN,
    DEFAULT_PRICE_CHEAP,
    DEFAULT_PRICE_EXPENSIVE,
    DEFAULT_TPI_COEF_EXT,
    DEFAULT_TPI_COEF_INT,
    DEFAULT_WINDOW_AZIMUTH,
    DEFAULT_WINDOW_DELAY_MIN,
    DOMAIN,
    HEATER_ALGORITHM_PID,
    HEATER_ALGORITHM_TPI,
)
from .engine.fleet import Device


MISSING = object()  # marks a key() call with no schema default
SCHEDULE_PRESETS = ("comfort", "eco", "boost", "away")
FLEET_KEYS = frozenset(f.name for f in dataclasses.fields(Device))

_DETECTABLE_OPTIONAL_ORDER = (
    CONF_ROOM_HUMIDITY,
    CONF_WINDOW,
    CONF_MOTION,
    CONF_CO2,
    CONF_PM25,
    CONF_COVER,
    CONF_WEATHER,
    CONF_PRICE,
)

_HINT_LABELS: dict[str, str] = {
    CONF_CLIMATE: "Air conditioner",
    CONF_POWER: "AC power sensor",
    CONF_ROOM_SENSORS: "Room temperature sensors",
    CONF_OUTDOOR: "Outdoor temperature sensor",
    CONF_ROOM_HUMIDITY: "Room humidity sensor",
    CONF_WINDOW: "Window or door sensor",
    CONF_MOTION: "Motion sensor",
    CONF_CO2: "CO2 sensor",
    CONF_PM25: "PM2.5 sensor",
    CONF_COVER: "Sun-shading blind",
    CONF_WEATHER: "Weather forecast",
    CONF_PRICE: "Electricity price sensor",
}

_PRESET_LABELS: dict[str, str] = {
    "comfort": "Comfort",
    "eco": "Eco",
    "boost": "Boost",
    "away": "Away",
}

_AREA_HINT_STEPS = frozenset({"air_quality", "occupancy", "weather_solar"})


def _number_ok(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and 0 <= value <= 10


def _price_errors(data: dict[str, Any]) -> dict[str, str]:
    """Return a form error for each invalid price threshold.

    Each threshold is a number from 0 to 10. When both are set, price_cheap must be below price_expensive.
    """
    errors: dict[str, str] = {}
    for name in (CONF_PRICE_CHEAP, CONF_PRICE_EXPENSIVE):
        if data.get(name) is not None and not _number_ok(data[name]):
            errors[name] = "invalid_price"
    cheap = data.get(CONF_PRICE_CHEAP, DEFAULT_PRICE_CHEAP) if data.get(CONF_PRICE_CHEAP) is not None else DEFAULT_PRICE_CHEAP
    expensive = (
        data.get(CONF_PRICE_EXPENSIVE) if data.get(CONF_PRICE_EXPENSIVE) is not None else DEFAULT_PRICE_EXPENSIVE
    )
    if not errors and cheap >= expensive:
        errors[CONF_PRICE_CHEAP] = "price_order"
    return errors


def _fleet_problem(value: Any) -> str | None:
    """Return why a room device list is invalid, or None when it is valid.

    Each device needs a unique device_id, a kind of cool or heat and rated_w. An entity_id, when set, is a climate entity or a heat switch.
    """
    if not isinstance(value, list):
        return "fleet must be a list"
    ids: set[str] = set()
    for device in value:
        if not isinstance(device, dict) or "device_id" not in device or "kind" not in device:
            return f"each device needs device_id and kind: {device}"
        if device["device_id"] in ids:
            return f"device_id must be unique: {device['device_id']}"
        ids.add(device["device_id"])
        if device["kind"] not in ("cool", "heat"):
            return f"kind must be cool or heat: {device['kind']}"
        if not device.get("rated_w"):
            return f"a device needs rated_w, the watts it draws while running: {device['device_id']}"
        unknown = sorted(set(device) - FLEET_KEYS)
        if unknown:
            return f"unknown key {', '.join(repr(k) for k in unknown)} in device {device['device_id']}; allowed keys: {', '.join(sorted(FLEET_KEYS))}"
        entity = device.get("entity_id")
        if entity is not None:
            domain = str(entity).split(".", 1)[0]
            if domain not in ("climate", "switch") or (domain == "switch" and device["kind"] == "cool"):
                return f"entity_id must be a climate entity, or a switch for a heat device: {device['device_id']}"
    return None


def _schedule_block_problem(value: Any) -> str | None:
    """Return why a schedule block list is invalid, or None when it is valid.

    The list holds {start_h, end_h, preset} dicts. Hours run from 0 to 24. A block with end_h below
    start_h crosses midnight.
    """
    if not isinstance(value, list):
        return "schedule blocks must be a list"
    for block in value:
        if not isinstance(block, dict) or set(block) != {"start_h", "end_h", "preset"}:
            return f"each block needs exactly start_h, end_h and preset: {block}"
        for hour in ("start_h", "end_h"):
            h = block[hour]
            if isinstance(h, bool) or not isinstance(h, (int, float)) or not 0 <= h <= 24:
                return f"{hour} must be a number from 0 to 24: {h}"
        if block["start_h"] == block["end_h"]:
            return f"start_h and end_h must differ: {block}"
        if block["preset"] not in SCHEDULE_PRESETS:
            return f"preset must be one of {', '.join(SCHEDULE_PRESETS)}: {block['preset']}"
    return None


def _schema(defaults: dict[str, Any]) -> vol.Schema:
    box = selector.NumberSelectorMode.BOX

    def key(name: str, required: bool = False, default: Any = MISSING, secret: bool = False):
        marker = vol.Required if required else vol.Optional
        kwargs: dict[str, Any] = {}
        if name in defaults and defaults[name] is not None and not secret:
            kwargs["description"] = {"suggested_value": defaults[name]}
        if default is MISSING:
            return marker(name, **kwargs)
        return marker(name, default=default, **kwargs)

    return vol.Schema(
        {
            key(CONF_AREA): selector.AreaSelector(),
            key(CONF_CLIMATE): selector.EntitySelector(selector.EntitySelectorConfig(domain="climate")),
            key(CONF_POWER): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="power")
            ),
            key(CONF_AC_RATED_W): selector.NumberSelector(
                selector.NumberSelectorConfig(min=50, max=10000, step=10, mode=box, unit_of_measurement="W")
            ),
            key(CONF_ROOM_SENSORS, True): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature", multiple=True)
            ),
            key(CONF_OUTDOOR, True): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            key(CONF_CLIMATE_2): selector.EntitySelector(selector.EntitySelectorConfig(domain="climate")),
            key(CONF_POWER_2): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="power")
            ),
            key(CONF_WEATHER): selector.EntitySelector(selector.EntitySelectorConfig(domain="weather")),
            key(CONF_HEATWAVE_WARNING): selector.EntitySelector(selector.EntitySelectorConfig(domain="binary_sensor")),
            key(CONF_PRICE): selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor")),
            key(CONF_HUMIDITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="humidity")
            ),
            key(CONF_ROOM_HUMIDITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="humidity")
            ),
            key(CONF_ENERGY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="energy")
            ),
            key(CONF_COVER): selector.EntitySelector(selector.EntitySelectorConfig(domain="cover")),
            key(CONF_WINDOW): selector.EntitySelector(selector.EntitySelectorConfig(domain="binary_sensor")),
            key(CONF_CO2): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="carbon_dioxide")
            ),
            key(CONF_FAN): selector.EntitySelector(selector.EntitySelectorConfig(domain="switch")),
            key(CONF_DEHUMIDIFIER): selector.EntitySelector(selector.EntitySelectorConfig(domain="switch")),
            key(CONF_BOILER): selector.EntitySelector(selector.EntitySelectorConfig(domain="switch")),
            key(CONF_HUMIDIFIER): selector.EntitySelector(selector.EntitySelectorConfig(domain="switch")),
            key(CONF_PM25): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="pm25")
            ),
            key(CONF_SCHEDULE): selector.EntitySelector(selector.EntitySelectorConfig(domain=["schedule", "sensor", "input_datetime"])),
            key(CONF_MOTION): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="binary_sensor", device_class=["motion", "occupancy", "presence"])
            ),
            key(CONF_PRESENCE): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["binary_sensor", "device_tracker", "person"], multiple=True)
            ),
            key(CONF_VALVE): selector.EntitySelector(selector.EntitySelectorConfig(domain="number")),
            key(CONF_TRV_TEMPERATURE): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            key(CONF_WHOLE_HOUSE_POWER): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="power")
            ),
            key(CONF_VACATION): selector.EntitySelector(selector.EntitySelectorConfig(domain=["input_boolean", "switch"])),
            key(CONF_VACATION_C): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=30, step=0.5, mode=box, unit_of_measurement="°C")
            ),
            key(CONF_HEATER_SWITCH): selector.EntitySelector(selector.EntitySelectorConfig(domain="switch")),
            key(CONF_RADIATORS, default=defaults.get(CONF_RADIATORS, False)): selector.BooleanSelector(),
            key(CONF_HEATER_POWER_W): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=10000, step=10, mode=box, unit_of_measurement="W")
            ),
            key(CONF_HEATER_KP): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=200, step=0.5, mode=box)),
            key(CONF_HEATER_KI): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=500, step=1, mode=box)),
            key(CONF_HEATER_KD): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=50, step=0.1, mode=box)),
            key(CONF_HEATER_ALGORITHM, default=defaults.get(CONF_HEATER_ALGORITHM, HEATER_ALGORITHM_PID)): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[HEATER_ALGORITHM_PID, HEATER_ALGORITHM_TPI],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    translation_key=CONF_HEATER_ALGORITHM,
                )
            ),
            key(CONF_TPI_COEF_INT, default=defaults.get(CONF_TPI_COEF_INT, DEFAULT_TPI_COEF_INT)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=5, step=0.01, mode=box)
            ),
            key(CONF_TPI_COEF_EXT, default=defaults.get(CONF_TPI_COEF_EXT, DEFAULT_TPI_COEF_EXT)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=1, step=0.001, mode=box)
            ),
            key(CONF_TPI_THRESHOLD_HIGH): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=5, step=0.1, mode=box, unit_of_measurement="°C")
            ),
            key(CONF_TPI_THRESHOLD_LOW): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=5, step=0.1, mode=box, unit_of_measurement="°C")
            ),
            key(CONF_MAX_ON_PERCENT): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=100, step=1, mode=box, unit_of_measurement="%")
            ),
            key(CONF_WHOLE_HOUSE_FAN): selector.EntitySelector(selector.EntitySelectorConfig(domain="switch")),
            key(CONF_LOCK_PIN, secret=True): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
            key(CONF_COIL_DRY, default=defaults.get(CONF_COIL_DRY, False)): selector.BooleanSelector(),
            key(CONF_DRY_FOR_HUMIDITY, default=defaults.get(CONF_DRY_FOR_HUMIDITY, False)): selector.BooleanSelector(),
            key(CONF_AC_HEAT, default=defaults.get(CONF_AC_HEAT, False)): selector.BooleanSelector(),
            key(CONF_MPC_HEAT_PLAN, default=defaults.get(CONF_MPC_HEAT_PLAN, False)): selector.BooleanSelector(),
            key(CONF_NIGHT_PLAN_ACT, default=defaults.get(CONF_NIGHT_PLAN_ACT, False)): selector.BooleanSelector(),
            key(CONF_ECONOMIZER_FAN, default=defaults.get(CONF_ECONOMIZER_FAN, False)): selector.BooleanSelector(),
            key(CONF_ACCURACY_PANEL, default=defaults.get(CONF_ACCURACY_PANEL, False)): selector.BooleanSelector(),
            key(CONF_WINDOW_ACTUATOR): selector.EntitySelector(selector.EntitySelectorConfig(domain=["cover", "switch"])),
            key(CONF_PEER_ENTRY): selector.ConfigEntrySelector(selector.ConfigEntrySelectorConfig(integration=DOMAIN)),
            key(CONF_PEER_SETPOINT_MODE, default=defaults.get(CONF_PEER_SETPOINT_MODE, False)): selector.BooleanSelector(),
            key(CONF_AUTO_FAN, default=defaults.get(CONF_AUTO_FAN, False)): selector.BooleanSelector(),
            key(CONF_FAN_WHEN_IDLE, default=defaults.get(CONF_FAN_WHEN_IDLE, False)): selector.BooleanSelector(),
            key(CONF_SETPOINT_REGULATION, default=defaults.get(CONF_SETPOINT_REGULATION, True)): selector.BooleanSelector(),
            key(CONF_HOUSE_SEALED, default=defaults.get(CONF_HOUSE_SEALED, False)): selector.BooleanSelector(),
            key(CONF_PRICE_CHEAP): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=10, step=0.01, mode=box)),
            key(CONF_PRICE_EXPENSIVE): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=10, step=0.01, mode=box)),
            key(CONF_MIN_ON_MIN): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=120, step=1, mode=box, unit_of_measurement="min")
            ),
            key(CONF_MIN_OFF_MIN): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=120, step=1, mode=box, unit_of_measurement="min")
            ),
            key(CONF_AWAY_DELAY_MIN): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=240, step=1, mode=box, unit_of_measurement="min")
            ),
            key(CONF_MOTION_AWAY_MIN, default=defaults.get(CONF_MOTION_AWAY_MIN, DEFAULT_MOTION_AWAY_MIN)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=240, step=1, mode=box, unit_of_measurement="min")
            ),
            key(CONF_STALL_WINDOW_S, default=defaults.get(CONF_STALL_WINDOW_S, 900.0)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=300, max=3600, step=30, mode=box, unit_of_measurement="s")
            ),
            key(CONF_SHED_MAX_W): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=50000, step=50, mode=box, unit_of_measurement="W")
            ),
            key(CONF_SHED_LOADS): selector.TextSelector(selector.TextSelectorConfig(multiple=True)),
            key(CONF_COMPRESSOR_GROUP): selector.TextSelector(),
            key(CONF_COMFORT_C, default=defaults.get(CONF_COMFORT_C, DEFAULT_COMFORT_C)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=16, max=30, step=0.5, mode=box, unit_of_measurement="°C")
            ),
            key(CONF_ECO_C): selector.NumberSelector(
                selector.NumberSelectorConfig(min=16, max=30, step=0.5, mode=box, unit_of_measurement="°C")
            ),
            key(CONF_COMFORT_ENERGY_WEIGHT): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=1, step=0.05, mode=selector.NumberSelectorMode.SLIDER)
            ),
            key(CONF_HEAT_ECO_C): selector.NumberSelector(
                selector.NumberSelectorConfig(min=10, max=30, step=0.5, mode=box, unit_of_measurement="°C")
            ),
            key(CONF_HEAT_BOOST_C): selector.NumberSelector(
                selector.NumberSelectorConfig(min=10, max=30, step=0.5, mode=box, unit_of_measurement="°C")
            ),
            key(CONF_BOOST_C, default=defaults.get(CONF_BOOST_C, DEFAULT_COMFORT_C - 1.0)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=16, max=30, step=0.5, mode=box, unit_of_measurement="°C")
            ),
            key(CONF_AWAY_C, default=defaults.get(CONF_AWAY_C, DEFAULT_AWAY_C)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=16, max=32, step=0.5, mode=box, unit_of_measurement="°C")
            ),
            key(CONF_WINDOW_DELAY_MIN, default=defaults.get(CONF_WINDOW_DELAY_MIN, DEFAULT_WINDOW_DELAY_MIN)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=120, step=1, mode=box, unit_of_measurement="min")
            ),
            key(CONF_WINDOW_AZIMUTH, default=defaults.get(CONF_WINDOW_AZIMUTH, DEFAULT_WINDOW_AZIMUTH)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=360, step=1, mode=box, unit_of_measurement="°")
            ),
            key(CONF_WINDOW_AREA_M2): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=50, step=0.1, mode=box, unit_of_measurement="m²")
            ),
            key(CONF_IRRADIANCE): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="irradiance")
            ),
            key(CONF_CONTROL, default=defaults.get(CONF_CONTROL, False)): selector.BooleanSelector(),
            key(CONF_HEATER_INVERTED, default=bool(defaults.get(CONF_HEATER_INVERTED, False))): selector.BooleanSelector(),
            key(CONF_OUTPUT_MIN): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=100, step=1, mode=box, unit_of_measurement="%")
            ),
            key(CONF_OUTPUT_MAX): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=100, step=1, mode=box, unit_of_measurement="%")
            ),
            key(CONF_OUTPUT_MIN_ENTITY): selector.EntitySelector(selector.EntitySelectorConfig(domain="number")),
            key(CONF_OUTPUT_MAX_ENTITY): selector.EntitySelector(selector.EntitySelectorConfig(domain="number")),
            key(CONF_DISPATCH_MODE, default=defaults.get(CONF_DISPATCH_MODE, "fast")): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=["fast", "economy"],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    translation_key=CONF_DISPATCH_MODE,
                )
            ),
            key(CONF_AI_CONVERSATION): selector.EntitySelector(selector.EntitySelectorConfig(domain="conversation")),
            key(CONF_AI_BUDGET): selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=100, step=1, mode=box)),
        }
    )


_SCHEMA_DEFAULTS: dict[str, Any] = {
    str(k): k.default()
    for k in _schema({}).schema
    if k.default is not vol.UNDEFINED
}

# Step layout: (top-level keys, {collapsible_section_key: section_keys}).
# Every scalar field of _schema() appears in exactly one step and never twice.
STEP_LAYOUT: dict[str, tuple[tuple[str, ...], dict[str, tuple[str, ...]]]] = {
    "room": (
        (CONF_AREA, CONF_CLIMATE, CONF_POWER, CONF_AC_RATED_W, CONF_HEATER_SWITCH, CONF_ROOM_SENSORS, CONF_OUTDOOR),
        {},
    ),
    "control": (
        (CONF_CONTROL, CONF_NIGHT_PLAN_ACT, CONF_ACCURACY_PANEL),
        {
            "safety_timing": (CONF_LOCK_PIN, CONF_MIN_OFF_MIN, CONF_STALL_WINDOW_S, CONF_SETPOINT_REGULATION, CONF_MIN_ON_MIN),
            "peer_and_ai": (CONF_PEER_ENTRY, CONF_PEER_SETPOINT_MODE, CONF_AI_CONVERSATION, CONF_AI_BUDGET),
        },
    ),
    "comfort": (
        (CONF_COMFORT_C, CONF_ECO_C, CONF_BOOST_C, CONF_AWAY_C, CONF_COMFORT_ENERGY_WEIGHT),
        {
            "heating_presets": (CONF_HEAT_ECO_C, CONF_HEAT_BOOST_C),
            "away_and_holiday": (CONF_SCHEDULE, CONF_AWAY_DELAY_MIN, CONF_VACATION, CONF_VACATION_C),
        },
    ),
    "weather_solar": (
        (CONF_WEATHER, CONF_HEATWAVE_WARNING, CONF_COVER),
        {
            "solar_gain": (CONF_WINDOW_AREA_M2, CONF_WINDOW_AZIMUTH, CONF_IRRADIANCE),
        },
    ),
    "occupancy": (
        (CONF_PRESENCE, CONF_MOTION, CONF_MOTION_AWAY_MIN, CONF_WINDOW, CONF_WINDOW_DELAY_MIN, CONF_WINDOW_ACTUATOR),
        {},
    ),
    "air_quality": (
        (CONF_ROOM_HUMIDITY, CONF_HUMIDITY, CONF_AUTO_FAN, CONF_FAN_WHEN_IDLE, CONF_DRY_FOR_HUMIDITY, CONF_COIL_DRY),
        {
            "ventilation_air": (CONF_CO2, CONF_PM25, CONF_FAN, CONF_ECONOMIZER_FAN, CONF_WHOLE_HOUSE_FAN, CONF_HOUSE_SEALED),
            "humidity_appliances": (CONF_DEHUMIDIFIER, CONF_HUMIDIFIER),
        },
    ),
    "heater": (
        (CONF_AC_HEAT, CONF_MPC_HEAT_PLAN, CONF_HEATER_POWER_W, CONF_RADIATORS, CONF_HEATER_INVERTED, CONF_HEATER_ALGORITHM),
        {
            "radiator_boiler": (CONF_VALVE, CONF_TRV_TEMPERATURE, CONF_BOILER),
            "heater_tuning": (
                CONF_OUTPUT_MIN,
                CONF_OUTPUT_MAX,
                CONF_OUTPUT_MIN_ENTITY,
                CONF_OUTPUT_MAX_ENTITY,
                CONF_HEATER_KP,
                CONF_HEATER_KI,
                CONF_HEATER_KD,
                CONF_TPI_COEF_INT,
                CONF_TPI_COEF_EXT,
                CONF_TPI_THRESHOLD_HIGH,
                CONF_TPI_THRESHOLD_LOW,
                CONF_MAX_ON_PERCENT,
            ),
        },
    ),
    "energy": (
        (CONF_PRICE, CONF_PRICE_CHEAP, CONF_PRICE_EXPENSIVE, CONF_ENERGY),
        {
            "power_limits": (CONF_WHOLE_HOUSE_POWER, CONF_SHED_MAX_W, CONF_SHED_LOADS),
        },
    ),
    "fleet": (
        (CONF_DISPATCH_MODE,),
        {
            "paired_units": (CONF_CLIMATE_2, CONF_POWER_2, CONF_COMPRESSOR_GROUP),
        },
    ),
}

SECTIONS: dict[str, tuple[str, ...]] = {
    step: top + tuple(name for sec_keys in sub.values() for name in sec_keys)
    for step, (top, sub) in STEP_LAYOUT.items()
}
OPTIONAL_SECTIONS = [name for name in SECTIONS if name != "room"]

# Field names in the form.
FORM_FIELDS = frozenset(str(k) for k in _schema({}).schema)

# Two settings are lists. Schedule is a dedicated list step; fleet combines its list with paired-unit scalars.
LIST_STEPS = ("schedule", "fleet")
MENU_ORDER = ["control", "comfort", "schedule", "weather_solar", "occupancy", "air_quality", "heater", "energy", "fleet"]


def _section_has_values(keys: tuple[str, ...], defaults: dict[str, Any]) -> bool:
    """Return True when any key in the collapsible section has a non-default stored value."""
    for name in keys:
        val = defaults.get(name)
        if val is None or val == "" or val == []:
            continue
        if name in _SCHEMA_DEFAULTS:
            if val != _SCHEMA_DEFAULTS[name]:
                return True
        else:
            return True
    return False


def _section_schema(section: str, defaults: dict[str, Any], errors: dict[str, str] | None = None) -> vol.Schema:
    """The form for one section, with suggested values from defaults and collapsible sub-sections."""
    top_keys, sub_sections = STEP_LAYOUT[section]
    full = _schema(defaults).schema
    by_name = {str(k): (k, v) for k, v in full.items()}
    err_keys = set(errors or ())
    fields: dict[Any, Any] = {}
    for name in top_keys:
        marker, validator = by_name[name]
        fields[marker] = validator
    for sec_key, sec_fields in sub_sections.items():
        sub_schema = vol.Schema({by_name[name][0]: by_name[name][1] for name in sec_fields})
        expanded = _section_has_values(sec_fields, defaults) or bool(err_keys & set(sec_fields))
        fields[vol.Optional(sec_key)] = data_entry_flow.section(sub_schema, {"collapsed": not expanded})
    return vol.Schema(fields)


def _flatten_section_input(section: str, user_input: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
    """Unpack nested collapsible section dicts into flat CONF_* keys and return which keys are clearable."""
    top_keys, sub_sections = STEP_LAYOUT[section]
    flat: dict[str, Any] = {k: v for k, v in user_input.items() if k not in sub_sections}
    clearable: set[str] = set(top_keys)
    for sec_key, sec_fields in sub_sections.items():
        if sec_key in user_input and isinstance(user_input[sec_key], dict):
            flat.update(user_input[sec_key])
            clearable.update(sec_fields)
    return flat, clearable


def _detected_schema(detected: dict[str, Any]) -> vol.Schema:
    """Dynamic form containing only detected optional sensors, pre-filled for explicit opt-in."""
    full = _schema(detected).schema
    by_name = {str(k): (k, v) for k, v in full.items()}
    fields: dict[Any, Any] = {}
    for name in _DETECTABLE_OPTIONAL_ORDER:
        if name in detected and name in by_name:
            marker, validator = by_name[name]
            fields[marker] = validator
    return vol.Schema(fields)


def _section_problems(section: str, data: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Return the form errors and description placeholders for a submitted section."""
    errors: dict[str, str] = {}
    placeholders: dict[str, str] = {}
    if section == "room":
        # The room needs a device: an AC or a heater. An AC needs its power, measured or rated.
        if not data.get(CONF_CLIMATE) and not data.get(CONF_HEATER_SWITCH):
            errors["base"] = "need_device"
        elif data.get(CONF_CLIMATE) and not data.get(CONF_POWER) and not data.get(CONF_AC_RATED_W):
            errors[CONF_POWER] = "need_power"
    if section == "energy":
        errors.update(_price_errors(data))
    if section == "heater":
        low, high = data.get(CONF_OUTPUT_MIN), data.get(CONF_OUTPUT_MAX)
        if low is not None and (high if high is not None else 100.0) < low:
            errors[CONF_OUTPUT_MIN] = "output_order"
        if (data.get(CONF_TPI_THRESHOLD_HIGH) or 0) > 0 and not (data.get(CONF_TPI_THRESHOLD_LOW) or 0) > 0:
            errors[CONF_TPI_THRESHOLD_LOW] = "tpi_threshold_pair"
        elif (data.get(CONF_TPI_THRESHOLD_LOW) or 0) > 0 and not (data.get(CONF_TPI_THRESHOLD_HIGH) or 0) > 0:
            errors[CONF_TPI_THRESHOLD_HIGH] = "tpi_threshold_pair"
    return errors, placeholders


def _covers(block: dict[str, Any], hour: float) -> bool:
    start, end = block["start_h"], block["end_h"]
    return start <= hour < end if start <= end else hour >= start or hour < end


def _overlapping_block(blocks: list[dict[str, Any]], new: dict[str, Any]) -> dict[str, Any] | None:
    """The first existing block that shares a time of day with `new`, or None.

    The schedule uses the first block that covers the hour, so an overlap would hide part of one block. Two blocks
    overlap when either one covers the other's start.
    """
    for block in blocks:
        if _covers(block, new["start_h"]) or _covers(new, block["start_h"]):
            return block
    return None


def _entities_of_area(hass: HomeAssistant, area_id: str) -> list[er.RegistryEntry]:
    """The enabled entities of an area: those placed in it, and those of its devices that have no area of their own.

    This integration's own entities are left out.
    """
    registry = er.async_get(hass)
    found = {e.entity_id: e for e in er.async_entries_for_area(registry, area_id)}
    for device in dr.async_entries_for_area(dr.async_get(hass), area_id):
        for entity in er.async_entries_for_device(registry, device.id):
            if entity.area_id is None:
                found[entity.entity_id] = entity
    return [e for _, e in sorted(found.items()) if e.disabled_by is None and e.platform != DOMAIN]


def area_suggestions(hass: HomeAssistant, area_id: str) -> dict[str, Any]:
    """Entities of the area that fit the fields of a room.

    The AC and its power sensor are suggested only when the area has exactly one, because they are driven or billed.
    Every temperature sensor of the area becomes a room sensor. The heater switch and the outdoor sensor are never
    guessed from the area: a switch can be anything, and the outdoor sensor is not in the room.
    """

    def of(domain: str, *classes: str) -> list[str]:
        out = []
        for entity in _entities_of_area(hass, area_id):
            state = hass.states.get(entity.entity_id)
            device_class = entity.device_class or entity.original_device_class or (state.attributes.get("device_class") if state else None)
            if entity.domain == domain and (not classes or device_class in classes):
                out.append(entity.entity_id)
        return out

    found: dict[str, Any] = {}
    if len(acs := of("climate")) == 1:
        found[CONF_CLIMATE] = acs[0]
    if len(power := of("sensor", "power")) == 1:
        found[CONF_POWER] = power[0]
    if temperatures := of("sensor", "temperature"):
        found[CONF_ROOM_SENSORS] = temperatures
    for field, domain, classes in (
        (CONF_ROOM_HUMIDITY, "sensor", ("humidity",)),
        (CONF_CO2, "sensor", ("carbon_dioxide",)),
        (CONF_PM25, "sensor", ("pm25",)),
        (CONF_MOTION, "binary_sensor", ("motion", "occupancy", "presence")),
        (CONF_WINDOW, "binary_sensor", ("window", "door", "opening")),
        (CONF_COVER, "cover", ()),
    ):
        if entities := of(domain, *classes):
            found[field] = entities[0]
    return found


def _detect_home_helpers(hass: HomeAssistant, area_id: str | None) -> dict[str, Any]:
    """Detect unambiguous home-wide helpers: single outdoor temperature, weather entity, and electricity price sensor."""
    registry = er.async_get(hass)
    area_ids = {e.entity_id for e in _entities_of_area(hass, area_id)} if area_id else set()
    candidates: dict[str, tuple[str, str | None, str, str]] = {}
    for state in hass.states.async_all():
        entry = registry.async_get(state.entity_id)
        if entry is not None and (entry.disabled_by is not None or entry.platform == DOMAIN):
            continue
        dc = (entry.device_class or entry.original_device_class) if entry else None
        dc = dc or state.attributes.get("device_class")
        unit = str(state.attributes.get("unit_of_measurement") or "")
        name = str(state.attributes.get("friendly_name") or (entry.name or entry.original_name if entry else "") or "")
        candidates[state.entity_id] = (state.domain, dc, unit, name)
    for entry in registry.entities.values():
        if entry.entity_id in candidates or entry.disabled_by is not None or entry.platform == DOMAIN:
            continue
        dc = entry.device_class or entry.original_device_class
        unit = str(entry.unit_of_measurement or "")
        name = str(entry.name or entry.original_name or "")
        candidates[entry.entity_id] = (entry.domain, dc, unit, name)

    found: dict[str, Any] = {}
    outdoor = [
        eid
        for eid, (domain, dc, _unit, name) in candidates.items()
        if domain == "sensor"
        and dc == "temperature"
        and eid not in area_ids
        and any(word in eid.lower() or word in name.lower() for word in ("outdoor", "outside"))
    ]
    if len(outdoor) == 1:
        found[CONF_OUTDOOR] = outdoor[0]

    weathers = [eid for eid, (domain, _dc, _unit, _name) in candidates.items() if domain == "weather"]
    if len(weathers) == 1:
        found[CONF_WEATHER] = weathers[0]

    prices = [
        eid
        for eid, (domain, _dc, unit, _name) in candidates.items()
        if domain == "sensor"
        and "kwh" in unit.lower()
        and any(word in eid.lower() for word in ("price", "tariff", "amber", "nordpool"))
    ]
    if len(prices) == 1:
        found[CONF_PRICE] = prices[0]

    return found


def _hour(value: Any) -> float | None:
    """Hours from a time selector value such as "06:30:00", or None when the field is empty."""
    if not value:
        return None
    parts = str(value).split(":")
    return int(parts[0]) + (int(parts[1]) if len(parts) > 1 else 0) / 60.0


def _clock(hour: float) -> str:
    return f"{int(hour) % 24:02d}:{round((hour % 1) * 60):02d}"


def _block_label(block: dict[str, Any]) -> str:
    return f"{_clock(block['start_h'])} to {_clock(block['end_h'])}: {block['preset']}"


def _block_display(block: dict[str, Any]) -> str:
    preset = _PRESET_LABELS.get(block["preset"], block["preset"])
    overnight = " (overnight)" if block["end_h"] < block["start_h"] else ""
    return f"{_clock(block['start_h'])}–{_clock(block['end_h'])} — {preset}{overnight}"


def _blocks_summary(blocks: list[dict[str, Any]]) -> str:
    if not blocks:
        return "No schedule blocks yet — the room uses Comfort all day."
    return "Active blocks: " + "; ".join(_block_display(b) for b in blocks) + "."


def _fleet_device_label(device: dict[str, Any]) -> str:
    parts: list[str] = []
    if kind := device.get("kind"):
        parts.append("Cooler" if kind == "cool" else "Heater")
    if rated := device.get("rated_w"):
        rated_num = float(rated)
        parts.append(f"{int(rated_num) if rated_num.is_integer() else rated_num} W")
    if entity := device.get("entity_id"):
        parts.append(str(entity))
    return f"{device['device_id']} — {', '.join(parts)}" if parts else str(device["device_id"])


def _fleet_summary(devices: list[dict[str, Any]]) -> str:
    if not devices:
        return "No extra room units configured yet."
    return "Configured units: " + "; ".join(_fleet_device_label(d) for d in devices) + "."


def _remove_selector(options: list[selector.SelectOptionDict]) -> Any:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(options=options, multiple=True, mode=selector.SelectSelectorMode.LIST)
    )


def _schedule_schema(blocks: list[dict[str, Any]]) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if blocks:
        fields[vol.Optional("remove", default=[])] = _remove_selector(
            [selector.SelectOptionDict(value=_block_label(b), label=_block_display(b)) for b in blocks]
        )
    fields[vol.Optional("start")] = selector.TimeSelector()
    fields[vol.Optional("end")] = selector.TimeSelector()
    fields[vol.Optional("preset", default="eco")] = selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=list(SCHEDULE_PRESETS),
            mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key="schedule_preset",
        )
    )
    fields[vol.Optional("add_another", default=False)] = selector.BooleanSelector()
    return vol.Schema(fields)


def _fleet_schema(
    devices: list[dict[str, Any]],
    defaults: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
) -> vol.Schema:
    defaults = defaults or {}
    full = _schema(defaults).schema
    by_name = {str(k): (k, v) for k, v in full.items()}
    err_keys = set(errors or ())
    fields: dict[Any, Any] = {}
    if devices:
        fields[vol.Optional("remove", default=[])] = _remove_selector(
            [selector.SelectOptionDict(value=str(d["device_id"]), label=_fleet_device_label(d)) for d in devices]
        )
    dispatch_marker, dispatch_validator = by_name[CONF_DISPATCH_MODE]
    fields[dispatch_marker] = dispatch_validator
    fields[vol.Optional("device_id")] = selector.TextSelector()
    fields[vol.Optional("kind", default="cool")] = selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=["cool", "heat"],
            mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key="device_kind",
        )
    )
    fields[vol.Optional("entity_id")] = selector.EntitySelector(selector.EntitySelectorConfig(domain=["climate", "switch"]))
    fields[vol.Optional("rated_w")] = selector.NumberSelector(
        selector.NumberSelectorConfig(min=10, max=20000, step=10, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="W")
    )
    fields[vol.Optional("power_sensor")] = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor", device_class="power"))
    fields[vol.Optional("rate_k_per_h_per_kw")] = selector.NumberSelector(
        selector.NumberSelectorConfig(min=0.05, max=20, step=0.05, mode=selector.NumberSelectorMode.BOX)
    )
    fields[vol.Optional("add_another", default=False)] = selector.BooleanSelector()
    _, sub_sections = STEP_LAYOUT["fleet"]
    for sec_key, sec_fields in sub_sections.items():
        sub_schema = vol.Schema({by_name[name][0]: by_name[name][1] for name in sec_fields})
        expanded = _section_has_values(sec_fields, defaults) or bool(err_keys & set(sec_fields))
        fields[vol.Optional(sec_key)] = data_entry_flow.section(sub_schema, {"collapsed": not expanded})
    return vol.Schema(fields)


ROOM_KEYS = frozenset(SECTIONS["room"])


def split_settings(settings: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split settings into the entry's data and its options.

    The data holds the Room step: the area, the devices and the sensors that make the room. Reconfigure changes it.
    The options hold every setting a user tunes. Configure changes them.
    """
    return ({k: v for k, v in settings.items() if k in ROOM_KEYS}, {k: v for k, v in settings.items() if k not in ROOM_KEYS})


class _SectionSteps:
    """The form steps of the sections, shared by setup, Reconfigure and Configure. A subclass says what follows a section."""

    hass: HomeAssistant
    _data: dict[str, Any]
    _room_suggested: dict[str, Any]  # core room suggestions, pre-filled ONLY on Setup room step
    _area_detected: dict[str, Any]  # optional area sensors for read-only hints (never silently saved)
    _area_id: str | None
    _stored_pin: str | None  # the PIN in the entry being changed

    def _show_menu(self) -> ConfigFlowResult:
        raise NotImplementedError

    def _load_area_hints(self, area_id: str | None) -> None:
        """Load optional sensors spotted in the room's area for read-only hints only."""
        self._area_id = area_id
        self._area_detected = {}
        if area_id and ar.async_get(self.hass).async_get_area(area_id) is not None:
            found = area_suggestions(self.hass, area_id)
            self._area_detected = {k: v for k, v in found.items() if k not in ROOM_KEYS}

    def _area_hints(self, section: str) -> str:
        """Return a read-only note listing unconnected sensors spotted in the room's area for this section."""
        if not self._area_detected or section not in _AREA_HINT_STEPS:
            return ""
        unconnected = [
            (field, self._area_detected[field])
            for field in SECTIONS.get(section, ())
            if field in self._area_detected and not self._data.get(field)
        ]
        if not unconnected:
            return ""
        area = ar.async_get(self.hass).async_get_area(self._area_id) if self._area_id else None
        area_name = area.name if area else "this area"
        parts = [f"{_HINT_LABELS.get(field, field)} ({entity_id})" for field, entity_id in unconnected]
        return f"\n\nSpotted in {area_name} (not connected): {', '.join(parts)}."

    def _detected_note(self) -> str:
        """Return a summary of core room fields pre-filled on the Setup room step."""
        if not self._room_suggested:
            return ""
        items: list[str] = []
        for field in (CONF_CLIMATE, CONF_POWER, CONF_ROOM_SENSORS, CONF_OUTDOOR):
            if val := self._room_suggested.get(field):
                label = _HINT_LABELS.get(field, field)
                if isinstance(val, list):
                    items.append(f"{label} ({len(val)})")
                else:
                    items.append(f"{label} ({val})")
        if not items:
            return ""
        return f"\n\nPre-filled automatically: {', '.join(items)}. Check each field before continuing."

    def _section_placeholders(self, section: str) -> dict[str, str]:
        if section == "room":
            return {"detected_note": self._detected_note()}
        if section in _AREA_HINT_STEPS:
            return {"area_hints": self._area_hints(section)}
        return {}

    def _menu_summary(self) -> str:
        """Build a live per-category status summary for the Setup and Configure menus."""
        d = self._data
        lines: list[str] = []

        # 1. Control, safety & smart features
        ctrl_parts = ["Active control" if d.get(CONF_CONTROL) else "Observe only"]
        if d.get(CONF_LOCK_PIN):
            ctrl_parts.append("PIN lock set")
        if d.get(CONF_NIGHT_PLAN_ACT):
            ctrl_parts.append("night plan active")
        if d.get(CONF_PEER_ENTRY):
            ctrl_parts.append("linked room")
        if d.get(CONF_AI_CONVERSATION):
            ctrl_parts.append("AI notes")
        lines.append(f"- **Control & safety:** {', '.join(ctrl_parts)}")

        # 2. Temperatures & presets
        comfort = d.get(CONF_COMFORT_C, DEFAULT_COMFORT_C)
        away = d.get(CONF_AWAY_C, DEFAULT_AWAY_C)
        temp_parts = [f"Comfort {comfort:g} °C"]
        if d.get(CONF_ECO_C) is not None:
            temp_parts.append(f"Eco {d[CONF_ECO_C]:g} °C")
        temp_parts.append(f"Away {away:g} °C")
        if d.get(CONF_VACATION):
            temp_parts.append("holiday switch")
        lines.append(f"- **Temperatures & presets:** {', '.join(temp_parts)}")

        # 3. Daily schedule
        blocks = d.get(CONF_SCHEDULE_BLOCKS) or []
        sched_text = f"{len(blocks)} block{'s' if len(blocks) != 1 else ''}" if blocks else "Comfort all day"
        lines.append(f"- **Daily schedule:** {sched_text}")

        # 4. Weather, sun & blinds
        ws_parts: list[str] = []
        if d.get(CONF_WEATHER):
            ws_parts.append("weather forecast")
        if d.get(CONF_HEATWAVE_WARNING):
            ws_parts.append("heatwave alert")
        if d.get(CONF_COVER):
            ws_parts.append("sun blind")
        if d.get(CONF_WINDOW_AREA_M2):
            ws_parts.append(f"{d[CONF_WINDOW_AREA_M2]:g} m² window")
        if d.get(CONF_IRRADIANCE):
            ws_parts.append("sunlight sensor")
        lines.append(f"- **Weather, sun & blinds:** {', '.join(ws_parts) if ws_parts else 'Not configured'}")

        # 5. People, motion & windows
        occ_parts: list[str] = []
        if presence := d.get(CONF_PRESENCE):
            occ_parts.append(f"{len(presence)} presence")
        if d.get(CONF_MOTION):
            occ_parts.append("motion sensor")
        if d.get(CONF_WINDOW):
            occ_parts.append("window sensor")
        if d.get(CONF_WINDOW_ACTUATOR):
            occ_parts.append("window opener")
        lines.append(f"- **People, motion & windows:** {', '.join(occ_parts) if occ_parts else 'Not configured'}")

        # 6. Humidity, air quality & fans
        aq_parts: list[str] = []
        if d.get(CONF_ROOM_HUMIDITY):
            aq_parts.append("room humidity")
        if d.get(CONF_HUMIDITY):
            aq_parts.append("outdoor humidity")
        if d.get(CONF_CO2):
            aq_parts.append("CO2")
        if d.get(CONF_PM25):
            aq_parts.append("PM2.5")
        if d.get(CONF_FAN):
            aq_parts.append("room fan")
        if d.get(CONF_AUTO_FAN):
            aq_parts.append("auto AC fan")
        if d.get(CONF_FAN_WHEN_IDLE):
            aq_parts.append("fan when idle")
        if d.get(CONF_DRY_FOR_HUMIDITY):
            aq_parts.append("AC dry mode")
        if d.get(CONF_DEHUMIDIFIER):
            aq_parts.append("dehumidifier")
        if d.get(CONF_HUMIDIFIER):
            aq_parts.append("humidifier")
        if d.get(CONF_WHOLE_HOUSE_FAN):
            aq_parts.append("whole-house fan")
        lines.append(f"- **Humidity, air quality & fans:** {', '.join(aq_parts) if aq_parts else 'Not configured'}")

        # 7. Heating, valves & tuning
        heat_parts: list[str] = []
        if d.get(CONF_AC_HEAT):
            heat_parts.append("AC heating")
        if d.get(CONF_VALVE):
            heat_parts.append("radiator valve")
        if d.get(CONF_BOILER):
            heat_parts.append("boiler")
        if d.get(CONF_RADIATORS):
            heat_parts.append("radiators")
        algo = d.get(CONF_HEATER_ALGORITHM, HEATER_ALGORITHM_PID)
        if algo != HEATER_ALGORITHM_PID or d.get(CONF_HEATER_POWER_W) or _section_has_values(STEP_LAYOUT["heater"][1]["heater_tuning"], d):
            heat_parts.append(f"{algo.upper()} tuning")
        lines.append(f"- **Heating, valves & tuning:** {', '.join(heat_parts) if heat_parts else 'Defaults'}")

        # 8. Electricity pricing & power limits
        en_parts: list[str] = []
        if d.get(CONF_PRICE):
            en_parts.append("price sensor")
        if d.get(CONF_ENERGY):
            en_parts.append("energy counter")
        if d.get(CONF_SHED_MAX_W):
            en_parts.append(f"limit {int(d[CONF_SHED_MAX_W])} W")
        elif d.get(CONF_WHOLE_HOUSE_POWER):
            en_parts.append("whole-house power")
        lines.append(f"- **Electricity pricing & power limits:** {', '.join(en_parts) if en_parts else 'Not configured'}")

        # 9. Extra room coolers & heaters
        fl_parts: list[str] = []
        fleet = d.get(CONF_FLEET) or []
        if fleet:
            fl_parts.append(f"{len(fleet)} extra unit{'s' if len(fleet) != 1 else ''}")
        if d.get(CONF_CLIMATE_2):
            fl_parts.append("second AC")
        if grp := d.get(CONF_COMPRESSOR_GROUP):
            fl_parts.append(f"group {grp}")
        lines.append(f"- **Extra room coolers & heaters:** {', '.join(fl_parts) if fl_parts else 'Single unit only'}")

        return "\n".join(lines)

    async def _async_section(self, section: str, user_input: dict | None) -> ConfigFlowResult:
        placeholders = self._section_placeholders(section)
        if user_input is None:
            defaults = {**self._room_suggested, **self._data} if section == "room" else self._data
            return self.async_show_form(
                step_id=section,
                data_schema=_section_schema(section, defaults),
                description_placeholders=placeholders or None,
            )
        flat, clearable = _flatten_section_input(section, user_input)
        errors, err_placeholders = _section_problems(section, flat)
        placeholders = {**placeholders, **err_placeholders}
        # A room thermostat of this integration is no device: as the AC of a room it would be a loop of two rooms.
        registry = er.async_get(self.hass)
        for field in (CONF_CLIMATE, CONF_CLIMATE_2):
            picked = flat.get(field) if field in SECTIONS[section] else None
            own = registry.async_get(picked) if picked else None
            if own is not None and own.platform == DOMAIN:
                errors[field] = "own_thermostat"
        if errors:
            shown = {**{k: v for k, v in self._data.items() if k not in clearable}, **flat}
            return self.async_show_form(
                step_id=section,
                data_schema=_section_schema(section, shown, errors=errors),
                errors=errors,
                description_placeholders=placeholders or None,
            )
        # Only top-level fields + keys of collapsible sections present in user_input are cleared when omitted.
        # A blank PIN box keeps the stored PIN.
        for name in clearable:
            self._data.pop(name, None)
        if CONF_LOCK_PIN in clearable and not flat.get(CONF_LOCK_PIN) and self._stored_pin:
            flat[CONF_LOCK_PIN] = self._stored_pin
        self._data.update(flat)
        return self._show_menu()

    async def async_step_control(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._async_section("control", user_input)

    async def async_step_comfort(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._async_section("comfort", user_input)

    async def async_step_weather_solar(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._async_section("weather_solar", user_input)

    async def async_step_occupancy(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._async_section("occupancy", user_input)

    async def async_step_air_quality(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._async_section("air_quality", user_input)

    async def async_step_heater(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._async_section("heater", user_input)

    async def async_step_energy(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._async_section("energy", user_input)

    async def async_step_schedule(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Daily schedule: tick the blocks to remove, and fill start, end and preset to add one."""
        blocks = list(self._data.get(CONF_SCHEDULE_BLOCKS) or [])
        if user_input is None:
            return self.async_show_form(
                step_id="schedule",
                data_schema=_schedule_schema(blocks),
                description_placeholders={"blocks_summary": _blocks_summary(blocks)},
            )
        blocks = [b for b in blocks if _block_label(b) not in user_input.get("remove", [])]
        start, end = _hour(user_input.get("start")), _hour(user_input.get("end"))
        errors: dict[str, str] = {}
        if (start is None) != (end is None):
            errors["base"] = "schedule_needs_both"
        elif start is not None and start == end:
            errors["base"] = "schedule_same_time"
        placeholders: dict[str, str] = {"blocks_summary": _blocks_summary(blocks)}
        new_block = None if start is None or errors else {"start_h": start, "end_h": end, "preset": user_input.get("preset", "eco")}
        if new_block is not None and (clash := _overlapping_block(blocks, new_block)) is not None:
            errors["base"] = "schedule_overlap"
            placeholders["block"] = _block_label(clash)
        if errors:
            return self.async_show_form(
                step_id="schedule",
                data_schema=_schedule_schema(blocks),
                errors=errors,
                description_placeholders=placeholders,
            )
        if new_block is not None:
            blocks.append(new_block)
        self._data[CONF_SCHEDULE_BLOCKS] = blocks
        if user_input.get("add_another"):
            return self.async_show_form(
                step_id="schedule",
                data_schema=_schedule_schema(blocks),
                description_placeholders={"blocks_summary": _blocks_summary(blocks)},
            )
        return self._show_menu()

    async def async_step_fleet(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Extra room coolers and heaters, dispatch mode, and paired AC / compressor group."""
        devices = list(self._data.get(CONF_FLEET) or [])
        if user_input is None:
            return self.async_show_form(
                step_id="fleet",
                data_schema=_fleet_schema(devices, self._data),
                description_placeholders={"fleet_summary": _fleet_summary(devices)},
            )
        flat, clearable = _flatten_section_input("fleet", user_input)
        kept = [d for d in devices if str(d["device_id"]) not in user_input.get("remove", [])]
        device = {
            k: user_input[k]
            for k in ("device_id", "kind", "entity_id", "rated_w", "power_sensor", "rate_k_per_h_per_kw")
            if user_input.get(k) not in (None, "")
        }
        adding = any(k in device for k in ("device_id", "entity_id", "rated_w"))
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"fleet_summary": _fleet_summary(devices)}
        registry = er.async_get(self.hass)
        picked2 = flat.get(CONF_CLIMATE_2)
        own2 = registry.async_get(picked2) if picked2 else None
        if own2 is not None and own2.platform == DOMAIN:
            errors[CONF_CLIMATE_2] = "own_thermostat"
        if adding and device.get("entity_id"):
            own_dev = registry.async_get(device["entity_id"])
            if own_dev is not None and own_dev.platform == DOMAIN:
                errors["entity_id"] = "own_thermostat"
        if adding and not errors:
            candidate = [*kept, device]
            if problem := _fleet_problem(candidate):
                errors["base"] = "invalid_fleet"
                placeholders["fleet_problem"] = problem
            else:
                kept = candidate
        if errors:
            scalar_flat = {k: v for k, v in flat.items() if k in SECTIONS["fleet"]}
            shown = {**{k: v for k, v in self._data.items() if k not in clearable}, **scalar_flat}
            return self.async_show_form(
                step_id="fleet",
                data_schema=_fleet_schema(devices, shown, errors=errors),
                errors=errors,
                description_placeholders=placeholders,
            )
        for name in clearable:
            self._data.pop(name, None)
        for name in SECTIONS["fleet"]:
            if name in flat:
                self._data[name] = flat[name]
        if kept or CONF_FLEET in self._data:
            self._data[CONF_FLEET] = kept
        if user_input.get("add_another"):
            return self.async_show_form(
                step_id="fleet",
                data_schema=_fleet_schema(kept, self._data),
                description_placeholders={"fleet_summary": _fleet_summary(kept)},
            )
        return self._show_menu()


class HorizonConfigFlow(_SectionSteps, ConfigFlow, domain=DOMAIN):
    VERSION = 3

    def __init__(self) -> None:
        self._data = {}
        self._stored_pin = None
        self._room_suggested = {}
        self._area_detected = {}
        self._area_id = None
        self._detected: dict[str, Any] = {}
        self._detected_reviewed = False

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HorizonOptionsFlow:
        return HorizonOptionsFlow()

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self.async_step_area()

    async def async_step_area(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Pick the area of the room. Core sensors pre-fill Room essentials; optional sensors appear for one-click opt-in."""
        if user_input is None:
            return self.async_show_form(step_id="area", data_schema=vol.Schema({vol.Optional(CONF_AREA): selector.AreaSelector()}))
        if area_id := user_input.get(CONF_AREA):
            self._data[CONF_AREA] = area_id
            self._area_id = area_id
            if ar.async_get(self.hass).async_get_area(area_id) is not None:
                area_found = area_suggestions(self.hass, area_id)
                helpers = _detect_home_helpers(self.hass, area_id)
                combined = {**helpers, **area_found}
                self._room_suggested = {k: v for k, v in combined.items() if k in ROOM_KEYS}
                self._area_detected = {k: v for k, v in area_found.items() if k not in ROOM_KEYS}
                self._detected = {k: v for k, v in combined.items() if k not in ROOM_KEYS}
        return await self.async_step_room()

    async def async_step_reconfigure(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Change the room itself: its area, devices and sensors. The tunable settings are behind Configure."""
        entry = self._get_reconfigure_entry()
        self._data = {k: v for k, v in entry.data.items() if k in ROOM_KEYS}
        self._room_suggested = {}
        if (area_id := self._data.get(CONF_AREA)) and ar.async_get(self.hass).async_get_area(area_id) is None:
            self._data.pop(CONF_AREA)  # the area was deleted in Home Assistant
        self._area_id = self._data.get(CONF_AREA)
        return await self.async_step_room()

    def _pending_detected(self) -> dict[str, Any]:
        if self._detected_reviewed or not self._detected:
            return {}
        return {k: v for k, v in self._detected.items() if k not in self._data}

    def _show_menu(self) -> ConfigFlowResult:
        if self.source == SOURCE_RECONFIGURE:
            return self._finish_reconfigure()  # Reconfigure has one form, the Room step
        options = ["finish"]
        if self._pending_detected():
            options.append("detected")
        options.extend(MENU_ORDER)
        return self.async_show_menu(
            step_id="menu",
            menu_options=options,
            description_placeholders={"summary": self._menu_summary()},
        )

    async def async_step_menu(self, user_input: dict | None = None) -> ConfigFlowResult:
        return self._show_menu()

    async def async_step_detected(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Explicit one-click opt-in for optional sensors spotted in the room's area or Home Assistant."""
        pending = self._pending_detected()
        if not pending:
            self._detected_reviewed = True
            return self._show_menu()
        if user_input is None:
            return self.async_show_form(step_id="detected", data_schema=_detected_schema(pending))
        for field, value in user_input.items():
            if field in pending and value not in (None, "", []):
                self._data[field] = value
        self._detected_reviewed = True
        return self._show_menu()

    async def async_step_room(self, user_input: dict | None = None) -> ConfigFlowResult:
        if user_input is not None and self.source != SOURCE_RECONFIGURE:
            await self.async_set_unique_id(user_input.get(CONF_CLIMATE) or user_input.get(CONF_HEATER_SWITCH))
            self._abort_if_unique_id_configured()
        return await self._async_section("room", user_input)

    def _finish_reconfigure(self) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        if (area_id := self._data.get(CONF_AREA)) and area_id != entry.data.get(CONF_AREA):
            # A new area moves the room's device. An unchanged one leaves a device the user moved by hand where it is.
            devices = dr.async_get(self.hass)
            if device := devices.async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id):
                devices.async_update_device(device.id, area_id=area_id)
        return self.async_update_reload_and_abort(entry, data=dict(self._data))

    async def async_step_finish(self, user_input: dict | None = None) -> ConfigFlowResult:
        data, options = split_settings({CONF_CONTROL: False, **self._data})  # finishing early leaves the room in observe-only mode
        device_id = data.get(CONF_CLIMATE) or data[CONF_HEATER_SWITCH]
        device = self.hass.states.get(device_id)
        title = device.attributes.get("friendly_name", device_id) if device else device_id
        area = ar.async_get(self.hass).async_get_area(data[CONF_AREA]) if data.get(CONF_AREA) else None
        return self.async_create_entry(title=area.name if area else title, data=data, options=options)


class HorizonOptionsFlow(_SectionSteps, OptionsFlowWithReload):
    """Configure: the settings a user tunes, one section at a time. Saving reloads the entry."""

    def __init__(self) -> None:
        self._data = {}
        self._stored_pin = None
        self._room_suggested = {}
        self._area_detected = {}
        self._area_id = None

    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        if not self._data:
            entry = self.config_entry
            self._data = dict(entry.options)
            self._stored_pin = entry.options.get(CONF_LOCK_PIN)
            self._load_area_hints(entry.data.get(CONF_AREA))
        return self._show_menu()

    def _show_menu(self) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="init",
            menu_options=["finish"] + MENU_ORDER,
            description_placeholders={"summary": self._menu_summary()},
        )

    async def async_step_finish(self, user_input: dict | None = None) -> ConfigFlowResult:
        return self.async_create_entry(data=dict(self._data))
