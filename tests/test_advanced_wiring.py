"""Integration smoke tests for wired Tier 2/3 modules (economic MPC, actuators, occupancy, house coupling)."""

from __future__ import annotations

from types import SimpleNamespace

from custom_components.hvac_horizon.const import (
    CONF_CLIMATE,
    CONF_HEATER_SWITCH,
    CONF_PEER_ENTRY,
    DOMAIN,
)
from custom_components.hvac_horizon.coordinator_peers import PeersMixin
from custom_components.hvac_horizon.engine.actuators import build_actuator_registry
from custom_components.hvac_horizon.engine.mpc import MpcRequest, solve_economic_mpc
from custom_components.hvac_horizon.room_model.occupancy import infer_occupied
from custom_components.hvac_horizon.room_model.state_space import humidity_ratio_g_per_kg


class _FakePeerCoord(PeersMixin):
    def __init__(self, entry_id: str, title: str, room_c: float, target_c: float, peer_ref: str = "") -> None:
        self.entry = SimpleNamespace(entry_id=entry_id, title=title)
        self._room_c = room_c
        self._cool_above_c = target_c
        self._ac_id = f"climate.{entry_id}"
        self.settings = {CONF_PEER_ENTRY: peer_ref} if peer_ref else {}
        self.hass = None

    def median_room_c(self) -> float:
        return self._room_c

    def _cool_power_kw(self, _now: float) -> float:
        return 1.2


def test_coordinator_peers_house_coupling_and_allocation() -> None:
    a = _FakePeerCoord("room_a", "Room A", room_c=27.0, target_c=24.0, peer_ref="room_b")
    b = _FakePeerCoord("room_b", "Room B", room_c=24.5, target_c=24.0)
    entries = [
        SimpleNamespace(entry_id="room_a", title="Room A", runtime_data=a),
        SimpleNamespace(entry_id="room_b", title="Room B", runtime_data=b),
    ]
    hass = SimpleNamespace(
        data={DOMAIN: {}},
        config_entries=SimpleNamespace(
            async_get_entry=lambda eid: next((e for e in entries if e.entry_id == eid), None),
            async_entries=lambda _d: entries,
        ),
        states=SimpleNamespace(get=lambda _eid: SimpleNamespace(state="off")),
    )
    a.hass = hass
    b.hass = hass

    gain = a.peer_coupling_heat_gain(k_peer_per_h=0.10)
    assert gain < 0.0  # room A (27 C) loses heat to cooler room B (24.5 C)

    plan = a.house_power_plan(budget_kw=1.5, base_load_kw=0.0)
    by_id = {x.entry_id: x for x in plan.allocations}
    assert by_id["room_a"].allowed is True
    assert by_id["room_b"].allowed is False
    assert plan.total_power_kw <= 1.5


def test_wired_economic_mpc_and_occupancy_inference() -> None:
    actuators = build_actuator_registry(
        {CONF_CLIMATE: "climate.ac", CONF_HEATER_SWITCH: "switch.heater"},
        primary_modes=["off", "cool", "dry", "fan_only"],
        default_cool_kw=1.1,
    )
    assert len(actuators) == 2
    w_in = humidity_ratio_g_per_kg(27.0, 65.0)
    plan = solve_economic_mpc(
        MpcRequest(
            actuators=actuators,
            t_air_c=27.0,
            humidity_pct=65.0,
            humidity_w=w_in,
            t_low_c=21.0,
            t_high_c=24.5,
            outdoor_c=30.0,
            prices_per_kwh=[0.20] * 12,
            step_minutes=[5.0] * 12,
        )
    )
    assert len(plan.steps) == 12
    assert infer_occupied(motion=False, presence=False, co2_excess_ppm=300.0) is True
    assert infer_occupied(motion=False, presence=False, co2_excess_ppm=10.0) is False
