"""Unified actuator registry for Economic MPC and control dispatch.

Merges primary/secondary ACs, heater switches, dehumidifiers, fans, window actuators,
whole-house fans, and fleet entries into one deduplicated pool without losing capabilities
such as ``dry`` or ``fan_only``.

Pure Python with zero Home Assistant or third-party dependencies.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..const import (
    CONF_AC_HEAT,
    CONF_AC_RATED_W,
    CONF_CLIMATE,
    CONF_CLIMATE_2,
    CONF_COMPRESSOR_GROUP,
    CONF_DEHUMIDIFIER,
    CONF_FAN,
    CONF_FLEET,
    CONF_HEATER_POWER_W,
    CONF_HEATER_SWITCH,
    CONF_MIN_OFF_MIN,
    CONF_MIN_ON_MIN,
    CONF_MPC_HEAT_PLAN,
    CONF_POWER,
    CONF_POWER_2,
    CONF_WHOLE_HOUSE_FAN,
    CONF_WINDOW_ACTUATOR,
)

MODE_COOL = "cool"
MODE_HEAT = "heat"
MODE_DRY = "dry"
MODE_FAN_ONLY = "fan_only"
MODE_FREE_COOL = "free_cool"

VALID_MODES: tuple[str, ...] = (MODE_COOL, MODE_HEAT, MODE_DRY, MODE_FAN_ONLY, MODE_FREE_COOL)

MOD_SETPOINT_REGULATED = "setpoint_regulated"
MOD_SUBTICK_PWM = "subtick_pwm"
MOD_BINARY = "binary"

_VALID_MODULATIONS: frozenset[str] = frozenset({MOD_SETPOINT_REGULATED, MOD_SUBTICK_PWM, MOD_BINARY})

# Lower noise rank means quieter operation during sleep hours.
NOISE_RANK_WINDOW = 0
NOISE_RANK_FAN = 1
NOISE_RANK_HEATER = 2
NOISE_RANK_CLIMATE = 3
NOISE_RANK_DEHUMIDIFIER = 4
NOISE_RANK_WHOLE_HOUSE_FAN = 5


@dataclass(frozen=True)
class Actuator:
    """One controllable room actuator with its physical and operational capabilities."""

    actuator_id: str
    entity_id: str | None
    modes: frozenset[str]
    modulation: str = MOD_BINARY
    rated_kw: float = 0.0
    learned_rate_k_per_h_per_kw: float | None = None
    k_exh: float = 0.0
    min_on_min: float = 0.0
    min_off_min: float = 0.0
    compressor_group: str | None = None
    noise_rank: int = NOISE_RANK_CLIMATE
    power_sensor: str | None = None
    mode_rates: tuple[tuple[str, float], ...] = ()

    @property
    def domain(self) -> str | None:
        """Home Assistant domain inferred from ``entity_id``, if present."""
        if self.entity_id and "." in self.entity_id:
            return self.entity_id.split(".", 1)[0]
        return None

    @property
    def has_compressor(self) -> bool:
        """True when the actuator drives a refrigerant compressor."""
        return (
            MODE_COOL in self.modes
            or MODE_DRY in self.modes
            or self.compressor_group is not None
        )

    def supports(self, mode: str) -> bool:
        """True when this actuator supports ``mode``."""
        return mode in self.modes

    def rate_for_mode(self, mode: str) -> float | None:
        """Learned rate (K/h per kW) for ``mode``, falling back to the actuator's default rate."""
        for m, rate in self.mode_rates:
            if m == mode and rate > 0.0:
                return rate
        if self.learned_rate_k_per_h_per_kw is not None and self.learned_rate_k_per_h_per_kw > 0.0:
            return self.learned_rate_k_per_h_per_kw
        return None


def _positive_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if num > 0.0 else None


def _nonneg_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, num)


def _normalise_group(value: Any) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    return text or None


def _normalise_modes(raw_modes: Iterable[str] | None) -> frozenset[str]:
    if not raw_modes:
        return frozenset()
    return frozenset(m for m in raw_modes if m in VALID_MODES)


