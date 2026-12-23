"""Unit tests for room_model.air_decay (PM2.5 and CO2 exponential decay fitting)."""

from __future__ import annotations

import math

import pytest

from custom_components.hvac_horizon.room_model.air_decay import (
    air_decay_summary,
    clearance_minutes,
    fit_exponential_decay,
)
from custom_components.hvac_horizon.room_model.collector import Entry


def _decay_series(
    t_start: float,
    mode: str,
    fan_mode: str | None,
    c0_pm25: float,
    k_pm25: float,
    bg_pm25: float,
    c0_co2: float,
    k_co2: float,
    bg_co2: float,
    steps: int = 8,
    dt_s: float = 300.0,
    window_open: bool = False,
) -> list[Entry]:
    out = []
    for i in range(steps):
        t_h = (i * dt_s) / 3600.0
        out.append(
            Entry(
                t=t_start + i * dt_s,
                room_c=24.0,
                outdoor_c=26.0,
                power_w=900.0 if mode == "cool" else 0.0,
                mode=mode,
                fan_mode=fan_mode,
                pm25_ug_m3=bg_pm25 + (c0_pm25 - bg_pm25) * math.exp(-k_pm25 * t_h),
                co2_ppm=bg_co2 + (c0_co2 - bg_co2) * math.exp(-k_co2 * t_h),
                window_open=window_open,
            )
        )
    return out


def test_fit_pm25_and_co2_decay_per_bucket_and_filtration_gap() -> None:
    entries = (
        [Entry(t=30_000.0 + i * 300.0, room_c=24.0, outdoor_c=26.0, power_w=0.0, mode="off", pm25_ug_m3=6.0, co2_ppm=420.0) for i in range(6)]
        + _decay_series(0.0, "off", None, 100.0, 0.5, 6.0, 1400.0, 0.3, 420.0)
        + _decay_series(10_000.0, "cool", "low", 100.0, 1.8, 6.0, 1400.0, 1.1, 420.0)
        + _decay_series(20_000.0, "cool", "high", 100.0, 3.6, 6.0, 1400.0, 2.2, 420.0)
    )
    summary = air_decay_summary(entries)
    assert summary["pm25"]["off"]["k_per_h"] == pytest.approx(0.5, rel=0.02)
    assert summary["pm25"]["cool:low"]["k_per_h"] == pytest.approx(1.8, rel=0.02)
    assert summary["pm25"]["cool:high"]["k_per_h"] == pytest.approx(3.6, rel=0.02)
    assert summary["co2"]["cool:high"]["k_per_h"] == pytest.approx(2.2, rel=0.02)
    assert summary["filtration_gap_per_h"]["cool:high"] == pytest.approx(1.4, abs=0.05)
    assert summary["pm25"]["cool:high"]["half_life_min"] == pytest.approx(math.log(2.0) / 3.6 * 60.0, abs=0.2)


def test_open_window_intervals_are_excluded() -> None:
    entries = _decay_series(0.0, "off", None, 120.0, 4.0, 6.0, 1500.0, 4.0, 420.0, window_open=True)
    assert fit_exponential_decay(entries, "pm25_ug_m3", baseline=6.0, min_excess=5.0) == {}
    assert fit_exponential_decay(entries, "co2_ppm", baseline=420.0, min_excess=80.0) == {}


def test_clearance_minutes() -> None:
    eta = clearance_minutes(current=86.0, target=26.0, baseline=6.0, k_per_h=2.0)
    assert eta == pytest.approx(math.log(4.0) / 2.0 * 60.0, rel=1e-3)
    assert clearance_minutes(current=20.0, target=25.0, baseline=6.0, k_per_h=2.0) == 0.0
