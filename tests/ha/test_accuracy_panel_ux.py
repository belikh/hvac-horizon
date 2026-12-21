"""Tests for the Room Intelligence & Forecast Accuracy panel API and frontend module."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from homeassistant.components.frontend import DATA_PANELS
from pytest_homeassistant.common import MockConfigEntry

from custom_components.hvac_horizon.const import (
    ACCURACY_PANEL_PATH,
    CONF_CLIMATE,
    CONF_OUTDOOR,
    CONF_POWER,
    CONF_PRICE,
    CONF_ROOM_SENSORS,
    DOMAIN,
)
from custom_components.hvac_horizon.room_model.model import Fit

CLIMATE = "climate.panel_test_ac"
POWER = "sensor.panel_test_power"
ROOM_A = "sensor.panel_test_room_a"
ROOM_B = "sensor.panel_test_room_b"
OUTDOOR = "sensor.panel_test_outdoor"
PRICE = "sensor.panel_test_price"

PANEL_JS = Path(__file__).resolve().parents[2] / "custom_components" / "hvac_horizon" / "frontend" / "accuracy-panel.js"


def _set_room_states(hass, *, room_c: str = "26.0", outdoor_c: str = "31.0", power_w: str = "1100", climate_state: str = "cool", target_c: float = 24.0):
    hass.states.async_set(CLIMATE, climate_state, {"temperature": target_c, "friendly_name": "Living AC"})
    hass.states.async_set(POWER, power_w, {"unit_of_measurement": "W", "device_class": "power"})
    hass.states.async_set(ROOM_A, room_c, {"unit_of_measurement": "°C", "device_class": "temperature"})
    hass.states.async_set(ROOM_B, room_c, {"unit_of_measurement": "°C", "device_class": "temperature"})
    hass.states.async_set(OUTDOOR, outdoor_c, {"unit_of_measurement": "°C", "device_class": "temperature"})
    hass.states.async_set(
        PRICE,
        "0.28",
        {
            "unit_of_measurement": "$/kWh",
            "forecast": [
                {"time": "2026-11-20T18:10:00+10:00", "value": 0.28},
                {"time": "2026-11-20T18:15:00+10:00", "value": 0.27},
            ],
        },
    )


def _base_config(**extra):
    data = {
        CONF_CLIMATE: CLIMATE,
        CONF_POWER: POWER,
        CONF_ROOM_SENSORS: [ROOM_A, ROOM_B],
        CONF_OUTDOOR: OUTDOOR,
        CONF_PRICE: PRICE,
        "accuracy_panel": True,
    }
    data.update(extra)
    return data


async def test_learning_room_api_payload_and_panel_registration(hass, hass_client, hass_client_no_auth, enable_custom_integrations):
    """A freshly set up entry in learning state exposes safe defaults and preserves panel registration contracts."""
    _set_room_states(hass)
    entry = MockConfigEntry(domain=DOMAIN, title="Living Room", data=_base_config(), unique_id=CLIMATE)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    panel = hass.data[DATA_PANELS][ACCURACY_PANEL_PATH]
    assert panel.component_name == "custom"
    assert panel.sidebar_title == "HVAC Accuracy"
    assert panel.sidebar_icon == "mdi:thermostat-auto"
    assert panel.config["_panel_custom"]["name"] == "hvac-horizon-accuracy"
    assert panel.config["_panel_custom"]["embed_iframe"] is False

    client = await hass_client()
    resp = await client.get(f"/api/hvac_horizon/accuracy/{entry.entry_id}")
    assert resp.status == 200
    body = await resp.json()

    # Legacy keys preserved
    assert body["entry_id"] == entry.entry_id
    assert body["median_abs_error_min"] is None
    assert body["accuracy_pairs"] == []
    assert body["range_coverage_pct"] is None
    assert body["range_runs"] == 0

    # Additive room intelligence snapshot keys
    assert body["title"] == "Living Room"
    assert body["control_enabled"] is False
    assert body["hvac_action"] == "cooling"
    assert body["room_c"] == pytest.approx(26.0)
    assert body["outdoor_c"] == pytest.approx(31.0)
    assert body["outdoor_source"] == "sensor"
    assert body["target_c"] == pytest.approx(24.0)
    assert body["status"] == "learning"
    assert body["samples"] >= 0
    assert body["model"] == {"k": None, "c": None, "g": None, "outliers_dropped": None}
    assert body["alerts"] == {
        "sensors_stalled": [],
        "commands_unconfirmed": [],
        "ac_failure": False,
        "heating_failure": False,
        "mould_risk": False,
        "heatwave": False,
        "watchdog_trips": 0,
    }

    # Auth and 404 boundaries preserved
    assert (await client.get("/api/hvac_horizon/accuracy/does-not-exist")).status == 404
    anonymous = await hass_client_no_auth()
    assert (await anonymous.get(f"/api/hvac_horizon/accuracy/{entry.entry_id}")).status == 401

    # Static panel module is served and honours security boundaries
    module_resp = await anonymous.get("/hvac_horizon/accuracy-panel.js")
    assert module_resp.status == 200
    module_src = await module_resp.text()
    assert "this._hass.callApi" in module_src
    assert "innerHTML" not in module_src and "localStorage" not in module_src and "hassTokens" not in module_src


async def test_enriched_room_detail_payload_with_fit_alerts_and_suggestion(hass, hass_client, enable_custom_integrations):
    """Enriched accuracy endpoint returns fitted model, forecast, investigation, alerts and suggestion state."""
    _set_room_states(hass)
    entry = MockConfigEntry(domain=DOMAIN, title="Study", data=_base_config(control=True), unique_id=CLIMATE)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data
    coordinator._fit = Fit(k=0.18, c=1.45, g=0.05, samples=180, residual_k_per_h=0.11, k_stderr=0.01, c_stderr=0.05, g_stderr=0.01, outliers_dropped=4)
    coordinator._baseline_k = 0.10
    coordinator.data.update(
        {
            "status": "reachable",
            "reason": "reachable",
            "forecast_mode": "cool",
            "minutes": 28.5,
            "minutes_low": 24.0,
            "minutes_high": 33.5,
            "energy_kwh": 0.52,
            "cost": 0.15,
            "samples": 180,
            "fit_confidence": "high",
            "fit_residual_k_per_h": 0.11,
            "fit_window_days": 14,
            "k": 0.18,
            "c": 1.45,
            "g": 0.05,
            "fit_outliers_dropped": 4,
            "forecast_error_min": 6.0,
            "accuracy_pairs": [
                {"predicted_min": 32.0, "measured_min": 30.0, "error_min": 2.0},
                {"predicted_min": 45.0, "measured_min": 55.0, "error_min": -10.0},
            ],
            "range_coverage_pct": 50.0,
            "range_runs": 2,
            "compliance_pct": 88.5,
            "window_advice": "close",
            "night_plan": "pre-cool",
            "day_type": "hot",
            "daily_briefing": "Hot day, target 24.0 C.",
            "investigation": {"answer": "The AC is running: above comfort target.", "recent": ["cool: above comfort target"]},
            "investigation_ai": "Cooling now because the study is 2 °C warmer than your comfort target.",
            "learning_suggestion": "Room heat gain is 80 % more than your baseline.",
            "pending": "start in 2 min: restart delay",
            "sensors_stalled": ["sensor.panel_test_room_b"],
            "commands_unconfirmed": ["climate.panel_test_ac"],
            "ac_failure": True,
            "heating_failure": False,
            "mould_risk": True,
            "heatwave": True,
            "watchdog_trips": 2,
        }
    )

    client = await hass_client()
    body = await (await client.get(f"/api/hvac_horizon/accuracy/{entry.entry_id}")).json()

    assert body["control_enabled"] is True
    assert body["mode"] == "auto"
    assert body["forecast_mode"] == "cool"
    assert body["minutes"] == pytest.approx(28.5)
    assert body["minutes_low"] == pytest.approx(24.0)
    assert body["minutes_high"] == pytest.approx(33.5)
    assert body["energy_kwh"] == pytest.approx(0.52)
    assert body["cost"] == pytest.approx(0.15)
    assert body["fit_confidence"] == "high"
    assert body["fit_window_days"] == 14
    assert body["model"] == {"k": 0.18, "c": 1.45, "g": 0.05, "outliers_dropped": 4}
    assert body["compliance_pct"] == pytest.approx(88.5)
    assert body["window_advice"] == "close"
    assert body["night_plan"] == "pre-cool"
    assert body["day_type"] == "hot"
    assert body["investigation_answer"] == "The AC is running: above comfort target."
    assert body["investigation_ai"] == "Cooling now because the study is 2 °C warmer than your comfort target."
    assert body["learning_suggestion"] == "Room heat gain is 80 % more than your baseline."
    assert body["pending"] == "start in 2 min: restart delay"
    assert body["alerts"] == {
        "sensors_stalled": ["sensor.panel_test_room_b"],
        "commands_unconfirmed": ["climate.panel_test_ac"],
        "ac_failure": True,
        "heating_failure": False,
        "mould_risk": True,
        "heatwave": True,
        "watchdog_trips": 2,
    }
    assert body["range_coverage_pct"] == pytest.approx(50.0)
    assert body["range_runs"] == 2
    assert len(body["accuracy_pairs"]) == 2

    # Responding to the suggestion (dismiss or accept) immediately clears it on the next API fetch
    await hass.services.async_call(
        DOMAIN,
        "respond_suggestion",
        {"entry_id": entry.entry_id, "accept": False},
        blocking=True,
    )
    after_dismiss = await (await client.get(f"/api/hvac_horizon/accuracy/{entry.entry_id}")).json()
    assert after_dismiss["learning_suggestion"] is None

    # Re-open suggestion by clearing dismissal, then accept
    coordinator._dismissed_for_k = None
    reopened = await (await client.get(f"/api/hvac_horizon/accuracy/{entry.entry_id}")).json()
    assert reopened["learning_suggestion"] == "Room heat gain is 80 % more than your baseline."

    await hass.services.async_call(
        DOMAIN,
        "respond_suggestion",
        {"entry_id": entry.entry_id, "accept": True},
        blocking=True,
    )
    after_accept = await (await client.get(f"/api/hvac_horizon/accuracy/{entry.entry_id}")).json()
    assert after_accept["learning_suggestion"] is None


async def test_multi_room_entries_endpoint_returns_summaries(hass, hass_client, enable_custom_integrations):
    """GET /api/hvac_horizon/entries returns per-room summaries for the overview grid in one call."""
    _set_room_states(hass)
    hass.states.async_set("climate.bedroom_ac", "off", {"temperature": 22.0, "friendly_name": "Bedroom AC"})
    hass.states.async_set("sensor.bedroom_temp", "23.2", {"unit_of_measurement": "°C", "device_class": "temperature"})

    living = MockConfigEntry(domain=DOMAIN, title="Living Room", data=_base_config(control=True), unique_id=CLIMATE)
    bedroom = MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom",
        data=_base_config(climate="climate.bedroom_ac", room_sensors=["sensor.bedroom_temp"], control=False),
        unique_id="climate.bedroom_ac",
    )
    living.add_to_hass(hass)
    assert await hass.config_entries.async_setup(living.entry_id)
    await hass.async_block_till_done()
    bedroom.add_to_hass(hass)
    assert await hass.config_entries.async_setup(bedroom.entry_id)
    await hass.async_block_till_done()

    living.runtime_data.data.update(
        {
            "mould_risk": True,
            "fit_confidence": "high",
            "forecast_error_min": 4.2,
            "samples": 240,
            "learning_suggestion": "Room heat gain is 50 % more than your baseline.",
        }
    )

    client = await hass_client()
    entries = await (await client.get("/api/hvac_horizon/entries")).json()
    by_title = {item["title"]: item for item in entries}
    assert set(by_title) == {"Living Room", "Bedroom"}

    liv = by_title["Living Room"]
    assert liv["entry_id"] == living.entry_id
    assert liv["control_enabled"] is True
    assert liv["room_c"] == pytest.approx(26.0)
    assert liv["target_c"] is not None
    assert liv["hvac_action"] == "cooling"
    assert liv["fit_confidence"] == "high"
    assert liv["median_abs_error_min"] == pytest.approx(4.2)
    assert liv["samples"] == 240
    assert liv["has_alerts"] is True
    assert liv["has_suggestion"] is True

    bed = by_title["Bedroom"]
    assert bed["entry_id"] == bedroom.entry_id
    assert bed["control_enabled"] is False
    assert bed["room_c"] == pytest.approx(23.2)
    assert bed["has_alerts"] is False
    assert bed["has_suggestion"] is False


def test_panel_javascript_security_invariants_and_syntax():
    """Verify JS security boundaries, HA-native tokens, interactive hooks, and valid syntax."""
    source = PANEL_JS.read_text(encoding="utf-8")

    # Hard security invariants (must not appear anywhere, not even in comments)
    assert "this._hass.callApi" in source
    for forbidden in ("innerHTML", "localStorage", "hassTokens"):
        assert forbidden not in source, f"Forbidden substring {forbidden!r} found in accuracy-panel.js"

    # Required element registration, DOM/SVG construction, accessibility, and HA integration hooks
    assert 'customElements.define("hvac-horizon-accuracy"' in source
    assert "createElementNS" in source
    assert "hass-toggle-menu" in source
    assert "respond_suggestion" in source
    assert "tabular-nums" in source
    assert "focus-visible" in source
    assert 'aria-live' in source
    for token in (
        "--primary-background-color",
        "--card-background-color",
        "--primary-text-color",
        "--secondary-text-color",
        "--divider-color",
        "--primary-color",
        "--success-color",
        "--warning-color",
        "--error-color",
        "--ha-card-border-radius",
        "--ha-card-border-color",
    ):
        assert token in source, f"Missing HA CSS token {token}"

    node = shutil.which("node")
    if node is not None:
        check = subprocess.run([node, "--check", str(PANEL_JS)], capture_output=True, text=True, check=False)
        assert check.returncode == 0, f"node --check failed:\n{check.stderr}"
