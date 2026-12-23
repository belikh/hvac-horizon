"""House-level multi-room thermal coupling and shared-capacity power allocation.

Replaces the binary 2 K peer flag with:
1. Continuous inter-room thermal conductance ``k_peer * (T_peer - T_room)``.
2. A dual-decomposition allocator that respects ``CONF_WHOLE_HOUSE_POWER``,
   prefers already-running rooms to prevent short-cycling, and reports the
   binding shadow price per kW.

Pure Python with zero Home Assistant or external dependencies.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

_EPS = 1e-9
_DUAL_TOL = 1e-6
_RUNNING_HYSTERESIS_FACTOR = 1.25
_RUNNING_HYSTERESIS_FLOOR = 0.05


@dataclass(frozen=True)
class RoomDemand:
    """Power request and thermal state for one room in the house."""

    entry_id: str
    room_c: float
    target_c: float
    urgency_k: float
    power_kw: float
    priority: float = 1.0
    is_running: bool = False
    can_defer: bool = True
    k_peer_per_h: float = 0.0
    peer_entry_id: str | None = None


@dataclass(frozen=True)
class RoomAllocation:
    """Allocation decision returned for one room."""

    entry_id: str
    allowed: bool
    power_kw: float
    shadow_price_per_kw: float
    peer_heat_gain_k_per_h: float
    reason: str


@dataclass(frozen=True)
class HousePlan:
    """Coordinated power allocation plan across all rooms in one house."""

    allocations: tuple[RoomAllocation, ...]
    total_power_kw: float
    budget_kw: float | None
    dual_price: float
    converged: bool
    iterations: int


def peer_heat_gain_k_per_h(
    room_c: float,
    peer_c: float,
    k_peer_per_h: float,
) -> float:
    """Continuous inter-room heat transfer rate in K/h.

    Computes ``k_peer_per_h * (peer_c - room_c)``. Positive values indicate
    heat flowing into the room from a warmer peer; negative values indicate
    heat flowing out to a cooler peer. Non-positive coupling returns ``0.0``.
    """
    if not (k_peer_per_h > 0.0):
        return 0.0
    return k_peer_per_h * (peer_c - room_c)


def _marginal_value_per_kw(room: RoomDemand) -> float:
    """Marginal value per kW for dual-decomposition ranking.

    Combines comfort urgency and room priority divided by requested power,
    with a hysteresis bonus for rooms that are already running to avoid
    short-cycling.
    """
    power_kw = max(0.0, room.power_kw)
    if power_kw <= _EPS:
        return 0.0
    urgency = max(0.0, room.urgency_k)
    priority = max(0.0, room.priority)
    base = (urgency * priority) / power_kw
    if room.is_running:
        return base * _RUNNING_HYSTERESIS_FACTOR + _RUNNING_HYSTERESIS_FLOOR
    return base


def _peer_gains(rooms: Sequence[RoomDemand]) -> dict[str, float]:
    """Compute continuous peer heat gain (K/h) for every room."""
    temps = {r.entry_id: r.room_c for r in rooms}
    gains: dict[str, float] = {}
    for room in rooms:
        peer_c = temps.get(room.peer_entry_id) if room.peer_entry_id else None
        if peer_c is None:
            gains[room.entry_id] = 0.0
        else:
            gains[room.entry_id] = peer_heat_gain_k_per_h(
                room.room_c,
                peer_c,
                room.k_peer_per_h,
            )
    return gains


def _sort_key(room: RoomDemand, values: dict[str, float]) -> tuple[float, int, float, str]:
    """Deterministic priority ordering: highest value, running, smallest power, id."""
    return (
        -values[room.entry_id],
        0 if room.is_running else 1,
        max(0.0, room.power_kw),
        room.entry_id,
    )


def allocate_house_power(
    rooms: Sequence[RoomDemand],
    budget_kw: float | None,
    base_load_kw: float = 0.0,
    max_iters: int = 25,
) -> HousePlan:
    """Allocate shared house power across rooms via dual decomposition.

    Parameters
    ----------
    rooms:
        Requested power and thermal state for each room.
    budget_kw:
        Whole-house power ceiling in kW (from ``CONF_WHOLE_HOUSE_POWER``), or
        ``None`` when no house-level cap applies.
    base_load_kw:
        Non-HVAC background load in kW already consuming part of the budget.
    max_iters:
        Maximum iterations for the dual price bisection loop when capacity
        binds.

    Returns
    -------
    HousePlan
        Per-room allocations, total allocated HVAC power, binding shadow price,
        convergence status, and iteration count.
    """
    if not rooms:
        return HousePlan(
            allocations=(),
            total_power_kw=0.0,
            budget_kw=budget_kw,
            dual_price=0.0,
            converged=True,
            iterations=0,
        )

    gains = _peer_gains(rooms)
    clamped_base_kw = max(0.0, base_load_kw)
    demands = {r.entry_id: max(0.0, r.power_kw) for r in rooms}
    total_requested_kw = sum(demands.values())

    # Unconstrained pass-through when no house-level cap is configured.
    if budget_kw is None:
        allocations = tuple(
            RoomAllocation(
                entry_id=r.entry_id,
                allowed=True,
                power_kw=demands[r.entry_id],
                shadow_price_per_kw=0.0,
                peer_heat_gain_k_per_h=gains[r.entry_id],
                reason="unconstrained" if demands[r.entry_id] > _EPS else "zero_demand",
            )
            for r in rooms
        )
        return HousePlan(
            allocations=allocations,
            total_power_kw=total_requested_kw,
            budget_kw=None,
            dual_price=0.0,
            converged=True,
            iterations=0,
        )

    available_kw = max(0.0, budget_kw - clamped_base_kw)

    # All requests fit comfortably within available headroom.
    if total_requested_kw <= available_kw + _EPS:
        allocations = tuple(
            RoomAllocation(
                entry_id=r.entry_id,
                allowed=True,
                power_kw=demands[r.entry_id],
                shadow_price_per_kw=0.0,
                peer_heat_gain_k_per_h=gains[r.entry_id],
                reason="within_budget" if demands[r.entry_id] > _EPS else "zero_demand",
            )
            for r in rooms
        )
        return HousePlan(
            allocations=allocations,
            total_power_kw=total_requested_kw,
            budget_kw=budget_kw,
            dual_price=0.0,
            converged=True,
            iterations=1,
        )

    values = {r.entry_id: _marginal_value_per_kw(r) for r in rooms}
    non_deferrable = sorted(
        (r for r in rooms if not r.can_defer and demands[r.entry_id] > _EPS),
        key=lambda r: _sort_key(r, values),
    )
    deferrable = sorted(
        (r for r in rooms if r.can_defer and demands[r.entry_id] > _EPS),
        key=lambda r: _sort_key(r, values),
    )

    # Dual decomposition over the shared capacity constraint:
    # each room selects x_i = 1 iff v_i >= lambda; bisect lambda until the
    # Lagrangian dual finds the lowest feasible clearing price.
    lo = 0.0
    hi = max(values.values(), default=0.0) + 1.0
    dual_price = hi
    iterations = 0
    converged = False
    iters_limit = max(1, max_iters)

    if available_kw <= _EPS:
        # No headroom remains at all; clearing price equals the highest shed value.
        dual_price = max(values.values(), default=0.0)
        converged = True
        iterations = 1
    else:
        for step in range(1, iters_limit + 1):
            iterations = step
            mid = 0.5 * (lo + hi)
            used_mid = sum(
                demands[r.entry_id]
                for r in rooms
                if demands[r.entry_id] > _EPS
                and (not r.can_defer or values[r.entry_id] >= mid)
            )
            if used_mid > available_kw + _EPS:
                lo = mid
            else:
                hi = mid
                dual_price = mid
            if (hi - lo) <= _DUAL_TOL:
                converged = True
                break

    # Primal-feasible allocation honouring the hard capacity ceiling.
    used_kw = 0.0
    allocated: dict[str, tuple[bool, float, str]] = {}

    for r in rooms:
        if demands[r.entry_id] <= _EPS:
            allocated[r.entry_id] = (True, 0.0, "zero_demand")

    base_saturated = available_kw <= _EPS

    for r in non_deferrable:
        req = demands[r.entry_id]
        if used_kw + req <= available_kw + _EPS:
            used_kw += req
            allocated[r.entry_id] = (True, req, "non_deferrable_allocated")
        else:
            reason = "base_load_exceeds_budget" if base_saturated else "shed_over_budget"
            allocated[r.entry_id] = (False, 0.0, reason)

    shed_deferrable_values: list[float] = []
    for r in deferrable:
        req = demands[r.entry_id]
        if used_kw + req <= available_kw + _EPS:
            used_kw += req
            reason = "allocated_hysteresis" if r.is_running else "allocated_priority"
            allocated[r.entry_id] = (True, req, reason)
        else:
            shed_deferrable_values.append(values[r.entry_id])
            reason = "base_load_exceeds_budget" if base_saturated else "shed_budget_binding"
            allocated[r.entry_id] = (False, 0.0, reason)

    # For discrete allocation, keep each allocated room's shadow price at or below its own marginal value
    # so a skipped larger unit never tricks a smaller allocated room into self-shedding.
    allocated_values = [values[r.entry_id] for r in deferrable if allocated[r.entry_id][0]]
    if shed_deferrable_values:
        # Marginal clearing price is the highest shed value that does not exceed the lowest allocated value
        # when discrete packing skipped a larger high-value unit.
        cap = min(allocated_values) if allocated_values else None
        raw_shadow = max(shed_deferrable_values)
        dual_price = max(dual_price, min(raw_shadow, cap) if cap is not None else raw_shadow)
    elif dual_price < 0.0:
        dual_price = 0.0

    allocations = tuple(
        RoomAllocation(
            entry_id=r.entry_id,
            allowed=allocated[r.entry_id][0],
            power_kw=allocated[r.entry_id][1],
            shadow_price_per_kw=(
                min(dual_price, values[r.entry_id])
                if allocated[r.entry_id][0] and r.can_defer
                else dual_price
            ),
            peer_heat_gain_k_per_h=gains[r.entry_id],
            reason=allocated[r.entry_id][2],
        )
        for r in rooms
    )

    return HousePlan(
        allocations=allocations,
        total_power_kw=used_kw,
        budget_kw=budget_kw,
        dual_price=dual_price,
        converged=converged,
        iterations=iterations,
    )
