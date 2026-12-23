"""Exponential decay fitting for indoor PM2.5 and CO2 across AC mode and fan-speed buckets.

Indoor pollutant decay after a spike ends follows:
    C(t) = C_bg + (C_0 - C_bg) * exp(-k * t)

Fitting ``k`` (1/h) per ``(mode, fan_mode)`` bucket gives:
- ``k_co2``: true air-exchange rate (ACH) from infiltration, exhaust, and open windows.
- ``k_pm25``: total removal rate (air exchange + filtration + surface settling).
- ``k_pm25 - k_co2``: pure filtration and settling rate for each bucket.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import Any

from .collector import Entry

CO2_DEFAULT_BASELINE_PPM = 420.0
PM25_DEFAULT_BASELINE_UG_M3 = 6.0
PM25_MIN_EXCESS_UG_M3 = 5.0
CO2_MIN_EXCESS_PPM = 80.0
MAX_INTERVAL_H = 0.5
MIN_SAMPLES_PER_BUCKET = 3


@dataclass(frozen=True)
class DecayRate:
    """Fitted exponential decay rate for one ``(mode, fan_mode)`` bucket."""

    k_per_h: float
    half_life_min: float
    samples: int
    baseline: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "k_per_h": round(self.k_per_h, 3),
            "half_life_min": round(self.half_life_min, 1),
            "samples": self.samples,
            "baseline": round(self.baseline, 1),
        }


def _bucket_label(entry: Entry) -> str:
    mode = (entry.mode or "unknown").strip().lower()
    if mode == "off":
        return "off"
    fan = (entry.fan_mode or "").strip().lower()
    return f"{mode}:{fan}" if fan else mode


def _estimate_baseline(values: list[float], fallback: float) -> float:
    if len(values) < 10:
        return fallback
    ordered = sorted(values)
    idx = max(0, int(0.10 * (len(ordered) - 1)))
    return float(ordered[idx])


def clearance_minutes(current: float, target: float, baseline: float, k_per_h: float) -> float | None:
    """Minutes to decay from ``current`` to ``target`` at exponential rate ``k_per_h``."""
    if k_per_h <= 0.0:
        return None
    if current <= target:
        return 0.0
    if target <= baseline:
        return None
    ratio = (current - baseline) / (target - baseline)
    if ratio <= 1.0:
        return 0.0
    return (math.log(ratio) / k_per_h) * 60.0


def fit_exponential_decay(
    entries: list[Entry],
    field: str,
    *,
    baseline: float,
    min_excess: float,
    min_samples: int = MIN_SAMPLES_PER_BUCKET,
) -> dict[str, DecayRate]:
    """Fit median exponential decay rate ``k`` (1/h) per ``(mode, fan_mode)`` bucket.

    Only uses closed-window falling intervals where both endpoints stay at least
    ``min_excess`` above ``baseline`` and the mode/fan bucket stays constant.
    """
    samples_by_bucket: dict[str, list[float]] = {}
    for a, b in zip(entries, entries[1:]):
        dt_h = (b.t - a.t) / 3600.0
        if dt_h <= 0.0 or dt_h > MAX_INTERVAL_H:
            continue
        if a.window_open or b.window_open or a.free_cooling or b.free_cooling:
            continue
        bucket_a = _bucket_label(a)
        if bucket_a != _bucket_label(b):
            continue
        v0 = getattr(a, field, None)
        v1 = getattr(b, field, None)
        if v0 is None or v1 is None:
            continue
        e0 = v0 - baseline
        e1 = v1 - baseline
        if e0 < min_excess or e1 <= 0.0 or e1 >= e0:
            continue
        k = -math.log(e1 / e0) / dt_h
        if 0.0 < k < 30.0:
            samples_by_bucket.setdefault(bucket_a, []).append(k)

    out: dict[str, DecayRate] = {}
    for bucket, rates in sorted(samples_by_bucket.items()):
        if len(rates) < min_samples:
            continue
        k_med = float(statistics.median(rates))
        half_life = (math.log(2.0) / k_med) * 60.0
        out[bucket] = DecayRate(
            k_per_h=k_med,
            half_life_min=half_life,
            samples=len(rates),
            baseline=baseline,
        )
    return out


def air_decay_summary(entries: list[Entry]) -> dict[str, Any]:
    """Return PM2.5 and CO2 decay rates per mode/fan bucket plus filtration gap and current ETAs."""
    pm25_vals = [e.pm25_ug_m3 for e in entries if e.pm25_ug_m3 is not None]
    co2_vals = [e.co2_ppm for e in entries if e.co2_ppm is not None]
    pm25_bg = _estimate_baseline(pm25_vals, PM25_DEFAULT_BASELINE_UG_M3)
    co2_bg = min(CO2_DEFAULT_BASELINE_PPM, _estimate_baseline(co2_vals, CO2_DEFAULT_BASELINE_PPM)) if co2_vals else CO2_DEFAULT_BASELINE_PPM

    pm25_rates = fit_exponential_decay(
        entries,
        "pm25_ug_m3",
        baseline=pm25_bg,
        min_excess=PM25_MIN_EXCESS_UG_M3,
    )
    co2_rates = fit_exponential_decay(
        entries,
        "co2_ppm",
        baseline=co2_bg,
        min_excess=CO2_MIN_EXCESS_PPM,
    )

    filtration_gap = {
        bucket: round(pm25_rates[bucket].k_per_h - co2_rates[bucket].k_per_h, 3)
        for bucket in sorted(set(pm25_rates) & set(co2_rates))
    }

    pm25_eta_25: float | None = None
    co2_eta_800: float | None = None
    if entries:
        last = entries[-1]
        bucket = _bucket_label(last)
        if last.pm25_ug_m3 is not None and bucket in pm25_rates:
            eta = clearance_minutes(last.pm25_ug_m3, 25.0, pm25_bg, pm25_rates[bucket].k_per_h)
            pm25_eta_25 = None if eta is None else round(eta, 1)
        if last.co2_ppm is not None and bucket in co2_rates:
            eta = clearance_minutes(last.co2_ppm, 800.0, co2_bg, co2_rates[bucket].k_per_h)
            co2_eta_800 = None if eta is None else round(eta, 1)

    return {
        "pm25": {k: v.to_dict() for k, v in pm25_rates.items()},
        "co2": {k: v.to_dict() for k, v in co2_rates.items()},
        "filtration_gap_per_h": filtration_gap,
        "pm25_baseline": round(pm25_bg, 1),
        "co2_baseline": round(co2_bg, 1),
        "pm25_eta_25_min": pm25_eta_25,
        "co2_eta_800_min": co2_eta_800,
    }