def _default_modulation(entity_id: str | None, modes: frozenset[str]) -> str:
    domain = entity_id.split(".", 1)[0] if entity_id and "." in entity_id else None
    if domain == "climate":
        return MOD_SETPOINT_REGULATED
    if domain == "switch" and modes == frozenset({MODE_HEAT}):
        return MOD_SUBTICK_PWM
    return MOD_BINARY


def _default_noise_rank(entity_id: str | None, modes: frozenset[str]) -> int:
    domain = entity_id.split(".", 1)[0] if entity_id and "." in entity_id else None
    if MODE_FREE_COOL in modes and domain == "cover":
        return NOISE_RANK_WINDOW
    if modes == frozenset({MODE_FAN_ONLY}):
        return NOISE_RANK_FAN
    if modes == frozenset({MODE_HEAT}):
        return NOISE_RANK_HEATER
    if modes == frozenset({MODE_DRY}):
        return NOISE_RANK_DEHUMIDIFIER
    if MODE_FREE_COOL in modes:
        return NOISE_RANK_WHOLE_HOUSE_FAN
    return NOISE_RANK_CLIMATE


def _merge_mode_rates(
    existing: tuple[tuple[str, float], ...],
    mode: str | None,
    rate: float | None,
) -> tuple[tuple[str, float], ...]:
    if not mode or rate is None or rate <= 0.0:
        return existing
    mapping = dict(existing)
    mapping[mode] = rate
    return tuple(sorted(mapping.items()))


def _merge_actuator(base: Actuator, incoming: Actuator, incoming_mode: str | None = None, incoming_rate: float | None = None) -> Actuator:
    """Merge ``incoming`` into ``base`` without dropping existing capabilities such as ``dry`` or ``fan_only``."""
    modes = base.modes | incoming.modes
    rated_kw = incoming.rated_kw if incoming.rated_kw > 0.0 else base.rated_kw
    learned_rate = (
        incoming.learned_rate_k_per_h_per_kw
        if incoming.learned_rate_k_per_h_per_kw is not None and incoming.learned_rate_k_per_h_per_kw > 0.0
        else base.learned_rate_k_per_h_per_kw
    )
    mode_rates = dict(base.mode_rates)
    mode_rates.update(dict(incoming.mode_rates))
    if incoming_mode and incoming_rate is not None and incoming_rate > 0.0:
        mode_rates[incoming_mode] = incoming_rate
    # Keep climate setpoint regulation if either entry declares it.
    if base.modulation == MOD_SETPOINT_REGULATED or incoming.modulation == MOD_SETPOINT_REGULATED:
        modulation = MOD_SETPOINT_REGULATED
    elif incoming.modulation != MOD_BINARY:
        modulation = incoming.modulation
    else:
        modulation = base.modulation
    return Actuator(
        actuator_id=base.actuator_id,
        entity_id=base.entity_id or incoming.entity_id,
        modes=modes,
        modulation=modulation,
        rated_kw=rated_kw,
        learned_rate_k_per_h_per_kw=learned_rate,
        k_exh=max(base.k_exh, incoming.k_exh),
        min_on_min=incoming.min_on_min if incoming.min_on_min > 0.0 else base.min_on_min,
        min_off_min=incoming.min_off_min if incoming.min_off_min > 0.0 else base.min_off_min,
        compressor_group=incoming.compressor_group or base.compressor_group,
        noise_rank=base.noise_rank if base.noise_rank < incoming.noise_rank else incoming.noise_rank,
        power_sensor=incoming.power_sensor or base.power_sensor,
        mode_rates=tuple(sorted(mode_rates.items())),
    )


def _register(
    pool: dict[str, Actuator],
    actuator: Actuator,
    incoming_mode: str | None = None,
    incoming_rate: float | None = None,
) -> None:
    key = actuator.entity_id or actuator.actuator_id
    if key in pool:
        pool[key] = _merge_actuator(pool[key], actuator, incoming_mode=incoming_mode, incoming_rate=incoming_rate)
    else:
        pool[key] = actuator


