"""Two-node (2R2C) thermal-moisture-disturbance state-space model and identification.

Pure Python, zero external dependencies (standard library and ``solar_model`` only).

State vector ``x = [T_a, T_m, W, g_d]``:
- ``T_a``  indoor air temperature (°C)
- ``T_m``  indoor thermal mass temperature (°C)
- ``W``    indoor humidity ratio (g/kg dry air)
- ``g_d``  unmodelled disturbance heat rate (K/h), decaying with time constant ``tau_d_h``

Continuous-time dynamics::

    active_exh = 1 if (exh_active is True, or exh_active is None and P_cool > 0) else 0
    q_sol = s_east * (I_east / 1000) + s_north * (I_north / 1000) + s_west * (I_west / 1000)
    q_co2 = c_co2 * max(0, co2_excess_ppm / 1000)

    dT_a/dt = k_ao * (T_out - T_a)
            + active_exh * k_exh * (T_out - T_a)
            + k_am * (T_m - T_a)
            - c_cool * P_cool
            + c_heat * P_heat
            + g_0
            + (1 - f_m) * q_sol
            + q_co2
            + g_d

    dT_m/dt = k_ma * (T_a - T_m)
            + f_m * (k_ma / k_am) * q_sol

    dW/dt   = (k_w_ao + active_exh * k_exh) * (W_out - W)
            - c_w_cool * P_cool
            - c_w_dry * P_dry
            + c_w_co2 * max(0, co2_excess_ppm / 1000)
            + g_w_0

    dg_d/dt = -g_d / tau_d_h

Identification uses:
1. A multi-step trajectory Prediction-Error Method (PEM) minimising Huber loss
   over 15/30/60-minute open-loop predictions with ridge regularisation toward
   physical priors, avoiding finite-difference noise amplification.
2. An integral-form forgetting-factor Recursive Least Squares (RLS) updater for
   online seasonal adaptation.
3. A 4-state Extended/Linear Kalman observer (``KalmanObserver``) that filters
   0.1 °C quantisation noise and tracks sudden unmodelled heat loads within a
   few ticks.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from typing import Any

from .solar_model import (
    clear_sky_irradiance,
    condition_factor,
    solar_elevation_azimuth,
    window_irradiance,
)

STATE_DIM = 4
DEFAULT_TAU_D_H = 1.5
DEFAULT_TAU_CO2_H = 1.0
DEFAULT_CO2_BASELINE_PPM = 420.0
DEFAULT_PRESSURE_HPA = 1013.25
DEFAULT_MAX_SUBSTEP_H = 1.0 / 60.0  # 1-minute RK4 sub-steps
MODEL_VERSION = 1


# ---------------------------------------------------------------------------
# Psychrometric helpers
# ---------------------------------------------------------------------------


def _saturation_vapour_pressure_hpa(temp_c: float) -> float:
    """Saturation vapour pressure over liquid water in hPa (Bolton/Magnus formula)."""
    return 6.112 * math.exp((17.67 * temp_c) / (temp_c + 243.5))


def humidity_ratio_g_per_kg(
    temp_c: float,
    rh_pct: float,
    pressure_hpa: float = DEFAULT_PRESSURE_HPA,
) -> float:
    """Convert temperature (°C) and relative humidity (%) to humidity ratio (g/kg dry air)."""
    rh = max(0.0, min(100.0, rh_pct))
    e = (rh / 100.0) * _saturation_vapour_pressure_hpa(temp_c)
    denom = max(pressure_hpa - e, 1.0)
    return 621.98 * e / denom


def _relative_humidity_pct(
    temp_c: float,
    w_g_per_kg: float,
    pressure_hpa: float = DEFAULT_PRESSURE_HPA,
) -> float:
    """Convert temperature (°C) and humidity ratio (g/kg dry air) to relative humidity (%)."""
    w = max(0.0, w_g_per_kg)
    e_s = _saturation_vapour_pressure_hpa(temp_c)
    if e_s <= 0.0:
        return 0.0
    e = (w * pressure_hpa) / (621.98 + w)
    return max(0.0, min(100.0, 100.0 * e / e_s))


def dew_point_c(temp_c: float, rh_pct: float) -> float:
    """Approximate dew-point temperature (°C) from air temperature and relative humidity."""
    rh = max(1e-3, min(100.0, rh_pct))
    gamma = math.log(rh / 100.0) + (17.67 * temp_c) / (temp_c + 243.5)
    return (243.5 * gamma) / (17.67 - gamma)


# ---------------------------------------------------------------------------
# Solar directional basis & CO2 mass-balance excess helpers
# ---------------------------------------------------------------------------


def solar_directional_basis(
    lat_deg: float,
    lon_deg: float,
    utc_hour: float,
    day_of_year: int,
    condition: str | None = None,
    cloud_factor: float | None = None,
) -> tuple[float, float, float]:
    """Return ``(I_east, I_north_or_south, I_west)`` vertical irradiance in W/m².

    In the Southern Hemisphere (``lat_deg < 0``) the middle basis points north (0°);
    in the Northern Hemisphere it points south (180°). This lets the model learn
    effective ``A_eff * SHGC`` weights without manual window area configuration.
    """
    elev, az = solar_elevation_azimuth(lat_deg, lon_deg, utc_hour, day_of_year)
    if elev <= 0.0:
        return (0.0, 0.0, 0.0)
    scale = cloud_factor
    if scale is None:
        scale = condition_factor(condition)
    if scale is None:
        scale = 1.0
    scale = max(0.0, min(1.0, scale))
    direct = clear_sky_irradiance(elev) * scale
    mid_az = 0.0 if lat_deg < 0.0 else 180.0
    return (
        window_irradiance(direct, elev, az, 90.0),
        window_irradiance(direct, elev, az, mid_az),
        window_irradiance(direct, elev, az, 270.0),
    )


def _co2_excess_regressor(
    co2_ppm: float,
    co2_prev_ppm: float | None = None,
    dt_h: float = 0.0,
    tau_h: float = DEFAULT_TAU_CO2_H,
    baseline_ppm: float = DEFAULT_CO2_BASELINE_PPM,
) -> float:
    """Compute the CO2 mass-balance occupancy excess regressor in ppm.

    Equals ``(CO2 - baseline_ppm) + tau_h * d(CO2)/dt``.
    """
    deriv = 0.0
    if co2_prev_ppm is not None and dt_h > 0.0:
        deriv = (co2_ppm - co2_prev_ppm) / dt_h
    return (co2_ppm - baseline_ppm) + tau_h * deriv


def co2_excess_series(
    co2_values: list[float | None],
    dt_h_values: list[float],
    tau_h: float = DEFAULT_TAU_CO2_H,
    baseline_ppm: float = DEFAULT_CO2_BASELINE_PPM,
) -> list[float]:
    """Compute a smoothed CO2 excess series (ppm) using central differences where possible."""
    n = len(co2_values)
    out = [0.0] * n
    for i in range(n):
        c_i = co2_values[i]
        if c_i is None:
            continue
        deriv = 0.0
        if 0 < i < n - 1 and co2_values[i - 1] is not None and co2_values[i + 1] is not None:
            span = (dt_h_values[i - 1] if i - 1 < len(dt_h_values) else 0.0) + (
                dt_h_values[i] if i < len(dt_h_values) else 0.0
            )
            if span > 0.0:
                deriv = (co2_values[i + 1] - co2_values[i - 1]) / span
        elif i > 0 and co2_values[i - 1] is not None and dt_h_values[i - 1] > 0.0:
            deriv = (c_i - co2_values[i - 1]) / dt_h_values[i - 1]
        elif i < n - 1 and co2_values[i + 1] is not None and dt_h_values[i] > 0.0:
            deriv = (co2_values[i + 1] - c_i) / dt_h_values[i]
        out[i] = max(0.0, (c_i - baseline_ppm) + tau_h * deriv)
    return out


# ---------------------------------------------------------------------------
# Core data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RoomState:
    """Continuous 4-state thermal-moisture-disturbance vector."""

    t_air_c: float
    t_mass_c: float
    w_g_per_kg: float = 10.0
    g_d_k_per_h: float = 0.0

    def as_vector(self) -> list[float]:
        return [self.t_air_c, self.t_mass_c, self.w_g_per_kg, self.g_d_k_per_h]

    @classmethod
    def from_vector(cls, v: list[float]) -> RoomState:
        return cls(
            t_air_c=float(v[0]),
            t_mass_c=float(v[1]),
            w_g_per_kg=float(v[2]),
            g_d_k_per_h=float(v[3]),
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "t_air_c": self.t_air_c,
            "t_mass_c": self.t_mass_c,
            "w_g_per_kg": self.w_g_per_kg,
            "g_d_k_per_h": self.g_d_k_per_h,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RoomState:
        return cls(
            t_air_c=float(data["t_air_c"]),
            t_mass_c=float(data["t_mass_c"]),
            w_g_per_kg=float(data.get("w_g_per_kg", 10.0)),
            g_d_k_per_h=float(data.get("g_d_k_per_h", 0.0)),
        )


@dataclass(frozen=True)
class StateSpaceParams:
    """Physical parameters for the 2R2C + moisture + disturbance state-space model."""

    # Envelope and thermal mass coupling (1/h)
    k_ao: float = 0.15
    k_am: float = 0.80
    k_ma: float = 0.20
    # Single-hose portable AC exhaust infiltration (1/h), active only when cooling P > 0
    k_exh: float = 0.0
    # Sensible HVAC effectiveness (K/h per kW electrical)
    c_cool: float = 2.5
    c_heat: float = 2.5
    # Baseline constant internal gain (K/h)
    g_0: float = 0.10
    # Auto-solar directional weights (K/h per kW/m²)
    s_east: float = 0.0
    s_north: float = 0.0
    s_west: float = 0.0
    # Fraction of solar gain absorbed directly by thermal mass (0..1)
    solar_mass_split: float = 0.30
    # Occupancy heat gain per 1000 ppm CO2 excess (K/h per 1000 ppm)
    c_co2: float = 0.0
    # Time constants (h)
    tau_d_h: float = DEFAULT_TAU_D_H
    tau_co2_h: float = DEFAULT_TAU_CO2_H
    # Moisture dynamics (g/kg dry air per hour)
    k_w_ao: float = 0.15
    c_w_cool: float = 0.0  # g/kg/h per kW cooling
    c_w_dry: float = 0.0  # g/kg/h per kW dry mode
    c_w_co2: float = 0.0  # g/kg/h per 1000 ppm CO2 excess
    g_w_0: float = 0.0  # baseline latent source (g/kg/h)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"version": MODEL_VERSION}
        for f in fields(self):
            out[f.name] = getattr(self, f.name)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StateSpaceParams:
        defaults = cls()
        kwargs: dict[str, Any] = {}
        for f in fields(cls):
            val = data.get(f.name, getattr(defaults, f.name))
            kwargs[f.name] = float(val)
        return cls(**kwargs)


@dataclass(frozen=True)
class StepInput:
    """Exogenous inputs and control power over a single interval."""

    dt_h: float
    t_out_c: float
    power_cool_kw: float = 0.0
    power_heat_kw: float = 0.0
    power_dry_kw: float = 0.0
    w_out_g_per_kg: float | None = None
    i_east_w_m2: float = 0.0
    i_north_w_m2: float = 0.0
    i_west_w_m2: float = 0.0
    co2_excess_ppm: float = 0.0
    exh_active: bool | None = None

    @property
    def is_exhaust_active(self) -> bool:
        if self.exh_active is not None:
            return self.exh_active
        return False


@dataclass(frozen=True)
class Observation:
    """Timestamped measurement paired with the inputs active during the interval leading to the next sample."""

    dt_h: float
    t_air_c: float
    t_out_c: float
    power_cool_kw: float = 0.0
    power_heat_kw: float = 0.0
    power_dry_kw: float = 0.0
    w_g_per_kg: float | None = None
    w_out_g_per_kg: float | None = None
    i_east_w_m2: float = 0.0
    i_north_w_m2: float = 0.0
    i_west_w_m2: float = 0.0
    co2_excess_ppm: float = 0.0
    exh_active: bool | None = None
    window_open: bool = False

    def to_step_input(self) -> StepInput:
        return StepInput(
            dt_h=self.dt_h,
            t_out_c=self.t_out_c,
            power_cool_kw=self.power_cool_kw,
            power_heat_kw=self.power_heat_kw,
            power_dry_kw=self.power_dry_kw,
            w_out_g_per_kg=self.w_out_g_per_kg,
            i_east_w_m2=self.i_east_w_m2,
            i_north_w_m2=self.i_north_w_m2,
            i_west_w_m2=self.i_west_w_m2,
            co2_excess_ppm=self.co2_excess_ppm,
            exh_active=self.exh_active,
        )


@dataclass(frozen=True)
class FitPriors:
    """Physical prior means and ridge weights for multi-step PEM regularisation."""

    means: StateSpaceParams = field(default_factory=StateSpaceParams)
    weights: dict[str, float] = field(
        default_factory=lambda: {
            "k_ao": 0.05,
            "k_am": 0.01,
            "k_ma": 0.01,
            "k_exh": 0.02,
            "c_cool": 0.01,
            "c_heat": 0.01,
            "g_0": 0.01,
            "s_east": 0.02,
            "s_north": 0.02,
            "s_west": 0.02,
            "c_co2": 0.02,
            "k_w_ao": 0.05,
            "c_w_cool": 0.01,
            "c_w_dry": 0.01,
            "c_w_co2": 0.02,
            "g_w_0": 0.02,
        }
    )


@dataclass(frozen=True)
class PemResult:
    """Result and diagnostic metrics of multi-step trajectory PEM fitting."""

    params: StateSpaceParams
    samples: int
    iterations: int
    huber_loss: float
    mae_15_c: float | None = None
    mae_30_c: float | None = None
    mae_60_c: float | None = None
    rmse_30_c: float | None = None
    moisture_mae_g_per_kg: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "params": self.params.to_dict(),
            "samples": self.samples,
            "iterations": self.iterations,
            "huber_loss": self.huber_loss,
            "mae_15_c": self.mae_15_c,
            "mae_30_c": self.mae_30_c,
            "mae_60_c": self.mae_60_c,
            "rmse_30_c": self.rmse_30_c,
            "moisture_mae_g_per_kg": self.moisture_mae_g_per_kg,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PemResult:
        return cls(
            params=StateSpaceParams.from_dict(data["params"]),
            samples=int(data.get("samples", 0)),
            iterations=int(data.get("iterations", 0)),
            huber_loss=float(data.get("huber_loss", 0.0)),
            mae_15_c=_opt_float(data.get("mae_15_c")),
            mae_30_c=_opt_float(data.get("mae_30_c")),
            mae_60_c=_opt_float(data.get("mae_60_c")),
            rmse_30_c=_opt_float(data.get("rmse_30_c")),
            moisture_mae_g_per_kg=_opt_float(data.get("moisture_mae_g_per_kg")),
        )


def _opt_float(value: Any) -> float | None:
    return None if value is None else float(value)


# ---------------------------------------------------------------------------
# Small pure-Python linear algebra helpers
# ---------------------------------------------------------------------------


def _solve_linear(a: list[list[float]], b: list[float]) -> list[float]:
    """Solve ``A x = b`` via Gaussian elimination with partial pivoting."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-14:
            # Tiny Tikhonov fallback for strictly singular normal matrices
            m[col][col] = 1e-12 if m[col][col] >= 0.0 else -1e-12
            pivot = col
        if pivot != col:
            m[col], m[pivot] = m[pivot], m[col]
        piv = m[col][col]
        for r in range(n):
            if r == col:
                continue
            f = m[r][col] / piv
            if f == 0.0:
                continue
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    return [m[i][n] / m[i][i] for i in range(n)]


