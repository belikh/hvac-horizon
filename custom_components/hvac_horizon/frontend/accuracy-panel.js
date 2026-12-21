// HVAC Horizon Room Intelligence and Forecast Accuracy panel.
// Home Assistant loads this ES module as a custom panel and passes `hass`, `narrow`, and `panel`.
// Every API request uses `this._hass.callApi`, so authentication stays inside Home Assistant.
// All DOM and SVG nodes are constructed programmatically with createElement, createElementNS, textContent and setAttribute.

const SVG_NS = "http://www.w3.org/2000/svg";

const STYLE = `
  :host {
    display: block;
    min-height: 100vh;
    box-sizing: border-box;
    color: var(--primary-text-color, #212121);
    background: var(--primary-background-color, #fafafa);
    font-family: var(--paper-font-body1_-_font-family, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif);
    font-size: 14px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }

  *, *::before, *::after {
    box-sizing: border-box;
  }

  .tabular {
    font-variant-numeric: tabular-nums;
  }

  .shell {
    max-width: 1240px;
    margin: 0 auto;
    padding: 0 16px 32px;
  }

  /* Top bar */
  .topbar {
    position: sticky;
    top: 0;
    z-index: 4;
    background: var(--card-background-color, #ffffff);
    border-bottom: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
    margin: 0 -16px 20px;
    padding: 12px 16px;
  }

  .topbar-inner {
    max-width: 1208px;
    margin: 0 auto;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px;
    justify-content: space-between;
  }

  .topbar-brand {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }

  .menu-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 38px;
    height: 38px;
    border-radius: 50%;
    border: 1px solid transparent;
    background: transparent;
    color: var(--primary-text-color);
    cursor: pointer;
    flex-shrink: 0;
  }

  .menu-btn:hover {
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.12));
  }

  .menu-btn[hidden] {
    display: none;
  }

  .brand-title {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    letter-spacing: -0.01em;
    line-height: 1.25;
  }

  .brand-sub {
    margin: 0;
    font-size: 12px;
    color: var(--secondary-text-color);
  }

  .topbar-actions {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-left: auto;
  }

  .updated-label {
    font-size: 12px;
    color: var(--secondary-text-color);
    white-space: nowrap;
  }

  .btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    font: inherit;
    font-size: 13px;
    font-weight: 500;
    line-height: 1.2;
    padding: 7px 13px;
    border-radius: 8px;
    border: 1px solid var(--ha-card-border-color, var(--divider-color, rgba(0, 0, 0, 0.16)));
    background: var(--card-background-color, #ffffff);
    color: var(--primary-text-color);
    cursor: pointer;
    transition: background-color 120ms ease, border-color 120ms ease, opacity 120ms ease;
  }

  .btn:hover:not(:disabled) {
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.1));
  }

  .btn:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }

  .btn-primary {
    background: var(--primary-color, #03a9f4);
    border-color: var(--primary-color, #03a9f4);
    color: var(--text-primary-color, #ffffff);
  }

  .btn-primary:hover:not(:disabled) {
    filter: brightness(0.95);
    background: var(--primary-color, #03a9f4);
  }

  .btn-ghost {
    background: transparent;
  }

  button:focus-visible,
  summary:focus-visible,
  [tabindex="0"]:focus-visible {
    outline: 2px solid var(--primary-color, #03a9f4);
    outline-offset: 2px;
  }

  /* Room tabs */
  .tabs-bar {
    max-width: 1208px;
    margin: 10px auto 0;
    display: flex;
    flex-wrap: nowrap;
    overflow-x: auto;
    gap: 6px;
    padding-bottom: 2px;
    scrollbar-width: thin;
  }

  .tab-btn {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    font: inherit;
    font-size: 13px;
    font-weight: 500;
    white-space: nowrap;
    padding: 6px 12px;
    border-radius: 999px;
    border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.14));
    background: transparent;
    color: var(--secondary-text-color);
    cursor: pointer;
    transition: background-color 120ms ease, color 120ms ease, border-color 120ms ease;
  }

  .tab-btn:hover {
    color: var(--primary-text-color);
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.1));
  }

  .tab-btn.active {
    background: var(--primary-color, #03a9f4);
    border-color: var(--primary-color, #03a9f4);
    color: var(--text-primary-color, #ffffff);
  }

  .tab-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    flex-shrink: 0;
  }

  .tab-dot.alert {
    background: var(--error-color, #d32f2f);
  }

  .tab-dot.suggest {
    background: var(--warning-color, #ed6c02);
  }

  .tab-btn.active .tab-dot {
    box-shadow: 0 0 0 1.5px var(--text-primary-color, #ffffff);
  }

  /* Live status strip */
  .live-region {
    margin: 0 0 14px;
    font-size: 13px;
    color: var(--secondary-text-color);
    min-height: 0;
  }

  .live-region:empty {
    display: none;
  }

  .live-region.is-error {
    padding: 12px 14px;
    border-radius: var(--ha-card-border-radius, 12px);
    background: color-mix(in srgb, var(--error-color, #d32f2f) 12%, var(--card-background-color, #ffffff));
    border: 1px solid color-mix(in srgb, var(--error-color, #d32f2f) 38%, transparent);
    color: var(--primary-text-color);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }

  .live-region.is-notice {
    padding: 10px 14px;
    border-radius: var(--ha-card-border-radius, 12px);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 10%, var(--card-background-color, #ffffff));
    border: 1px solid color-mix(in srgb, var(--primary-color, #03a9f4) 30%, transparent);
    color: var(--primary-text-color);
  }

  /* Cards & badges */
  .card {
    background: var(--card-background-color, #ffffff);
    border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color, rgba(0, 0, 0, 0.12)));
    border-radius: var(--ha-card-border-radius, 12px);
    box-shadow: var(--ha-card-box-shadow, none);
    padding: 16px 18px;
  }

  .section-gap {
    display: flex;
    flex-direction: column;
    gap: 16px;
  }

  .badge {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 500;
    line-height: 1.3;
    white-space: nowrap;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.14));
    color: var(--primary-text-color);
  }

  .badge-primary {
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 15%, transparent);
    color: var(--primary-color, #03a9f4);
  }

  .badge-success {
    background: color-mix(in srgb, var(--success-color, #2e7d32) 15%, transparent);
    color: var(--success-color, #2e7d32);
  }

  .badge-warning {
    background: color-mix(in srgb, var(--warning-color, #ed6c02) 16%, transparent);
    color: var(--warning-color, #ed6c02);
  }

  .badge-error {
    background: color-mix(in srgb, var(--error-color, #d32f2f) 15%, transparent);
    color: var(--error-color, #d32f2f);
  }

  .badge-muted {
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.12));
    color: var(--secondary-text-color);
  }

  /* Overview grid */
  .overview-header {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 12px;
  }

  .overview-header h2 {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
  }

  .overview-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
    gap: 14px;
  }

  .room-card {
    display: flex;
    flex-direction: column;
    gap: 12px;
    text-align: left;
    width: 100%;
    font: inherit;
    color: inherit;
    cursor: pointer;
    transition: border-color 140ms ease, transform 140ms ease;
  }

  .room-card:hover {
    border-color: var(--primary-color, #03a9f4);
    transform: translateY(-1px);
  }

  .room-card-top {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 8px;
  }

  .room-card-title {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
  }

  .room-card-badges {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }

  .room-card-temps {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 10px;
  }

  .temp-pair {
    display: flex;
    align-items: baseline;
    gap: 6px;
  }

  .temp-now {
    font-size: 26px;
    font-weight: 600;
    letter-spacing: -0.02em;
  }

  .temp-arrow {
    color: var(--secondary-text-color);
    font-size: 15px;
  }

  .temp-target {
    font-size: 16px;
    font-weight: 500;
    color: var(--secondary-text-color);
  }

  .room-card-stats {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
    padding-top: 10px;
    border-top: 1px solid var(--divider-color, rgba(0, 0, 0, 0.1));
  }

  .mini-stat-label {
    display: block;
    font-size: 11px;
    color: var(--secondary-text-color);
  }

  .mini-stat-val {
    display: block;
    font-size: 13px;
    font-weight: 600;
    margin-top: 1px;
  }

  /* Alerts & suggestions */
  .banners {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }

  .banner {
    border-radius: var(--ha-card-border-radius, 12px);
    padding: 13px 16px;
    border: 1px solid transparent;
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    justify-content: space-between;
    gap: 12px;
  }

  .banner-error {
    background: color-mix(in srgb, var(--error-color, #d32f2f) 10%, var(--card-background-color, #ffffff));
    border-color: color-mix(in srgb, var(--error-color, #d32f2f) 38%, transparent);
  }

  .banner-warning {
    background: color-mix(in srgb, var(--warning-color, #ed6c02) 11%, var(--card-background-color, #ffffff));
    border-color: color-mix(in srgb, var(--warning-color, #ed6c02) 40%, transparent);
  }

  .banner-info {
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 10%, var(--card-background-color, #ffffff));
    border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 36%, transparent);
  }

  .banner-body {
    flex: 1 1 260px;
    min-width: 0;
  }

  .banner-title {
    margin: 0 0 3px;
    font-size: 14px;
    font-weight: 600;
  }

  .banner-text {
    margin: 0;
    font-size: 13px;
    color: var(--primary-text-color);
  }

  .banner-list {
    margin: 4px 0 0;
    padding-left: 18px;
    font-size: 13px;
  }

  .banner-list li + li {
    margin-top: 3px;
  }

  .banner-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }

  /* Hero card */
  .hero-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 14px;
  }

  .hero-title {
    margin: 0;
    font-size: 20px;
    font-weight: 600;
    letter-spacing: -0.01em;
  }

  .hero-pills {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }

  .hero-body {
    display: grid;
    grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
    gap: 16px;
    align-items: start;
  }

  .hero-metrics {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 12px;
  }

  .metric-box {
    padding: 12px 14px;
    border-radius: 10px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.08));
  }

  .metric-label {
    font-size: 12px;
    color: var(--secondary-text-color);
    margin-bottom: 4px;
  }

  .metric-value {
    font-size: 24px;
    font-weight: 600;
    line-height: 1.15;
    letter-spacing: -0.02em;
  }

  .metric-sub {
    font-size: 12px;
    color: var(--secondary-text-color);
    margin-top: 4px;
  }

  .decision-box {
    padding: 13px 15px;
    border-radius: 10px;
    border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.1));
    background: var(--primary-background-color, rgba(127, 127, 127, 0.04));
  }

  .decision-kicker {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--secondary-text-color);
    margin-bottom: 5px;
  }

  .decision-text {
    margin: 0;
    font-size: 14px;
    color: var(--primary-text-color);
  }

  .decision-secondary {
    margin: 6px 0 0;
    font-size: 12px;
    color: var(--secondary-text-color);
  }

  .advice-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 14px;
    padding-top: 12px;
    border-top: 1px solid var(--divider-color, rgba(0, 0, 0, 0.08));
  }

  /* 4 KPI grid */
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 14px;
  }

  .kpi-card {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .kpi-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }

  .kpi-label {
    font-size: 12px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    color: var(--secondary-text-color);
  }

  .kpi-value {
    font-size: 24px;
    font-weight: 600;
    line-height: 1.2;
    letter-spacing: -0.02em;
  }

  .kpi-sub {
    font-size: 13px;
    color: var(--secondary-text-color);
    margin: 0;
  }

  .kpi-meta {
    font-size: 12px;
    color: var(--secondary-text-color);
    margin: 2px 0 0;
  }

  .progress-track {
    width: 100%;
    height: 6px;
    border-radius: 999px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.16));
    overflow: hidden;
    margin-top: 4px;
  }

  .progress-fill {
    height: 100%;
    border-radius: 999px;
    background: var(--success-color, #2e7d32);
  }

  /* Details disclosure for k/c/g */
  details.model-details {
    margin-top: 6px;
    border-top: 1px solid var(--divider-color, rgba(0, 0, 0, 0.1));
    padding-top: 8px;
  }

  details.model-details summary {
    cursor: pointer;
    font-size: 12px;
    font-weight: 500;
    color: var(--primary-color, #03a9f4);
    list-style: none;
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }

  details.model-details summary::-webkit-details-marker {
    display: none;
  }

  .model-kv {
    display: grid;
    grid-template-columns: auto 1fr;
    gap: 4px 10px;
    margin: 8px 0 4px;
    font-size: 12px;
  }

  .model-kv dt {
    color: var(--secondary-text-color);
  }

  .model-kv dd {
    margin: 0;
    text-align: right;
    font-weight: 500;
  }

  .model-note {
    margin: 6px 0 0;
    font-size: 11px;
    color: var(--secondary-text-color);
    line-height: 1.4;
  }

  /* Chart & Runs table */
  .section-head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 12px;
  }

  .section-title {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
  }

  .section-sub {
    margin: 2px 0 0;
    font-size: 13px;
    color: var(--secondary-text-color);
  }

  .legend {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px;
    font-size: 12px;
    color: var(--secondary-text-color);
  }

  .legend-item {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }

  .legend-swatch {
    width: 10px;
    height: 10px;
    border-radius: 2px;
    display: inline-block;
  }

  .chart-wrap {
    width: 100%;
    overflow-x: auto;
    margin-bottom: 16px;
  }

  .accuracy-svg {
    display: block;
    width: 100%;
    height: auto;
    min-width: 340px;
  }

  .table-wrap {
    width: 100%;
    overflow-x: auto;
  }

  table {
    border-collapse: collapse;
    width: 100%;
    font-size: 13px;
  }

  th, td {
    padding: 9px 10px;
    border-bottom: 1px solid var(--divider-color, rgba(0, 0, 0, 0.1));
    text-align: right;
    white-space: nowrap;
  }

  th {
    font-size: 12px;
    font-weight: 600;
    color: var(--secondary-text-color);
  }

  th:first-child, td:first-child {
    text-align: left;
  }

  tbody tr:last-child td {
    border-bottom: 0;
  }

  tbody tr:hover {
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.06));
  }

  /* Empty / learning state */
  .empty-state {
    padding: 24px 18px;
    text-align: center;
    border-radius: 10px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.06));
  }

  .empty-state h3 {
    margin: 0 0 6px;
    font-size: 16px;
    font-weight: 600;
  }

  .empty-state p {
    margin: 0 auto 8px;
    max-width: 560px;
    color: var(--secondary-text-color);
    font-size: 13px;
  }

  .empty-state p:last-child {
    margin-bottom: 0;
  }

  .muted {
    color: var(--secondary-text-color);
  }

  @media (max-width: 1040px) {
    .kpi-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .hero-body {
      grid-template-columns: 1fr;
    }
  }

  @media (max-width: 600px) {
    .shell {
      padding: 0 12px 24px;
    }
    .topbar {
      margin: 0 -12px 16px;
      padding: 10px 12px;
    }
    .kpi-grid {
      grid-template-columns: 1fr;
    }
    .hero-metrics {
      grid-template-columns: 1fr;
    }
    .updated-label {
      display: none;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .btn, .tab-btn, .room-card {
      transition: none;
    }
    .room-card:hover {
      transform: none;
    }
  }
`;

