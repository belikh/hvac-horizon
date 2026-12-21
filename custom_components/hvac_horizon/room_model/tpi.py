"""Room rate coefficients (k, g, c) from the stored history, and an online cooling gain.

learn_room_rates fits k and g from the AC-off intervals, then c from the AC-on intervals. It runs at each refit.

adjust_cool_gain runs once per interval between two readings. It scales the fitted c by a gain that follows the
AC's measured effect on the room. In cool mode a room that warms faster than predicted lowers the gain, and a room
that cools faster raises it. The gain stays between GAIN_MIN and GAIN_MAX and moves at most GAIN_STEP_MAX per interval.
The forecast and the pre-cool estimate use the scaled c. The AC's setpoint and mode are not changed by these values.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from .model import (
    MAX_CONDITION,
    MIN_COEFFICIENT,
    MIN_OUTDOOR_SPREAD_K,
    Fit,
    NotEnoughData,
    Sample,
    _condition,
    _invert,
    _least_squares,
    _normal_matrix,
    _outlier_indices,
)

MIN_STATE_SAMPLES = 12  # about one hour of 5-minute samples in each state
GAIN_MIN = 0.5  # the cool gain never drops below half the fitted cooling
GAIN_MAX = 1.5  # the cool gain never rises above 1.5 times the fitted cooling
GAIN_RATE = 0.2  # share of the gap between the gain and the implied gain applied in one interval
GAIN_STEP_MAX = 0.02  # largest change of the cool gain in one interval
GAIN_REFIT_DECAY = 0.05  # share of the online gain offset decayed toward 1.0 on each hourly refit
MIN_AC_DROP_K = 0.05  # cooling per interval below this, at gain 1.0, says nothing about the gain
MIN_GAIN_ERROR_K = 0.03  # prediction error below this per interval is treated as noise/quantisation


@dataclass(frozen=True)
class TpiFit:
    k: float  # heat-gain rate toward outdoors, 1/h, from the AC-off intervals
    g: float  # constant gain, K/h, from the AC-off intervals
    c: float  # cooling effect, K/h per kW, from the AC-on intervals, before the online gain
    samples_off: int
    samples_on: int
    # Standard errors from the least-squares fits. None when the fit could not compute them.
    k_stderr: float | None = None  # 1/h
    g_stderr: float | None = None  # K/h
    c_stderr: float | None = None  # K/h per kW, before the online gain
    residual_k_per_h: float | None = None  # residual standard deviation of the fit, K/h
    condition: float | None = None  # eigenvalue ratio of the scaled AC-off normal matrix
    outliers_dropped: int = 0  # samples removed by the MAD residual filter

    def to_fit(self, cool_gain: float = 1.0) -> Fit:
        """The coefficients as a model fit. `cool_gain` scales c and its standard error; the forecast passes the online gain."""
        return Fit(
            k=self.k,
            c=self.c * cool_gain,
            g=self.g,
            samples=self.samples_off + self.samples_on,
            residual_k_per_h=self.residual_k_per_h,
            k_stderr=self.k_stderr,
            c_stderr=None if self.c_stderr is None else self.c_stderr * cool_gain,
            g_stderr=self.g_stderr,
            condition=self.condition,
            outliers_dropped=self.outliers_dropped,
        )


def decay_gain(gain: float, rate: float = GAIN_REFIT_DECAY) -> float:
    """Pull an online gain a share `rate` closer to 1.0 so stale drift cannot stick across refits."""
    return 1.0 + (gain - 1.0) * (1.0 - rate)


def adjust_cool_gain(gain: float, sample: Sample, tpi: TpiFit) -> float:
    """Return the cool gain after one measured interval.

    The implied gain is the value that would have predicted the measured room change. The gain moves toward it by
    GAIN_RATE of the gap, by at most GAIN_STEP_MAX, and stays within GAIN_MIN to GAIN_MAX. The gain comes back
    unchanged when the interval has no AC power, too little predicted cooling, or an error within MIN_GAIN_ERROR_K.
    """
    if sample.power_kw <= 0 or sample.minutes <= 0 or tpi.c <= 0:
        return gain
    dt_h = sample.minutes / 60.0
    drop_at_unit_gain = tpi.c * sample.power_kw * dt_h  # K removed in the interval when the gain is 1.0
    if drop_at_unit_gain < MIN_AC_DROP_K:
        return gain
    rise_without_ac = (tpi.k * (sample.outdoor_c - sample.temp_c) + tpi.g) * dt_h  # K, the AC off
    measured = sample.temp_next_c - sample.temp_c  # K, as the room changed
    predicted = rise_without_ac - drop_at_unit_gain * gain
    if abs(measured - predicted) < MIN_GAIN_ERROR_K:
        return gain
    implied = (rise_without_ac - measured) / drop_at_unit_gain
    step = max(-GAIN_STEP_MAX, min(GAIN_STEP_MAX, GAIN_RATE * (implied - gain)))
    return min(GAIN_MAX, max(GAIN_MIN, gain + step))


HEAT_RATE_MAX = 20.0  # K/h at full heater output; a learned heat rate above this is clamped


def _fit_off_rates(off: list[Sample]) -> tuple[float, float, float, float | None, float | None, float | None, float, int, list[Sample]]:
    """Fit k and g from AC-off samples with MAD outlier rejection and a condition-number gate."""
    rows = [[s.outdoor_c - s.temp_c, 1.0] for s in off]
    y = [(s.temp_next_c - s.temp_c) / (s.minutes / 60.0) for s in off]
    if max(r[0] for r in rows) - min(r[0] for r in rows) < MIN_OUTDOOR_SPREAD_K:
        raise NotEnoughData("AC-off intervals hardly varied in outdoor minus room temperature")
    k_raw, g = _least_squares(rows, y, [0, 1])
    dropped = 0
    bad = _outlier_indices([t - (k_raw * r[0] + g * r[1]) for r, t in zip(rows, y)])
    kept_off = off
    if bad and len(rows) - len(bad) >= MIN_STATE_SAMPLES:
        keep = [i for i in range(len(rows)) if i not in bad]
        rows = [rows[i] for i in keep]
        y = [y[i] for i in keep]
        kept_off = [off[i] for i in keep]
        dropped = len(bad)
        if max(r[0] for r in rows) - min(r[0] for r in rows) < MIN_OUTDOOR_SPREAD_K:
            raise NotEnoughData("AC-off intervals hardly varied in outdoor minus room temperature")
        k_raw, g = _least_squares(rows, y, [0, 1])
    cond = _condition(_normal_matrix(rows, [0, 1]))
    if cond > MAX_CONDITION:
        raise NotEnoughData(
            f"AC-off samples are nearly collinear (condition {cond:.0f} above {MAX_CONDITION:.0f}); cannot separate heat gain"
        )
    k = max(k_raw, 0.0)
    k_stderr, g_stderr, residual = _off_fit_errors(rows, y, k_raw, g)
    return k_raw, k, g, k_stderr, g_stderr, residual, cond, dropped, kept_off


def learn_passive_rates(samples: list[Sample]) -> TpiFit:
    """Fit k and g of a room with no AC, from the intervals in which nothing heated or cooled. c is 0.

    Raises NotEnoughData with too few samples, poor conditioning, or when outdoor minus room temperature hardly varied.
    """
    off = [s for s in samples if s.minutes > 0 and s.power_kw <= 0]
    if len(off) < MIN_STATE_SAMPLES:
        raise NotEnoughData(f"need {MIN_STATE_SAMPLES} samples with the heater off, got {len(off)}")
    _, k, g, k_stderr, g_stderr, residual, cond, dropped, _ = _fit_off_rates(off)
    return TpiFit(
        k=k, g=g, c=0.0, samples_off=len(off), samples_on=0,
        k_stderr=k_stderr, g_stderr=g_stderr, residual_k_per_h=residual,
        condition=cond, outliers_dropped=dropped,
    )


def learn_heat_rate(pairs: list[tuple[Sample, float]], k: float, g: float) -> float:
    """Heat rate in K/h at 100 percent heater output, from the AC-off intervals in which the heater ran.

    Each interval gives: measured rise per hour minus the passive rise (k * (outdoor - room) + g) equals h * duty.
    The fit is least squares through zero. Raises NotEnoughData with fewer than MIN_STATE_SAMPLES heating intervals.
    """
    rows: list[tuple[float, float]] = []
    for sample, duty_pct in pairs:
        if sample.minutes <= 0 or sample.power_kw > 0 or duty_pct <= 0:
            continue
        duty = duty_pct / 100.0
        rise = (sample.temp_next_c - sample.temp_c) / (sample.minutes / 60.0)
        rows.append((duty, rise - (k * (sample.outdoor_c - sample.temp_c) + g)))
    if len(rows) < MIN_STATE_SAMPLES:
        raise NotEnoughData(f"need {MIN_STATE_SAMPLES} heating intervals, got {len(rows)}")
    den = sum(x * x for x, _ in rows)
    if den <= 0:
        raise NotEnoughData("heater duty is zero in every interval; cannot fit the heat rate")
    return min(HEAT_RATE_MAX, max(0.0, sum(x * y for x, y in rows) / den))


def heat_up_minutes(room_c: float, target_c: float, outdoor_c: float, k: float, g: float, heat_rate: float, limit_min: float = 360.0, outdoor_series: Callable[[float], float] | None = None) -> float | None:
    """Minutes for the room to reach `target_c` at full heater output, stepping the room model one minute at a time.

    `outdoor_series` maps minutes from now to the outdoor temperature. Without it `outdoor_c` holds.

    Returns 0 when the room is already at the target. Returns None when it does not get there within `limit_min`.
    """
    if room_c >= target_c:
        return 0.0
    temp = room_c
    minutes = 0.0
    while minutes < limit_min:
        outdoor = outdoor_c if outdoor_series is None else outdoor_series(minutes + 0.5)
        rate = k * (outdoor - temp) + g + heat_rate  # K per hour, heater at full output
        if rate <= 0:
            return None
        temp += rate / 60.0
        minutes += 1.0
        if temp >= target_c:
            return minutes
    return None


MIN_HEAT_RISE_K = 0.01  # heating per interval below this, at gain 1.0, says nothing about the heat gain


def adjust_heat_gain(gain: float, sample: Sample, duty_pct: float, heat_rate: float, k: float, g: float) -> float:
    """Return the heat gain after one interval with the heater running and the AC off.

    The heat gain scales the learned heat rate. The implied gain is the value that would have predicted the measured
    room change. The gain moves toward it by GAIN_RATE of the gap, by at most GAIN_STEP_MAX, and stays within GAIN_MIN
    to GAIN_MAX. The gain comes back unchanged when the AC ran, the heater was off or the heat rate is not known.
    """
    if sample.power_kw > 0 or sample.minutes <= 0 or duty_pct <= 0 or heat_rate <= 0:
        return gain
    dt_h = sample.minutes / 60.0
    heat_at_unit_gain = heat_rate * (duty_pct / 100.0) * dt_h  # K added in the interval when the gain is 1.0
    if heat_at_unit_gain < MIN_HEAT_RISE_K:
        return gain
    passive = (k * (sample.outdoor_c - sample.temp_c) + g) * dt_h  # K, the room drifts without the heater
    measured = sample.temp_next_c - sample.temp_c  # K, as the room changed
    predicted = passive + heat_at_unit_gain * gain
    if abs(measured - predicted) < MIN_GAIN_ERROR_K:
        return gain
    implied = (measured - passive) / heat_at_unit_gain
    step = max(-GAIN_STEP_MAX, min(GAIN_STEP_MAX, GAIN_RATE * (implied - gain)))
    return min(GAIN_MAX, max(GAIN_MIN, gain + step))


def learn_room_rates(samples: list[Sample]) -> TpiFit:
    """Fit the room's k and g from the AC-off intervals, then c from the AC-on intervals.

    Uses MAD outlier rejection on both stages, checks the condition number of the AC-off fit, and rejects
    non-positive cooling coefficients so a degenerate fit never masks the single-stage model.
    Raises NotEnoughData when a state has too few samples, poor conditioning, or non-positive cooling.
    """
    usable = [s for s in samples if s.minutes > 0]
    off = [s for s in usable if s.power_kw <= 0]
    on = [s for s in usable if s.power_kw > 0]
    if len(off) < MIN_STATE_SAMPLES or len(on) < MIN_STATE_SAMPLES:
        raise NotEnoughData(f"need {MIN_STATE_SAMPLES} AC-off and AC-on samples, got {len(off)} and {len(on)}")
    x1 = [s.outdoor_c - s.temp_c for s in usable]
    if max(x1) - min(x1) < MIN_OUTDOOR_SPREAD_K:
        raise NotEnoughData("outdoor minus room temperature hardly varied; cannot fit heat gain")

    _, k, g, k_stderr, g_stderr, _, cond, dropped_off, kept_off = _fit_off_rates(off)

    # With k and g fixed, each AC-on interval gives c = (k x1 + g - y) / P. Least squares over the on intervals.
    def _fit_c(group: list[Sample]) -> tuple[float, float]:
        num = 0.0
        den = 0.0
        for s in group:
            rise = (s.temp_next_c - s.temp_c) / (s.minutes / 60.0)
            predicted_without_ac = k * (s.outdoor_c - s.temp_c) + g
            num += s.power_kw * (predicted_without_ac - rise)
            den += s.power_kw * s.power_kw
        return num, den

    num, den = _fit_c(on)
    if den <= 0:
        raise NotEnoughData("AC power never varied; cannot separate cooling from heat gain")
    c_raw = num / den
    dropped_on = 0
    kept_on = on
    on_res = [
        (k * (s.outdoor_c - s.temp_c) + g - (s.temp_next_c - s.temp_c) / (s.minutes / 60.0)) - c_raw * s.power_kw
        for s in on
    ]
    bad_on = _outlier_indices(on_res)
    if bad_on and len(on) - len(bad_on) >= MIN_STATE_SAMPLES:
        kept_on = [s for i, s in enumerate(on) if i not in bad_on]
        dropped_on = len(bad_on)
        num, den = _fit_c(kept_on)
        if den <= 0:
            raise NotEnoughData("AC power never varied; cannot separate cooling from heat gain")
        c_raw = num / den
    c = max(c_raw, 0.0)
    if c < MIN_COEFFICIENT:
        raise NotEnoughData("cooling effect is zero or negative; cannot fit room cooling rate")
    c_stderr = _on_fit_error(kept_on, k, g, c_raw, den)
    residual = _combined_residual(kept_off, kept_on, k, g, c)
    return TpiFit(
        k=k, g=g, c=c, samples_off=len(off), samples_on=len(on),
        k_stderr=k_stderr, g_stderr=g_stderr, c_stderr=c_stderr,
        residual_k_per_h=residual, condition=cond, outliers_dropped=dropped_off + dropped_on,
    )


def _combined_residual(off: list[Sample], on: list[Sample], k: float, g: float, c: float) -> float | None:
    """Residual standard deviation across kept AC-off and AC-on samples, K/h, comparable to model.fit()."""
    kept = off + on
    dof = len(kept) - 3
    if dof <= 0:
        return None
    sse = 0.0
    for s in kept:
        rise = (s.temp_next_c - s.temp_c) / (s.minutes / 60.0)
        pred = k * (s.outdoor_c - s.temp_c) + g - c * s.power_kw
        err = rise - pred
        sse += err * err
    return math.sqrt(sse / dof)


def _off_fit_errors(rows: list[list[float]], y: list[float], k: float, g: float) -> tuple[float | None, float | None, float | None]:
    """Standard errors of k and g, and the residual standard deviation, of the AC-off least-squares fit.

    Uses the unclamped k. Returns None for the errors when there are no spare degrees of freedom.
    """
    dof = len(rows) - 2
    if dof <= 0:
        return None, None, None
    res = [t - (k * r[0] + g * r[1]) for r, t in zip(rows, y)]
    variance = sum(e * e for e in res) / dof
    try:
        inv = _invert([[sum(r[i] * r[j] for r in rows) for j in range(2)] for i in range(2)])
    except NotEnoughData:
        return None, None, math.sqrt(variance)
    return math.sqrt(max(variance * inv[0][0], 0.0)), math.sqrt(max(variance * inv[1][1], 0.0)), math.sqrt(variance)


def _on_fit_error(on: list[Sample], k: float, g: float, c: float, den: float) -> float | None:
    """Standard error of c, K/h per kW: the residual of the one-coefficient fit over sum of P squared. k and g are taken as fixed."""
    if len(on) < 2 or den <= 0:
        return None
    res = []
    for s in on:
        rise = (s.temp_next_c - s.temp_c) / (s.minutes / 60.0)
        res.append((k * (s.outdoor_c - s.temp_c) + g - rise) - c * s.power_kw)
    variance = sum(e * e for e in res) / (len(on) - 1)
    return math.sqrt(variance / den)


def tpi_on_percent(target_c: float, room_c: float, outdoor_c: float, coef_int: float, coef_ext: float, max_pct: float | None = None) -> float:
    """Heater on-percent from the TPI rule: coef_int * (target - room) + coef_ext * (target - outdoor), 0 to 100.

    The result is in percent. A room above the target gives 0. A value above 100 is clamped to 100.
    `max_pct` caps the result when it is set.
    """
    raw = coef_int * (target_c - room_c) + coef_ext * (target_c - outdoor_c)
    pct = min(100.0, max(0.0, 100.0 * raw))
    return pct if max_pct is None else min(pct, max_pct)


def tpi_threshold_forced_off(room_c: float, target_c: float, slope: float | None, high_k: float, low_k: float) -> bool:
    """True when the activation thresholds force the TPI output to 0.

    `slope` is the room's
    change since the previous tick, so its sign is the trend. A rising or flat room is forced off when it is more than
    `high_k` above the target. A falling room is forced off when it is more than `low_k` above the target.
    The rule does not apply when there is no slope, or when either threshold is 0 or below.
    """
    if slope is None or high_k <= 0 or low_k <= 0:
        return False
    error = room_c - target_c
    return (slope >= 0 and error > high_k) or (slope < 0 and error > low_k)