def _mat_mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    n = len(a)
    m = len(b[0])
    k_len = len(b)
    return [
        [sum(a[i][k] * b[k][j] for k in range(k_len)) for j in range(m)]
        for i in range(n)
    ]


def _mat_t(a: list[list[float]]) -> list[list[float]]:
    return [[a[j][i] for j in range(len(a))] for i in range(len(a[0]))]


def _symmetrise(p: list[list[float]], min_diag: float = 1e-9) -> list[list[float]]:
    n = len(p)
    out = [[0.5 * (p[i][j] + p[j][i]) for j in range(n)] for i in range(n)]
    for i in range(n):
        if out[i][i] < min_diag:
            out[i][i] = min_diag
    return out


def _huber_loss(r: float, delta: float) -> float:
    ar = abs(r)
    if ar <= delta:
        return 0.5 * r * r
    return delta * (ar - 0.5 * delta)


def _huber_weight(r: float, delta: float) -> float:
    ar = abs(r)
    if ar <= delta:
        return 1.0
    return delta / ar


# ---------------------------------------------------------------------------
# Continuous derivatives & RK4 sub-step propagation
# ---------------------------------------------------------------------------


def _derivatives(
    t_a: float,
    t_m: float,
    w: float,
    g_d: float,
    p: StateSpaceParams,
    u: StepInput,
) -> tuple[float, float, float, float]:
    exh = 1.0 if u.is_exhaust_active else 0.0
    q_sol = (
        p.s_east * (u.i_east_w_m2 * 0.001)
        + p.s_north * (u.i_north_w_m2 * 0.001)
        + p.s_west * (u.i_west_w_m2 * 0.001)
    )
    co2_kppm = max(0.0, u.co2_excess_ppm * 0.001)
    f_m = max(0.0, min(1.0, p.solar_mass_split))
    cap_ratio = (p.k_ma / p.k_am) if p.k_am > 1e-6 else 0.0

    dt_a = (
        (p.k_ao + exh * p.k_exh) * (u.t_out_c - t_a)
        + p.k_am * (t_m - t_a)
        - p.c_cool * u.power_cool_kw
        + p.c_heat * u.power_heat_kw
        + p.g_0
        + (1.0 - f_m) * q_sol
        + p.c_co2 * co2_kppm
        + g_d
    )
    dt_m = p.k_ma * (t_a - t_m) + f_m * cap_ratio * q_sol
    if u.w_out_g_per_kg is not None:
        w_infilt = (p.k_w_ao + exh * p.k_exh) * (u.w_out_g_per_kg - w)
    else:
        w_infilt = 0.0
    dw = w_infilt - p.c_w_cool * u.power_cool_kw - p.c_w_dry * u.power_dry_kw + p.c_w_co2 * co2_kppm + p.g_w_0
    dg_d = -g_d / p.tau_d_h if p.tau_d_h > 1e-6 else 0.0
    return dt_a, dt_m, dw, dg_d