const STATUS_LABELS = {
  reachable: "On track",
  "at setpoint": "At target temperature",
  learning: "Learning room behaviour",
  "no running power yet": "Waiting for first AC run",
  unreachable: "Cannot reach target",
  "no input": "Waiting for sensors",
};

const ACTION_LABELS = {
  cooling: "Cooling",
  heating: "Heating",
  drying: "Drying",
  fan: "Fan only",
  idle: "Idle",
  off: "Off",
};

const MODE_LABELS = {
  auto: "Auto",
  cool: "Cool",
  heat: "Heat",
  dry: "Dry",
  fan_only: "Fan only",
  off: "Off",
};

const PRESET_LABELS = {
  comfort: "Comfort",
  eco: "Eco",
  boost: "Boost",
  away: "Away",
};

const CONFIDENCE_LABELS = {
  high: "High",
  medium: "Medium",
  low: "Low",
};

const WINDOW_LABELS = {
  open: "Open windows",
  close: "Close windows",
  hold: "Keep windows as is",
};

const NIGHT_PLAN_LABELS = {
  "pre-cool": "Overnight pre-cool",
  hold: "Hold overnight",
};

const DAY_TYPE_LABELS = {
  hot: "Hot day",
  warm: "Warm day",
  mild: "Mild day",
  cool: "Cool day",
  cold: "Cold day",
};

