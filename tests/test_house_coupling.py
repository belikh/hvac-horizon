"""Unit tests for house-level multi-room coupling and power allocation."""

from __future__ import annotations

import pytest

from custom_components.hvac_horizon.engine.house_coupling import (
    HousePlan,
    RoomAllocation,
    RoomDemand,
    allocate_house_power,
    peer_heat_gain_k_per_h,
)


def _by_id(plan: HousePlan) -> dict[str, RoomAllocation]:
    return {a.entry_id: a for a in plan.allocations}


def test_empty_rooms_returns_empty_converged_plan() -> None:
    plan = allocate_house_power([], budget_kw=5.0, base_load_kw=1.0)
    assert plan.allocations == ()
    assert plan.total_power_kw == 0.0
    assert plan.budget_kw == 5.0
    assert plan.dual_price == 0.0
    assert plan.converged is True
    assert plan.iterations == 0


def test_unconstrained_pass_through() -> None:
    rooms = [
        RoomDemand(
            entry_id="living",
            room_c=26.0,
            target_c=23.0,
            urgency_k=3.0,
            power_kw=2.5,
            priority=1.0,
        ),
        RoomDemand(
            entry_id="bedroom",
            room_c=25.0,
            target_c=23.0,
            urgency_k=2.0,
            power_kw=1.5,
            priority=2.0,
        ),
    ]
    plan = allocate_house_power(rooms, budget_kw=None)
    assert plan.budget_kw is None
    assert plan.dual_price == 0.0
    assert plan.converged is True
    assert plan.total_power_kw == pytest.approx(4.0)
    by_id = _by_id(plan)
    assert by_id["living"].allowed is True
    assert by_id["living"].power_kw == pytest.approx(2.5)
    assert by_id["living"].shadow_price_per_kw == 0.0
    assert by_id["bedroom"].allowed is True
    assert by_id["bedroom"].power_kw == pytest.approx(1.5)


def test_within_budget_has_zero_shadow_price() -> None:
    rooms = [
        RoomDemand("r1", 25.0, 23.0, urgency_k=2.0, power_kw=2.0),
        RoomDemand("r2", 24.5, 23.0, urgency_k=1.5, power_kw=1.5),
    ]
    plan = allocate_house_power(rooms, budget_kw=6.0, base_load_kw=2.0)
    assert plan.converged is True
    assert plan.dual_price == 0.0
    assert plan.total_power_kw == pytest.approx(3.5)
    assert all(a.allowed for a in plan.allocations)
    assert all(a.shadow_price_per_kw == 0.0 for a in plan.allocations)


def test_binding_budget_sheds_lower_priority_room() -> None:
    rooms = [
        RoomDemand(
            entry_id="living",
            room_c=26.0,
            target_c=23.0,
            urgency_k=3.0,
            power_kw=2.0,
            priority=2.0,
        ),
        RoomDemand(
            entry_id="study",
            room_c=24.0,
            target_c=23.0,
            urgency_k=1.0,
            power_kw=2.0,
            priority=0.5,
        ),
    ]
    plan = allocate_house_power(rooms, budget_kw=3.5, base_load_kw=1.0)
    by_id = _by_id(plan)

    assert plan.total_power_kw + 1.0 <= 3.5 + 1e-9
    assert by_id["living"].allowed is True
    assert by_id["living"].power_kw == pytest.approx(2.0)
    assert by_id["study"].allowed is False
    assert by_id["study"].power_kw == 0.0
    assert plan.dual_price > 0.0
    assert by_id["living"].shadow_price_per_kw == pytest.approx(plan.dual_price)
    assert by_id["study"].shadow_price_per_kw == pytest.approx(plan.dual_price)
    assert plan.converged is True


def test_running_room_hysteresis_prefers_already_running_room() -> None:
    rooms = [
        RoomDemand(
            entry_id="idle_room",
            room_c=24.0,
            target_c=23.0,
            urgency_k=1.0,
            power_kw=2.0,
            priority=1.0,
            is_running=False,
        ),
        RoomDemand(
            entry_id="running_room",
            room_c=24.0,
            target_c=23.0,
            urgency_k=1.0,
            power_kw=2.0,
            priority=1.0,
            is_running=True,
        ),
    ]
    plan = allocate_house_power(rooms, budget_kw=2.5, base_load_kw=0.0)
    by_id = _by_id(plan)

    assert by_id["running_room"].allowed is True
    assert by_id["running_room"].power_kw == pytest.approx(2.0)
    assert by_id["idle_room"].allowed is False
    assert by_id["idle_room"].power_kw == 0.0
    assert plan.total_power_kw <= 2.5 + 1e-9