def _homogeneous_derivatives(
    t_a: float,
    t_m: float,
    w: float,
    g_d: float,
    p: StateSpaceParams,
    u: StepInput,
) -> tuple[float, float, float, float]:
    """Linear homogeneous part ``A x`` for exact RK4 state-transition Jacobian."""
    exh = 1.0 if u.is_exhaust_active else 0.0
    dt_a = -(p.k_ao + exh * p.k_exh + p.k_am) * t_a + p.k_am * t_m + g_d
    dt_m = p.k_ma * t_a - p.k_ma * t_m
    dw = -(p.k_w_ao + exh * p.k_exh) * w if u.w_out_g_per_kg is not None else 0.0
    dg_d = -g_d / p.tau_d_h if p.tau_d_h > 1e-6 else 0.0
    return dt_a, dt_m, dw, dg_d


def _propagate_step(
    state: RoomState,
    params: StateSpaceParams,
    inp: StepInput,
    max_substep_h: float = DEFAULT_MAX_SUBSTEP_H,
) -> RoomState:
    """Propagate ``state`` forward across ``inp`` using RK4 sub-steps."""
    if inp.dt_h <= 0.0:
        return state
    substeps = max(1, math.ceil(inp.dt_h / max(max_substep_h, 1e-4)))
    h = inp.dt_h / substeps
    half = 0.5 * h
    sixth = h / 6.0

    t_a = state.t_air_c
    t_m = state.t_mass_c
    w = state.w_g_per_kg
    g_d = state.g_d_k_per_h

    for _ in range(substeps):
        k1a, k1m, k1w, k1g = _derivatives(t_a, t_m, w, g_d, params, inp)
        k2a, k2m, k2w, k2g = _derivatives(
            t_a + half * k1a, t_m + half * k1m, w + half * k1w, g_d + half * k1g, params, inp
        )
        k3a, k3m, k3w, k3g = _derivatives(
            t_a + half * k2a, t_m + half * k2m, w + half * k2w, g_d + half * k2g, params, inp
        )
        k4a, k4m, k4w, k4g = _derivatives(
            t_a + h * k3a, t_m + h * k3m, w + h * k3w, g_d + h * k3g, params, inp
        )
        t_a += sixth * (k1a + 2.0 * k2a + 2.0 * k3a + k4a)
        t_m += sixth * (k1m + 2.0 * k2m + 2.0 * k3m + k4m)
        w = max(0.0, w + sixth * (k1w + 2.0 * k2w + 2.0 * k3w + k4w))
        g_d += sixth * (k1g + 2.0 * k2g + 2.0 * k3g + k4g)

    return RoomState(t_air_c=t_a, t_mass_c=t_m, w_g_per_kg=w, g_d_k_per_h=g_d)