const FORECAST_MODE_LABELS = {
  cool: "Cooling",
  heat: "Heating",
  dry: "Drying",
};

const OUTDOOR_SOURCE_LABELS = {
  sensor: "Outdoor sensor",
  forecast: "Weather forecast",
};

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function svgEl(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      node.setAttribute(key, String(value));
    }
  }
  return node;
}

function makeIconSvg(pathData, size) {
  const svg = svgEl("svg", {
    viewBox: "0 0 24 24",
    width: size || 20,
    height: size || 20,
    "aria-hidden": "true",
    focusable: "false",
  });
  svg.style.display = "block";
  svg.style.fill = "currentColor";
  svg.appendChild(svgEl("path", { d: pathData }));
  return svg;
}

function errorMessage(error) {
  if (!error) return "unknown error";
  if (typeof error === "string") return error;
  return error.message || error.error || "request failed";
}

function fmtTemp(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  return Number(value).toFixed(1) + " °C";
}

function fmtMinutes(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const mins = Math.round(Number(value));
  if (mins >= 120) {
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    return m ? h + " h " + m + " min" : h + " h";
  }
  return mins + " min";
}

function fmtSigned(value, digits) {
  const n = Number(value);
  if (Number.isNaN(n)) return "—";
  const prefix = n > 0 ? "+" : "";
  return prefix + n.toFixed(digits === undefined ? 1 : digits);
}

function fmtNumber(value, digits) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  return Number(value).toFixed(digits === undefined ? 1 : digits);
}

