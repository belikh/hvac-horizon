"""Tests for Tier 2 unified actuators, continuous-state DP fix, and Economic MPC."""

from __future__ import annotations

import statistics
import time

import pytest

from custom_components.hvac_horizon.const import (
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
    CONF_WHOLE_HOUSE_FAN,
    CONF_WINDOW_ACTUATOR,
)
from custom_components.hvac_horizon.engine.actuators import (
    MOD_BINARY,
    MOD_SETPOINT_REGULATED,
    MOD_SUBTICK_PWM,
    MODE_COOL,
    MODE_DRY,
    MODE_FAN_ONLY,
    MODE_FREE_COOL,
    MODE_HEAT,
    Actuator,
    build_actuator_registry,
)
from custom_components.hvac_horizon.engine.features import _mpc_dp, mpc_plan
from custom_components.hvac_horizon.engine.mpc import (
    DEFAULT_STEP_MINUTES,
    MpcRequest,
    SleepProfile,
    solve_economic_mpc,
)


def _split_ac(
    actuator_id: str = "main_ac",
    rated_kw: float = 1.2,
    cool_rate: float = 2.5,
    heat_rate: float | None = 3.0,
    min_on_min: float = 15.0,
    min_off_min: float = 15.0,
    k_exh: float = 0.0,
) -> Actuator:
    modes = {MODE_COOL, MODE_DRY, MODE_FAN_ONLY}
    mode_rates = [(MODE_COOL, cool_rate)]
    if heat_rate is not None:
        modes.add(MODE_HEAT)
        mode_rates.append((MODE_HEAT, heat_rate))
    return Actuator(
        actuator_id=actuator_id,
        entity_id=f"climate.{actuator_id}",
        modes=frozenset(modes),
        modulation=MOD_SETPOINT_REGULATED,
        rated_kw=rated_kw,
        learned_rate_k_per_h_per_kw=cool_rate,
        k_exh=k_exh,
        min_on_min=min_on_min,
        min_off_min=min_off_min,
        compressor_group="living",
        noise_rank=3,
        mode_rates=tuple(mode_rates),
    )


def _resistive_heater(actuator_id: str = "plug_heater", rated_kw: float = 1.5, rate: float = 1.0) -> Actuator:
    return Actuator(
        actuator_id=actuator_id,
        entity_id=f"switch.{actuator_id}",
        modes=frozenset({MODE_HEAT}),
        modulation=MOD_SUBTICK_PWM,
        rated_kw=rated_kw,
        learned_rate_k_per_h_per_kw=rate,
        noise_rank=2,
    )


class TestActuatorRegistry:
    def test_deduplicates_primary_heater_and_fleet_preserving_dry_and_fan_only(self):
        settings = {
            CONF_CLIMATE: "climate.bedroom_ac",
            CONF_AC_RATED_W: 1200,
            CONF_HEATER_SWITCH: "switch.bedroom_heater",
            CONF_HEATER_POWER_W: 1500,
            CONF_MIN_ON_MIN: 10.0,
            CONF_MIN_OFF_MIN: 15.0,
            CONF_COMPRESSOR_GROUP: "upstairs",
            CONF_FLEET: [
                {
                    "device_id": "main_ac",
                    "kind": "cool",
                    "entity_id": "climate.bedroom_ac",
                    "rated_w": 1350,
                    "rate_k_per_h_per_kw": 2.4,
                },
                {
                    "device_id": "plug_heater",
                    "kind": "heat",
                    "entity_id": "switch.bedroom_heater",
                    "rated_w": 1500,
                    "rate_k_per_h_per_kw": 1.1,
                },
                {
                    "device_id": "portable_ac",
                    "kind": "cool",
                    "entity_id": "climate.portable",
                    "rated_w": 1100,
                    "k_exh": 0.08,
                    "rate_k_per_h_per_kw": 1.6,
                },
            ],
        }
        registry = build_actuator_registry(
            settings,
            primary_modes=("off", "cool", "heat", "dry", "fan_only"),
        )
        assert len(registry) == 3
        by_entity = {a.entity_id: a for a in registry}

        primary = by_entity["climate.bedroom_ac"]
        assert {MODE_COOL, MODE_HEAT, MODE_DRY, MODE_FAN_ONLY}.issubset(primary.modes)
        assert primary.modulation == MOD_SETPOINT_REGULATED
        assert primary.rated_kw == pytest.approx(1.35)
        assert primary.rate_for_mode(MODE_COOL) == pytest.approx(2.4)
        assert primary.min_on_min == pytest.approx(10.0)
        assert primary.min_off_min == pytest.approx(15.0)
        assert primary.compressor_group == "upstairs"
        assert primary.has_compressor

        heater = by_entity["switch.bedroom_heater"]
        assert heater.modes == frozenset({MODE_HEAT})
        assert heater.modulation == MOD_SUBTICK_PWM
        assert heater.rated_kw == pytest.approx(1.5)
        assert heater.rate_for_mode(MODE_HEAT) == pytest.approx(1.1)
        assert not heater.has_compressor

        portable = by_entity["climate.portable"]
        assert portable.modes == frozenset({MODE_COOL})
        assert portable.k_exh == pytest.approx(0.08)
        assert portable.rate_for_mode(MODE_COOL) == pytest.approx(1.6)

    def test_includes_secondary_dehum_fan_window_and_whf(self):
        settings = {
            CONF_CLIMATE: "climate.a",
            CONF_CLIMATE_2: "climate.b",
            CONF_DEHUMIDIFIER: "switch.dehum",
            CONF_FAN: "switch.fan",
            CONF_WINDOW_ACTUATOR: "cover.window",
            CONF_WHOLE_HOUSE_FAN: "switch.whf",
        }
        registry = build_actuator_registry(settings)
        by_entity = {a.entity_id: a for a in registry}
        assert set(by_entity) == {
            "climate.a",
            "climate.b",
            "switch.dehum",
            "switch.fan",
            "cover.window",
            "switch.whf",
        }
        assert by_entity["switch.dehum"].modes == frozenset({MODE_DRY})
        assert by_entity["switch.dehum"].modulation == MOD_BINARY
        assert by_entity["switch.fan"].modes == frozenset({MODE_FAN_ONLY})
        assert by_entity["cover.window"].modes == frozenset({MODE_FREE_COOL})
        assert by_entity["switch.whf"].modes == frozenset({MODE_FREE_COOL})
        assert by_entity["cover.window"].noise_rank < by_entity["switch.whf"].noise_rank