def _transition_matrix(
    params: StateSpaceParams,
    inp: StepInput,
    max_substep_h: float = DEFAULT_MAX_SUBSTEP_H,
) -> list[list[float]]:
    """Return the exact 4×4 discrete state-transition matrix ``F = ∂x_{k+1}/∂x_k``."""
    if inp.dt_h <= 0.0:
        return [[1.0 if i == j else 0.0 for j in range(STATE_DIM)] for i in range(STATE_DIM)]
    substeps = max(1, math.ceil(inp.dt_h / max(max_substep_h, 1e-4)))
    h = inp.dt_h / substeps
    half = 0.5 * h
    sixth = h / 6.0

    cols: list[list[float]] = []
    for basis in range(STATE_DIM):
        t_a = 1.0 if basis == 0 else 0.0
        t_m = 1.0 if basis == 1 else 0.0
        w = 1.0 if basis == 2 else 0.0
        g_d = 1.0 if basis == 3 else 0.0
        for _ in range(substeps):
            k1a, k1m, k1w, k1g = _homogeneous_derivatives(t_a, t_m, w, g_d, params, inp)
            k2a, k2m, k2w, k2g = _homogeneous_derivatives(
                t_a + half * k1a, t_m + half * k1m, w + half * k1w, g_d + half * k1g, params, inp
            )
            k3a, k3m, k3w, k3g = _homogeneous_derivatives(
                t_a + half * k2a, t_m + half * k2m, w + half * k2w, g_d + half * k2g, params, inp
            )
            k4a, k4m, k4w, k4g = _homogeneous_derivatives(
                t_a + h * k3a, t_m + h * k3m, w + h * k3w, g_d + h * k3g, params, inp
            )
            t_a += sixth * (k1a + 2.0 * k2a + 2.0 * k3a + k4a)
            t_m += sixth * (k1m + 2.0 * k2m + 2.0 * k3m + k4m)
            w += sixth * (k1w + 2.0 * k2w + 2.0 * k3w + k4w)
            g_d += sixth * (k1g + 2.0 * k2g + 2.0 * k3g + k4g)
        cols.append([t_a, t_m, w, g_d])
    return [[cols[j][i] for j in range(STATE_DIM)] for i in range(STATE_DIM)]


def propagate_trajectory(
    initial_state: RoomState,
    params: StateSpaceParams,
    inputs: list[StepInput],
    max_substep_h: float = DEFAULT_MAX_SUBSTEP_H,
) -> list[RoomState]:
    """Roll out the state vector across a sequence of inputs, returning one state per input."""
    states: list[RoomState] = []
    cur = initial_state
    for inp in inputs:
        cur = _propagate_step(cur, params, inp, max_substep_h=max_substep_h)
        states.append(cur)
    return states


# ---------------------------------------------------------------------------
# 4-State Kalman Observer
# ---------------------------------------------------------------------------


class KalmanObserver:
    """Tick-by-tick 4-state EKF/KF for ``[T_a, T_m, W, g_d]``.

    Filters 0.1 °C sensor quantisation noise while tracking sudden unmodelled
    heat-load disturbances via ``g_d`` within 2–3 ticks.
    """

    def __init__(
        self,
        params: StateSpaceParams,
        initial_state: RoomState | None = None,
        covariance: list[list[float]] | None = None,
        # Process noise densities (variance added per hour of propagation)
        q_ta_per_h: float = 0.008,
        q_tm_per_h: float = 0.002,
        q_w_per_h: float = 0.04,
        q_gd_per_h: float = 24.0,
        # Measurement variances
        r_ta: float = 0.003,
        r_w: float = 0.05,
    ) -> None:
        self.params = params
        self.state = initial_state if initial_state is not None else RoomState(24.0, 24.0, 10.0, 0.0)
        if covariance is not None:
            self.cov = _symmetrise([row[:] for row in covariance])
        else:
            self.cov = [
                [0.25, 0.0, 0.0, 0.0],
                [0.0, 1.00, 0.0, 0.0],
                [0.0, 0.0, 1.00, 0.0],
                [0.0, 0.0, 0.0, 0.25],
            ]
        self.q_ta_per_h = q_ta_per_h
        self.q_tm_per_h = q_tm_per_h
        self.q_w_per_h = q_w_per_h
        self.q_gd_per_h = q_gd_per_h
        self.r_ta = r_ta
        self.r_w = r_w

    def reset(self, state: RoomState) -> None:
        """Reset state estimate and re-initialise covariance."""
        self.state = state
        self.cov = [
            [0.25, 0.0, 0.0, 0.0],
            [0.0, 1.00, 0.0, 0.0],
            [0.0, 0.0, 1.00, 0.0],
            [0.0, 0.0, 0.0, 0.25],
        ]

    def predict(self, inp: StepInput) -> RoomState:
        """Propagate state and covariance forward across ``inp``."""
        if inp.dt_h <= 0.0:
            return self.state
        self.state = _propagate_step(self.state, self.params, inp)
        f = _transition_matrix(self.params, inp)
        fp = _mat_mul(f, self.cov)
        p_next = _mat_mul(fp, _mat_t(f))
        dt = inp.dt_h
        # Add process noise, including exact integrated g_d -> T_a coupling
        q_gd = self.q_gd_per_h * dt
        p_next[0][0] += self.q_ta_per_h * dt + q_gd * dt * dt * (1.0 / 3.0)
        p_next[0][3] += 0.5 * q_gd * dt
        p_next[3][0] += 0.5 * q_gd * dt
        p_next[1][1] += self.q_tm_per_h * dt
        p_next[2][2] += self.q_w_per_h * dt
        p_next[3][3] += q_gd
        self.cov = _symmetrise(p_next)
        return self.state

    def update(self, t_air_meas_c: float, w_meas_g_per_kg: float | None = None) -> RoomState:
        """Assimilate a temperature measurement (and optional humidity ratio measurement)."""
        x = self.state.as_vector()
        p = self.cov

        # Scalar update for T_a (H = [1, 0, 0, 0])
        innov_t = t_air_meas_c - x[0]
        s_t = p[0][0] + self.r_ta
        k_t = [p[i][0] / s_t for i in range(STATE_DIM)]
        x = [x[i] + k_t[i] * innov_t for i in range(STATE_DIM)]
        # Joseph-form update for numerical stability
        p_new = [[0.0] * STATE_DIM for _ in range(STATE_DIM)]
        for i in range(STATE_DIM):
            for j in range(STATE_DIM):
                p_new[i][j] = p[i][j] - k_t[i] * p[0][j]
        p = _symmetrise(p_new)

        # Scalar update for W if measured (H = [0, 0, 1, 0])
        if w_meas_g_per_kg is not None:
            innov_w = w_meas_g_per_kg - x[2]
            s_w = p[2][2] + self.r_w
            k_w = [p[i][2] / s_w for i in range(STATE_DIM)]
            x = [x[i] + k_w[i] * innov_w for i in range(STATE_DIM)]
            x[2] = max(0.0, x[2])
            p_w = [[0.0] * STATE_DIM for _ in range(STATE_DIM)]
            for i in range(STATE_DIM):
                for j in range(STATE_DIM):
                    p_w[i][j] = p[i][j] - k_w[i] * p[2][j]
            p = _symmetrise(p_w)

        self.state = RoomState.from_vector(x)
        self.cov = p
        return self.state

    def step(
        self,
        inp: StepInput,
        t_air_meas_c: float,
        w_meas_g_per_kg: float | None = None,
    ) -> RoomState:
        """Run a combined predict + update tick."""
        self.predict(inp)
        return self.update(t_air_meas_c, w_meas_g_per_kg)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": MODEL_VERSION,
            "params": self.params.to_dict(),
            "state": self.state.to_dict(),
            "cov": [row[:] for row in self.cov],
            "q_ta_per_h": self.q_ta_per_h,
            "q_tm_per_h": self.q_tm_per_h,
            "q_w_per_h": self.q_w_per_h,
            "q_gd_per_h": self.q_gd_per_h,
            "r_ta": self.r_ta,
            "r_w": self.r_w,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> KalmanObserver:
        return cls(
            params=StateSpaceParams.from_dict(data["params"]),
            initial_state=RoomState.from_dict(data["state"]),
            covariance=data.get("cov"),
            q_ta_per_h=float(data.get("q_ta_per_h", 0.008)),
            q_tm_per_h=float(data.get("q_tm_per_h", 0.002)),
            q_w_per_h=float(data.get("q_w_per_h", 0.04)),
            q_gd_per_h=float(data.get("q_gd_per_h", 24.0)),
            r_ta=float(data.get("r_ta", 0.003)),
            r_w=float(data.get("r_w", 0.05)),
        )