function fmtTime(date) {
  if (!date) return "";
  try {
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch (_err) {
    return "";
  }
}

function humanStatus(status) {
  if (!status) return "Waiting for update";
  return STATUS_LABELS[status] || status;
}

function errorTier(absErr) {
  if (absErr <= 5) return { key: "good", label: "Within 5 min", colour: "var(--success-color, #2e7d32)", badge: "badge-success" };
  if (absErr <= 15) return { key: "warn", label: "Within 15 min", colour: "var(--warning-color, #ed6c02)", badge: "badge-warning" };
  return { key: "poor", label: "Over 15 min", colour: "var(--error-color, #d32f2f)", badge: "badge-error" };
}

function accuracyQuality(median) {
  if (median === null || median === undefined || Number.isNaN(Number(median))) return null;
  const abs = Math.abs(Number(median));
  if (abs <= 5) return { label: "Excellent", badge: "badge-success" };
  if (abs <= 15) return { label: "Good", badge: "badge-warning" };
  return { label: "Needs more data", badge: "badge-error" };
}

function actionBadgeClass(action) {
  if (action === "cooling") return "badge-primary";
  if (action === "heating") return "badge-warning";
  if (action === "drying") return "badge-primary";
  if (action === "fan") return "badge-success";
  return "badge-muted";
}

function confidenceBadgeClass(confidence) {
  if (confidence === "high") return "badge-success";
  if (confidence === "medium") return "badge-warning";
  if (confidence === "low") return "badge-error";
  return "badge-muted";
}

class HvacHorizonAccuracy extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._narrow = false;
    this._panelEntryIds = [];
    this._entries = [];
    this._view = "overview"; // "overview" | "detail"
    this._selectedEntryId = null;
    this._detail = null;
    this._loading = false;
    this._busySuggestion = false;
    this._errorText = "";
    this._noticeText = "";
    this._updatedAt = null;
    this._started = false;
    this._requestSeq = 0;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._started && this._hass) {
      this._started = true;
      this._initialLoad();
    }
  }

  set narrow(value) {
    const next = Boolean(value);
    if (this._narrow !== next) {
      this._narrow = next;
      const menuBtn = this.shadowRoot && this.shadowRoot.querySelector(".menu-btn");
      if (menuBtn) menuBtn.hidden = !this._narrow;
    }
  }

  set panel(panel) {
    const ids = (panel && panel.config && Array.isArray(panel.config.entry_ids)) ? panel.config.entry_ids : [];
    const prevKey = this._panelEntryIds.join(",");
    const nextKey = ids.join(",");
    this._panelEntryIds = ids.slice();
    if (this._started && prevKey !== nextKey) {
      this._initialLoad();
    }
  }

  _toggleMenu() {
    this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }));
  }

  async _initialLoad() {
    const seq = ++this._requestSeq;
    this._loading = true;
    this._errorText = "";
    this._noticeText = "";
    this._render();

    try {
      const entries = await this._hass.callApi("GET", "hvac_horizon/entries");
      if (seq !== this._requestSeq) return;
      this._entries = Array.isArray(entries) ? entries : [];
      this._updatedAt = new Date();

      if (this._panelEntryIds.length === 1) {
        await this._loadDetail(this._panelEntryIds[0], seq);
        return;
      }
      if (this._entries.length === 1) {
        await this._loadDetail(this._entries[0].entry_id, seq);
        return;
      }
      if (this._selectedEntryId && this._entries.some((e) => e.entry_id === this._selectedEntryId)) {
        await this._loadDetail(this._selectedEntryId, seq);
        return;
      }
      this._view = "overview";
      this._selectedEntryId = null;
      this._detail = null;
      this._loading = false;
      this._render();
    } catch (error) {
      if (seq !== this._requestSeq) return;
      this._loading = false;
      this._errorText = "Could not load rooms (" + errorMessage(error) + ").";
      this._render();
    }
  }

  async _loadDetail(entryId, existingSeq) {
    const seq = existingSeq !== undefined ? existingSeq : ++this._requestSeq;
    this._view = "detail";
    this._selectedEntryId = entryId;
    this._loading = true;
    this._errorText = "";
    this._render();

    try {
      const detail = await this._hass.callApi("GET", "hvac_horizon/accuracy/" + encodeURIComponent(entryId));
      if (seq !== this._requestSeq) return;
      this._detail = detail;
      this._updatedAt = new Date();
      this._loading = false;
      this._render();
    } catch (error) {
      if (seq !== this._requestSeq) return;
      this._loading = false;
      this._errorText = "Could not load room intelligence (" + errorMessage(error) + ").";
      this._render();
    }
  }

  async _showOverview() {
    const seq = ++this._requestSeq;
    this._view = "overview";
    this._selectedEntryId = null;
    this._detail = null;
    this._loading = true;
    this._errorText = "";
    this._noticeText = "";
    this._render();

    try {
      const entries = await this._hass.callApi("GET", "hvac_horizon/entries");
      if (seq !== this._requestSeq) return;
      this._entries = Array.isArray(entries) ? entries : [];
      this._updatedAt = new Date();
      this._loading = false;
      this._render();
    } catch (error) {
      if (seq !== this._requestSeq) return;
      this._loading = false;
      this._errorText = "Could not refresh rooms (" + errorMessage(error) + ").";
      this._render();
    }
  }

  async _refresh() {
    this._noticeText = "";
    if (this._view === "detail" && this._selectedEntryId) {
      const seq = ++this._requestSeq;
      this._loading = true;
      this._errorText = "";
      this._render();
      try {
        const [entries, detail] = await Promise.all([
          this._hass.callApi("GET", "hvac_horizon/entries"),
          this._hass.callApi("GET", "hvac_horizon/accuracy/" + encodeURIComponent(this._selectedEntryId)),
        ]);
        if (seq !== this._requestSeq) return;
        this._entries = Array.isArray(entries) ? entries : this._entries;
        this._detail = detail;
        this._updatedAt = new Date();
        this._loading = false;
        this._render();
      } catch (error) {
        if (seq !== this._requestSeq) return;
        this._loading = false;
        this._errorText = "Could not refresh room data (" + errorMessage(error) + ").";
        this._render();
      }
      return;
    }
    await this._showOverview();
  }

  async _respondSuggestion(entryId, accept) {
    if (this._busySuggestion) return;
    this._busySuggestion = true;
    this._errorText = "";
    this._noticeText = accept ? "Accepting new thermal baseline..." : "Dismissing suggestion...";
    this._render();

    try {
      await this._hass.callService("hvac_horizon", "respond_suggestion", {
        entry_id: entryId,
        accept: Boolean(accept),
      });
      this._busySuggestion = false;
      this._noticeText = accept
        ? "Accepted the new thermal baseline."
        : "Suggestion dismissed until the room heat gain shifts again.";
      await this._refresh();
    } catch (error) {
      this._busySuggestion = false;
      this._noticeText = "";
      this._errorText = "Could not update suggestion (" + errorMessage(error) + "). Admin access may be required.";
      this._render();
    }
  }

  _render() {
    const root = this.shadowRoot;
    root.replaceChildren();
    root.appendChild(el("style", STYLE));

    const shell = el("div", null, "shell");
    shell.appendChild(this._buildTopBar());
    shell.appendChild(this._buildLiveRegion());

    const main = el("main");
    if (this._loading && !this._detail && !this._entries.length) {
      const box = el("div", null, "card empty-state");
      box.appendChild(el("h3", "Loading room intelligence"));
      box.appendChild(el("p", "Fetching live readings and forecast history from Home Assistant."));
      main.appendChild(box);
    } else if (this._view === "detail" && this._detail) {
      main.appendChild(this._buildDetailView(this._detail));
    } else {
      main.appendChild(this._buildOverviewView());
    }

    shell.appendChild(main);
    root.appendChild(shell);
  }

  _buildTopBar() {
    const header = el("header", null, "topbar");
    const inner = el("div", null, "topbar-inner");

    const brand = el("div", null, "topbar-brand");
    const menuBtn = el("button", null, "menu-btn");
    menuBtn.setAttribute("type", "button");
    menuBtn.setAttribute("aria-label", "Toggle sidebar menu");
    menuBtn.hidden = !this._narrow;
    menuBtn.appendChild(makeIconSvg("M3 6h18v2H3V6m0 5h18v2H3v-2m0 5h18v2H3v-2Z", 22));
    menuBtn.addEventListener("click", () => this._toggleMenu());
    brand.appendChild(menuBtn);

    const titles = el("div");
    titles.appendChild(el("h1", "HVAC Horizon", "brand-title"));
    titles.appendChild(el("p", "Room intelligence & forecast accuracy", "brand-sub"));
    brand.appendChild(titles);
    inner.appendChild(brand);

    const actions = el("div", null, "topbar-actions");
    if (this._updatedAt) {
      actions.appendChild(el("span", "Updated " + fmtTime(this._updatedAt), "updated-label tabular"));
    }
    const refreshBtn = el("button", null, "btn");
    refreshBtn.setAttribute("type", "button");
    refreshBtn.disabled = this._loading;
    refreshBtn.appendChild(makeIconSvg("M17.65 6.35A7.958 7.958 0 0 0 12 4a8 8 0 1 0 7.75 10h-2.1A6 6 0 1 1 12 6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35Z", 16));
    refreshBtn.appendChild(el("span", this._loading ? "Refreshing..." : "Refresh"));
    refreshBtn.addEventListener("click", () => this._refresh());
    actions.appendChild(refreshBtn);
    inner.appendChild(actions);

    header.appendChild(inner);

    if (this._entries.length > 0) {
      const tabs = el("nav", null, "tabs-bar");
      tabs.setAttribute("aria-label", "Rooms");

      if (this._entries.length > 1) {
        const allBtn = el("button", "All rooms (" + this._entries.length + ")", "tab-btn" + (this._view === "overview" ? " active" : ""));
        allBtn.setAttribute("type", "button");
        allBtn.setAttribute("aria-pressed", String(this._view === "overview"));
        allBtn.addEventListener("click", () => this._showOverview());
        tabs.appendChild(allBtn);
      }

      for (const entry of this._entries) {
        const isActive = this._view === "detail" && this._selectedEntryId === entry.entry_id;
        const tab = el("button", null, "tab-btn" + (isActive ? " active" : ""));
        tab.setAttribute("type", "button");
        tab.setAttribute("aria-pressed", String(isActive));
        tab.appendChild(el("span", entry.title));
        if (entry.has_alerts) {
          const dot = el("span", null, "tab-dot alert");
          dot.setAttribute("aria-label", "Has active alerts");
          tab.appendChild(dot);
        } else if (entry.has_suggestion) {
          const dot = el("span", null, "tab-dot suggest");
          dot.setAttribute("aria-label", "Has model update suggestion");
          tab.appendChild(dot);
        }
        tab.addEventListener("click", () => this._loadDetail(entry.entry_id));
        tabs.appendChild(tab);
      }

      header.appendChild(tabs);
    }

    return header;
  }

  _buildLiveRegion() {
    const region = el("div", null, "live-region");
    region.setAttribute("aria-live", "polite");
    region.setAttribute("role", "status");

    if (this._errorText) {
      region.classList.add("is-error");
      region.appendChild(el("span", this._errorText));
      const retry = el("button", "Try again", "btn");
      retry.setAttribute("type", "button");
      retry.addEventListener("click", () => this._refresh());
      region.appendChild(retry);
    } else if (this._noticeText) {
      region.classList.add("is-notice");
      region.appendChild(el("span", this._noticeText));
    }

    return region;
  }

  _buildOverviewView() {
    const wrap = el("section");
    if (!this._entries.length) {
      const empty = el("div", null, "card empty-state");
      empty.appendChild(el("h3", "No HVAC Horizon rooms loaded"));
      empty.appendChild(el("p", "Add an HVAC Horizon room in Settings → Devices & services, then enable the accuracy panel option to view live intelligence and forecast history here."));
      wrap.appendChild(empty);
      return wrap;
    }

    const head = el("div", null, "overview-header");
    head.appendChild(el("h2", "All rooms"));
    head.appendChild(el("span", "Select a room for detailed thermal intelligence and accuracy history.", "muted"));
    wrap.appendChild(head);

    const grid = el("div", null, "overview-grid");
    for (const room of this._entries) {
      const card = el("button", null, "card room-card");
      card.setAttribute("type", "button");
      card.addEventListener("click", () => this._loadDetail(room.entry_id));

      const top = el("div", null, "room-card-top");
      top.appendChild(el("h3", room.title, "room-card-title"));

      const badges = el("div", null, "room-card-badges");
      badges.appendChild(el("span", room.control_enabled ? "Active control" : "Observe only", "badge " + (room.control_enabled ? "badge-primary" : "badge-muted")));
      if (room.has_alerts) {
        badges.appendChild(el("span", "Alert", "badge badge-error"));
      } else if (room.has_suggestion) {
        badges.appendChild(el("span", "Suggestion", "badge badge-warning"));
      }
      top.appendChild(badges);
      card.appendChild(top);

      const temps = el("div", null, "room-card-temps");
      const pair = el("div", null, "temp-pair tabular");
      pair.appendChild(el("span", fmtTemp(room.room_c), "temp-now"));
      pair.appendChild(el("span", "→", "temp-arrow"));
      pair.appendChild(el("span", fmtTemp(room.target_c), "temp-target"));
      temps.appendChild(pair);

      const actionLabel = ACTION_LABELS[room.hvac_action] || humanStatus(room.status);
      temps.appendChild(el("span", actionLabel, "badge " + actionBadgeClass(room.hvac_action)));
      card.appendChild(temps);

      const stats = el("div", null, "room-card-stats tabular");

      const confStat = el("div");
      confStat.appendChild(el("span", "Model", "mini-stat-label"));
      const confVal = room.fit_confidence ? (CONFIDENCE_LABELS[room.fit_confidence] || room.fit_confidence) : "Learning";
      confStat.appendChild(el("span", confVal, "mini-stat-val"));
      stats.appendChild(confStat);

      const errStat = el("div");
      errStat.appendChild(el("span", "Median error", "mini-stat-label"));
      const errVal = room.median_abs_error_min !== null && room.median_abs_error_min !== undefined
        ? "±" + fmtNumber(room.median_abs_error_min, 1) + " min"
        : "—";
      errStat.appendChild(el("span", errVal, "mini-stat-val"));
      stats.appendChild(errStat);

      const sampleStat = el("div");
      sampleStat.appendChild(el("span", "Samples", "mini-stat-label"));
      sampleStat.appendChild(el("span", String(room.samples || 0), "mini-stat-val"));
      stats.appendChild(sampleStat);

      card.appendChild(stats);
      grid.appendChild(card);
    }

    wrap.appendChild(grid);
    return wrap;
  }

  _buildDetailView(detail) {
    const container = el("div", null, "section-gap");

    const banners = this._buildBanners(detail);
    if (banners) container.appendChild(banners);

    container.appendChild(this._buildHero(detail));
    container.appendChild(this._buildKpiGrid(detail));
    container.appendChild(this._buildAccuracySection(detail));

    return container;
  }

  _buildBanners(detail) {
    const alerts = detail.alerts || {};
    const errorItems = [];
    const warnItems = [];

    if (Array.isArray(alerts.sensors_stalled) && alerts.sensors_stalled.length) {
      errorItems.push("Sensors not updating: " + alerts.sensors_stalled.join(", ") + ". Check sensor batteries or connectivity.");
    }
    if (alerts.ac_failure) {
      errorItems.push("AC compressor is not drawing running power despite demand. On a portable unit, check the water tank.");
    }
    if (alerts.heating_failure) {
      errorItems.push("Heater has been on without warming the room. Check the heater power and smart plug.");
    }
    if (Array.isArray(alerts.commands_unconfirmed) && alerts.commands_unconfirmed.length) {
      warnItems.push("Unconfirmed device commands: " + alerts.commands_unconfirmed.join(", ") + ".");
    }
    if (alerts.mould_risk) {
      warnItems.push("Mould risk detected from elevated surface humidity. Cooling threshold is raised by 1 °C.");
    }
    if (alerts.heatwave) {
      warnItems.push("Heatwave conditions active.");
    }
    if (Number(alerts.watchdog_trips) > 0) {
      const count = Number(alerts.watchdog_trips);
      warnItems.push("Safety watchdog tripped " + count + (count === 1 ? " time" : " times") + " since startup.");
    }
    if (detail.pending) {
      warnItems.push("Restart delay active: " + detail.pending + ".");
    }

    const hasSuggestion = Boolean(detail.learning_suggestion);
    if (!errorItems.length && !warnItems.length && !hasSuggestion) return null;

    const stack = el("div", null, "banners");

    if (errorItems.length) {
      stack.appendChild(this._makeAlertBanner("Attention needed", errorItems, "banner-error"));
    }
    if (warnItems.length) {
      stack.appendChild(this._makeAlertBanner("Active advisories", warnItems, "banner-warning"));
    }

    if (hasSuggestion) {
      const banner = el("div", null, "banner banner-info");
      const body = el("div", null, "banner-body");
      body.appendChild(el("h2", "Model update suggestion", "banner-title"));
      body.appendChild(el("p", detail.learning_suggestion, "banner-text"));
      banner.appendChild(body);

      const actions = el("div", null, "banner-actions");
      const acceptBtn = el("button", "Accept new baseline", "btn btn-primary");
      acceptBtn.setAttribute("type", "button");
      acceptBtn.disabled = this._busySuggestion;
      acceptBtn.addEventListener("click", () => this._respondSuggestion(detail.entry_id, true));

      const dismissBtn = el("button", "Dismiss", "btn");
      dismissBtn.setAttribute("type", "button");
      dismissBtn.disabled = this._busySuggestion;
      dismissBtn.addEventListener("click", () => this._respondSuggestion(detail.entry_id, false));

      actions.appendChild(acceptBtn);
      actions.appendChild(dismissBtn);
      banner.appendChild(actions);
      stack.appendChild(banner);
    }

    return stack;
  }

  _makeAlertBanner(title, items, variantClass) {
    const banner = el("div", null, "banner " + variantClass);
    const body = el("div", null, "banner-body");
    body.appendChild(el("h2", title, "banner-title"));
    if (items.length === 1) {
      body.appendChild(el("p", items[0], "banner-text"));
    } else {
      const list = el("ul", null, "banner-list");
      for (const text of items) list.appendChild(el("li", text));
      body.appendChild(list);
    }
    banner.appendChild(body);
    return banner;
  }

  _buildHero(detail) {
    const card = el("section", null, "card");

    const header = el("div", null, "hero-header");
    header.appendChild(el("h2", detail.title || "Room", "hero-title"));

    const pills = el("div", null, "hero-pills");
    pills.appendChild(el("span", detail.control_enabled ? "Active control" : "Observe only", "badge " + (detail.control_enabled ? "badge-primary" : "badge-muted")));
    if (detail.hvac_action) {
      pills.appendChild(el("span", ACTION_LABELS[detail.hvac_action] || detail.hvac_action, "badge " + actionBadgeClass(detail.hvac_action)));
    }
    if (detail.mode) {
      pills.appendChild(el("span", "Mode: " + (MODE_LABELS[detail.mode] || detail.mode), "badge badge-muted"));
    }
    if (detail.preset) {
      pills.appendChild(el("span", "Preset: " + (PRESET_LABELS[detail.preset] || detail.preset), "badge badge-muted"));
    }
    if (detail.occupancy) {
      pills.appendChild(el("span", detail.occupancy === "home" ? "Home" : "Away", "badge " + (detail.occupancy === "home" ? "badge-success" : "badge-muted")));
    }
    header.appendChild(pills);
    card.appendChild(header);

    const body = el("div", null, "hero-body");

    const metrics = el("div", null, "hero-metrics tabular");

    const roomBox = el("div", null, "metric-box");
    roomBox.appendChild(el("div", "Room temperature", "metric-label"));
    roomBox.appendChild(el("div", fmtTemp(detail.room_c), "metric-value"));
    roomBox.appendChild(el("div", detail.status ? humanStatus(detail.status) : "Live sensor median", "metric-sub"));
    metrics.appendChild(roomBox);

    const targetBox = el("div", null, "metric-box");
    targetBox.appendChild(el("div", "Target temperature", "metric-label"));
    targetBox.appendChild(el("div", fmtTemp(detail.target_c), "metric-value"));
    const bands = [];
    if (detail.cool_on_above_c !== null && detail.cool_on_above_c !== undefined) {
      bands.push("Cool > " + Number(detail.cool_on_above_c).toFixed(1) + " °C");
    }
    if (detail.heat_on_below_c !== null && detail.heat_on_below_c !== undefined) {
      bands.push("Heat < " + Number(detail.heat_on_below_c).toFixed(1) + " °C");
    }
    targetBox.appendChild(el("div", bands.length ? bands.join(" · ") : "Active setpoint", "metric-sub"));
    metrics.appendChild(targetBox);

    const outdoorBox = el("div", null, "metric-box");
    outdoorBox.appendChild(el("div", "Outdoor temperature", "metric-label"));
    outdoorBox.appendChild(el("div", fmtTemp(detail.outdoor_c), "metric-value"));
    const sourceLabel = OUTDOOR_SOURCE_LABELS[detail.outdoor_source] || "Outdoor source";
    outdoorBox.appendChild(el("div", sourceLabel, "metric-sub"));
    metrics.appendChild(outdoorBox);

    body.appendChild(metrics);

    const decisionBox = el("div", null, "decision-box");
    if (detail.investigation_ai) {
      decisionBox.appendChild(el("div", "AI summary", "decision-kicker"));
      decisionBox.appendChild(el("p", detail.investigation_ai, "decision-text"));
      if (detail.investigation_answer) {
        decisionBox.appendChild(el("p", detail.investigation_answer, "decision-secondary"));
      }
    } else if (detail.investigation_answer) {
      decisionBox.appendChild(el("div", "Current decision", "decision-kicker"));
      decisionBox.appendChild(el("p", detail.investigation_answer, "decision-text"));
    } else if (detail.daily_briefing) {
      decisionBox.appendChild(el("div", "Daily briefing", "decision-kicker"));
      decisionBox.appendChild(el("p", detail.daily_briefing, "decision-text"));
    } else {
      decisionBox.appendChild(el("div", "Current decision", "decision-kicker"));
      const fallback = detail.control_enabled
        ? "Waiting for the next control tick to explain the current room action."
        : "Observe-only mode is active. HVAC Horizon is monitoring temperatures and learning without sending device commands.";
      decisionBox.appendChild(el("p", fallback, "decision-text"));
    }
    body.appendChild(decisionBox);

    card.appendChild(body);

    const advicePills = [];
    if (detail.window_advice && WINDOW_LABELS[detail.window_advice]) {
      const cls = detail.window_advice === "open" ? "badge-success" : "badge-muted";
      advicePills.push(el("span", "Windows: " + WINDOW_LABELS[detail.window_advice], "badge " + cls));
    }
    if (detail.night_plan && NIGHT_PLAN_LABELS[detail.night_plan]) {
      advicePills.push(el("span", NIGHT_PLAN_LABELS[detail.night_plan], "badge badge-primary"));
    }
    if (detail.day_type && DAY_TYPE_LABELS[detail.day_type]) {
      const cls = detail.day_type === "hot" ? "badge-warning" : "badge-muted";
      advicePills.push(el("span", DAY_TYPE_LABELS[detail.day_type], "badge " + cls));
    }

    if (advicePills.length) {
      const adviceRow = el("div", null, "advice-row");
      for (const pill of advicePills) adviceRow.appendChild(pill);
      card.appendChild(adviceRow);
    }

    return card;
  }

  _buildKpiGrid(detail) {
    const grid = el("section", null, "kpi-grid");
    grid.setAttribute("aria-label", "Room intelligence summary");

    grid.appendChild(this._buildForecastKpi(detail));
    grid.appendChild(this._buildAccuracyKpi(detail));
    grid.appendChild(this._buildModelKpi(detail));
    grid.appendChild(this._buildComfortKpi(detail));

    return grid;
  }

  _buildForecastKpi(detail) {
    const card = el("div", null, "card kpi-card tabular");
    const top = el("div", null, "kpi-top");
    top.appendChild(el("span", "Next forecast", "kpi-label"));
    if (detail.forecast_mode && FORECAST_MODE_LABELS[detail.forecast_mode]) {
      top.appendChild(el("span", FORECAST_MODE_LABELS[detail.forecast_mode], "badge badge-primary"));
    }
    card.appendChild(top);

    const status = detail.status;
    if (status === "reachable" && detail.minutes !== null && detail.minutes !== undefined) {
      card.appendChild(el("div", fmtMinutes(detail.minutes), "kpi-value"));
      if (detail.minutes_low !== null && detail.minutes_low !== undefined && detail.minutes_high !== null && detail.minutes_high !== undefined) {
        card.appendChild(el("p", "Likely range: " + Math.round(Number(detail.minutes_low)) + "–" + Math.round(Number(detail.minutes_high)) + " min", "kpi-sub"));
      } else {
        card.appendChild(el("p", "Estimated time to reach target.", "kpi-sub"));
      }
      const extras = [];
      if (detail.energy_kwh !== null && detail.energy_kwh !== undefined) {
        extras.push(fmtNumber(detail.energy_kwh, 2) + " kWh");
      }
      if (detail.cost !== null && detail.cost !== undefined) {
        extras.push("$" + fmtNumber(detail.cost, 2));
      }
      if (extras.length) {
        card.appendChild(el("p", "Est. " + extras.join(" · "), "kpi-meta"));
      }
    } else if (status === "at setpoint") {
      card.appendChild(el("div", "At target", "kpi-value"));
      card.appendChild(el("p", "The room is already within its target temperature.", "kpi-sub"));
    } else if (status === "no running power yet") {
      card.appendChild(el("div", "Waiting for AC", "kpi-value"));
      card.appendChild(el("p", "Needs one cooling run to measure the AC's running power.", "kpi-sub"));
    } else if (status === "learning") {
      card.appendChild(el("div", "Learning", "kpi-value"));
      card.appendChild(el("p", "Building the room thermal model from ongoing readings.", "kpi-sub"));
    } else if (status === "unreachable") {
      card.appendChild(el("div", "Unreachable", "kpi-value"));
      card.appendChild(el("p", detail.reason || "At current power and outdoor heat, the AC cannot reach target.", "kpi-sub"));
    } else if (status === "no input") {
      card.appendChild(el("div", "No sensors", "kpi-value"));
      card.appendChild(el("p", "Waiting for room, outdoor, or climate sensor readings.", "kpi-sub"));
    } else {
      card.appendChild(el("div", humanStatus(status), "kpi-value"));
      if (detail.reason) card.appendChild(el("p", detail.reason, "kpi-sub"));
    }

    return card;
  }

  _buildAccuracyKpi(detail) {
    const card = el("div", null, "card kpi-card tabular");
    const top = el("div", null, "kpi-top");
    top.appendChild(el("span", "Forecast accuracy", "kpi-label"));
    const quality = accuracyQuality(detail.median_abs_error_min);
    if (quality) {
      top.appendChild(el("span", quality.label, "badge " + quality.badge));
    }
    card.appendChild(top);

    const median = detail.median_abs_error_min;
    if (median !== null && median !== undefined) {
      card.appendChild(el("div", "±" + fmtNumber(median, 1) + " min", "kpi-value"));
      card.appendChild(el("p", "Median absolute error across backtest runs.", "kpi-sub"));
    } else {
      card.appendChild(el("div", "No runs yet", "kpi-value"));
      card.appendChild(el("p", "Backtest accuracy appears once the model has enough completed runs.", "kpi-sub"));
    }

    if (detail.range_runs) {
      const cov = detail.range_coverage_pct !== null && detail.range_coverage_pct !== undefined
        ? fmtNumber(detail.range_coverage_pct, 0) + "%"
        : "—";
      card.appendChild(el("p", cov + " inside predicted range (" + detail.range_runs + " runs)", "kpi-meta"));
    }

    return card;
  }

  _buildModelKpi(detail) {
    const card = el("div", null, "card kpi-card tabular");
    const top = el("div", null, "kpi-top");
    top.appendChild(el("span", "Thermal model", "kpi-label"));
    if (detail.fit_confidence) {
      top.appendChild(el("span", (CONFIDENCE_LABELS[detail.fit_confidence] || detail.fit_confidence) + " confidence", "badge " + confidenceBadgeClass(detail.fit_confidence)));
    } else {
      top.appendChild(el("span", "Learning", "badge badge-muted"));
    }
    card.appendChild(top);

    const confText = detail.fit_confidence ? (CONFIDENCE_LABELS[detail.fit_confidence] || detail.fit_confidence) : "Learning";
    card.appendChild(el("div", confText, "kpi-value"));

    const windowPart = detail.fit_window_days ? " · " + detail.fit_window_days + "-day window" : "";
    card.appendChild(el("p", String(detail.samples || 0) + " samples" + windowPart, "kpi-sub"));

    if (detail.fit_residual_k_per_h !== null && detail.fit_residual_k_per_h !== undefined) {
      card.appendChild(el("p", "Residual error: " + fmtNumber(detail.fit_residual_k_per_h, 3) + " °C/h", "kpi-meta"));
    }

    const model = detail.model || {};
    const hasCoeffs = model.k !== null && model.k !== undefined || model.c !== null && model.c !== undefined || model.g !== null && model.g !== undefined;
    if (hasCoeffs) {
      const details = el("details", null, "model-details");
      details.appendChild(el("summary", "Model parameters (k, c, g)"));

      const dl = el("dl", null, "model-kv");
      const rows = [
        ["Heat gain (k)", fmtNumber(model.k, 4) + " /h"],
        ["Cooling rate (c)", fmtNumber(model.c, 4) + " °C/h·kW"],
        ["Baseline drift (g)", fmtSigned(model.g, 4) + " °C/h"],
      ];
      if (model.outliers_dropped !== null && model.outliers_dropped !== undefined) {
        rows.push(["Outliers filtered", String(model.outliers_dropped)]);
      }
      for (const [label, value] of rows) {
        dl.appendChild(el("dt", label));
        dl.appendChild(el("dd", value));
      }
      details.appendChild(dl);
      details.appendChild(el("p", "k measures how fast outdoor heat enters, c measures AC cooling per kW, and g captures steady internal heat.", "model-note"));
      card.appendChild(details);
    }

    return card;
  }

  _buildComfortKpi(detail) {
    const card = el("div", null, "card kpi-card tabular");
    const top = el("div", null, "kpi-top");
    top.appendChild(el("span", "Time in comfort", "kpi-label"));
    if (detail.day_type && DAY_TYPE_LABELS[detail.day_type]) {
      top.appendChild(el("span", DAY_TYPE_LABELS[detail.day_type], "badge badge-muted"));
    }
    card.appendChild(top);

    const pct = detail.compliance_pct;
    if (pct !== null && pct !== undefined && !Number.isNaN(Number(pct))) {
      const clamped = Math.max(0, Math.min(100, Number(pct)));
      card.appendChild(el("div", clamped.toFixed(0) + "%", "kpi-value"));
      const track = el("div", null, "progress-track");
      const fill = el("div", null, "progress-fill");
      fill.style.width = clamped.toFixed(1) + "%";
      if (clamped < 60) fill.style.background = "var(--warning-color, #ed6c02)";
      track.appendChild(fill);
      card.appendChild(track);
      card.appendChild(el("p", "Share of monitored time inside the comfort band.", "kpi-sub"));
    } else {
      card.appendChild(el("div", "—", "kpi-value"));
      card.appendChild(el("p", "Comfort time tracks automatically as room readings accumulate.", "kpi-sub"));
    }

    return card;
  }

  _buildAccuracySection(detail) {
    const section = el("section", null, "card");
    const pairs = Array.isArray(detail.accuracy_pairs) ? detail.accuracy_pairs : [];

    const head = el("div", null, "section-head");
    const titleWrap = el("div");
    titleWrap.appendChild(el("h2", "Forecast accuracy history", "section-title"));
    titleWrap.appendChild(el(
      "p",
      pairs.length
        ? "Last " + pairs.length + " backtest runs, oldest first. Comparing predicted time to target against measured time."
        : "Predicted versus measured cooling time for recent runs.",
      "section-sub"
    ));
    head.appendChild(titleWrap);

    if (pairs.length) {
      head.appendChild(this._buildLegend());
    }
    section.appendChild(head);

    if (!pairs.length) {
      section.appendChild(this._buildEmptyAccuracyState(detail));
      return section;
    }

    section.appendChild(this._buildAccuracyChart(pairs));
    section.appendChild(this._buildRunsTable(pairs));
    return section;
  }

  _buildLegend() {
    const legend = el("div", null, "legend");
    const items = [
      { label: "Predicted", colour: "var(--primary-color, #03a9f4)", opacity: "0.45" },
      { label: "Measured (≤5 min err)", colour: "var(--success-color, #2e7d32)" },
      { label: "≤15 min err", colour: "var(--warning-color, #ed6c02)" },
      { label: ">15 min err", colour: "var(--error-color, #d32f2f)" },
    ];
    for (const item of items) {
      const span = el("span", null, "legend-item");
      const swatch = el("span", null, "legend-swatch");
      swatch.style.background = item.colour;
      if (item.opacity) swatch.style.opacity = item.opacity;
      span.appendChild(swatch);
      span.appendChild(document.createTextNode(item.label));
      legend.appendChild(span);
    }
    return legend;
  }

  _buildAccuracyChart(pairs) {
    const wrap = el("div", null, "chart-wrap");
    const count = pairs.length;
    const padLeft = 44;
    const padRight = 16;
    const padTop = 26;
    const padBottom = 30;
    const plotHeight = 160;
    const groupWidth = Math.max(38, Math.min(68, Math.floor(680 / Math.max(count, 1))));
    const plotWidth = Math.max(300, count * groupWidth);
    const width = padLeft + plotWidth + padRight;
    const height = padTop + plotHeight + padBottom;

    let maxVal = 10;
    for (const pair of pairs) {
      const p = Number(pair.predicted_min) || 0;
      const m = Number(pair.measured_min) || 0;
      if (p > maxVal) maxVal = p;
      if (m > maxVal) maxVal = m;
    }
    const niceMax = Math.ceil(maxVal / 10) * 10 || 10;

    const svg = svgEl("svg", {
      viewBox: "0 0 " + width + " " + height,
      role: "img",
      "aria-label": "Paired bar chart comparing predicted and measured minutes across " + count + " backtest runs.",
      class: "accuracy-svg",
    });

    // Horizontal gridlines & Y-axis ticks
    const ticks = 4;
    for (let i = 0; i <= ticks; i++) {
      const val = (niceMax * i) / ticks;
      const y = padTop + plotHeight - (val / niceMax) * plotHeight;
      svg.appendChild(svgEl("line", {
        x1: padLeft,
        x2: padLeft + plotWidth,
        y1: y.toFixed(1),
        y2: y.toFixed(1),
        stroke: "var(--divider-color, rgba(127, 127, 127, 0.24))",
        "stroke-width": i === 0 ? 1.2 : 1,
        "stroke-dasharray": i === 0 ? "" : "3 3",
      }));

      const label = svgEl("text", {
        x: padLeft - 8,
        y: (y + 4).toFixed(1),
        "text-anchor": "end",
        "font-size": 11,
        fill: "var(--secondary-text-color, #666666)",
      });
      label.textContent = Math.round(val) + "m";
      svg.appendChild(label);
    }

    const barGap = 4;
    const barWidth = Math.max(10, Math.min(20, Math.floor((groupWidth - 14) / 2)));

    pairs.forEach((pair, index) => {
      const pred = Math.max(0, Number(pair.predicted_min) || 0);
      const meas = Math.max(0, Number(pair.measured_min) || 0);
      const err = Number(pair.error_min) || 0;
      const tier = errorTier(Math.abs(err));

      const groupX = padLeft + index * groupWidth + (groupWidth - (barWidth * 2 + barGap)) / 2;
      const predH = Math.max(2, (pred / niceMax) * plotHeight);
      const measH = Math.max(2, (meas / niceMax) * plotHeight);
      const predY = padTop + plotHeight - predH;
      const measY = padTop + plotHeight - measH;

      const group = svgEl("g");
      const tip = svgEl("title");
      tip.textContent =
        "Run " + (index + 1) +
        ": predicted " + pred.toFixed(1) + " min, measured " + meas.toFixed(1) +
        " min (error " + fmtSigned(err, 1) + " min)";
      group.appendChild(tip);

      group.appendChild(svgEl("rect", {
        x: groupX.toFixed(1),
        y: predY.toFixed(1),
        width: barWidth,
        height: predH.toFixed(1),
        rx: 3,
        fill: "var(--primary-color, #03a9f4)",
        "fill-opacity": "0.45",
      }));

      group.appendChild(svgEl("rect", {
        x: (groupX + barWidth + barGap).toFixed(1),
        y: measY.toFixed(1),
        width: barWidth,
        height: measH.toFixed(1),
        rx: 3,
        fill: tier.colour,
      }));

      const deltaText = svgEl("text", {
        x: (groupX + barWidth + barGap / 2).toFixed(1),
        y: (Math.min(predY, measY) - 6).toFixed(1),
        "text-anchor": "middle",
        "font-size": 10,
        "font-weight": 600,
        fill: tier.colour,
      });
      deltaText.textContent = fmtSigned(err, 0) + "m";
      group.appendChild(deltaText);

      const xLabel = svgEl("text", {
        x: (groupX + barWidth + barGap / 2).toFixed(1),
        y: (padTop + plotHeight + 18).toFixed(1),
        "text-anchor": "middle",
        "font-size": 11,
        fill: "var(--secondary-text-color, #666666)",
      });
      xLabel.textContent = "#" + (index + 1);
      group.appendChild(xLabel);

      svg.appendChild(group);
    });

    wrap.appendChild(svg);
    return wrap;
  }

  _buildRunsTable(pairs) {
    const wrap = el("div", null, "table-wrap");
    const table = el("table", null, "tabular");

    const thead = el("thead");
    const headRow = el("tr");
    for (const title of ["Run", "Predicted (min)", "Measured (min)", "Error (min)", "Accuracy"]) {
      const th = el("th", title);
      th.setAttribute("scope", "col");
      headRow.appendChild(th);
    }
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = el("tbody");
    pairs.forEach((pair, index) => {
      const err = Number(pair.error_min) || 0;
      const tier = errorTier(Math.abs(err));
      const row = el("tr");
      row.appendChild(el("td", "Run " + (index + 1)));
      row.appendChild(el("td", fmtNumber(pair.predicted_min, 1)));
      row.appendChild(el("td", fmtNumber(pair.measured_min, 1)));
      row.appendChild(el("td", fmtSigned(err, 1)));

      const accCell = el("td");
      accCell.appendChild(el("span", tier.label, "badge " + tier.badge));
      row.appendChild(accCell);

      tbody.appendChild(row);
    });

    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  _buildEmptyAccuracyState(detail) {
    const box = el("div", null, "empty-state");
    const samples = Number(detail.samples || 0);
    const status = detail.status;

    if (status === "learning") {
      box.appendChild(el("h3", "Learning this room's thermal behaviour"));
      box.appendChild(el(
        "p",
        "HVAC Horizon needs at least 3 hours of AC on and off time across 3 separate runs before it can fit a thermal model and backtest forecast accuracy."
      ));
      const progress = samples > 0
        ? "Progress so far: " + samples + " readings collected."
        : "Readings are recorded automatically every 5 minutes once room, outdoor, and power sensors report.";
      box.appendChild(el("p", progress));
    } else if (status === "no running power yet") {
      box.appendChild(el("h3", "Waiting for the first AC cooling run"));
      box.appendChild(el(
        "p",
        "The thermal model is ready, but HVAC Horizon has not yet measured the AC's running power. Forecasts and accuracy runs will appear automatically after the next cooling cycle."
      ));
      box.appendChild(el("p", "Progress so far: " + samples + " readings collected."));
    } else if (status === "no input") {
      box.appendChild(el("h3", "Waiting for temperature sensors"));
      box.appendChild(el(
        "p",
        "Check that the room temperature sensor, outdoor temperature sensor, and climate entity are online and reporting valid values."
      ));
    } else {
      box.appendChild(el("h3", "No backtest runs recorded yet"));
      box.appendChild(el(
        "p",
        "Accuracy comparisons appear automatically once enough complete cooling runs have been collected to compare predicted versus measured cooling times."
      ));
      box.appendChild(el("p", "Current history: " + samples + " samples recorded."));
    }

    return box;
  }
}

customElements.define("hvac-horizon-accuracy", HvacHorizonAccuracy);