def test_urgent_room_overrides_running_hysteresis() -> None:
    rooms = [
        RoomDemand(
            entry_id="running_mild",
            room_c=23.3,
            target_c=23.0,
            urgency_k=0.3,
            power_kw=2.0,
            priority=1.0,
            is_running=True,
        ),
        RoomDemand(
            entry_id="idle_urgent",
            room_c=27.0,
            target_c=23.0,
            urgency_k=4.0,
            power_kw=2.0,
            priority=2.0,
            is_running=False,
        ),
    ]
    plan = allocate_house_power(rooms, budget_kw=2.5, base_load_kw=0.0)
    by_id = _by_id(plan)

    assert by_id["idle_urgent"].allowed is True
    assert by_id["running_mild"].allowed is False


def test_non_deferrable_room_is_protected_before_deferrable() -> None:
    rooms = [
        RoomDemand(
            entry_id="high_deferrable",
            room_c=27.0,
            target_c=23.0,
            urgency_k=4.0,
            power_kw=2.0,
            priority=2.0,
            can_defer=True,
        ),
        RoomDemand(
            entry_id="protected",
            room_c=24.0,
            target_c=23.0,
            urgency_k=1.0,
            power_kw=2.0,
            priority=0.5,
            can_defer=False,
        ),
    ]
    plan = allocate_house_power(rooms, budget_kw=2.5, base_load_kw=0.0)
    by_id = _by_id(plan)

    assert by_id["protected"].allowed is True
    assert by_id["protected"].power_kw == pytest.approx(2.0)
    assert by_id["high_deferrable"].allowed is False
    assert by_id["high_deferrable"].power_kw == 0.0
    assert plan.total_power_kw <= 2.5 + 1e-9


def test_base_load_exceeds_budget_sheds_deferrable_cleanly() -> None:
    rooms = [
        RoomDemand("living", 26.0, 23.0, urgency_k=3.0, power_kw=2.0, can_defer=True),
        RoomDemand("bedroom", 25.0, 23.0, urgency_k=2.0, power_kw=1.5, can_defer=True),
    ]
    plan = allocate_house_power(rooms, budget_kw=5.0, base_load_kw=5.5)
    assert plan.total_power_kw == 0.0
    assert plan.converged is True
    assert plan.dual_price > 0.0
    for alloc in plan.allocations:
        assert alloc.allowed is False
        assert alloc.power_kw == 0.0
        assert alloc.reason == "base_load_exceeds_budget"


def test_base_load_equal_to_budget_sheds_cleanly() -> None:
    rooms = [RoomDemand("living", 26.0, 23.0, urgency_k=2.0, power_kw=1.5)]
    plan = allocate_house_power(rooms, budget_kw=4.0, base_load_kw=4.0)
    assert plan.total_power_kw == 0.0
    assert plan.allocations[0].allowed is False
    assert plan.allocations[0].power_kw == 0.0
    assert plan.dual_price > 0.0


def test_peer_heat_gain_sign_and_magnitude() -> None:
    # Warmer peer transfers positive heat into room.
    assert peer_heat_gain_k_per_h(22.0, 25.0, 0.4) == pytest.approx(1.2)
    # Cooler peer draws heat out of room.
    assert peer_heat_gain_k_per_h(25.0, 22.0, 0.4) == pytest.approx(-1.2)
    # Equal temperatures give zero net transfer.
    assert peer_heat_gain_k_per_h(23.0, 23.0, 0.4) == pytest.approx(0.0)
    # Non-positive conductance disables coupling.
    assert peer_heat_gain_k_per_h(20.0, 30.0, 0.0) == 0.0
    assert peer_heat_gain_k_per_h(20.0, 30.0, -0.5) == 0.0


def test_allocate_house_power_populates_peer_heat_gains() -> None:
    rooms = [
        RoomDemand(
            entry_id="living",
            room_c=22.0,
            target_c=22.0,
            urgency_k=0.5,
            power_kw=1.5,
            k_peer_per_h=0.5,
            peer_entry_id="sunroom",
        ),
        RoomDemand(
            entry_id="sunroom",
            room_c=26.0,
            target_c=23.0,
            urgency_k=3.0,
            power_kw=2.0,
            k_peer_per_h=0.25,
            peer_entry_id="living",
        ),
    ]
    plan = allocate_house_power(rooms, budget_kw=None)
    by_id = _by_id(plan)

    assert by_id["living"].peer_heat_gain_k_per_h == pytest.approx(2.0)
    assert by_id["sunroom"].peer_heat_gain_k_per_h == pytest.approx(-1.0)