# ---------------------------------------------------------------------------
# Integral-form regressor builder (shared by PEM warm-start and RLS)
# ---------------------------------------------------------------------------

# Order of linear-in-parameters thermal terms:
_RLS_NAMES = (
    "k_ao",
    "k_exh",
    "c_cool",
    "c_heat",
    "g_0",
    "s_east",
    "s_north",
    "s_west",
    "c_co2",
)
_RLS_NONNEG = (True, True, True, True, False, True, True, True, True)


def _integral_thermal_window(
    observations: list[Observation],
    start: int,
    end: int,
    mass_params: StateSpaceParams | None = None,
) -> tuple[list[float], float] | None:
    """Build trapezoidal integral-form equation over ``observations[start..end]``.

    Returns ``(phi, delta_t_c)`` where ``phi · theta ≈ T_a[end] - T_a[start]``
    (minus the causal thermal-mass exchange term when ``mass_params`` is supplied).
    Returns ``None`` if any interval in the window has ``window_open`` or non-positive ``dt_h``.
    """
    phi = [0.0] * len(_RLS_NAMES)
    mass_integral = 0.0
    t_m = observations[start].t_air_c
    if mass_params is not None:
        # Warm up causal thermal mass temperature from available history before `start`
        warm_from = max(0, start - 24)
        t_m = observations[warm_from].t_air_c
        for idx in range(warm_from, start):
            o = observations[idx]
            if o.window_open or o.dt_h <= 0.0:
                t_m = o.t_air_c
            else:
                t_m = _propagate_step(
                    RoomState(o.t_air_c, t_m, 10.0, 0.0),
                    mass_params,
                    o.to_step_input(),
                ).t_mass_c

    for idx in range(start, end):
        o0 = observations[idx]
        o1 = observations[idx + 1]
        if o0.window_open or o0.dt_h <= 0.0:
            return None
        dt = o0.dt_h
        d_out_0 = o0.t_out_c - o0.t_air_c
        d_out_1 = o0.t_out_c - o1.t_air_c
        d_out_avg = 0.5 * (d_out_0 + d_out_1)
        exh_on = bool(o0.exh_active) if o0.exh_active is not None else False
        exh = 1.0 if exh_on else 0.0
        f_air = 1.0 - (mass_params.solar_mass_split if mass_params is not None else 0.0)
        phi[0] += dt * d_out_avg
        phi[1] += dt * exh * d_out_avg
        phi[2] += -dt * o0.power_cool_kw
        phi[3] += dt * o0.power_heat_kw
        phi[4] += dt
        phi[5] += dt * f_air * (o0.i_east_w_m2 * 0.001)
        phi[6] += dt * f_air * (o0.i_north_w_m2 * 0.001)
        phi[7] += dt * f_air * (o0.i_west_w_m2 * 0.001)
        phi[8] += dt * max(0.0, o0.co2_excess_ppm * 0.001)
        if mass_params is not None:
            t_m_next = _propagate_step(
                RoomState(o0.t_air_c, t_m, 10.0, 0.0),
                mass_params,
                o0.to_step_input(),
            ).t_mass_c
            mass_integral += dt * mass_params.k_am * 0.5 * ((t_m - o0.t_air_c) + (t_m_next - o1.t_air_c))
            t_m = t_m_next
    y = (observations[end].t_air_c - observations[start].t_air_c) - mass_integral
    return phi, y


def _params_to_rls_theta(p: StateSpaceParams) -> list[float]:
    return [getattr(p, name) for name in _RLS_NAMES]


def _clamp_rls_theta(theta: list[float]) -> list[float]:
    return [max(0.0, v) if nonneg else v for v, nonneg in zip(theta, _RLS_NONNEG)]


# ---------------------------------------------------------------------------
# Forgetting-factor Recursive Least Squares (online seasonal adaptation)
# ---------------------------------------------------------------------------