class TestRoundingTrapFix:
    def test_features_mpc_dp_accumulates_small_drift(self):
        # Drift of +0.10 K/h over 24 × 15-min steps (6 h) = +0.60 K total.
        # Under the old 0.1 C rounding DP, +0.025 K per step rounded back to 23.9 forever
        # so the AC never turned on even after the real room drifted to 24.5 C.
        plan = mpc_plan(
            fit_k=0.0,
            fit_c=1.0,
            fit_g=0.10,
            room_c=23.9,
            target_c=24.0,
            outdoor_c=23.9,
            running_kw=1.0,
            prices=[0.01] * 24,
            step_min=15.0,
            discomfort_per_k_step=2.0,
            cost_weight=1.0,
        )
        assert any(plan), "Expected _mpc_dp to detect +0.10 K/h drift crossing target_c"

        # Negative drift (-0.10 K/h) below target must also accumulate and trigger heating in _mpc_dp.
        heat_plan = _mpc_dp(
            room_c=20.1,
            low=10.0,
            rate=lambda t, p, o: -0.10 + 1.0 * p,
            running_kw=1.0,
            discomfort_at=lambda t: 2.0 * max(0.0, 20.0 - t),
            prices=[0.01] * 24,
            step_min=15.0,
            cost_weight=1.0,
            outdoor_c=20.0,
            outdoor_series=None,
        )
        assert any(heat_plan), "Expected _mpc_dp to detect -0.10 K/h drift crossing below 20.0 C"

    def test_economic_mpc_accumulates_small_drift_without_rounding_erasure(self):
        # Pure passive drift of +0.10 K/h across 7 h (12×5 + 24×15 = 420 min = 7.0 h).
        # No actuators -> exact continuous rise should be +0.70 K (22.00 -> 22.70 C).
        plan = solve_economic_mpc(
            MpcRequest(
                actuators=(),
                t_air_c=22.0,
                t_mass_c=22.0,
                t_low_c=18.0,
                t_high_c=30.0,
                outdoor_c=22.0,
                k_ao=0.0,
                k_am=0.0,
                k_ma=0.0,
                k_w=0.0,
                disturbance_k_per_h=0.10,
                prices_per_kwh=[0.20] * len(DEFAULT_STEP_MINUTES),
            )
        )
        assert len(plan.steps) == 36
        assert plan.steps[-1].t_air_c == pytest.approx(22.70, abs=0.005)


