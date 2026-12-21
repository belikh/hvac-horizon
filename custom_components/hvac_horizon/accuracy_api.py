"""Accuracy & Room Intelligence panel: authenticated JSON views and the custom panel module that reads them.

The panel is a web component that Home Assistant loads into its own frontend. It calls the views through
hass.callApi, so it never handles a token itself. The static path serves the module only: one JavaScript file
with no data in it."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from aiohttp import web
from homeassistant.components.frontend import async_register_built_in_panel, async_remove_panel
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import ACCURACY_PANEL_PATH, CONF_ACCURACY_PANEL, CONF_CONTROL, DOMAIN
from .coordinator_common import _round_or_none, entry_settings
from .engine.features import suggestion_visible

ACCURACY_URL = "/api/hvac_horizon/accuracy/{entry_id}"
PAGE_URL = "/hvac_horizon"  # the panel module is served at /hvac_horizon/accuracy-panel.js
PANEL_ELEMENT = "hvac-horizon-accuracy"  # the custom element the module defines
REGISTERED_KEY = "accuracy_page_registered"  # set in hass.data[DOMAIN] once the view and page are registered


def _alerts_payload(data: Mapping[str, Any]) -> dict[str, Any]:
    """Structured alert flags for a room from coordinator data."""
    return {
        "sensors_stalled": list(data.get("sensors_stalled") or []),
        "commands_unconfirmed": list(data.get("commands_unconfirmed") or []),
        "ac_failure": bool(data.get("ac_failure", False)),
        "heating_failure": bool(data.get("heating_failure", False)),
        "mould_risk": bool(data.get("mould_risk", False)),
        "heatwave": bool(data.get("heatwave", False)),
        "watchdog_trips": int(data.get("watchdog_trips") or 0),
    }


def _has_alerts(alerts: Mapping[str, Any]) -> bool:
    """True when any alert condition is currently active."""
    return bool(
        alerts.get("sensors_stalled")
        or alerts.get("commands_unconfirmed")
        or alerts.get("ac_failure")
        or alerts.get("heating_failure")
        or alerts.get("mould_risk")
        or alerts.get("heatwave")
        or int(alerts.get("watchdog_trips") or 0) > 0
    )


def _active_suggestion(coordinator: Any, data: Mapping[str, Any]) -> str | None:
    """Active learning suggestion, reflecting any accept or dismiss before the next tick."""
    suggestion = data.get("learning_suggestion")
    if not suggestion:
        return None
    fit = getattr(coordinator, "_fit", None)
    if fit is None:
        return str(suggestion)
    dismissed = getattr(coordinator, "_dismissed_for_k", None)
    if dismissed is not None and suggestion_visible(str(suggestion), dismissed_for_k=dismissed, learned_k=fit.k) is None:
        return None
    baseline = getattr(coordinator, "_baseline_k", None)
    if baseline is not None and abs(fit.k - baseline) <= 1e-9:
        return None
    return str(suggestion)


def _entry_mode(coordinator: Any, control_enabled: bool) -> str | None:
    """Active room control mode, or the AC state in observe-only mode."""
    if coordinator is None:
        return None
    if control_enabled:
        if getattr(coordinator, "user_off", False):
            return "off"
        return getattr(coordinator, "user_mode", None)
    mode_now = getattr(coordinator, "_mode_now", None)
    return mode_now() if callable(mode_now) else None


def _safe_device_action(coordinator: Any) -> str | None:
    """Current live device action, or None if the coordinator is not ready."""
    device_action = getattr(coordinator, "device_action", None)
    return device_action() if callable(device_action) else None


def _safe_room_outdoor(coordinator: Any) -> tuple[float | None, float | None, str | None]:
    """Current median room temperature, outdoor temperature and outdoor source."""
    if coordinator is None:
        return None, None, None
    median_room = getattr(coordinator, "median_room_c", None)
    room_c = _round_or_none(median_room(), 2) if callable(median_room) else None
    outdoor_reading = getattr(coordinator, "_outdoor_reading", None)
    if callable(outdoor_reading):
        raw_outdoor, source = outdoor_reading()
        return room_c, _round_or_none(raw_outdoor, 2), source
    return room_c, None, None


def _entry_target_c(coordinator: Any, data: Mapping[str, Any], mode: str | None) -> float | None:
    """Effective target temperature for the room."""
    target = data.get("target_c")
    if target is not None:
        return _round_or_none(float(target), 2)
    effective = getattr(coordinator, "effective_target_c", None)
    if callable(effective):
        return _round_or_none(effective(mode == "heat"), 2)
    return None


def _investigation_answer(data: Mapping[str, Any]) -> str | None:
    """Rule-based plain-English explanation of the latest AC decision."""
    investigation = data.get("investigation")
    if isinstance(investigation, Mapping):
        answer = investigation.get("answer")
        return str(answer) if answer else None
    return None


def _entry_summary(entry: ConfigEntry) -> dict[str, Any]:
    """Per-room summary for the multi-room overview grid."""
    coordinator = getattr(entry, "runtime_data", None)
    data = (getattr(coordinator, "data", None) or {}) if coordinator is not None else {}
    control_enabled = bool(entry_settings(entry).get(CONF_CONTROL, False))
    mode = _entry_mode(coordinator, control_enabled)
    room_c, _, _ = _safe_room_outdoor(coordinator)
    alerts = _alerts_payload(data)
    suggestion = _active_suggestion(coordinator, data)
    return {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "room_c": room_c,
        "target_c": _entry_target_c(coordinator, data, mode),
        "hvac_action": _safe_device_action(coordinator),
        "control_enabled": control_enabled,
        "mode": mode,
        "preset": data.get("preset") or getattr(coordinator, "preset_now", None),
        "status": data.get("status"),
        "fit_confidence": data.get("fit_confidence"),
        "median_abs_error_min": data.get("forecast_error_min"),
        "samples": data.get("samples") if data.get("samples") is not None else 0,
        "has_alerts": _has_alerts(alerts),
        "has_suggestion": bool(suggestion),
    }


def _entry_detail(entry: ConfigEntry) -> dict[str, Any]:
    """Full room intelligence and forecast accuracy payload for a single entry."""
    coordinator = entry.runtime_data
    data = coordinator.data or {}
    control_enabled = bool(entry_settings(entry).get(CONF_CONTROL, False))
    mode = _entry_mode(coordinator, control_enabled)
    room_c, outdoor_c, outdoor_source = _safe_room_outdoor(coordinator)
    alerts = _alerts_payload(data)
    return {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "median_abs_error_min": data.get("forecast_error_min"),
        "accuracy_pairs": data.get("accuracy_pairs") or [],
        "range_coverage_pct": data.get("range_coverage_pct"),
        "range_runs": data.get("range_runs") or 0,
        "control_enabled": control_enabled,
        "mode": mode,
        "hvac_action": _safe_device_action(coordinator),
        "action": data.get("action"),
        "room_c": room_c,
        "outdoor_c": outdoor_c,
        "outdoor_source": data.get("outdoor_source") or outdoor_source,
        "target_c": _entry_target_c(coordinator, data, mode),
        "cool_on_above_c": data.get("cool_on_above_c"),
        "heat_on_below_c": data.get("heat_on_below_c"),
        "preset": data.get("preset") or getattr(coordinator, "preset_now", None),
        "occupancy": data.get("occupancy"),
        "status": data.get("status"),
        "reason": data.get("reason"),
        "forecast_mode": data.get("forecast_mode"),
        "minutes": data.get("minutes"),
        "minutes_low": data.get("minutes_low"),
        "minutes_high": data.get("minutes_high"),
        "energy_kwh": data.get("energy_kwh"),
        "cost": data.get("cost"),
        "samples": data.get("samples") if data.get("samples") is not None else 0,
        "fit_confidence": data.get("fit_confidence"),
        "fit_residual_k_per_h": data.get("fit_residual_k_per_h"),
        "fit_window_days": data.get("fit_window_days"),
        "model": {
            "k": data.get("k"),
            "c": data.get("c"),
            "g": data.get("g"),
            "outliers_dropped": data.get("fit_outliers_dropped"),
        },
        "compliance_pct": data.get("compliance_pct"),
        "window_advice": data.get("window_advice"),
        "night_plan": data.get("night_plan"),
        "day_type": data.get("day_type"),
        "daily_briefing": data.get("daily_briefing"),
        "investigation_answer": _investigation_answer(data),
        "investigation_ai": data.get("investigation_ai"),
        "learning_suggestion": _active_suggestion(coordinator, data),
        "pending": data.get("pending"),
        "alerts": alerts,
    }


class HorizonAccuracyView(HomeAssistantView):
    """GET /api/hvac_horizon/accuracy/{entry_id}: room intelligence snapshot, backtest pairs and accuracy metrics.

    Needs a signed-in user. Returns 404 for an entry that is not loaded.
    """

    url = ACCURACY_URL
    name = "api:hvac_horizon:accuracy"
    requires_auth = True

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN or not hasattr(entry, "runtime_data"):
            return self.json_message("unknown HVAC Horizon entry", status_code=404)
        return self.json(_entry_detail(entry))


class HorizonEntriesView(HomeAssistantView):
    """GET /api/hvac_horizon/entries: loaded entries with per-room overview summaries. Needs a signed-in user."""

    url = "/api/hvac_horizon/entries"
    name = "api:hvac_horizon:entries"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        return self.json([_entry_summary(e) for e in _loaded_entries(hass)])


def _loaded_entries(hass: HomeAssistant, exclude_entry_id: str | None = None):
    """HVAC Horizon entries that are loaded or still setting up, in the order Home Assistant lists them."""
    return [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS) and e.entry_id != exclude_entry_id
    ]


def sync_accuracy_panel(hass: HomeAssistant, exclude_entry_id: str | None = None) -> None:
    """Register the sidebar panel for the entries with accuracy_panel on, or remove it when none has it on.

    Runs at setup and unload. Registration replaces the panel's config, so a second entry changes it to the list.
    """
    flagged = [e.entry_id for e in _loaded_entries(hass, exclude_entry_id) if entry_settings(e).get(CONF_ACCURACY_PANEL, False)]
    if not flagged:
        async_remove_panel(hass, ACCURACY_PANEL_PATH, warn_if_unknown=False)
        return
    # A "custom" panel is Home Assistant's own loader for a web component. It passes `hass` and this config to the element.
    async_register_built_in_panel(
        hass,
        "custom",
        sidebar_title="HVAC Accuracy",
        sidebar_icon="mdi:thermostat-auto",
        frontend_url_path=ACCURACY_PANEL_PATH,
        require_admin=False,
        config={
            "_panel_custom": {
                "name": PANEL_ELEMENT,
                "embed_iframe": False,
                "trust_external": False,
                "module_url": f"{PAGE_URL}/accuracy-panel.js",
            },
            "entry_ids": flagged,
        },
        update=True,
    )


async def async_register_accuracy_page(hass: HomeAssistant) -> None:
    """Register the view and the static page once per Home Assistant instance."""
    store = hass.data.setdefault(DOMAIN, {})
    if store.get(REGISTERED_KEY):
        return
    hass.http.register_view(HorizonAccuracyView())
    hass.http.register_view(HorizonEntriesView())
    await hass.http.async_register_static_paths(
        [StaticPathConfig(PAGE_URL, str(Path(__file__).parent / "frontend"), cache_headers=False)]
    )
    store[REGISTERED_KEY] = True