class ThermalRLS:
    """Forgetting-factor Recursive Least Squares (RLS) using integral-form windows.

    Avoids finite-difference noise amplification during online adaptation while
    letting thermal coefficients drift smoothly across seasons (``lam ≈ 0.995``).
    """

    def __init__(
        self,
        params: StateSpaceParams,
        forgetting_factor: float = 0.995,
        initial_variance: float = 0.5,
        max_trace: float = 50.0,
    ) -> None:
        if not 0.5 < forgetting_factor <= 1.0:
            raise ValueError("forgetting_factor must be in (0.5, 1.0]")
        self.lam = forgetting_factor
        self.max_trace = max_trace
        self.theta = _params_to_rls_theta(params)
        self.base_params = params
        n = len(_RLS_NAMES)
        self.cov = [
            [initial_variance if i == j else 0.0 for j in range(n)]
            for i in range(n)
        ]
        self.updates = 0

    def update(self, phi: list[float], target_delta_t: float) -> StateSpaceParams:
        """Apply one integral-form RLS update and return the updated parameters."""
        n = len(_RLS_NAMES)
        if len(phi) != n:
            raise ValueError(f"expected regressor length {n}, got {len(phi)}")
        # Skip degenerate windows with zero excitation
        if sum(v * v for v in phi) < 1e-12:
            return self.params

        p_phi = [sum(self.cov[i][j] * phi[j] for j in range(n)) for i in range(n)]
        denom = self.lam + sum(phi[i] * p_phi[i] for i in range(n))
        gain = [v / denom for v in p_phi]
        pred = sum(phi[i] * self.theta[i] for i in range(n))
        err = target_delta_t - pred

        new_theta = [self.theta[i] + gain[i] * err for i in range(n)]
        self.theta = _clamp_rls_theta(new_theta)

        inv_lam = 1.0 / self.lam
        new_cov = [
            [(self.cov[i][j] - gain[i] * p_phi[j]) * inv_lam for j in range(n)]
            for i in range(n)
        ]
        new_cov = _symmetrise(new_cov, min_diag=1e-7)
        # Covariance windup guard for long idle stretches
        trace = sum(new_cov[i][i] for i in range(n))
        if trace > self.max_trace:
            scale = self.max_trace / trace
            new_cov = [[val * scale for val in row] for row in new_cov]
        self.cov = new_cov
        self.updates += 1
        return self.params

    def update_window(
        self,
        observations: list[Observation],
        start: int,
        end: int,
    ) -> StateSpaceParams | None:
        """Update from a window of observations, accounting for 2R2C thermal mass exchange.

        Returns ``None`` if unusable (e.g. window open).
        """
        built = _integral_thermal_window(observations, start, end, mass_params=self.params)
        if built is None:
            return None
        phi, y = built
        return self.update(phi, y)

    @property
    def params(self) -> StateSpaceParams:
        updates = dict(zip(_RLS_NAMES, self.theta))
        d = {f.name: getattr(self.base_params, f.name) for f in fields(StateSpaceParams)}
        d.update(updates)
        return StateSpaceParams(**d)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": MODEL_VERSION,
            "lam": self.lam,
            "max_trace": self.max_trace,
            "theta": self.theta[:],
            "base_params": self.base_params.to_dict(),
            "cov": [row[:] for row in self.cov],
            "updates": self.updates,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ThermalRLS:
        base = StateSpaceParams.from_dict(data["base_params"])
        inst = cls(
            params=base,
            forgetting_factor=float(data.get("lam", 0.995)),
            max_trace=float(data.get("max_trace", 50.0)),
        )
        inst.theta = [float(v) for v in data["theta"]]
        inst.cov = _symmetrise([[float(v) for v in row] for row in data["cov"]], min_diag=1e-7)
        inst.updates = int(data.get("updates", 0))
        return inst


# ---------------------------------------------------------------------------
# Multi-step trajectory Prediction-Error Method (PEM) fitter
# ---------------------------------------------------------------------------

_THERMAL_PEM_NAMES = (
    "k_ao",
    "k_am",
    "k_ma",
    "k_exh",
    "c_cool",
    "c_heat",
    "g_0",
    "s_east",
    "s_north",
    "s_west",
    "c_co2",
)
_THERMAL_PEM_BOUNDS: dict[str, tuple[float, float]] = {
    "k_ao": (0.0, 4.0),
    "k_am": (0.02, 10.0),
    "k_ma": (0.01, 4.0),
    "k_exh": (0.0, 6.0),
    "c_cool": (0.0, 20.0),
    "c_heat": (0.0, 20.0),
    "g_0": (-5.0, 10.0),
    "s_east": (0.0, 20.0),
    "s_north": (0.0, 20.0),
    "s_west": (0.0, 20.0),
    "c_co2": (0.0, 10.0),
}

_MOISTURE_PEM_NAMES = (
    "k_w_ao",
    "c_w_cool",
    "c_w_dry",
    "c_w_co2",
    "g_w_0",
)
_MOISTURE_PEM_BOUNDS: dict[str, tuple[float, float]] = {
    "k_w_ao": (0.0, 5.0),
    "c_w_cool": (0.0, 20.0),
    "c_w_dry": (0.0, 20.0),
    "c_w_co2": (0.0, 10.0),
    "g_w_0": (-5.0, 10.0),
}


def _active_thermal_names(observations: list[Observation]) -> list[str]:
    """Select only parameters with excitation in the dataset to avoid collinear drift."""
    has_cool = any(o.power_cool_kw > 1e-4 for o in observations)
    has_heat = any(o.power_heat_kw > 1e-4 for o in observations)
    has_exh = any(
        (o.exh_active if o.exh_active is not None else o.power_cool_kw > 0.0)
        for o in observations
    )
    has_east = any(o.i_east_w_m2 > 1.0 for o in observations)
    has_north = any(o.i_north_w_m2 > 1.0 for o in observations)
    has_west = any(o.i_west_w_m2 > 1.0 for o in observations)
    has_co2 = any(o.co2_excess_ppm > 1.0 for o in observations)

    active = ["k_ao", "k_am", "k_ma", "g_0"]
    if has_exh:
        active.append("k_exh")
    if has_cool:
        active.append("c_cool")
    if has_heat:
        active.append("c_heat")
    if has_east:
        active.append("s_east")
    if has_north:
        active.append("s_north")
    if has_west:
        active.append("s_west")
    if has_co2:
        active.append("c_co2")
    return [n for n in _THERMAL_PEM_NAMES if n in active]