class TestEconomicMpcBehaviour:
    def test_solve_speed_benchmark(self):
        ac = _split_ac()
        heater = _resistive_heater()
        fan = Actuator(
            actuator_id="fan",
            entity_id="switch.fan",
            modes=frozenset({MODE_FAN_ONLY}),
            noise_rank=1,
        )
        prices = [-0.05] * 6 + [0.15] * 12 + [1.20] * 10 + [0.25] * 8
        req = MpcRequest(
            actuators=(ac, heater, fan),
            t_air_c=24.0,
            t_mass_c=24.0,
            humidity_pct=58.0,
            t_low_c=21.0,
            t_high_c=24.5,
            outdoor_c=33.0,
            outdoor_humidity_pct=62.0,
            prices_per_kwh=prices,
            step_minutes=DEFAULT_STEP_MINUTES,
        )
        # Warm up once, then time 15 consecutive 36-step solves.
        solve_economic_mpc(req)
        timings = []
        for _ in range(15):
            t0 = time.perf_counter()
            plan = solve_economic_mpc(req)
            timings.append((time.perf_counter() - t0) * 1000.0)
            assert len(plan.steps) == 36
        median_ms = statistics.median(timings)
        assert median_ms < 50.0, f"Median solve time too slow: {median_ms:.2f} ms"
        # Also record exact median via assertion message visibility when run with -s.
        print(f"Economic MPC 36-step median solve time: {median_ms:.2f} ms")

    def test_negative_price_triggers_proactive_thermal_mass_precooling(self):
        ac = _split_ac(rated_kw=1.2, cool_rate=2.5, min_on_min=10.0, min_off_min=10.0)
        # First 12 steps (1 h): negative tariff (-0.15 $/kWh).
        # Next 24 steps (6 h): extreme spike (2.00 $/kWh) on a hot 34 C afternoon.
        prices = [-0.15] * 12 + [2.00] * 24
        plan = solve_economic_mpc(
            MpcRequest(
                actuators=(ac,),
                t_air_c=23.8,
                t_mass_c=23.8,
                t_low_c=20.5,
                t_high_c=24.5,
                outdoor_c=34.0,
                prices_per_kwh=prices,
                step_minutes=DEFAULT_STEP_MINUTES,
                comfort_warm_per_k_h=0.60,
                comfort_cold_per_k_h=0.40,
                c_switch=0.03,
            )
        )
        first_hour = plan.steps[:12]
        # Negative tariff drives proactive sensible cooling + latent drying across the pre-spike window.
        comp_steps = [s for s in first_hour if s.mode in (MODE_COOL, MODE_DRY)]
        cool_steps = [s for s in first_hour if s.mode == MODE_COOL]
        assert len(comp_steps) >= 8, "Negative tariff should drive proactive pre-cooling/drying"
        assert len(cool_steps) >= 1
        # Thermal mass should be noticeably cooler at the end of the negative-price window.
        assert first_hour[-1].t_air_c < 22.5
        assert first_hour[-1].t_mass_c < 23.8
        assert any(s.energy_cost < 0.0 for s in first_hour)

    def test_dwell_constraints_and_switch_penalty_prevent_short_cycling(self):
        # Grossly oversized AC: 2.5 kW × 4.0 K/h/kW = 10 K/h cooling!
        oversized_ac = _split_ac(
            actuator_id="big_ac",
            rated_kw=2.5,
            cool_rate=4.0,
            heat_rate=None,
            min_on_min=15.0,
            min_off_min=15.0,
        )
        plan = solve_economic_mpc(
            MpcRequest(
                actuators=(oversized_ac,),
                t_air_c=25.0,
                t_mass_c=25.0,
                t_low_c=20.0,
                t_high_c=24.5,
                outdoor_c=35.0,
                prices_per_kwh=[0.20] * 36,
                c_switch=0.05,
                initial_mode=MODE_COOL,
                initial_actuator_id="big_ac",
                initial_dwell_min=5.0,  # already ran 5 min; must stay on >= 10 more min
            )
        )
        # First two 5-min steps must stay ON to satisfy min_on_min=15.
        assert plan.steps[0].mode == MODE_COOL
        assert plan.steps[1].mode == MODE_COOL

        # Verify every contiguous compressor run and off gap respects min_on_min / min_off_min.
        runs: list[tuple[bool, float]] = []
        cur_on = True
        cur_dur = 5.0  # initial dwell already elapsed
        for step in plan.steps:
            is_on = step.mode in (MODE_COOL, MODE_DRY)
            if is_on == cur_on:
                cur_dur += step.duration_min
            else:
                runs.append((cur_on, cur_dur))
                cur_on = is_on
                cur_dur = step.duration_min
        runs.append((cur_on, cur_dur))
        for idx, (is_on, dur) in enumerate(runs[:-1]):
            if is_on:
                assert dur >= 15.0 - 1e-9, f"Run {idx} violated min_on_min: {dur} min"
            else:
                assert dur >= 15.0 - 1e-9, f"Gap {idx} violated min_off_min: {dur} min"

    def test_cop_arbitrage_chooses_cheaper_heat_source(self):
        ac_with_heat = _split_ac(rated_kw=1.0, cool_rate=2.5, heat_rate=3.2, min_on_min=5.0, min_off_min=5.0)
        heater = _resistive_heater(rated_kw=1.5, rate=1.0)

        # Case 1: Mild winter evening (10 C outdoors) — AC COP ~3.2 beats resistive heater (1.0).
        plan_ac = solve_economic_mpc(
            MpcRequest(
                actuators=(ac_with_heat, heater),
                t_air_c=18.5,
                t_mass_c=18.5,
                t_low_c=21.0,
                t_high_c=24.0,
                outdoor_c=10.0,
                prices_per_kwh=[0.30] * 12,
                step_minutes=[15.0] * 12,
                c_switch=0.01,
            )
        )
        heat_modes_ac = [s for s in plan_ac.steps if s.mode == MODE_HEAT]
        assert heat_modes_ac
        assert all(s.actuator_id == "main_ac" for s in heat_modes_ac)

        # Case 2: Extreme cold where AC COP collapses to 0.25 (0.8 K/h/kW < resistive 1.0 K/h/kW).
        plan_res = solve_economic_mpc(
            MpcRequest(
                actuators=(ac_with_heat, heater),
                t_air_c=18.5,
                t_mass_c=18.5,
                t_low_c=21.0,
                t_high_c=24.0,
                outdoor_c=-10.0,
                prices_per_kwh=[0.30] * 12,
                step_minutes=[15.0] * 12,
                c_switch=0.03,
                ac_heat_cop_fn=lambda out_c: 0.25 if out_c < 0.0 else 1.0,
            )
        )
        heat_modes_res = [s for s in plan_res.steps if s.mode == MODE_HEAT]
        assert heat_modes_res
        assert all(s.actuator_id == "plug_heater" for s in heat_modes_res)

        # Case 3: Cool-only AC (no heat mode) falls back to resistive heater.
        cool_only = _split_ac(rated_kw=1.0, cool_rate=2.5, heat_rate=None)
        plan_fallback = solve_economic_mpc(
            MpcRequest(
                actuators=(cool_only, heater),
                t_air_c=18.5,
                t_mass_c=18.5,
                t_low_c=21.0,
                t_high_c=24.0,
                outdoor_c=8.0,
                prices_per_kwh=[0.30] * 12,
                step_minutes=[15.0] * 12,
            )
        )
        heat_modes_fb = [s for s in plan_fallback.steps if s.mode == MODE_HEAT]
        assert heat_modes_fb
        assert all(s.actuator_id == "plug_heater" for s in heat_modes_fb)

    def test_sleep_profile_suppresses_starts_caps_fan_and_pauses_post_cool_fan(self):
        ac = _split_ac(rated_kw=1.5, cool_rate=3.0, heat_rate=None, min_on_min=10.0, min_off_min=10.0)
        sleep_off = SleepProfile(enabled=False)
        sleep_on = SleepProfile(
            enabled=True,
            start_h=22.0,
            end_h=7.0,
            start_penalty_mult=8.0,
            fan_cap_error_k=1.5,
            post_cool_fan_pause_min=30.0,
            noise_cost_per_rank_h=0.02,
        )
        common = dict(
            actuators=(ac,),
            t_air_c=24.6,
            t_mass_c=24.6,
            t_low_c=21.5,
            t_high_c=24.5,
            outdoor_c=28.0,
            prices_per_kwh=[0.25] * 36,
            c_switch=0.05,
            start_hour=23.0,
        )
        plan_day = solve_economic_mpc(MpcRequest(**common, sleep_profile=sleep_off))
        plan_night = solve_economic_mpc(MpcRequest(**common, sleep_profile=sleep_on))
        assert plan_night.compressor_starts <= plan_day.compressor_starts

        # Post-cool wet-coil re-evaporation pause: cooling stopped 5 min ago during sleep -> no fan_only for 25 min.
        plan_post_cool = solve_economic_mpc(
            MpcRequest(
                actuators=(ac,),
                t_air_c=23.8,
                t_mass_c=23.8,
                t_low_c=21.5,
                t_high_c=24.0,
                outdoor_c=26.0,
                humidity_pct=68.0,
                prices_per_kwh=[0.30] * 12,
                step_minutes=[5.0] * 12,
                start_hour=23.5,
                initial_mode="idle",
                initial_post_cool_min=5.0,
                sleep_profile=sleep_on,
            )
        )
        for step in plan_post_cool.steps[:5]:  # offsets 0, 5, 10, 15, 20 min -> post_cool < 30 min
            assert step.mode != MODE_FAN_ONLY, f"Expected wet-coil fan pause at {step.offset_min} min"

        # When sleep fan runs with small temperature error (< 1.5 K), fan speed cap must be "low".
        plan_fan_cap = solve_economic_mpc(
            MpcRequest(
                actuators=(
                    Actuator(
                        actuator_id="fan",
                        entity_id="switch.fan",
                        modes=frozenset({MODE_FAN_ONLY}),
                        noise_rank=1,
                    ),
                ),
                t_air_c=24.3,
                t_mass_c=24.3,
                t_low_c=22.0,
                t_high_c=24.2,
                outdoor_c=27.0,
                prices_per_kwh=[0.30] * 6,
                step_minutes=[5.0] * 6,
                start_hour=1.0,
                comfort_warm_per_k_h=1.0,
                sleep_profile=SleepProfile(enabled=True, fan_cap_error_k=1.5, post_cool_fan_pause_min=0.0),
            )
        )
        fan_steps = [s for s in plan_fan_cap.steps if s.mode == MODE_FAN_ONLY]
        assert fan_steps
        assert all(s.fan_speed_cap == "low" for s in fan_steps)

    def test_portable_ac_exhaust_infiltration_adds_heat_gain(self):
        split = _split_ac(actuator_id="split", rated_kw=1.0, cool_rate=2.0, heat_rate=None, k_exh=0.0)
        portable = _split_ac(actuator_id="portable", rated_kw=1.0, cool_rate=2.0, heat_rate=None, k_exh=0.15)
        common = dict(
            t_air_c=25.0,
            t_mass_c=25.0,
            t_low_c=20.0,
            t_high_c=23.0,
            outdoor_c=38.0,
            prices_per_kwh=[0.10] * 6,
            step_minutes=[10.0] * 6,
            comfort_warm_per_k_h=2.0,
        )
        p_split = solve_economic_mpc(MpcRequest(actuators=(split,), **common))
        p_portable = solve_economic_mpc(MpcRequest(actuators=(portable,), **common))
        # Single-hose exhaust draws hot 38 C outdoor air in, so room stays warmer than split AC.
        assert p_portable.steps[-1].t_air_c > p_split.steps[-1].t_air_c

    def test_contaminated_air_blocks_free_cool_and_penalises_exhaust(self):
        portable = _split_ac(actuator_id="portable", rated_kw=1.0, cool_rate=2.0, heat_rate=None, k_exh=0.45)
        split = _split_ac(actuator_id="split", rated_kw=1.0, cool_rate=2.0, heat_rate=None, k_exh=0.0)
        window = Actuator(
            actuator_id="window",
            entity_id="cover.window",
            modes=frozenset({MODE_FREE_COOL}),
        )
        free_cool_common = dict(
            actuators=(portable, window),
            t_air_c=26.0,
            t_mass_c=26.0,
            t_low_c=21.0,
            t_high_c=24.0,
            outdoor_c=18.0,
            prices_per_kwh=[0.30] * 6,
            step_minutes=[10.0] * 6,
            comfort_warm_per_k_h=1.0,
        )
        clean_plan = solve_economic_mpc(MpcRequest(outdoor_pm25=5.0, **free_cool_common))
        smoky_plan = solve_economic_mpc(MpcRequest(outdoor_pm25=180.0, **free_cool_common))
        assert any(s.mode == MODE_FREE_COOL for s in clean_plan.steps)
        assert not any(s.mode == MODE_FREE_COOL for s in smoky_plan.steps)

        smoke_common = dict(
            t_air_c=25.6,
            t_mass_c=25.6,
            t_low_c=21.0,
            t_high_c=24.0,
            outdoor_c=26.0,
            prices_per_kwh=[0.30] * 6,
            step_minutes=[10.0] * 6,
            comfort_warm_per_k_h=1.0,
            outdoor_pm25=180.0,
        )
        smoke_portable = solve_economic_mpc(MpcRequest(actuators=(portable,), **smoke_common))
        smoke_split = solve_economic_mpc(MpcRequest(actuators=(split,), **smoke_common))
        assert smoke_portable.total_cost > smoke_split.total_cost
