"""Probabilistic occupancy hazard model for unscheduled pre-cooling.

Pure Python, zero external dependencies (standard library only).

Learns arrival and departure discrete-time hazard rates from historical binary
occupancy, motion or CO2 transitions, with hierarchical shrinkage from specific
``(weekday, hour)`` cells toward ``(is_weekend, hour)`` and hour-level Beta priors.

Forward semi-Markov propagation predicts:
    P(home_{t+k} | weekday, hour, current_away_duration_min)
and ``expected_arrival_minutes(...)`` computes the expected time until return
so MPC / pre-cooling can act ahead of likely arrivals without manual schedules.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Any

MODEL_VERSION = 1
DEFAULT_STEP_MIN = 15.0
# Away-duration bin upper bounds (minutes). Last bin is open-ended.
AWAY_BIN_EDGES_MIN: tuple[float, ...] = (15.0, 30.0, 60.0, 120.0, 240.0, 480.0)
NUM_AWAY_BINS = len(AWAY_BIN_EDGES_MIN) + 1
HOURS_PER_DAY = 24
WEEKDAYS = 7


def _away_bin(duration_min: float) -> int:
    d = max(0.0, duration_min)
    for idx, edge in enumerate(AWAY_BIN_EDGES_MIN):
        if d < edge:
            return idx
    return NUM_AWAY_BINS - 1


def _local_weekday_hour_minute(
    ts_epoch_s: float,
    tz_offset_min: int = 0,
    tz: datetime.tzinfo | None = None,
) -> tuple[int, int, int]:
    """Return ``(weekday, hour, minute)`` in ``tz`` (or fixed ``tz_offset_min`` when unset)."""
    zone = tz if tz is not None else datetime.timezone(datetime.timedelta(minutes=tz_offset_min))
    dt = datetime.datetime.fromtimestamp(ts_epoch_s, tz=zone)
    return dt.weekday(), dt.hour, dt.minute


def _advance_clock(
    weekday: int,
    hour: int,
    minute: int,
    delta_min: float,
) -> tuple[int, int, int]:
    total = int(round(minute + delta_min))
    add_h, new_min = divmod(total, 60)
    add_d, new_h = divmod(hour + add_h, 24)
    new_wd = (weekday + add_d) % WEEKDAYS
    return new_wd, new_h, new_min


@dataclass(frozen=True)
class OccupancyObservation:
    """Single historical occupancy sample (Unix epoch seconds, UTC)."""

    ts_epoch_s: float
    occupied: bool


def infer_occupied(
    motion: bool | None = None,
    presence: bool | None = None,
    co2_excess_ppm: float | None = None,
    co2_threshold_ppm: float = 120.0,
) -> bool | None:
    """Fuse binary presence, motion, and CO2 excess into a single occupancy signal.

    Returns ``None`` when no sensor input is available.
    """
    signals: list[bool] = []
    if presence is not None:
        signals.append(bool(presence))
    if motion is not None:
        signals.append(bool(motion))
    if co2_excess_ppm is not None:
        signals.append(co2_excess_ppm >= co2_threshold_ppm)
    if not signals:
        return None
    return any(signals)


class OccupancyHazardModel:
    """Discrete-time semi-Markov occupancy hazard model.

    Tracks arrival hazard ``h(weekday, hour, away_bin)`` and departure hazard
    ``d(weekday, hour)`` with hierarchical shrinkage so sparse weekday cells
    borrow statistical strength from weekday/weekend aggregates.
    """

    def __init__(
        self,
        step_min: float = DEFAULT_STEP_MIN,
        prior_arrival_strength: float = 2.0,
        prior_arrival_rate: float = 0.05,
        prior_departure_strength: float = 2.0,
        prior_departure_rate: float = 0.05,
        pool_weight: float = 4.0,
    ) -> None:
        if step_min <= 0.0:
            raise ValueError("step_min must be positive")
        self.step_min = float(step_min)
        self.prior_arrival_strength = float(prior_arrival_strength)
        self.prior_arrival_rate = float(prior_arrival_rate)
        self.prior_departure_strength = float(prior_departure_strength)
        self.prior_departure_rate = float(prior_departure_rate)
        self.pool_weight = float(pool_weight)

        # Counts indexed by [weekday][hour][away_bin]
        self.arr_hits: list[list[list[float]]] = [
            [[0.0] * NUM_AWAY_BINS for _ in range(HOURS_PER_DAY)] for _ in range(WEEKDAYS)
        ]
        self.arr_trials: list[list[list[float]]] = [
            [[0.0] * NUM_AWAY_BINS for _ in range(HOURS_PER_DAY)] for _ in range(WEEKDAYS)
        ]
        # Aggregated departure counts indexed by [weekday][hour]
        self.dep_hits: list[list[float]] = [[0.0] * HOURS_PER_DAY for _ in range(WEEKDAYS)]
        self.dep_trials: list[list[float]] = [[0.0] * HOURS_PER_DAY for _ in range(WEEKDAYS)]
        # Baseline marginal occupancy counts indexed by [weekday][hour]
        self.occ_hits: list[list[float]] = [[0.0] * HOURS_PER_DAY for _ in range(WEEKDAYS)]
        self.occ_trials: list[list[float]] = [[0.0] * HOURS_PER_DAY for _ in range(WEEKDAYS)]
        self.total_transitions: int = 0

    def observe_transition(
        self,
        weekday: int,
        hour: int,
        prev_occupied: bool,
        curr_occupied: bool,
        away_duration_min: float = 0.0,
        dt_min: float | None = None,
    ) -> None:
        """Record one state observation/transition.

        When ``dt_min`` differs from ``self.step_min``, the hazard trial is scaled
        proportionally (``weight = dt_min / step_min``) capped sensibly so large
        telemetry gaps do not distort transition counts.
        """
        wd = weekday % WEEKDAYS
        hr = hour % HOURS_PER_DAY
        step = self.step_min if dt_min is None else dt_min
        if step <= 0.0:
            return
        weight = min(1.0, step / self.step_min)

        self.occ_trials[wd][hr] += weight
        if curr_occupied:
            self.occ_hits[wd][hr] += weight

        if prev_occupied:
            self.dep_trials[wd][hr] += weight
            if not curr_occupied:
                self.dep_hits[wd][hr] += 1.0
        else:
            b = _away_bin(away_duration_min)
            self.arr_trials[wd][hr][b] += weight
            if curr_occupied:
                self.arr_hits[wd][hr][b] += 1.0
        self.total_transitions += 1

    def fit_history(
        self,
        observations: list[OccupancyObservation],
        tz_offset_min: int = 0,
        max_gap_min: float = 120.0,
        tz: datetime.tzinfo | None = None,
    ) -> int:
        """Ingest a chronological sequence of occupancy observations.

        Gaps longer than ``max_gap_min`` skip the missing interval without fabricating
        arrivals or departures or resetting an unknown away-duration into the ``<15 min`` bin.
        """
        if len(observations) < 2:
            return 0
        ordered = sorted(observations, key=lambda o: o.ts_epoch_s)
        added = 0
        away_min: float | None = 0.0 if ordered[0].occupied else None
        for prev, curr in zip(ordered, ordered[1:]):
            dt_min = (curr.ts_epoch_s - prev.ts_epoch_s) / 60.0
            if dt_min <= 0.0:
                continue
            if dt_min > max_gap_min:
                away_min = 0.0 if curr.occupied else None
                continue
            if not prev.occupied and away_min is None:
                if curr.occupied:
                    away_min = 0.0
                continue
            wd, hr, _ = _local_weekday_hour_minute(prev.ts_epoch_s, tz_offset_min, tz=tz)
            self.observe_transition(
                weekday=wd,
                hour=hr,
                prev_occupied=prev.occupied,
                curr_occupied=curr.occupied,
                away_duration_min=away_min or 0.0,
                dt_min=dt_min,
            )
            added += 1
            if curr.occupied:
                away_min = 0.0
            else:
                away_min = ((away_min or 0.0) + dt_min) if not prev.occupied else dt_min
        return added

    def _pooled_arrival_rate(self, is_weekend: bool, hour: int, away_b: int) -> float:
        """Pool arrival hazard across matching weekdays/weekend days for ``(hour, away_bin)``."""
        days = (5, 6) if is_weekend else (0, 1, 2, 3, 4)
        # First shrink toward the hour's pooled rate across all away bins
        h_hits = sum(self.arr_hits[d][hour][b] for d in days for b in range(NUM_AWAY_BINS))
        h_trials = sum(self.arr_trials[d][hour][b] for d in days for b in range(NUM_AWAY_BINS))
        hour_prior = (
            h_hits + self.prior_arrival_strength * self.prior_arrival_rate
        ) / (h_trials + self.prior_arrival_strength)

        b_hits = sum(self.arr_hits[d][hour][away_b] for d in days)
        b_trials = sum(self.arr_trials[d][hour][away_b] for d in days)
        return (b_hits + self.pool_weight * hour_prior) / (b_trials + self.pool_weight)

    def arrival_hazard(self, weekday: int, hour: int, away_duration_min: float) -> float:
        """Probability of arriving within one ``step_min`` given current away duration."""
        wd = weekday % WEEKDAYS
        hr = hour % HOURS_PER_DAY
        b = _away_bin(away_duration_min)
        pooled = self._pooled_arrival_rate(wd >= 5, hr, b)
        hits = self.arr_hits[wd][hr][b]
        trials = self.arr_trials[wd][hr][b]
        rate = (hits + self.pool_weight * pooled) / (trials + self.pool_weight)
        return max(0.0, min(1.0, rate))

    def departure_hazard(self, weekday: int, hour: int) -> float:
        """Probability of leaving within one ``step_min`` when currently home."""
        wd = weekday % WEEKDAYS
        hr = hour % HOURS_PER_DAY
        days = (5, 6) if wd >= 5 else (0, 1, 2, 3, 4)
        p_hits = sum(self.dep_hits[d][hr] for d in days)
        p_trials = sum(self.dep_trials[d][hr] for d in days)
        pooled = (
            p_hits + self.prior_departure_strength * self.prior_departure_rate
        ) / (p_trials + self.prior_departure_strength)
        rate = (self.dep_hits[wd][hr] + self.pool_weight * pooled) / (
            self.dep_trials[wd][hr] + self.pool_weight
        )
        return max(0.0, min(1.0, rate))

    def baseline_occupancy(self, weekday: int, hour: int) -> float:
        """Marginal probability of being home during ``(weekday, hour)``."""
        wd = weekday % WEEKDAYS
        hr = hour % HOURS_PER_DAY
        days = (5, 6) if wd >= 5 else (0, 1, 2, 3, 4)
        p_hits = sum(self.occ_hits[d][hr] for d in days)
        p_trials = sum(self.occ_trials[d][hr] for d in days)
        pooled = (p_hits + 1.0) / (p_trials + 2.0)
        return (self.occ_hits[wd][hr] + self.pool_weight * pooled) / (
            self.occ_trials[wd][hr] + self.pool_weight
        )

    def _propagate_distribution(
        self,
        weekday: int,
        hour: int,
        current_away_duration_min: float | None,
        horizon_min: float,
        minute: int = 0,
    ) -> list[tuple[float, float]]:
        """Forward semi-Markov propagation returning ``[(offset_min, p_home), ...]``."""
        if horizon_min <= 0.0:
            p0 = 1.0 if current_away_duration_min is None else 0.0
            return [(0.0, p0)]

        steps = max(1, int(round(horizon_min / self.step_min)))
        # Discrete distribution over away duration bins plus home state
        p_home = 1.0 if current_away_duration_min is None else 0.0
        # Track mass by exact away duration (quantised to step_min, capped at last bin edge)
        max_steps_tracked = int(AWAY_BIN_EDGES_MIN[-1] / self.step_min) + 1
        away_mass: dict[int, float] = {}
        if current_away_duration_min is not None:
            init_idx = min(max_steps_tracked, max(0, int(round(max(0.0, current_away_duration_min) / self.step_min))))
            away_mass[init_idx] = 1.0

        wd, hr, mn = weekday % WEEKDAYS, hour % HOURS_PER_DAY, minute % 60
        out: list[tuple[float, float]] = []

        for step in range(1, steps + 1):
            d_rate = self.departure_hazard(wd, hr)
            next_home = p_home * (1.0 - d_rate)
            next_away: dict[int, float] = {}
            left = p_home * d_rate
            if left > 0.0:
                next_away[0] = next_away.get(0, 0.0) + left

            for idx, mass in away_mass.items():
                if mass <= 1e-12:
                    continue
                dur_min = idx * self.step_min
                h_rate = self.arrival_hazard(wd, hr, dur_min)
                arr = mass * h_rate
                stay = mass - arr
                next_home += arr
                if stay > 1e-12:
                    next_idx = min(max_steps_tracked, idx + 1)
                    next_away[next_idx] = next_away.get(next_idx, 0.0) + stay

            p_home = max(0.0, min(1.0, next_home))
            away_mass = next_away
            out.append((step * self.step_min, p_home))
            wd, hr, mn = _advance_clock(wd, hr, mn, self.step_min)
        return out

    def predict_home_probability(
        self,
        weekday: int,
        hour: int,
        current_away_duration_min: float | None,
        horizon_min: float,
        minute: int = 0,
    ) -> float:
        """Predict ``P(home_{t+k} | weekday, hour, current_away_duration_min)``."""
        dist = self._propagate_distribution(weekday, hour, current_away_duration_min, horizon_min, minute)
        return dist[-1][1]

    def expected_arrival_minutes(
        self,
        weekday: int,
        hour: int,
        current_away_duration_min: float | None,
        minute: int = 0,
        max_horizon_min: float = 720.0,
        min_arrival_probability: float = 0.25,
    ) -> float | None:
        """Expected minutes until first arrival from the discrete hazard survival curve.

        Returns ``0.0`` when already home (``current_away_duration_min is None``),
        and ``None`` if cumulative arrival probability within ``max_horizon_min``
        remains below ``min_arrival_probability``.
        """
        if current_away_duration_min is None:
            return 0.0
        steps = max(1, int(round(max_horizon_min / self.step_min)))
        survival = 1.0
        weighted_time = 0.0
        cum_arr = 0.0
        wd, hr, mn = weekday % WEEKDAYS, hour % HOURS_PER_DAY, minute % 60
        dur = max(0.0, current_away_duration_min)

        for step in range(1, steps + 1):
            h_rate = self.arrival_hazard(wd, hr, dur)
            p_arr = survival * h_rate
            t_mid = (step - 0.5) * self.step_min
            weighted_time += p_arr * t_mid
            cum_arr += p_arr
            survival -= p_arr
            if survival < 1e-6:
                break
            dur += self.step_min
            wd, hr, mn = _advance_clock(wd, hr, mn, self.step_min)

        if cum_arr < min_arrival_probability:
            return None
        return weighted_time / cum_arr

    def likely_arrival_minutes(
        self,
        weekday: int,
        hour: int,
        current_away_duration_min: float | None,
        minute: int = 0,
        max_horizon_min: float = 720.0,
        probability_threshold: float = 0.5,
    ) -> float | None:
        """Return first offset (min) where cumulative arrival probability meets ``probability_threshold``."""
        if current_away_duration_min is None:
            return 0.0
        steps = max(1, int(round(max_horizon_min / self.step_min)))
        survival = 1.0
        wd, hr, mn = weekday % WEEKDAYS, hour % HOURS_PER_DAY, minute % 60
        dur = max(0.0, current_away_duration_min)

        for step in range(1, steps + 1):
            h_rate = self.arrival_hazard(wd, hr, dur)
            survival *= 1.0 - h_rate
            if 1.0 - survival >= probability_threshold:
                return step * self.step_min
            dur += self.step_min
            wd, hr, mn = _advance_clock(wd, hr, mn, self.step_min)
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": MODEL_VERSION,
            "step_min": self.step_min,
            "prior_arrival_strength": self.prior_arrival_strength,
            "prior_arrival_rate": self.prior_arrival_rate,
            "prior_departure_strength": self.prior_departure_strength,
            "prior_departure_rate": self.prior_departure_rate,
            "pool_weight": self.pool_weight,
            "arr_hits": [[row[:] for row in day] for day in self.arr_hits],
            "arr_trials": [[row[:] for row in day] for day in self.arr_trials],
            "dep_hits": [row[:] for row in self.dep_hits],
            "dep_trials": [row[:] for row in self.dep_trials],
            "occ_hits": [row[:] for row in self.occ_hits],
            "occ_trials": [row[:] for row in self.occ_trials],
            "total_transitions": self.total_transitions,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OccupancyHazardModel:
        model = cls(
            step_min=float(data.get("step_min", DEFAULT_STEP_MIN)),
            prior_arrival_strength=float(data.get("prior_arrival_strength", 2.0)),
            prior_arrival_rate=float(data.get("prior_arrival_rate", 0.05)),
            prior_departure_strength=float(data.get("prior_departure_strength", 2.0)),
            prior_departure_rate=float(data.get("prior_departure_rate", 0.05)),
            pool_weight=float(data.get("pool_weight", 4.0)),
        )
        if "arr_hits" in data:
            model.arr_hits = [[[float(v) for v in row] for row in day] for day in data["arr_hits"]]
        if "arr_trials" in data:
            model.arr_trials = [[[float(v) for v in row] for row in day] for day in data["arr_trials"]]
        if "dep_hits" in data:
            model.dep_hits = [[float(v) for v in row] for row in data["dep_hits"]]
        if "dep_trials" in data:
            model.dep_trials = [[float(v) for v in row] for row in data["dep_trials"]]
        if "occ_hits" in data:
            model.occ_hits = [[float(v) for v in row] for row in data["occ_hits"]]
        if "occ_trials" in data:
            model.occ_trials = [[float(v) for v in row] for row in data["occ_trials"]]
        model.total_transitions = int(data.get("total_transitions", 0))
        return model