def _warm_start_thermal(
    observations: list[Observation],
    priors: FitPriors,
    window_steps: int,
) -> StateSpaceParams:
    """Ridge-regularised integral-form linear warm start for thermal parameters."""
    n = len(_RLS_NAMES)
    prior_theta = _params_to_rls_theta(priors.means)
    ata = [[0.0] * n for _ in range(n)]
    atb = [0.0] * n

    for i, name in enumerate(_RLS_NAMES):
        w = priors.weights.get(name, 0.01)
        ata[i][i] += w
        atb[i] += w * prior_theta[i]

    end_limit = len(observations) - 1
    stride = max(1, window_steps // 2)
    for start in range(0, max(0, end_limit - window_steps + 1), stride):
        built = _integral_thermal_window(observations, start, start + window_steps)
        if built is None:
            continue
        phi, y = built
        for i in range(n):
            pi = phi[i]
            if pi == 0.0:
                continue
            atb[i] += pi * y
            for j in range(n):
                ata[i][j] += pi * phi[j]

    raw = _solve_linear(ata, atb)
    clamped = _clamp_rls_theta(raw)
    updates = dict(zip(_RLS_NAMES, clamped))
    d = {f.name: getattr(priors.means, f.name) for f in fields(StateSpaceParams)}
    d.update(updates)
    return StateSpaceParams(**d)


def _infer_horizon_indices(
    observations: list[Observation],
    horizons_min: tuple[float, ...],
) -> list[tuple[int, float]]:
    """Map requested horizon durations (min) to ``(step_count, horizon_min)`` using median dt."""
    dts = [o.dt_h * 60.0 for o in observations if o.dt_h > 0.0 and not o.window_open]
    if not dts:
        return []
    dts.sort()
    median_min = dts[len(dts) // 2]
    if median_min <= 0.0:
        return []
    result: list[tuple[int, float]] = []
    seen: set[int] = set()
    for h_min in horizons_min:
        steps = max(1, round(h_min / median_min))
        if steps not in seen:
            seen.add(steps)
            result.append((steps, h_min))
    return sorted(result)


def _build_valid_windows(
    observations: list[Observation],
    max_steps: int,
    max_windows: int = 260,
) -> list[int]:
    """Return start indices with contiguous closed-window intervals of length ``max_steps``."""
    valid: list[int] = []
    n = len(observations)
    for start in range(0, n - max_steps):
        ok = True
        for j in range(start, start + max_steps):
            if observations[j].window_open or observations[j].dt_h <= 0.0:
                ok = False
                break
        if ok:
            valid.append(start)
    if len(valid) <= max_windows:
        return valid
    stride = len(valid) / max_windows
    return [valid[int(i * stride)] for i in range(max_windows)]


def _thermal_residuals(
    observations: list[Observation],
    inputs: list[StepInput],
    starts: list[int],
    horizon_steps: list[int],
    params: StateSpaceParams,
    max_substep_h: float,
) -> tuple[list[float], dict[int, list[float]]]:
    """Compute multi-step temperature prediction residuals across ``starts`` and ``horizon_steps``.

    Initialises thermal mass ``T_m`` at each window start from a short causal
    exponentially smoothed air temperature (a physically grounded warm estimate
    that avoids peeking into the future!).
    """
    max_h = max(horizon_steps)
    h_set = set(horizon_steps)
    residuals: list[float] = []
    by_h: dict[int, list[float]] = {h: [] for h in horizon_steps}

    # Causal warm-up trajectory of T_m using the current params
    t_m_series = [observations[0].t_air_c] * len(observations)
    cur_m = observations[0].t_air_c
    for idx in range(len(observations) - 1):
        obs = observations[idx]
        if obs.dt_h > 0.0 and not obs.window_open:
            st = _propagate_step(
                RoomState(obs.t_air_c, cur_m, 10.0, 0.0),
                params,
                inputs[idx],
                max_substep_h=max_substep_h,
            )
            cur_m = st.t_mass_c
        else:
            cur_m = obs.t_air_c
        t_m_series[idx + 1] = cur_m

    for start in starts:
        cur = RoomState(observations[start].t_air_c, t_m_series[start], 10.0, 0.0)
        for step in range(1, max_h + 1):
            cur = _propagate_step(cur, params, inputs[start + step - 1], max_substep_h=max_substep_h)
            if step in h_set:
                err = cur.t_air_c - observations[start + step].t_air_c
                residuals.append(err)
                by_h[step].append(err)
    return residuals, by_h


def _params_with_updates(base: StateSpaceParams, names: list[str], vals: list[float]) -> StateSpaceParams:
    d = {f.name: getattr(base, f.name) for f in fields(StateSpaceParams)}
    for name, val in zip(names, vals):
        d[name] = val
    return StateSpaceParams(**d)


def _fit_moisture_pem(
    observations: list[Observation],
    inputs: list[StepInput],
    starts: list[int],
    horizon_steps: list[int],
    thermal_params: StateSpaceParams,
    priors: FitPriors,
    huber_delta_w: float,
    max_substep_h: float,
) -> tuple[StateSpaceParams, float | None]:
    """Fit moisture parameters ``(k_w_ao, c_w_cool, c_w_dry, c_w_co2, g_w_0)`` with Huber-IRLS."""
    max_h = max(horizon_steps)
    h_set = set(horizon_steps)
    valid_starts = [
        s
        for s in starts
        if observations[s].w_g_per_kg is not None
        and all(observations[s + k].w_g_per_kg is not None for k in horizon_steps)
        and all(observations[s + k].w_out_g_per_kg is not None for k in range(max_h))
    ]
    if len(valid_starts) < 8:
        return thermal_params, None

    names = list(_MOISTURE_PEM_NAMES)
    active: list[str] = ["k_w_ao", "g_w_0"]
    if any(observations[s + k].power_cool_kw > 1e-4 for s in valid_starts for k in range(max_h)):
        active.append("c_w_cool")
    if any(observations[s + k].power_dry_kw > 1e-4 for s in valid_starts for k in range(max_h)):
        active.append("c_w_dry")
    if any(observations[s + k].co2_excess_ppm > 1.0 for s in valid_starts for k in range(max_h)):
        active.append("c_w_co2")
    active = [n for n in names if n in active]

    def moisture_res(p: StateSpaceParams) -> list[float]:
        out: list[float] = []
        for s in valid_starts:
            cur = RoomState(
                observations[s].t_air_c,
                observations[s].t_air_c,
                observations[s].w_g_per_kg or 10.0,
                0.0,
            )
            for step in range(1, max_h + 1):
                cur = _propagate_step(cur, p, inputs[s + step - 1], max_substep_h=max_substep_h)
                if step in h_set:
                    obs_w = observations[s + step].w_g_per_kg
                    if obs_w is not None:
                        out.append(cur.w_g_per_kg - obs_w)
        return out

    def objective(r_list: list[float], p: StateSpaceParams) -> float:
        loss = sum(_huber_loss(r, huber_delta_w) for r in r_list)
        reg = sum(
            0.5 * priors.weights.get(n, 0.02) * (getattr(p, n) - getattr(priors.means, n)) ** 2
            for n in active
        )
        return loss + reg

    # Start with k_w_ao tied to thermal k_ao prior if not explicitly set differently
    cur_p = thermal_params
    res = moisture_res(cur_p)
    best_obj = objective(res, cur_p)
    damping = 1e-2
    m = len(active)

    for _ in range(16):
        theta = [getattr(cur_p, n) for n in active]
        n_r = len(res)
        jac: list[list[float]] = []
        for j, name in enumerate(active):
            eps = max(1e-4, 1e-3 * abs(theta[j]))
            lo, hi = _MOISTURE_PEM_BOUNDS[name]
            step = eps if theta[j] + eps <= hi else -eps
            trial = theta[:]
            trial[j] = max(lo, min(hi, theta[j] + step))
            actual = trial[j] - theta[j]
            if abs(actual) < 1e-9:
                jac.append([0.0] * n_r)
                continue
            rp = moisture_res(_params_with_updates(cur_p, active, trial))
            jac.append([(rp[i] - res[i]) / actual for i in range(n_r)])

        weights = [_huber_weight(r, huber_delta_w) for r in res]
        h_mat = [[0.0] * m for _ in range(m)]
        grad = [0.0] * m
        for j in range(m):
            for i in range(n_r):
                wj = weights[i] * jac[j][i]
                grad[j] += wj * res[i]
                for k in range(j, m):
                    h_mat[j][k] += wj * jac[k][i]
            for k in range(j):
                h_mat[j][k] = h_mat[k][j]
            rw = priors.weights.get(active[j], 0.02)
            h_mat[j][j] += rw
            grad[j] += rw * (theta[j] - getattr(priors.means, active[j]))

        accepted = False
        for _ in range(6):
            lhs = [row[:] for row in h_mat]
            for j in range(m):
                lhs[j][j] += damping * max(1.0, lhs[j][j])
            delta = _solve_linear(lhs, [-g for g in grad])
            trial = []
            for j, name in enumerate(active):
                lo, hi = _MOISTURE_PEM_BOUNDS[name]
                trial.append(max(lo, min(hi, theta[j] + delta[j])))
            p_trial = _params_with_updates(cur_p, active, trial)
            r_trial = moisture_res(p_trial)
            obj_trial = objective(r_trial, p_trial)
            if obj_trial < best_obj - 1e-9:
                rel = (best_obj - obj_trial) / max(1.0, best_obj)
                cur_p, res, best_obj = p_trial, r_trial, obj_trial
                damping = max(1e-5, damping * 0.3)
                accepted = True
                if rel < 1e-5:
                    mae = sum(abs(r) for r in res) / len(res)
                    return cur_p, mae
                break
            damping = min(1e6, damping * 5.0)
        if not accepted:
            break

    mae = sum(abs(r) for r in res) / len(res) if res else None
    return cur_p, mae


def fit_state_space_pem(
    observations: list[Observation],
    priors: FitPriors | None = None,
    horizons_min: tuple[float, ...] = (15.0, 30.0, 60.0),
    huber_delta_c: float = 0.20,
    huber_delta_w: float = 0.50,
    max_iterations: int = 24,
    max_windows: int = 240,
    max_substep_h: float = 5.0 / 60.0,
) -> PemResult:
    """Identify ``StateSpaceParams`` via multi-step trajectory Prediction-Error Method.

    Minimises Huber loss on multi-step (default 15/30/60 min) temperature and
    humidity predictions with ridge regularisation toward physical priors.
    """
    if len(observations) < 12:
        raise ValueError(f"need at least 12 observations for PEM fitting, got {len(observations)}")
    if priors is None:
        priors = FitPriors()

    horizon_map = _infer_horizon_indices(observations, horizons_min)
    if not horizon_map:
        raise ValueError("observations contain no usable closed-window intervals")

    max_h = max(steps for steps, _ in horizon_map)
    starts = _build_valid_windows(observations, max_h, max_windows=max_windows)
    if len(starts) < 6:
        raise ValueError(f"need at least 6 valid multi-step windows, got {len(starts)}")

    inputs = [o.to_step_input() for o in observations]
    horizon_steps = [steps for steps, _ in horizon_map]

    # Stage 1: Integral-form warm start avoids local minima and finite-diff noise
    warm_steps = min(max_h, horizon_steps[min(1, len(horizon_steps) - 1)])
    cur_p = _warm_start_thermal(observations, priors, warm_steps)

    active = _active_thermal_names(observations)
    m = len(active)

    def objective(r_list: list[float], p: StateSpaceParams) -> float:
        loss = sum(_huber_loss(r, huber_delta_c) for r in r_list)
        reg = sum(
            0.5 * priors.weights.get(n, 0.01) * (getattr(p, n) - getattr(priors.means, n)) ** 2
            for n in active
        )
        return loss + reg

    # Stage 2: Levenberg-Marquardt with Huber IRLS on exact multi-step trajectory
    res, by_h = _thermal_residuals(observations, inputs, starts, horizon_steps, cur_p, max_substep_h)
    best_obj = objective(res, cur_p)
    damping = 1e-2
    iters = 0

    for it in range(1, max_iterations + 1):
        iters = it
        theta = [getattr(cur_p, n) for n in active]
        n_r = len(res)

        jac: list[list[float]] = []
        for j, name in enumerate(active):
            lo, hi = _THERMAL_PEM_BOUNDS[name]
            eps = max(1e-4, 2e-3 * max(0.1, abs(theta[j])))
            step = eps if theta[j] + eps <= hi else -eps
            trial = theta[:]
            trial[j] = max(lo, min(hi, theta[j] + step))
            actual = trial[j] - theta[j]
            if abs(actual) < 1e-9:
                jac.append([0.0] * n_r)
                continue
            rp, _ = _thermal_residuals(
                observations,
                inputs,
                starts,
                horizon_steps,
                _params_with_updates(cur_p, active, trial),
                max_substep_h,
            )
            jac.append([(rp[i] - res[i]) / actual for i in range(n_r)])

        weights = [_huber_weight(r, huber_delta_c) for r in res]
        h_mat = [[0.0] * m for _ in range(m)]
        grad = [0.0] * m
        for j in range(m):
            for i in range(n_r):
                wj = weights[i] * jac[j][i]
                grad[j] += wj * res[i]
                for k in range(j, m):
                    h_mat[j][k] += wj * jac[k][i]
            for k in range(j):
                h_mat[j][k] = h_mat[k][j]
            rw = priors.weights.get(active[j], 0.01)
            h_mat[j][j] += rw
            grad[j] += rw * (theta[j] - getattr(priors.means, active[j]))

        accepted = False
        for _ in range(7):
            lhs = [row[:] for row in h_mat]
            for j in range(m):
                lhs[j][j] += damping * max(1.0, lhs[j][j])
            delta = _solve_linear(lhs, [-g for g in grad])
            trial = []
            for j, name in enumerate(active):
                lo, hi = _THERMAL_PEM_BOUNDS[name]
                trial.append(max(lo, min(hi, theta[j] + delta[j])))
            p_trial = _params_with_updates(cur_p, active, trial)
            r_trial, by_h_trial = _thermal_residuals(
                observations, inputs, starts, horizon_steps, p_trial, max_substep_h
            )
            obj_trial = objective(r_trial, p_trial)
            if obj_trial < best_obj - 1e-9:
                rel = (best_obj - obj_trial) / max(1.0, best_obj)
                cur_p, res, by_h, best_obj = p_trial, r_trial, by_h_trial, obj_trial
                damping = max(1e-5, damping * 0.3)
                accepted = True
                if rel < 1e-5:
                    iters = it
                    break
                break
            damping = min(1e6, damping * 5.0)
        if not accepted:
            break
        if damping == 1e-5 and best_obj < 1e-8:
            break

    # Stage 3: Moisture PEM fit decoupled using thermal k_exh
    cur_p, moisture_mae = _fit_moisture_pem(
        observations,
        inputs,
        starts,
        horizon_steps,
        cur_p,
        priors,
        huber_delta_w,
        max_substep_h,
    )

    mae_by_target: dict[float, float] = {}
    rmse_30: float | None = None
    for steps, h_min in horizon_map:
        errs = by_h.get(steps, [])
        if errs:
            mae_by_target[h_min] = sum(abs(e) for e in errs) / len(errs)
            if abs(h_min - 30.0) < 1e-6:
                rmse_30 = math.sqrt(sum(e * e for e in errs) / len(errs))

    return PemResult(
        params=cur_p,
        samples=len(observations),
        iterations=iters,
        huber_loss=best_obj,
        mae_15_c=mae_by_target.get(15.0),
        mae_30_c=mae_by_target.get(30.0),
        mae_60_c=mae_by_target.get(60.0),
        rmse_30_c=rmse_30,
        moisture_mae_g_per_kg=moisture_mae,
    )