def build_actuator_registry(
    settings: Mapping[str, Any],
    primary_modes: Iterable[str] | None = None,
    secondary_modes: Iterable[str] | None = None,
    default_cool_kw: float = 0.0,
) -> tuple[Actuator, ...]:
    """Build a deduplicated tuple of ``Actuator`` objects from integration settings and fleet entries.

    Deduplication keys on ``entity_id`` (falling back to ``actuator_id`` when no entity is set).
    When a fleet entry matches an existing primary AC, heater switch, fan, or dehumidifier, its
    calibration metadata is merged while preserving capabilities such as ``dry`` and ``fan_only``.
    """
    pool: dict[str, Actuator] = {}
    min_on = _nonneg_float(settings.get(CONF_MIN_ON_MIN), 0.0)
    min_off = _nonneg_float(settings.get(CONF_MIN_OFF_MIN), 0.0)
    group = _normalise_group(settings.get(CONF_COMPRESSOR_GROUP))
    ac_rated_kw = _nonneg_float(settings.get(CONF_AC_RATED_W), 0.0) / 1000.0
    if ac_rated_kw <= 0.0 and default_cool_kw > 0.0:
        ac_rated_kw = default_cool_kw
    heater_rated_kw = _nonneg_float(settings.get(CONF_HEATER_POWER_W), 0.0) / 1000.0

    # 1. Primary climate entity.
    primary_entity = settings.get(CONF_CLIMATE)
    if primary_entity:
        if primary_modes is not None:
            modes = _normalise_modes(primary_modes) or frozenset({MODE_COOL})
        else:
            base_modes = {MODE_COOL}
            if settings.get(CONF_AC_HEAT) or settings.get(CONF_MPC_HEAT_PLAN):
                base_modes.add(MODE_HEAT)
            modes = frozenset(base_modes)
        _register(
            pool,
            Actuator(
                actuator_id="climate_primary",
                entity_id=str(primary_entity),
                modes=modes,
                modulation=MOD_SETPOINT_REGULATED,
                rated_kw=ac_rated_kw,
                min_on_min=min_on,
                min_off_min=min_off,
                compressor_group=group,
                noise_rank=NOISE_RANK_CLIMATE,
                power_sensor=settings.get(CONF_POWER) or None,
            ),
        )

    # 2. Secondary climate entity.
    secondary_entity = settings.get(CONF_CLIMATE_2)
    if secondary_entity:
        if secondary_modes is not None:
            modes2 = _normalise_modes(secondary_modes) or frozenset({MODE_COOL})
        else:
            modes2 = frozenset({MODE_COOL, MODE_HEAT}) if settings.get(CONF_AC_HEAT) else frozenset({MODE_COOL})
        _register(
            pool,
            Actuator(
                actuator_id="climate_secondary",
                entity_id=str(secondary_entity),
                modes=modes2,
                modulation=MOD_SETPOINT_REGULATED,
                rated_kw=ac_rated_kw,
                min_on_min=min_on,
                min_off_min=min_off,
                compressor_group=group,
                noise_rank=NOISE_RANK_CLIMATE,
                power_sensor=settings.get(CONF_POWER_2) or None,
            ),
        )

    # 3. Resistive heater switch.
    heater_entity = settings.get(CONF_HEATER_SWITCH)
    if heater_entity:
        _register(
            pool,
            Actuator(
                actuator_id="heater_switch",
                entity_id=str(heater_entity),
                modes=frozenset({MODE_HEAT}),
                modulation=MOD_SUBTICK_PWM,
                rated_kw=heater_rated_kw,
                noise_rank=NOISE_RANK_HEATER,
            ),
        )

    # 4. Dehumidifier switch.
    dehum_entity = settings.get(CONF_DEHUMIDIFIER)
    if dehum_entity:
        _register(
            pool,
            Actuator(
                actuator_id="dehumidifier",
                entity_id=str(dehum_entity),
                modes=frozenset({MODE_DRY}),
                modulation=MOD_BINARY,
                rated_kw=0.0,
                min_on_min=min_on,
                min_off_min=min_off,
                compressor_group=group,
                noise_rank=NOISE_RANK_DEHUMIDIFIER,
            ),
        )

    # 5. Room circulation fan.
    fan_entity = settings.get(CONF_FAN)
    if fan_entity:
        _register(
            pool,
            Actuator(
                actuator_id="fan",
                entity_id=str(fan_entity),
                modes=frozenset({MODE_FAN_ONLY}),
                modulation=MOD_BINARY,
                rated_kw=0.0,
                noise_rank=NOISE_RANK_FAN,
            ),
        )

    # 6. Window actuator (passive free cooling).
    window_entity = settings.get(CONF_WINDOW_ACTUATOR)
    if window_entity:
        _register(
            pool,
            Actuator(
                actuator_id="window_actuator",
                entity_id=str(window_entity),
                modes=frozenset({MODE_FREE_COOL}),
                modulation=MOD_BINARY,
                rated_kw=0.0,
                noise_rank=NOISE_RANK_WINDOW,
            ),
        )

    # 7. Whole-house fan (powered free cooling).
    whf_entity = settings.get(CONF_WHOLE_HOUSE_FAN)
    if whf_entity:
        _register(
            pool,
            Actuator(
                actuator_id="whole_house_fan",
                entity_id=str(whf_entity),
                modes=frozenset({MODE_FREE_COOL}),
                modulation=MOD_BINARY,
                rated_kw=0.0,
                noise_rank=NOISE_RANK_WHOLE_HOUSE_FAN,
            ),
        )

    # 8. Fleet entries — deduplicate and merge into existing actuators by entity_id.
    for entry in settings.get(CONF_FLEET) or ():
        if not isinstance(entry, Mapping):
            continue
        entity_raw = entry.get("entity_id")
        entity_id = str(entity_raw).strip() if entity_raw else None
        device_id = str(entry.get("device_id") or entity_id or "").strip()
        if not device_id:
            continue
        kind_raw = str(entry.get("kind") or "").strip().lower()
        fleet_modes = _normalise_modes(entry.get("modes"))
        if kind_raw in VALID_MODES:
            fleet_modes = fleet_modes | {kind_raw}
        rated_w = _positive_float(entry.get("rated_w"))
        rated_kw = rated_w / 1000.0 if rated_w is not None else _nonneg_float(entry.get("rated_kw"), 0.0)
        rate = _positive_float(entry.get("rate_k_per_h_per_kw"))
        k_exh = _nonneg_float(entry.get("k_exh"), 0.0)
        entry_min_on = _nonneg_float(entry.get("min_on_min"), min_on if MODE_COOL in fleet_modes or MODE_DRY in fleet_modes else 0.0)
        entry_min_off = _nonneg_float(entry.get("min_off_min"), min_off if MODE_COOL in fleet_modes or MODE_DRY in fleet_modes else 0.0)
        entry_group = _normalise_group(entry.get("compressor_group"))
        mod_raw = entry.get("modulation")
        modulation = str(mod_raw) if mod_raw in _VALID_MODULATIONS else _default_modulation(entity_id, fleet_modes)
        noise_raw = entry.get("noise_rank")
        noise_rank = int(noise_raw) if isinstance(noise_raw, (int, float)) and not isinstance(noise_raw, bool) else _default_noise_rank(entity_id, fleet_modes)
        mode_rates = _merge_mode_rates((), kind_raw if kind_raw in VALID_MODES else None, rate)

        _register(
            pool,
            Actuator(
                actuator_id=device_id,
                entity_id=entity_id,
                modes=fleet_modes,
                modulation=modulation,
                rated_kw=rated_kw,
                learned_rate_k_per_h_per_kw=rate,
                k_exh=k_exh,
                min_on_min=entry_min_on,
                min_off_min=entry_min_off,
                compressor_group=entry_group,
                noise_rank=noise_rank,
                power_sensor=entry.get("power_sensor") or None,
                mode_rates=mode_rates,
            ),
            incoming_mode=kind_raw if kind_raw in VALID_MODES else None,
            incoming_rate=rate,
        )

    return tuple(pool.values())
