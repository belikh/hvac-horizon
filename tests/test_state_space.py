"""Tests for the 2R2C thermal-moisture-disturbance state-space model and occupancy hazard model."""

from __future__ import annotations

import datetime
import json
import math
import random

import pytest

from custom_components.hvac_horizon.room_model.occupancy import (
    OccupancyHazardModel,
    OccupancyObservation,
    infer_occupied,
)
from custom_components.hvac_horizon.room_model.state_space import (
    FitPriors,
    KalmanObserver,
    Observation,
    RoomState,
    StateSpaceParams,
    StepInput,
    ThermalRLS,
    _co2_excess_regressor,
    co2_excess_series,
    dew_point_c,
    fit_state_space_pem,
    humidity_ratio_g_per_kg,
    _propagate_step,
    propagate_trajectory,
    _relative_humidity_pct,
    _saturation_vapour_pressure_hpa,
    solar_directional_basis,
    _transition_matrix,
)


def _quantise(val: float, step: float = 0.1) -> float:
    return round(val / step) * step


def _simulate_dataset(
    true_params: StateSpaceParams,
    hours: int = 72,
    dt_min: float = 5.0,
    seed: int = 42,
    quantise_temp: bool = True,
    quantise_w: bool = False,
    with_solar: bool = True,
    with_co2: bool = True,
    with_portable_ac: bool = True,
    outdoor_base: float = 29.0,
    outdoor_amp: float = 6.0,
    include_window_open: bool = False,
) -> list[Observation]:
    """Generate a realistic synthetic 5-min sensor trace from true 2R2C dynamics."""
    rng = random.Random(seed)
    dt_h = dt_min / 60.0
    n_steps = int(hours * 60 / dt_min)
    state = RoomState(t_air_c=25.0, t_mass_c=25.2, w_g_per_kg=11.0, g_d_k_per_h=0.0)
    obs: list[Observation] = []

    for i in range(n_steps):
        t_h = i * dt_h
        hour_of_day = t_h % 24.0
        t_out = outdoor_base + outdoor_amp * math.sin(2.0 * math.pi * (hour_of_day - 9.0) / 24.0)
        w_out = 13.5 + 2.0 * math.cos(2.0 * math.pi * (hour_of_day - 6.0) / 24.0)

        # Brisbane-like clear-sky solar basis (lat -27.47, lon 153.02)
        if with_solar:
            utc_hour = (hour_of_day - 10.0) % 24.0
            i_east, i_north, i_west = solar_directional_basis(
                lat_deg=-27.47,
                lon_deg=153.02,
                utc_hour=utc_hour,
                day_of_year=15 + int(t_h // 24.0),
            )
        else:
            i_east = i_north = i_west = 0.0

        # Occupancy CO2 excess (evening & morning occupancy bursts)
        if with_co2:
            if 18.0 <= hour_of_day <= 23.0 or 6.5 <= hour_of_day <= 8.5:
                co2_excess = 650.0 + 180.0 * math.sin(t_h * 1.1)
            else:
                co2_excess = 40.0
        else:
            co2_excess = 0.0

        # Rich thermostat / portable-AC duty cycle across varying outdoor temperatures
        window_open = include_window_open and (40.0 <= t_h < 42.0)
        if window_open:
            p_cool = 0.0
        elif with_portable_ac:
            if state.t_air_c > 25.4 and (i % 24) < 12:
                p_cool = 1.0 + 0.25 * ((i // 24) % 2)
            elif 11.0 <= hour_of_day <= 16.0 and state.t_air_c > 24.0 and (i % 18) < 10:
                p_cool = 1.15
            elif 1.0 <= hour_of_day <= 4.0 and (i % 20) < 8:
                # Night-time cooling when T_out is lower gives strong k_exh vs k_ao separation
                p_cool = 1.0
            else:
                p_cool = 0.0
        else:
            p_cool = 0.0

        t_meas = _quantise(state.t_air_c, 0.1) if quantise_temp else state.t_air_c
        w_meas = _quantise(state.w_g_per_kg, 0.1) if quantise_w else state.w_g_per_kg

        obs.append(
            Observation(
                dt_h=dt_h,
                t_air_c=t_meas,
                t_out_c=t_out,
                power_cool_kw=p_cool,
                w_g_per_kg=w_meas,
                w_out_g_per_kg=w_out,
                i_east_w_m2=i_east,
                i_north_w_m2=i_north,
                i_west_w_m2=i_west,
                co2_excess_ppm=co2_excess,
                exh_active=with_portable_ac and p_cool > 0.0,
                window_open=window_open,
            )
        )
        # Mild unmodelled noise to keep it realistic
        state = _propagate_step(state, true_params, obs[-1].to_step_input())
        if window_open:
            # Rapidly pull indoor air toward outdoor when window is open
            state = RoomState(
                t_air_c=state.t_air_c + 0.35 * (t_out - state.t_air_c),
                t_mass_c=state.t_mass_c + 0.05 * (t_out - state.t_mass_c),
                w_g_per_kg=state.w_g_per_kg + 0.25 * (w_out - state.w_g_per_kg),
                g_d_k_per_h=0.0,
            )
        # Tiny zero-mean stochastic drift
        state = RoomState(
            t_air_c=state.t_air_c + rng.gauss(0.0, 0.005),
            t_mass_c=state.t_mass_c,
            w_g_per_kg=max(0.0, state.w_g_per_kg + rng.gauss(0.0, 0.005)),
            g_d_k_per_h=state.g_d_k_per_h,
        )
    return obs


# ---------------------------------------------------------------------------
# Psychrometrics, solar basis, CO2 excess
# ---------------------------------------------------------------------------


def test_psychrometric_round_trip():
    for temp in (16.0, 22.0, 26.5, 32.0):
        for rh in (25.0, 50.0, 75.0, 92.0):
            w = humidity_ratio_g_per_kg(temp, rh)
            rh_back = _relative_humidity_pct(temp, w)
            assert math.isclose(rh_back, rh, abs_tol=1e-6)
            dp = dew_point_c(temp, rh)
            assert dp <= temp + 1e-6
            assert _saturation_vapour_pressure_hpa(dp) == pytest.approx(
                _saturation_vapour_pressure_hpa(temp) * (rh / 100.0), rel=1e-3
            )


def test_solar_directional_basis_southern_hemisphere():
    # Brisbane summer morning (UTC 21:00 = 07:00 AEST) -> strong east irradiance
    i_e, i_n, i_w = solar_directional_basis(-27.47, 153.02, utc_hour=21.0, day_of_year=15)
    assert i_e > 100.0
    assert i_e > i_w
    # Brisbane summer afternoon (UTC 06:00 = 16:00 AEST) -> strong west irradiance
    i_e2, i_n2, i_w2 = solar_directional_basis(-27.47, 153.02, utc_hour=6.0, day_of_year=15)
    assert i_w2 > 100.0
    assert i_w2 > i_e2
    # Night (UTC 14:00 = 00:00 AEST) -> zero
    assert solar_directional_basis(-27.47, 153.02, utc_hour=14.0, day_of_year=15) == (0.0, 0.0, 0.0)


def test_co2_excess_regressor_and_series():
    # Steady 820 ppm -> excess = 400 ppm
    assert _co2_excess_regressor(820.0, 820.0, dt_h=5 / 60.0, tau_h=1.0) == pytest.approx(400.0)
    # Rising 420 -> 520 ppm in 5 min (1200 ppm/h) with tau=1 h -> 100 + 1200 = 1300 ppm
    assert _co2_excess_regressor(520.0, 420.0, dt_h=5 / 60.0, tau_h=1.0) == pytest.approx(1300.0)
    # Series uses central differences
    series = co2_excess_series([420.0, 470.0, 520.0, 520.0], [1 / 12, 1 / 12, 1 / 12, 1 / 12], tau_h=1.0)
    assert series[1] == pytest.approx(50.0 + 600.0, rel=1e-6)
    assert series[3] == pytest.approx(100.0, rel=1e-6)


# ---------------------------------------------------------------------------
# RK4 propagation & bilinear single-hose exhaust physics
# ---------------------------------------------------------------------------


def test_bilinear_portable_ac_exhaust_only_active_when_cooling():
    params = StateSpaceParams(
        k_ao=0.15,
        k_am=0.0,
        k_ma=0.0,
        k_exh=0.50,
        c_cool=0.0,
        g_0=0.0,
        k_w_ao=0.15,
    )
    init = RoomState(t_air_c=24.0, t_mass_c=24.0, w_g_per_kg=10.0)
    # When P_cool == 0, k_exh must NOT act
    idle_step = _propagate_step(
        init, params, StepInput(dt_h=0.5, t_out_c=34.0, power_cool_kw=0.0, w_out_g_per_kg=18.0)
    )
    # When exh_active=True (e.g. P_cool > 0 with c_cool=0), k_exh pulls hot/humid outdoor air in
    exh_step = _propagate_step(
        init, params, StepInput(dt_h=0.5, t_out_c=34.0, power_cool_kw=0.0, exh_active=True, w_out_g_per_kg=18.0)
    )
    expected_idle_t = 34.0 - 10.0 * math.exp(-0.15 * 0.5)
    expected_exh_t = 34.0 - 10.0 * math.exp(-(0.15 + 0.50) * 0.5)
    assert idle_step.t_air_c == pytest.approx(expected_idle_t, abs=1e-5)
    assert exh_step.t_air_c == pytest.approx(expected_exh_t, abs=1e-5)
    assert exh_step.w_g_per_kg > idle_step.w_g_per_kg


def test_transition_matrix_matches_finite_difference():
    params = StateSpaceParams(k_ao=0.2, k_am=0.9, k_ma=0.25, k_exh=0.4, k_w_ao=0.2, tau_d_h=1.5)
    inp = StepInput(dt_h=5 / 60.0, t_out_c=32.0, power_cool_kw=1.0, w_out_g_per_kg=15.0)
    f = _transition_matrix(params, inp)
    base = RoomState(24.0, 25.0, 11.0, 0.3)
    y0 = _propagate_step(base, params, inp).as_vector()
    eps = 1e-5
    for col in range(4):
        v = base.as_vector()
        v[col] += eps
        y1 = _propagate_step(RoomState.from_vector(v), params, inp).as_vector()
        for row in range(4):
            fd = (y1[row] - y0[row]) / eps
            assert f[row][col] == pytest.approx(fd, abs=1e-5)


# ---------------------------------------------------------------------------
# Multi-step PEM identification on 0.1 °C quantised data
# ---------------------------------------------------------------------------


def test_pem_achieves_low_30min_mae_on_quantised_trace():
    true_params = StateSpaceParams(
        k_ao=0.18,
        k_am=0.90,
        k_ma=0.22,
        k_exh=0.35,
        c_cool=3.2,
        g_0=0.12,
        s_east=0.80,
        s_north=0.45,
        s_west=1.10,
        solar_mass_split=0.30,
        c_co2=0.35,
        k_w_ao=0.18,
        c_w_cool=1.6,
        c_w_co2=0.4,
        g_w_0=0.05,
    )
    data = _simulate_dataset(true_params, hours=72, seed=101, quantise_temp=True, include_window_open=True)
    # Split into train (first 48 h) and held-out validation (last 24 h)
    split = int(48 * 12)
    train, val = data[:split], data[split:]

    result = fit_state_space_pem(train, priors=FitPriors())
    assert result.mae_30_c is not None
    assert result.mae_30_c < 0.15, f"train 30-min MAE too high: {result.mae_30_c:.3f}"

    # Verify held-out 30-min open-loop prediction MAE < 0.15 °C (with KalmanObserver state init)
    obs = KalmanObserver(
        result.params,
        initial_state=RoomState(val[0].t_air_c, val[0].t_air_c, val[0].w_g_per_kg or 10.0, 0.0),
    )
    est_states = [obs.state]
    for i in range(len(val) - 1):
        obs.step(val[i].to_step_input(), val[i + 1].t_air_c, val[i + 1].w_g_per_kg)
        est_states.append(obs.state)

    errs_30: list[float] = []
    for s in range(6, len(val) - 7, 3):
        if any(val[s + k].window_open for k in range(6)):
            continue
        traj = propagate_trajectory(est_states[s], result.params, [val[s + k].to_step_input() for k in range(6)])
        errs_30.append(abs(traj[-1].t_air_c - val[s + 6].t_air_c))
    val_mae_30 = sum(errs_30) / len(errs_30)
    assert val_mae_30 < 0.15, f"validation 30-min MAE too high: {val_mae_30:.3f}"

    # Serialisation round-trip for PEM result and params
    raw = json.dumps(result.to_dict())
    restored = result.from_dict(json.loads(raw))
    assert restored.params == result.params
    assert restored.mae_30_c == result.mae_30_c


def test_pem_distinguishes_portable_ac_k_exh_from_envelope_k_ao():
    true_params = StateSpaceParams(
        k_ao=0.14,
        k_am=0.80,
        k_ma=0.20,
        k_exh=0.55,
        c_cool=3.6,
        g_0=0.08,
        s_east=0.0,
        s_north=0.0,
        s_west=0.0,
        c_co2=0.0,
    )
    data = _simulate_dataset(
        true_params,
        hours=84,
        seed=202,
        quantise_temp=True,
        with_solar=False,
        with_co2=False,
        outdoor_base=30.0,
        outdoor_amp=7.0,
    )
    # Use light priors far from true k_exh so recovery must come from the data itself
    priors = FitPriors(
        means=StateSpaceParams(k_ao=0.20, k_exh=0.0, c_cool=2.5, k_am=0.80, k_ma=0.20, g_0=0.0),
        weights={"k_ao": 0.005, "k_exh": 0.005, "c_cool": 0.005, "k_am": 0.01, "k_ma": 0.01, "g_0": 0.005},
    )
    result = fit_state_space_pem(data, priors=priors)
    p = result.params
    assert p.k_exh > 0.30, f"expected clear single-hose k_exh recovery, got {p.k_exh:.3f}"
    assert p.k_exh > p.k_ao * 1.8, f"expected k_exh ({p.k_exh:.3f}) clearly separated from k_ao ({p.k_ao:.3f})"
    assert abs(p.k_ao - true_params.k_ao) < 0.09, f"k_ao error too large: {p.k_ao:.3f} vs {true_params.k_ao:.3f}"
    assert abs(p.k_exh - true_params.k_exh) < 0.18, f"k_exh error too large: {p.k_exh:.3f} vs {true_params.k_exh:.3f}"
    assert result.mae_30_c is not None and result.mae_30_c < 0.15


# ---------------------------------------------------------------------------
# Kalman observer filtering & disturbance tracking
# ---------------------------------------------------------------------------


def test_kalman_observer_tracks_disturbance_step_within_3_ticks():
    params = StateSpaceParams(k_ao=0.15, k_am=0.80, k_ma=0.20, c_cool=3.0, g_0=0.10, tau_d_h=1.5)
    init = RoomState(t_air_c=24.0, t_mass_c=24.0, w_g_per_kg=10.5, g_d_k_per_h=0.0)
    observer = KalmanObserver(params, initial_state=init)
    truth = init
    inp = StepInput(dt_h=5.0 / 60.0, t_out_c=26.0, power_cool_kw=0.0, w_out_g_per_kg=10.5)

    # Settle cleanly for 12 ticks with zero disturbance
    for _ in range(12):
        truth = _propagate_step(truth, params, inp)
        est = observer.step(inp, truth.t_air_c, truth.w_g_per_kg)
    assert abs(est.g_d_k_per_h) < 0.05

    # Inject a sudden unmodelled +1.0 K/h heat load (e.g. guests / cooking / oven)
    truth_with_load = RoomState(truth.t_air_c, truth.t_mass_c, truth.w_g_per_kg, 0.0)
    step_params = StateSpaceParams(k_ao=0.15, k_am=0.80, k_ma=0.20, c_cool=3.0, g_0=1.10, tau_d_h=1.5)
    tracked_g_d: list[float] = []
    for _ in range(3):
        truth_with_load = _propagate_step(truth_with_load, step_params, inp)
        est = observer.step(inp, _quantise(truth_with_load.t_air_c, 0.1), truth_with_load.w_g_per_kg)
        tracked_g_d.append(est.g_d_k_per_h)

    assert tracked_g_d[-1] >= 0.75, f"expected g_d to track +1.0 K/h within 3 ticks, got {tracked_g_d}"
    assert tracked_g_d[-1] <= 1.35, f"expected g_d not to overshoot wildly, got {tracked_g_d}"

    # Round-trip serialisation
    restored = KalmanObserver.from_dict(json.loads(json.dumps(observer.to_dict())))
    assert restored.state.g_d_k_per_h == pytest.approx(observer.state.g_d_k_per_h)
    assert restored.state.t_air_c == pytest.approx(observer.state.t_air_c)


def test_kalman_observer_filters_quantisation_noise():
    params = StateSpaceParams(k_ao=0.15, k_am=0.80, k_ma=0.20, c_cool=3.0, g_0=0.10)
    init = RoomState(t_air_c=24.02, t_mass_c=24.02, w_g_per_kg=10.5, g_d_k_per_h=0.0)
    observer = KalmanObserver(params, initial_state=init, q_gd_per_h=1.5)
    truth = init
    inp = StepInput(dt_h=5.0 / 60.0, t_out_c=25.0, power_cool_kw=0.0)

    raw_sq = 0.0
    est_sq = 0.0
    steps = 120
    for i in range(steps):
        truth = _propagate_step(truth, params, inp)
        meas = _quantise(truth.t_air_c, 0.1)
        est = observer.step(inp, meas)
        if i >= 12:
            raw_sq += (meas - truth.t_air_c) ** 2
            est_sq += (est.t_air_c - truth.t_air_c) ** 2
    n = steps - 12
    raw_rmse = math.sqrt(raw_sq / n)
    est_rmse = math.sqrt(est_sq / n)
    assert est_rmse < raw_rmse, f"observer should reduce quantisation RMSE: {est_rmse:.4f} vs {raw_rmse:.4f}"


# ---------------------------------------------------------------------------
# Forgetting-factor RLS online seasonal adaptation
# ---------------------------------------------------------------------------


def test_rls_adapts_to_seasonal_envelope_shift_and_round_trips():
    base = StateSpaceParams(k_ao=0.12, k_am=0.80, k_ma=0.20, k_exh=0.0, c_cool=3.0, g_0=0.05)
    rls = ThermalRLS(base, forgetting_factor=0.995, initial_variance=0.4)

    # New season has double the envelope loss (k_ao = 0.28)
    shifted = StateSpaceParams(k_ao=0.28, k_am=0.80, k_ma=0.20, k_exh=0.0, c_cool=3.0, g_0=0.05)
    data = _simulate_dataset(shifted, hours=60, seed=303, quantise_temp=True, with_solar=False, with_co2=False)
    for start in range(0, len(data) - 7, 2):
        rls.update_window(data, start, start + 6)

    assert rls.params.k_ao > 0.20, f"expected RLS to adapt k_ao upward toward 0.28, got {rls.params.k_ao:.3f}"
    assert rls.updates > 100

    restored = ThermalRLS.from_dict(json.loads(json.dumps(rls.to_dict())))
    assert restored.updates == rls.updates
    assert restored.params.k_ao == pytest.approx(rls.params.k_ao)


# ---------------------------------------------------------------------------
# Tier 3 Occupancy Hazard Model
# ---------------------------------------------------------------------------


def test_occupancy_hazard_predicts_typical_weekday_arrival_and_round_trips():
    model = OccupancyHazardModel(step_min=15.0)
    # Generate 4 weeks of history (tz UTC+10 Brisbane):
    # - Weekdays (Mon-Fri): leave at 08:30, return at 17:30
    # - Weekends (Sat-Sun): home all day
    tz_offset_min = 600
    tz = datetime.timezone(datetime.timedelta(minutes=tz_offset_min))
    start_dt = datetime.datetime(2026, 11, 2, 0, 0, tzinfo=tz)  # Monday
    observations: list[OccupancyObservation] = []
    step_s = 15 * 60
    for day in range(28):
        dt_day = start_dt + datetime.timedelta(days=day)
        is_weekend = dt_day.weekday() >= 5
        for slot in range(96):  # 96 * 15 min = 24 h
            hour = (slot * 15) / 60.0
            occ = True if is_weekend else not (8.5 <= hour < 17.5)
            observations.append(
                OccupancyObservation(ts_epoch_s=dt_day.timestamp() + slot * step_s, occupied=occ)
            )

    added = model.fit_history(observations, tz_offset_min=tz_offset_min)
    assert added > 2000

    # At Monday 16:00, away for 7.5 h (450 min):
    # - P(home in 15 min, i.e. 16:15) should be low
    # - P(home in 120 min, i.e. 18:00) should be high
    p_15 = model.predict_home_probability(weekday=0, hour=16, current_away_duration_min=450.0, horizon_min=15.0)
    p_120 = model.predict_home_probability(weekday=0, hour=16, current_away_duration_min=450.0, horizon_min=120.0)
    assert p_15 < 0.25, f"expected low probability at 16:15, got {p_15:.3f}"
    assert p_120 > 0.75, f"expected high probability at 18:00, got {p_120:.3f}"

    # Expected arrival minutes from Monday 16:00 should be close to 90 min (17:30)
    exp_arr = model.expected_arrival_minutes(weekday=0, hour=16, current_away_duration_min=450.0)
    assert exp_arr is not None
    assert 60.0 <= exp_arr <= 150.0, f"expected arrival ~90 min from 16:00, got {exp_arr:.1f}"

    # Likely (median) arrival minutes should also cluster near 90 min
    med_arr = model.likely_arrival_minutes(
        weekday=0, hour=16, current_away_duration_min=450.0, probability_threshold=0.5
    )
    assert med_arr is not None
    assert 60.0 <= med_arr <= 150.0

    # Already home -> 0.0 min
    assert model.expected_arrival_minutes(weekday=0, hour=19, current_away_duration_min=None) == 0.0

    # Round-trip JSON serialisation preserves exact predictions
    raw = json.dumps(model.to_dict())
    restored = OccupancyHazardModel.from_dict(json.loads(raw))
    assert restored.total_transitions == model.total_transitions
    assert restored.predict_home_probability(0, 16, 450.0, 120.0) == pytest.approx(p_120)
    assert restored.expected_arrival_minutes(0, 16, 450.0) == pytest.approx(exp_arr)


def test_infer_occupied_fuses_signals():
    assert infer_occupied() is None
    assert infer_occupied(motion=False, co2_excess_ppm=30.0) is False
    assert infer_occupied(motion=False, co2_excess_ppm=250.0) is True
    assert infer_occupied(presence=True, motion=False) is True
    assert infer_occupied(presence=False, motion=True) is True
