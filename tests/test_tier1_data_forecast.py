"""Tests for Tier 1 data, forecast, backfill, weather bias and mould fixes."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from custom_components.hvac_horizon.const import (
    CONF_AC_RATED_W,
    CONF_CLIMATE,
    CONF_OUTDOOR,
    CONF_PRICE,
    CONF_ROOM_HUMIDITY,
    CONF_ROOM_SENSORS,
    CONF_SCHEDULE_BLOCKS,
)
from custom_components.hvac_horizon.coordinator_common import _entry_from_dict
from custom_components.hvac_horizon.coordinator_forecast import ForecastMixin
from custom_components.hvac_horizon.coordinator_inputs import InputsMixin
from custom_components.hvac_horizon.room_model import kept
from custom_components.hvac_horizon.room_model.collector import (
    STEP_S,
    Entry,
    entries_from_history,
    fleet_samples_from_entries,
    heat_pairs_from_entries,
    humidity_rates_from_entries,
    mode_samples_from_entries,
    room_samples_from_entries,
    running_power_fallback_kw,
    samples_from_entries,
)
from custom_components.hvac_horizon.room_model.corrections import Corrections
from custom_components.hvac_horizon.room_model.model import Fit
from custom_components.hvac_horizon.room_model.outdoor import HourlyPoint, OutdoorBias, temperature_now


class _FakeState:
    def __init__(self, state: str, attributes: dict | None = None, last_reported: datetime | None = None) -> None:
        self.state = state
        self.attributes = attributes or {}
        self.last_reported = last_reported or datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)


class _FakeStates:
    def __init__(self, mapping: dict[str, _FakeState]) -> None:
        self._mapping = mapping

    def get(self, entity_id: str) -> _FakeState | None:
        return self._mapping.get(entity_id)


class _FakeForecast(ForecastMixin):
    def __init__(self, settings: dict, states: dict[str, _FakeState], entries: list[Entry] | None = None, fit: Fit | None = None) -> None:
        self.settings = settings
        self.hass = SimpleNamespace(
            states=_FakeStates(states),
            config=SimpleNamespace(latitude=-27.47, longitude=153.02),
        )
        self.entry = SimpleNamespace(title="Lounge", entry_id="test")
        self._entries = entries or []
        self._kept = {}
        self._kept_used = set()
        self._fit = fit
        self._tpi = None
        self._corrections = None
        self._hourly = []
        self._hourly_at = None
        self._outdoor_bias = OutdoorBias()
        self._series_cache = None
        self._precool_status = None
        self._precool_warned = None
        self._price_warned = False
        self._ac_id = settings.get(CONF_CLIMATE, "climate.ac")
        self._last_periodic_save_s = None
        self._store = SimpleNamespace(async_delay_save=lambda *_a, **_kw: None)
        self.comfort_c = 24.0

    def _active_fit(self) -> Fit | None:
        return self._fit

    def _optional(self, key: str) -> _FakeState | None:
        entity = self.settings.get(key)
        return self.hass.states.get(entity) if entity else None

    def _stalled_sensors(self, _now: float) -> list[str]:
        return []

    def _save_periodic(self, _now: float) -> None:
        pass


class _FakeInputs(InputsMixin):
    def __init__(self, settings: dict, states: dict[str, _FakeState], outdoor: float | None = None, rooms: list[float] | None = None) -> None:
        self.settings = settings
        self.hass = SimpleNamespace(states=_FakeStates(states))
        self.entry = SimpleNamespace(title="Lounge", entry_id="test")
        self._outdoor_override = outdoor
        self._rooms_override = rooms

    def _outdoor_now(self) -> float | None:
        return self._outdoor_override

    def _rooms(self) -> list[float]:
        return list(self._rooms_override or [])


# --- 1. Running-power amnesia & kept cool_kw ---


def test_kept_persists_cool_kw_and_rejects_invalid() -> None:
    raw = kept.to_store({"cool_kw": (1.45, 1_700_000_000.0)})
    loaded = kept.from_store(raw)
    assert loaded["cool_kw"] == (1.45, 1_700_000_000.0)

    bad = kept.from_store({"cool_kw": {"t": 1_700_000_000.0, "value": 0.0}})
    assert "cool_kw" not in bad


def test_running_power_fallback_chain() -> None:
    now = 1_700_000_000.0
    # 2 h recent wins
    recent = [Entry(t=now - 600, room_c=25, outdoor_c=30, power_w=1200)]
    assert running_power_fallback_kw(recent, now, kept_cool_kw=1.5, rated_w=2000) == 1.2

    # 30 d older wins over kept and rated
    older = [Entry(t=now - 5 * 86400, room_c=25, outdoor_c=30, power_w=1350)]
    assert running_power_fallback_kw(older, now, kept_cool_kw=1.5, rated_w=2000) == 1.35

    # kept wins over rated when no entries in 30 d
    assert running_power_fallback_kw([], now, kept_cool_kw=1.5, rated_w=2000) == 1.5

    # rated wins when no kept
    assert running_power_fallback_kw([], now, kept_cool_kw=None, rated_w=2000) == 2.0

    # 0.0 when nothing available
    assert running_power_fallback_kw([], now, kept_cool_kw=None, rated_w=None) == 0.0


def test_coordinator_cool_power_kw_persists_into_kept() -> None:
    now = 1_700_000_000.0
    entries = [Entry(t=now - 3600, room_c=26, outdoor_c=32, power_w=1100)]
    coord = _FakeForecast({CONF_AC_RATED_W: 2500}, {}, entries=entries)
    assert coord._cool_power_kw(now) == 1.1
    assert coord._kept["cool_kw"] == (1.1, now - 3600)

    # After entries age out, kept value is used before rated_w
    later = now + 40 * 86400
    assert coord._cool_power_kw(later) == 1.1

    # Without kept value, rated_w / 1000.0 is used
    coord._kept.clear()
    assert coord._cool_power_kw(later) == 2.5


# --- 2. Hourly weather alignment & outdoor bias ---


def test_temperature_now_accepts_first_point_within_one_hour() -> None:
    t0 = 1_700_000_000.0
    points = [HourlyPoint(t0 + 1800, 27.5, "sunny"), HourlyPoint(t0 + 5400, 29.5, "sunny")]
    assert temperature_now(points, t0) == 27.5
    assert temperature_now(points, t0 + 1800) == 27.5
    assert temperature_now(points, t0 + 3600) == 28.5
    # Exact 1 h gap is allowed
    assert temperature_now(points, t0 - 1800) == 27.5
    # More than 1 h ahead returns None
    assert temperature_now(points, t0 - 1801) is None
    # Past last point returns None
    assert temperature_now(points, t0 + 5401) is None


def test_learn_outdoor_bias_records_pair_when_forecast_starts_next_hour() -> None:
    now = 1_700_000_000.0
    coord = _FakeForecast(
        {CONF_OUTDOOR: "sensor.outdoor"},
        {"sensor.outdoor": _FakeState("28.5")},
    )
    coord._hourly = [HourlyPoint(now + 1200, 27.0, "sunny"), HourlyPoint(now + 4800, 29.0, "sunny")]
    coord._hourly_at = now
    with patch("custom_components.hvac_horizon.coordinator_forecast.dt_util.utcnow") as mock_now:
        mock_now.return_value = datetime.fromtimestamp(now, tz=timezone.utc)
        coord._learn_outdoor_bias()
    assert coord._outdoor_bias.total == 1


# --- 3. Backfill optional fields & open-air exclusion ---


def test_entry_backwards_compatible_deserialisation() -> None:
    legacy = _entry_from_dict({"t": 1000.0, "room_c": 24.0, "outdoor_c": 30.0, "power_w": 500.0})
    assert legacy.window_open is None
    assert legacy.free_cooling is None
    assert legacy.irradiance_wm2 is None

    modern = _entry_from_dict({
        "t": 1000.0,
        "room_c": 24.0,
        "outdoor_c": 30.0,
        "power_w": 500.0,
        "window_open": True,
        "free_cooling": False,
        "irradiance_wm2": 420.5,
    })
    assert modern.window_open is True
    assert modern.free_cooling is False
    assert modern.irradiance_wm2 == 420.5


def test_entries_from_history_optional_fields() -> None:
    t0 = 1_700_000_000.0
    built = entries_from_history(
        rooms=[[(t0, 24.0)]],
        outdoor=[(t0, 22.0)],
        power=[(t0, 800.0)],
        start=t0,
        end=t0 + STEP_S,
        modes=[(t0, "cool")],
        heater_switch=[(t0, "off"), (t0 + STEP_S, "on")],
        window_open=[(t0, "off"), (t0 + STEP_S, "on")],
        free_cooling=[(t0, "idle"), (t0 + STEP_S, "running")],
        room_humidity=[(t0, 58.0)],
        humidity=[(t0, 65.0)],
        irradiance=[(t0, 350.0)],
    )
    assert len(built) == 2
    assert built[0].heat_pct == 0.0
    assert built[0].window_open is False
    assert built[0].free_cooling is False
    assert built[0].room_humidity_pct == 58.0
    assert built[0].humidity_pct == 65.0
    assert built[0].irradiance_wm2 == 350.0
    assert built[1].heat_pct == 100.0
    assert built[1].window_open is True
    assert built[1].free_cooling is True


def test_open_window_and_free_cooling_excluded_from_model_fitting() -> None:
    t0 = 1_700_000_000.0
    closed = [
        Entry(t=t0, room_c=25.0, outdoor_c=30.0, power_w=1000.0, mode="cool", room_humidity_pct=60.0, device_kw={"ac": 1.0}),
        Entry(t=t0 + STEP_S, room_c=24.6, outdoor_c=30.0, power_w=1000.0, mode="cool", room_humidity_pct=58.0, device_kw={"ac": 1.0}),
    ]
    win_open = [
        Entry(t=t0, room_c=25.0, outdoor_c=30.0, power_w=1000.0, mode="cool", window_open=True, room_humidity_pct=60.0, device_kw={"ac": 1.0}),
        Entry(t=t0 + STEP_S, room_c=24.6, outdoor_c=30.0, power_w=1000.0, mode="cool", room_humidity_pct=58.0, device_kw={"ac": 1.0}),
    ]
    fc_on = [
        Entry(t=t0, room_c=25.0, outdoor_c=30.0, power_w=0.0, mode="off", free_cooling=True, room_humidity_pct=60.0, device_kw={"ac": 0.0}),
        Entry(t=t0 + STEP_S, room_c=24.5, outdoor_c=20.0, power_w=0.0, mode="off", room_humidity_pct=58.0, device_kw={"ac": 0.0}),
    ]

    assert len(samples_from_entries(closed)) == 1
    assert samples_from_entries(win_open) == []
    assert samples_from_entries(fc_on) == []
    assert heat_pairs_from_entries(win_open) == []
    assert mode_samples_from_entries(win_open, "cool") == []
    assert humidity_rates_from_entries(win_open, "cool") == []
    assert room_samples_from_entries(fc_on) == []
    assert fleet_samples_from_entries(win_open) == []


# --- 4. Subtropical _mould_risk inversion fix ---


def test_mould_risk_uses_wall_surface_temp_and_ignores_subtropical_dew_point() -> None:
    settings = {CONF_ROOM_HUMIDITY: "sensor.rh"}
    # Subtropical humid room: 26 C, 70% RH -> dew point ~20.1 C (> 16 C). Must NOT raise setpoint!
    subtropical = _FakeInputs(settings, {"sensor.rh": _FakeState("70")}, outdoor=22.0, rooms=[26.0])
    assert subtropical._mould_risk() is False

    # Mild cool exterior with moderate indoor RH: 21 C, 65% RH -> dew point ~14.2 C (<= 16 C).
    # Raw outdoor 10 C would wrongly flag 100% surface RH, but wall T_surf = 21 - 0.2*(21-10) = 18.8 C -> ~74% RH (< 80%).
    mild = _FakeInputs(settings, {"sensor.rh": _FakeState("65")}, outdoor=10.0, rooms=[21.0])
    assert mild._mould_risk() is False

    # Cold winter exterior with high RH: 20 C, 72% RH -> dew point ~14.8 C (<= 16 C).
    # Wall T_surf = 20 - 0.2*(20-2) = 16.4 C -> surface RH > 80%.
    cold = _FakeInputs(settings, {"sensor.rh": _FakeState("72")}, outdoor=2.0, rooms=[20.0])
    assert cold._mould_risk() is True


# --- 5. Price forecast supporting both forecast and Amber Express forecasts ---


def test_price_forecast_supports_standard_and_amber_express_shapes() -> None:
    now = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc).timestamp()
    standard_state = _FakeState(
        "0.20",
        {"forecast": [{"time": "2026-06-15T12:00:00+00:00", "value": 0.15}, {"time": "2026-06-15T12:30:00+00:00", "value": 0.35}]},
    )
    coord = _FakeForecast({CONF_PRICE: "sensor.price"}, {"sensor.price": standard_state})
    slots = coord._price_forecast(now)
    assert len(slots) == 2
    assert slots[0].price_per_kwh == 0.15
    assert slots[1].price_per_kwh == 0.35

    amber_state = _FakeState(
        "0.22",
        {"forecasts": [{"start_time": "2026-06-15T12:00:00+00:00", "per_kwh": 0.12}, {"start_time": "2026-06-15T12:30:00+00:00", "per_kwh": 0.42}]},
    )
    coord_amber = _FakeForecast({CONF_PRICE: "sensor.price"}, {"sensor.price": amber_state})
    amber_slots = coord_amber._price_forecast(now)
    assert len(amber_slots) == 2
    assert amber_slots[0].price_per_kwh == 0.12
    assert amber_slots[1].price_per_kwh == 0.42


# --- 6. Built-in CONF_SCHEDULE_BLOCKS and corrections in _precool_start ---


def test_precool_start_uses_schedule_blocks_power_fallback_and_corrections() -> None:
    # 16:00 UTC == 02:00 local? Use UTC timezone so schedule blocks are deterministic.
    now_dt = datetime(2026, 6, 15, 16, 0, tzinfo=timezone.utc)
    now = now_dt.timestamp()
    settings = {
        CONF_CLIMATE: "climate.ac",
        CONF_OUTDOOR: "sensor.outdoor",
        CONF_ROOM_SENSORS: ["sensor.room"],
        CONF_AC_RATED_W: 2000,
        CONF_SCHEDULE_BLOCKS: [
            {"start_h": 18.0, "end_h": 22.0, "preset": "comfort"},
        ],
    }
    states = {
        "climate.ac": _FakeState("off"),
        "sensor.outdoor": _FakeState("32.0"),
        "sensor.room": _FakeState("27.0"),
    }
    base_fit = Fit(k=0.2, c=2.0, g=0.1, samples=100)
    coord = _FakeForecast(settings, states, entries=[], fit=base_fit)
    coord._corrections = Corrections(s=0.0, c_out=-0.05, c_rh=0.0, improvement_pct=5.0)
    with (
        patch("custom_components.hvac_horizon.coordinator_forecast.dt_util.get_default_time_zone", return_value=timezone.utc),
        patch("custom_components.hvac_horizon.coordinator_forecast.dt_util.utcnow", return_value=now_dt),
    ):
        start = coord._precool_start(now, [27.0])
    assert start is not None
    assert start >= 0.0
    assert coord._precool_status is not None
    assert "No schedule configured" not in coord._precool_status
