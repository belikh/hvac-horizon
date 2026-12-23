"""Receding-horizon Economic MPC using forward lattice / beam-pruned DP.

Solves a 36-step multi-resolution horizon (12 × 5-min + 24 × 15-min = 7 h) over exact
continuous states ``(t_air_c, t_mass_c, humidity_w, cost)`` kept inside Pareto-dominant
buckets keyed by ``(t_air_bucket, action_idx, dwell_bucket)``. Zero quantisation erasure.

Pure Python with zero Home Assistant or third-party dependencies.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from .actuators import (
    MODE_COOL,
    MODE_DRY,
    MODE_FAN_ONLY,
    MODE_FREE_COOL,
    MODE_HEAT,
    MOD_SUBTICK_PWM,
    Actuator,
)

# 12 × 5-min (1 h fine control) + 24 × 15-min (6 h lookahead) = 7 h horizon.
DEFAULT_STEP_MINUTES: tuple[float, ...] = tuple([5.0] * 12 + [15.0] * 24)
MODE_IDLE = "idle"
_EPS = 1e-9
_STD_PRESSURE_HPA = 1013.25
_W_TO_HPA = _STD_PRESSURE_HPA / 621.97


@dataclass(frozen=True)
class SleepProfile:
    """Acoustic and comfort adjustments during quiet/sleep hours."""

    enabled: bool = False
    start_h: float = 22.0
    end_h: float = 7.0
    start_penalty_mult: float = 4.0
    fan_cap_error_k: float = 1.5
    post_cool_fan_pause_min: float = 30.0
    noise_cost_per_rank_h: float = 0.0


@dataclass(frozen=True)
class MpcRequest:
    """Input problem specification for one Economic MPC solve."""

    actuators: Sequence[Actuator]
    t_air_c: float
    t_mass_c: float | None = None
    humidity_pct: float = 50.0
    humidity_w: float | None = None
    t_low_c: float = 21.0
    t_high_c: float = 24.5
    outdoor_c: Sequence[float] | float = 28.0
    outdoor_humidity_pct: Sequence[float] | float = 50.0
    prices_per_kwh: Sequence[float] = ()
    step_minutes: Sequence[float] = DEFAULT_STEP_MINUTES
    occupancy_weights: Sequence[float] | float = 1.0
    solar_gain_k_per_h: Sequence[float] | float = 0.0
    disturbance_k_per_h: Sequence[float] | float = 0.0
    k_ao: float = 0.08
    k_am: float = 0.35
    k_ma: float = 0.12
    k_w: float = 0.15
    c_switch: float = 0.03
    comfort_warm_per_k_h: float = 0.40
    comfort_cold_per_k_h: float = 0.40
    initial_actuator_id: str | None = None
    initial_mode: str = MODE_IDLE
    initial_dwell_min: float = 1e6
    initial_post_cool_min: float = 1e6
    start_hour: float = 12.0
    sleep_profile: SleepProfile = field(default_factory=SleepProfile)
    ac_heat_cop_fn: Callable[[float], float] | None = None
    free_cool_blocked: bool = False
    outdoor_pm25: float | None = None
    pm25_limit: float = 25.0
    pm25_infiltration_cost_per_ug_h: float = 0.01
    free_cool_min_delta_c: float = 1.5
    free_cool_k_per_h: float = 0.8
    dry_latent_g_per_kg_h: float = 2.0
    dry_sensible_k_per_h_per_kw: float = 0.6
    fan_air_speed_cool_k: float = 0.8
    beam_width: int = 64
    t_bucket_c: float = 0.1
    max_pareto_per_bucket: int = 2
    terminal_mass_weight: float = 0.0


@dataclass(frozen=True)
class MpcStep:
    """One scheduled step in the receding-horizon plan."""

    index: int
    offset_min: float
    duration_min: float
    actuator_id: str | None
    entity_id: str | None
    mode: str
    power_kw: float
    price_per_kwh: float
    energy_cost: float
    comfort_cost: float
    switch_cost: float
    total_cost: float
    t_air_c: float
    t_mass_c: float
    humidity_w: float
    fan_speed_cap: str | None = None


@dataclass(frozen=True)
class MpcPlan:
    """Result returned by ``solve_economic_mpc``."""

    steps: tuple[MpcStep, ...]
    total_cost: float
    total_energy_cost: float
    total_comfort_cost: float
    total_switch_cost: float
    compressor_starts: int
    solve_ms: float
    expanded_states: int


@dataclass(frozen=True)
class _CandidateAction:
    idx: int
    actuator_id: str | None
    entity_id: str | None
    mode: str
    power_kw: float
    rate_k_per_h: float
    is_ac_heat: bool
    is_compressor: bool
    is_free_cool: bool
    is_fan_only: bool
    is_cool: bool
    k_exh: float
    min_on_min: float
    min_off_min: float
    noise_rank: int
    air_speed_cool_k: float
    w_rate_g_per_kg_h: float


def _sat_vapour_hpa(temp_c: float) -> float:
    return 6.112 * math.exp(17.62 * temp_c / (243.12 + max(-40.0, min(60.0, temp_c))))


def _humidity_ratio_g_kg(temp_c: float, rh_pct: float) -> float:
    rh = max(1.0, min(100.0, rh_pct))
    pv = (rh / 100.0) * _sat_vapour_hpa(temp_c)
    denom = max(1.0, _STD_PRESSURE_HPA - pv)
    return 621.97 * pv / denom


def _vapour_pressure_from_w(w_g_kg: float) -> float:
    w = max(0.0, w_g_kg)
    return w * _STD_PRESSURE_HPA / (621.97 + w)


def _is_sleep_hour(hour_of_day: float, profile: SleepProfile) -> bool:
    if not profile.enabled:
        return False
    h = hour_of_day % 24.0
    if profile.start_h <= profile.end_h:
        return profile.start_h <= h < profile.end_h
    return h >= profile.start_h or h < profile.end_h


def _expand_series(value: Sequence[float] | float, length: int, default: float = 0.0) -> list[float]:
    if isinstance(value, (int, float)):
        return [float(value)] * length
    items = list(value)
    if not items:
        return [default] * length
    if len(items) >= length:
        return [float(items[i]) for i in range(length)]
    last = float(items[-1])
    return [float(items[i]) if i < len(items) else last for i in range(length)]


def _linear_2r2c_step(
    k_ao_eff: float,
    k_am: float,
    k_ma: float,
    r_a: float,
    dt_h: float,
    substeps: int,
) -> tuple[float, float, float, float, float, float]:
    """Compute exact affine step map ``[ta', tm'] = A * [ta, tm] + b`` via RK4 on the basis."""
    h = dt_h / substeps
    h2 = 0.5 * h
    h6 = h / 6.0
    k_sum = k_ao_eff + k_am

    def propagate(ta: float, tm: float, ra: float) -> tuple[float, float]:
        for _ in range(substeps):
            k1a = -k_sum * ta + k_am * tm + ra
            k1m = k_ma * (ta - tm)
            t2a = ta + h2 * k1a
            t2m = tm + h2 * k1m
            k2a = -k_sum * t2a + k_am * t2m + ra
            k2m = k_ma * (t2a - t2m)
            t3a = ta + h2 * k2a
            t3m = tm + h2 * k2m
            k3a = -k_sum * t3a + k_am * t3m + ra
            k3m = k_ma * (t3a - t3m)
            t4a = ta + h * k3a
            t4m = tm + h * k3m
            k4a = -k_sum * t4a + k_am * t4m + ra
            k4m = k_ma * (t4a - t4m)
            ta += h6 * (k1a + 2.0 * k2a + 2.0 * k3a + k4a)
            tm += h6 * (k1m + 2.0 * k2m + 2.0 * k3m + k4m)
        return ta, tm

    a11, a21 = propagate(1.0, 0.0, 0.0)
    a12, a22 = propagate(0.0, 1.0, 0.0)
    b1, b2 = propagate(0.0, 0.0, r_a)
    return a11, a12, b1, a21, a22, b2


def _build_actions(req: MpcRequest) -> list[_CandidateAction]:
    actions: list[_CandidateAction] = [
        _CandidateAction(
            idx=0,
            actuator_id=None,
            entity_id=None,
            mode=MODE_IDLE,
            power_kw=0.0,
            rate_k_per_h=0.0,
            is_ac_heat=False,
            is_compressor=False,
            is_free_cool=False,
            is_fan_only=False,
            is_cool=False,
            k_exh=0.0,
            min_on_min=0.0,
            min_off_min=0.0,
            noise_rank=0,
            air_speed_cool_k=0.0,
            w_rate_g_per_kg_h=0.0,
        )
    ]
    for act in req.actuators:
        if MODE_COOL in act.modes and act.rated_kw > 0.0:
            rate = act.rate_for_mode(MODE_COOL) or 2.0
            actions.append(
                _CandidateAction(
                    idx=len(actions),
                    actuator_id=act.actuator_id,
                    entity_id=act.entity_id,
                    mode=MODE_COOL,
                    power_kw=act.rated_kw,
                    rate_k_per_h=-rate * act.rated_kw,
                    is_ac_heat=False,
                    is_compressor=True,
                    is_free_cool=False,
                    is_fan_only=False,
                    is_cool=True,
                    k_exh=act.k_exh,
                    min_on_min=act.min_on_min,
                    min_off_min=act.min_off_min,
                    noise_rank=act.noise_rank,
                    air_speed_cool_k=0.0,
                    w_rate_g_per_kg_h=-0.8 * act.rated_kw,
                )
            )
        if MODE_HEAT in act.modes and act.rated_kw > 0.0:
            rate = act.rate_for_mode(MODE_HEAT) or 1.0
            is_ac_heat = act.has_compressor and act.modulation != MOD_SUBTICK_PWM
            actions.append(
                _CandidateAction(
                    idx=len(actions),
                    actuator_id=act.actuator_id,
                    entity_id=act.entity_id,
                    mode=MODE_HEAT,
                    power_kw=act.rated_kw,
                    rate_k_per_h=rate * act.rated_kw,
                    is_ac_heat=is_ac_heat,
                    is_compressor=is_ac_heat,
                    is_free_cool=False,
                    is_fan_only=False,
                    is_cool=False,
                    k_exh=act.k_exh if is_ac_heat else 0.0,
                    min_on_min=act.min_on_min if is_ac_heat else 0.0,
                    min_off_min=act.min_off_min if is_ac_heat else 0.0,
                    noise_rank=act.noise_rank,
                    air_speed_cool_k=0.0,
                    w_rate_g_per_kg_h=0.0,
                )
            )
        if MODE_DRY in act.modes:
            power_kw = act.rated_kw if act.rated_kw > 0.0 else 0.4
            sensible = act.rate_for_mode(MODE_DRY) or req.dry_sensible_k_per_h_per_kw
            actions.append(
                _CandidateAction(
                    idx=len(actions),
                    actuator_id=act.actuator_id,
                    entity_id=act.entity_id,
                    mode=MODE_DRY,
                    power_kw=power_kw,
                    rate_k_per_h=-sensible * power_kw,
                    is_ac_heat=False,
                    is_compressor=True,
                    is_free_cool=False,
                    is_fan_only=False,
                    is_cool=False,
                    k_exh=act.k_exh,
                    min_on_min=act.min_on_min,
                    min_off_min=act.min_off_min,
                    noise_rank=act.noise_rank,
                    air_speed_cool_k=0.0,
                    w_rate_g_per_kg_h=-req.dry_latent_g_per_kg_h,
                )
            )
        if MODE_FAN_ONLY in act.modes:
            actions.append(
                _CandidateAction(
                    idx=len(actions),
                    actuator_id=act.actuator_id,
                    entity_id=act.entity_id,
                    mode=MODE_FAN_ONLY,
                    power_kw=0.04 if act.rated_kw <= 0.0 else min(0.08, act.rated_kw),
                    rate_k_per_h=0.0,
                    is_ac_heat=False,
                    is_compressor=False,
                    is_free_cool=False,
                    is_fan_only=True,
                    is_cool=False,
                    k_exh=0.0,
                    min_on_min=0.0,
                    min_off_min=0.0,
                    noise_rank=act.noise_rank,
                    air_speed_cool_k=req.fan_air_speed_cool_k,
                    w_rate_g_per_kg_h=0.0,
                )
            )
        if MODE_FREE_COOL in act.modes:
            actions.append(
                _CandidateAction(
                    idx=len(actions),
                    actuator_id=act.actuator_id,
                    entity_id=act.entity_id,
                    mode=MODE_FREE_COOL,
                    power_kw=act.rated_kw,
                    rate_k_per_h=0.0,
                    is_ac_heat=False,
                    is_compressor=False,
                    is_free_cool=True,
                    is_fan_only=False,
                    is_cool=False,
                    k_exh=act.k_exh,
                    min_on_min=0.0,
                    min_off_min=0.0,
                    noise_rank=act.noise_rank,
                    air_speed_cool_k=0.3 if act.rated_kw > 0.0 else 0.0,
                    w_rate_g_per_kg_h=0.0,
                )
            )
    return actions


# Flat node tuple layout for minimal allocation overhead:
# (cost, ta, tm, w, comp_on, comp_off, post_cool, a_idx, parent)
def solve_economic_mpc(req: MpcRequest) -> MpcPlan:
    """Solve receding-horizon Economic MPC and return the optimal ``MpcPlan``."""
    t_start = time.perf_counter()
    if req.t_low_c > req.t_high_c:
        raise ValueError("t_low_c must not exceed t_high_c")
    if req.t_bucket_c <= 0.0:
        raise ValueError("t_bucket_c must be positive")
    if req.beam_width <= 0:
        raise ValueError("beam_width must be positive")

    step_mins = [float(d) for d in req.step_minutes]
    horizon = len(step_mins)
    if horizon == 0:
        return MpcPlan((), 0.0, 0.0, 0.0, 0.0, 0, (time.perf_counter() - t_start) * 1000.0, 0)

    outdoors = _expand_series(req.outdoor_c, horizon, 28.0)
    out_rhs = _expand_series(req.outdoor_humidity_pct, horizon, 50.0)
    prices = _expand_series(req.prices_per_kwh, horizon, 0.25)
    occ_weights = _expand_series(req.occupancy_weights, horizon, 1.0)
    solars = _expand_series(req.solar_gain_k_per_h, horizon, 0.0)
    dists = _expand_series(req.disturbance_k_per_h, horizon, 0.0)
    out_ws = [_humidity_ratio_g_kg(outdoors[i], out_rhs[i]) for i in range(horizon)]

    actions = _build_actions(req)
    max_dwell = max((max(a.min_on_min, a.min_off_min) for a in actions), default=0.0)

    init_idx = 0
    if req.initial_mode != MODE_IDLE:
        for a in actions:
            if a.mode == req.initial_mode and (req.initial_actuator_id is None or a.actuator_id == req.initial_actuator_id):
                init_idx = a.idx
                break
    init_act = actions[init_idx]
    init_w = req.humidity_w if req.humidity_w is not None else _humidity_ratio_g_kg(req.t_air_c, req.humidity_pct)
    init_mass = req.t_mass_c if req.t_mass_c is not None else req.t_air_c

    root = (
        0.0,
        float(req.t_air_c),
        float(init_mass),
        float(init_w),
        req.initial_dwell_min if init_act.is_compressor else 0.0,
        0.0 if init_act.is_compressor else req.initial_dwell_min,
        0.0 if init_act.is_cool else req.initial_post_cool_min,
        init_idx,
        None,
    )

    t_low = req.t_low_c
    t_high = req.t_high_c
    t_mid = 0.5 * (t_low + t_high)
    e_ref_hpa = _vapour_pressure_from_w(_humidity_ratio_g_kg(t_mid, 50.0))

    k_ao = req.k_ao
    k_am = req.k_am
    k_ma = req.k_ma
    k_w = req.k_w
    inv_bucket = 1.0 / req.t_bucket_c
    c_warm = req.comfort_warm_per_k_h
    c_cold = req.comfort_cold_per_k_h
    sleep = req.sleep_profile
    sleep_enabled = sleep.enabled
    sleep_fan_pause = sleep.post_cool_fan_pause_min
    sleep_fan_err = sleep.fan_cap_error_k
    sleep_noise_rate = sleep.noise_cost_per_rank_h
    cop_fn = req.ac_heat_cop_fn
    beam_width = req.beam_width
    max_pareto = max(1, req.max_pareto_per_bucket)
    c_switch_base = req.c_switch
    free_cool_blocked = req.free_cool_blocked or (
        req.outdoor_pm25 is not None and req.outdoor_pm25 >= req.pm25_limit
    )
    pm25_excess = (
        max(0.0, req.outdoor_pm25 - req.pm25_limit)
        if req.outdoor_pm25 is not None
        else 0.0
    )
    pm25_infil_rate = pm25_excess * req.pm25_infiltration_cost_per_ug_h
    free_cool_min_delta = req.free_cool_min_delta_c
    free_cool_k = req.free_cool_k_per_h

    avg_out = sum(outdoors) / horizon
    prefer_cool = avg_out >= t_mid

    # Precompute action attributes as parallel tuples for tight inner-loop lookup.
    n_act = len(actions)
    act_is_comp = [a.is_compressor for a in actions]
    act_aid = [a.actuator_id for a in actions]
    act_min_on = [a.min_on_min for a in actions]
    act_min_off = [a.min_off_min for a in actions]
    act_is_free = [a.is_free_cool for a in actions]
    act_is_fan = [a.is_fan_only for a in actions]
    act_is_cool = [a.is_cool for a in actions]
    act_idx_list = list(range(n_act))
    # Precompute same-compressor matrix.
    same_comp_tbl = [
        [
            act_is_comp[p] and act_is_comp[c] and act_aid[p] == act_aid[c]
            for c in act_idx_list
        ]
        for p in act_idx_list
    ]

    frontier = [root]
    expanded = 0
    offset_min = 0.0
    offsets: list[float] = []
    step_sleeping: list[bool] = []
    step_start_pen: list[float] = []
    step_cop_mult: list[float] = []

    for i in range(horizon):
        dt_min = step_mins[i]
        dt_h = dt_min / 60.0
        offsets.append(offset_min)
        hour_now = (req.start_hour + offset_min / 60.0) % 24.0
        sleeping = _is_sleep_hour(hour_now, sleep)
        step_sleeping.append(sleeping)
        start_penalty = c_switch_base * (sleep.start_penalty_mult if sleeping else 1.0)
        step_start_pen.append(start_penalty)

        outdoor = outdoors[i]
        out_w = out_ws[i]
        price = prices[i]
        occ = occ_weights[i]
        g_ext = solars[i] + dists[i]
        cop_mult = cop_fn(outdoor) if cop_fn is not None else 1.0
        step_cop_mult.append(cop_mult)
        substeps = 1 if dt_min <= 5.0 else (2 if dt_min <= 10.0 else 3)
        ew = math.exp(-k_w * dt_h) if k_w > 0.0 else 1.0
        one_minus_ew = 1.0 - ew
        occ_dt_warm = occ * dt_h * c_warm
        occ_dt_cold = occ * dt_h * c_cold
        fc_gain = free_cool_k * dt_h

        # Precompute exact affine transition tuple per candidate action for this step.
        # (a11, a12, b1, a21, a22, b2, bw, e_plus_noise_cost, air_cool_k)
        act_maps = []
        for a in actions:
            q_rate = a.rate_k_per_h * cop_mult if a.is_ac_heat else a.rate_k_per_h
            k_ao_eff = k_ao + a.k_exh
            r_a = k_ao_eff * outdoor + q_rate + g_ext
            a11, a12, b1, a21, a22, b2 = _linear_2r2c_step(k_ao_eff, k_am, k_ma, r_a, dt_h, substeps)
            bw = one_minus_ew * (out_w + a.w_rate_g_per_kg_h / k_w) if k_w > 0.0 else a.w_rate_g_per_kg_h * dt_h
            fixed_cost = price * a.power_kw * dt_h
            if pm25_infil_rate > 0.0 and a.k_exh > 0.0:
                fixed_cost += dt_h * pm25_infil_rate * a.k_exh
            if sleeping and sleep_noise_rate > 0.0 and a.noise_rank > 0:
                fixed_cost += dt_h * sleep_noise_rate * a.noise_rank
            act_maps.append((a11, a12, b1, a21, a22, b2, bw, fixed_cost, a.air_speed_cool_k))

        # Bucket storage: integer-packed key -> single node or list of up to max_pareto nodes.
        # key = ((t_b + 1024) << 12) | (c_idx << 6) | dwell_b
        buckets: dict[int, object] = {}
        buckets_get = buckets.get
        local_expanded = 0
        dwell_cap = max_dwell

        # Outer loop over candidate actions hoists action metadata and transition maps out of the hot loop.
        for c_idx in act_idx_list:
            c_is_free = act_is_free[c_idx]
            if c_is_free and free_cool_blocked:
                continue
            c_is_comp = act_is_comp[c_idx]
            c_is_fan = act_is_fan[c_idx]
            c_is_cool = act_is_cool[c_idx]
            c_min_off = act_min_off[c_idx]
            c_aid = act_aid[c_idx]
            c_key_base = c_idx << 6
            a11, a12, b1, a21, a22, b2, bw, fixed_cost, air_cool_base = act_maps[c_idx]
            sleep_pause_check = sleeping and sleep_fan_pause > 0.0 and c_is_fan
            sleep_cap_check = sleeping and c_is_fan

            for node in frontier:
                n_cost, ta, tm, w, comp_on, comp_off, post_cool, p_idx, _ = node
                p_is_comp = act_is_comp[p_idx]
                same_comp = p_is_comp and c_is_comp and act_aid[p_idx] == c_aid

                if p_is_comp and not same_comp and comp_on + _EPS < act_min_on[p_idx]:
                    continue
                if c_is_comp and not same_comp and comp_off + _EPS < c_min_off:
                    continue
                if c_is_free and outdoor > ta - free_cool_min_delta:
                    continue
                if sleep_pause_check and post_cool + _EPS < sleep_fan_pause:
                    continue

                ta_n = a11 * ta + a12 * tm + b1
                tm_n = a21 * ta + a22 * tm + b2
                if c_is_free and ta > outdoor:
                    ta_n -= fc_gain * (ta - outdoor)
                w_n = ew * w + bw
                if w_n < 0.5:
                    w_n = 0.5

                air_cool_eff = air_cool_base
                if sleep_cap_check and abs(ta - t_mid) < sleep_fan_err:
                    air_cool_eff *= 0.5

                w_mid = 0.5 * (w + w_n)
                t_eff = 0.5 * (ta + ta_n) + 0.33 * (w_mid * _STD_PRESSURE_HPA / (621.97 + w_mid) - e_ref_hpa) - air_cool_eff

                if t_eff > t_high:
                    over = t_eff - t_high
                    comf_cost = occ_dt_warm * (over + 0.5 * over * over)
                elif t_eff < t_low:
                    under = t_low - t_eff
                    comf_cost = occ_dt_cold * (under + 0.5 * under * under)
                else:
                    comf_cost = 0.0

                if same_comp:
                    nxt_on = comp_on + dt_min
                    nxt_off = 0.0
                    dwell_val = nxt_on
                    total_cost = n_cost + fixed_cost + comf_cost
                elif c_is_comp:
                    nxt_on = dt_min
                    nxt_off = 0.0
                    dwell_val = dt_min
                    total_cost = n_cost + fixed_cost + comf_cost + start_penalty
                else:
                    nxt_on = 0.0
                    nxt_off = comp_off + dt_min
                    dwell_val = nxt_off
                    total_cost = n_cost + fixed_cost + comf_cost
                nxt_post_cool = 0.0 if c_is_cool else (post_cool + dt_min)

                t_scaled = ta_n * inv_bucket
                t_b = int(t_scaled + 0.5 if t_scaled >= 0.0 else t_scaled - 0.5)
                d_b = int((dwell_val if dwell_val < dwell_cap else dwell_cap) // 5.0)
                if d_b > 63:
                    d_b = 63
                key = ((t_b + 1024) << 12) | c_key_base | d_b
                local_expanded += 1

                cur_entry = buckets_get(key)
                if cur_entry is None:
                    buckets[key] = (total_cost, ta_n, tm_n, w_n, nxt_on, nxt_off, nxt_post_cool, c_idx, node)
                elif max_pareto == 1:
                    if total_cost < cur_entry[0]:  # type: ignore[index]
                        buckets[key] = (total_cost, ta_n, tm_n, w_n, nxt_on, nxt_off, nxt_post_cool, c_idx, node)
                elif type(cur_entry) is tuple:
                    ec = cur_entry[0]
                    if ec <= total_cost + _EPS:
                        if (cur_entry[2] <= tm_n + _EPS if prefer_cool else cur_entry[2] >= tm_n - _EPS) and cur_entry[3] <= w_n + _EPS:
                            continue
                    elif total_cost <= ec + _EPS:
                        if (tm_n <= cur_entry[2] + _EPS if prefer_cool else tm_n >= cur_entry[2] - _EPS) and w_n <= cur_entry[3] + _EPS:
                            buckets[key] = (total_cost, ta_n, tm_n, w_n, nxt_on, nxt_off, nxt_post_cool, c_idx, node)
                            continue
                    child = (total_cost, ta_n, tm_n, w_n, nxt_on, nxt_off, nxt_post_cool, c_idx, node)
                    buckets[key] = [cur_entry, child] if ec <= total_cost else [child, cur_entry]
                else:
                    child = (total_cost, ta_n, tm_n, w_n, nxt_on, nxt_off, nxt_post_cool, c_idx, node)
                    dominated = False
                    for idx_e, ex in enumerate(cur_entry):  # type: ignore[arg-type]
                        ec = ex[0]
                        if ec <= total_cost + _EPS:
                            if (ex[2] <= tm_n + _EPS if prefer_cool else ex[2] >= tm_n - _EPS) and ex[3] <= w_n + _EPS:
                                dominated = True
                                break
                        elif total_cost <= ec + _EPS:
                            if (tm_n <= ex[2] + _EPS if prefer_cool else tm_n >= ex[2] - _EPS) and w_n <= ex[3] + _EPS:
                                cur_entry[idx_e] = child  # type: ignore[index]
                                cur_entry.sort()  # type: ignore[attr-defined]
                                dominated = True
                                break
                    if not dominated:
                        if len(cur_entry) < max_pareto:  # type: ignore[arg-type]
                            cur_entry.append(child)  # type: ignore[attr-defined]
                            cur_entry.sort()  # type: ignore[attr-defined]
                        elif total_cost < cur_entry[-1][0]:  # type: ignore[index]
                            cur_entry[-1] = child  # type: ignore[index]
                            cur_entry.sort()  # type: ignore[attr-defined]

        expanded += local_expanded
        next_frontier: list[tuple] = []
        append_nf = next_frontier.append
        extend_nf = next_frontier.extend
        for val in buckets.values():
            if type(val) is tuple:
                append_nf(val)
            else:
                extend_nf(val)  # type: ignore[arg-type]
        if len(next_frontier) > beam_width:
            next_frontier.sort()
            del next_frontier[beam_width:]
        frontier = next_frontier
        offset_min += dt_min

    if req.terminal_mass_weight != 0.0:
        sign = 1.0 if prefer_cool else -1.0
        best = min(frontier, key=lambda n: n[0] + sign * req.terminal_mass_weight * (n[2] - t_mid))
    else:
        best = min(frontier, key=lambda n: n[0])

    # Reconstruct winning chain and compute exact per-step cost breakdown once.
    chain: list[tuple] = []
    cur = best
    while cur is not None and cur[8] is not None:
        chain.append(cur)
        cur = cur[8]
    chain.reverse()

    steps: list[MpcStep] = []
    tot_energy = 0.0
    tot_comfort = 0.0
    tot_switch = 0.0
    comp_starts = 0
    prev_node = root
    for i, node in enumerate(chain):
        _, ta_n, tm_n, w_n, _, _, _, c_idx, _ = node
        _, ta_p, _, w_p, _, _, _, p_idx, _ = prev_node
        act = actions[c_idx]
        dt_h = step_mins[i] / 60.0
        sleeping = step_sleeping[i]
        e_cost = prices[i] * act.power_kw * dt_h
        same_comp = same_comp_tbl[p_idx][c_idx]
        started = act.is_compressor and not same_comp
        sw_cost = step_start_pen[i] if started else 0.0
        fan_cap: str | None = None
        air_cool_eff = act.air_speed_cool_k
        if sleeping and act.is_fan_only and abs(ta_p - t_mid) < sleep_fan_err:
            fan_cap = "low"
            air_cool_eff *= 0.5
        e_mid = _vapour_pressure_from_w(0.5 * (w_p + w_n))
        t_eff = 0.5 * (ta_p + ta_n) + 0.33 * (e_mid - e_ref_hpa) - air_cool_eff
        comf_cost = 0.0
        if t_eff > t_high:
            over = t_eff - t_high
            comf_cost = occ_weights[i] * dt_h * c_warm * (over + 0.5 * over * over)
        elif t_eff < t_low:
            under = t_low - t_eff
            comf_cost = occ_weights[i] * dt_h * c_cold * (under + 0.5 * under * under)
        if sleeping and sleep_noise_rate > 0.0 and act.noise_rank > 0:
            comf_cost += dt_h * sleep_noise_rate * act.noise_rank
        if pm25_infil_rate > 0.0 and act.k_exh > 0.0:
            comf_cost += dt_h * pm25_infil_rate * act.k_exh
        if started:
            comp_starts += 1
        tot_energy += e_cost
        tot_comfort += comf_cost
        tot_switch += sw_cost
        steps.append(
            MpcStep(
                index=i,
                offset_min=offsets[i],
                duration_min=step_mins[i],
                actuator_id=act.actuator_id,
                entity_id=act.entity_id,
                mode=act.mode,
                power_kw=act.power_kw,
                price_per_kwh=prices[i],
                energy_cost=e_cost,
                comfort_cost=comf_cost,
                switch_cost=sw_cost,
                total_cost=e_cost + comf_cost + sw_cost,
                t_air_c=ta_n,
                t_mass_c=tm_n,
                humidity_w=w_n,
                fan_speed_cap=fan_cap,
            )
        )
        prev_node = node

    solve_ms = (time.perf_counter() - t_start) * 1000.0
    return MpcPlan(
        steps=tuple(steps),
        total_cost=best[0],
        total_energy_cost=tot_energy,
        total_comfort_cost=tot_comfort,
        total_switch_cost=tot_switch,
        compressor_starts=comp_starts,
        solve_ms=solve_ms,
        expanded_states=expanded,
    )
