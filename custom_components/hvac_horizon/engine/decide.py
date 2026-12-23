"""Turn the room state into one AC action per control cycle. Pure logic.

Priority, highest first:
1. An open window longer than its delay pauses the AC.
2. Nobody home sets the away setpoint.
3. A scheduled arrival pre-cools when the planner says to start now.
4. Otherwise the comfort setpoint holds.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum

from custom_components.hvac_horizon.engine.features import mould_target


COOL_MIN_OUTDOOR_C = 16.0  # below this outdoors, cooling is blocked
MPC_DEADBAND_C = 0.5  # the MPC plan starts or idles a cool only when the room is this far past the cool threshold
COOL_DEADBAND_C = 0.5  # the AC starts above target plus this and stops below target minus this; between them it keeps its state


class Mode(str, Enum):
    OFF = "off"
    COOL = "cool"


@dataclass(frozen=True)
class RoomState:
    room_c: float
    window_open_min: float  # minutes the window has been open, 0 when closed
    someone_home: bool
    precool_start_in_min: float | None  # from the planner; None when no plan exists
    current_setpoint_c: float | None = None
    outdoor_c: float | None = None  # None means unknown: the outdoor limit is not applied
    night_precool_c: float | None = None  # set when the night plan says pre-cool: cool to this target, away or home


class Preset(str, Enum):
    COMFORT = "comfort"
    ECO = "eco"
    BOOST = "boost"
    AWAY = "away"


@dataclass(frozen=True)
class Settings:
    comfort_c: float
    away_c: float
    window_delay_min: float = 10.0
    eco_c: float | None = None  # setpoint for eco, a few degrees above comfort; None when unset
    boost_c: float | None = None  # setpoint for boost, a few degrees below comfort; None when unset
    preset: Preset = Preset.COMFORT


def cool_above_c(settings: Settings, someone_home: bool) -> float:
    """Room temperature above which decide() cools. Away uses eco when set, else the away setback."""
    if not someone_home:
        return settings.eco_c if settings.eco_c is not None else settings.away_c
    return _preset_setpoint(settings)


def raise_cool_thresholds(settings: Settings, mould: bool, bump_c: float = 1.0) -> Settings:
    """Raise every cooling setpoint (comfort, eco, boost, away) by `bump_c` when there is mould risk."""
    def raised(setpoint_c: float) -> float:
        return mould_target(setpoint_c, mould, bump_c)

    return replace(
        settings,
        comfort_c=raised(settings.comfort_c),
        away_c=raised(settings.away_c),
        eco_c=None if settings.eco_c is None else raised(settings.eco_c),
        boost_c=None if settings.boost_c is None else raised(settings.boost_c),
    )


def _preset_setpoint(settings: Settings) -> float:
    """The setpoint the active preset asks for. Eco and boost fall back to comfort when unset."""
    if settings.preset is Preset.ECO:
        return settings.eco_c if settings.eco_c is not None else settings.comfort_c
    if settings.preset is Preset.BOOST:
        return settings.boost_c if settings.boost_c is not None else settings.comfort_c
    if settings.preset is Preset.AWAY:
        return settings.away_c
    return settings.comfort_c


@dataclass(frozen=True)
class Action:
    mode: Mode
    setpoint_c: float | None  # None when the AC is off
    reason: str


def _cool_gate(window_open_min: float, window_delay_min: float, outdoor_c: float | None) -> str | None:
    """Reason the AC may not cool, or None when no gate applies: a window open past its delay, or outdoors below the limit."""
    if window_open_min >= window_delay_min:
        return f"window open {window_open_min:.0f} min"
    if outdoor_c is not None and outdoor_c < COOL_MIN_OUTDOOR_C:
        return f"outdoor {outdoor_c:.0f} C below cooling limit"
    return None


def _cool_wanted(room_c: float, target_c: float, ac_cooling: bool) -> bool:
    """Hysteresis around the target. A running AC keeps cooling until the room falls below target minus the band."""
    if ac_cooling:
        return room_c >= target_c - COOL_DEADBAND_C
    return room_c > target_c + COOL_DEADBAND_C


def decide(state: RoomState, settings: Settings, ac_cooling: bool = False) -> Action:
    gate = _cool_gate(state.window_open_min, settings.window_delay_min, state.outdoor_c)
    if gate is not None:
        return Action(Mode.OFF, None, gate)
    if state.night_precool_c is not None and state.room_c > state.night_precool_c:
        return Action(Mode.COOL, state.night_precool_c, "night pre-cool")
    precool_now = state.precool_start_in_min is not None and state.precool_start_in_min <= 0
    if not state.someone_home:
        # Away with a near deadline and a room above the comfort target: pre-cool so the room is ready on arrival.
        if precool_now and _cool_wanted(state.room_c, settings.comfort_c, ac_cooling):
            return Action(Mode.COOL, settings.comfort_c, "pre-cool starts now")
        # Away: hold the setback only when the room is above it. Never switch on for a cooler room.
        away_target = cool_above_c(settings, False)
        if _cool_wanted(state.room_c, away_target, ac_cooling):
            reason = "eco when unoccupied" if settings.eco_c is not None else "away setback"
            return Action(Mode.COOL, away_target, reason)
        return Action(Mode.OFF, None, "away, room within setback")
    if precool_now:
        return Action(Mode.COOL, settings.comfort_c, "pre-cool starts now")
    target = cool_above_c(settings, True)
    if _cool_wanted(state.room_c, target, ac_cooling):
        if state.room_c <= target:
            reason = f"finishing {settings.preset.value} cooling cycle (stops below {target - COOL_DEADBAND_C:.1f} C)"
        else:
            reason = f"above {settings.preset.value} target"
        return Action(Mode.COOL, target, reason)
    if state.room_c > target:
        return Action(Mode.OFF, None, f"within {settings.preset.value} deadband (starts above {target + COOL_DEADBAND_C:.1f} C)")
    return Action(Mode.OFF, None, f"at or below {settings.preset.value} target")
