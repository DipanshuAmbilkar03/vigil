const $ = (id) => document.getElementById(id);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const HAZARDS = {
  ppe_missing_helmet: "Missing head protection",
  ppe_missing_vest: "Missing hi-vis vest",
  unauthorized_zone: "Restricted zone entry",
  pedestrian_vehicle_proximity: "Worker–vehicle proximity",
};

const SEVERITY_ORDER = { critical: 0, high: 1, medium: 2, low: 3 };
const SEVERITY_COLORS = {
  critical: "#ef4444",
  high: "#f97316",
  medium: "#eab308",
  low: "#22c55e",
};
const DETECTION_COLORS = {
  person: "#60a5fa",
  helmet: "#34d399",
  vest: "#fbbf24",
  negative: "#f87171",
  other: "#94a3b8",
};
const API_KEY_STORAGE = "vigil-api-key";
const REVIEWER_STORAGE = "vigil-reviewer";

const state = {
  health: null,
  stats: null,
  reports: [],
  reportDetail: null,
  view: "analyze",
  filters: { query: "", severity: "", hazard: "", needsReview: false },
  session: { frames: [], activeId: null, running: false, showAll: false, seq: 0, reviewed: false },
  policy: { query: "", loaded: false, token: 0, body: null },
};

const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
};

const append = (parent, ...children) => {
  for (const child of children) {
    if (child !== null && child !== undefined) parent.append(child);
  }
  return parent;
};

function clear(node) {
  node.replaceChildren();
}

/**
 * Render light inline markup from policy text without trusting it as HTML.
 * Only **bold** spans are interpreted; everything else stays a text node.
 */
function appendInlineMarkup(parent, text) {
  const value = String(text ?? "");
  const pattern = /\*\*([^*]+)\*\*/g;
  let cursor = 0;
  for (const match of value.matchAll(pattern)) {
    if (match.index > cursor) parent.append(value.slice(cursor, match.index));
    parent.append(el("strong", null, match[1]));
    cursor = match.index + match[0].length;
  }
  if (cursor < value.length) parent.append(value.slice(cursor));
  return parent;
}

function plural(count, singular, pluralForm = `${singular}s`) {
  return `${count} ${count === 1 ? singular : pluralForm}`;
}

function formatTimestamp(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

function formatShortDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleDateString([], { month: "short", day: "numeric" });
}

function prettyModel(model) {
  if (!model) return "unknown model";
  if (model === "fake-policy-responder") return "offline policy responder";
  return model;
}

function percent(value) {
  return `${Math.round((Number(value) || 0) * 100)}%`;
}

function downloadFile(filename, contents, type) {
  const blob = new Blob([contents], { type });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function dateSlug() {
  return new Date().toISOString().slice(0, 10);
}

let toastTimer = null;

function toast(message, isError = false) {
  const node = $("toast");
  node.textContent = message;
  node.classList.toggle("error", isError);
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    node.hidden = true;
  }, 4200);
}

/* -------------------------------------------------------------------------- */
/* API                                                                        */
/* -------------------------------------------------------------------------- */

function apiKey() {
  const field = $("api-key");
  return (field?.value || sessionStorage.getItem(API_KEY_STORAGE) || "").trim();
}

function authHeaders() {
  const key = apiKey();
  return key ? { Authorization: `Bearer ${key}` } : {};
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("Accept", "application/json");
  for (const [name, value] of Object.entries(authHeaders())) headers.set(name, value);
  if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(path, { ...options, headers });
  const text = await response.text();
  let body = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }

  if (!response.ok) {
    if (response.status === 401) {
      const details = document.querySelector(".api-menu");
      if (details) details.open = true;
      throw new Error("This deployment requires an API key. Open “API key” in the header.");
    }
    const detail = body && typeof body === "object" ? body.detail : null;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? "The request was not valid."
          : `Request failed (${response.status})`;
    throw new Error(message);
  }

  return body;
}

/* -------------------------------------------------------------------------- */
/* Health and runtime status                                                   */
/* -------------------------------------------------------------------------- */

function statusRow(label, value, className = "") {
  const row = el("div", "status-row");
  const dt = el("dt", null, label);
  const dd = el("dd", className, value);
  row.append(dt, dd);
  return row;
}

function modeLabelText(health) {
  const offline = (health.llm_backend || "unknown") === "fake";
  if (offline) {
    return window.matchMedia("(max-width: 600px)").matches ? "Offline" : "Offline responder";
  }
  const backend = health.llm_backend || "unknown";
  const model = health.llm_model || "";
  return window.matchMedia("(max-width: 600px)").matches ? backend : `${backend} · ${model}`;
}

function renderHealth(health) {
  const backend = health.llm_backend || "unknown";
  const offline = backend === "fake";
  const model = health.llm_model || "";
  const modeLabel = $("mode-label");
  const modePill = $("mode-pill");

  modePill.classList.toggle("hosted", !offline);
  modePill.classList.remove("error");
  modeLabel.textContent = modeLabelText(health);
  modePill.title = offline
    ? "Deterministic policy responder — no external LLM calls"
    : `Hosted model: ${backend} · ${model}`;

  $("policy-chunks").textContent = String(health.chunks ?? "—");
  $("app-version").textContent = health.version ? `Vigil v${health.version}` : "Vigil";

  const databaseBackend = health.database_backend || "sqlite";
  const databaseLabel =
    databaseBackend === "sqlite" ? "SQLite file" : databaseBackend === "postgresql" ? "PostgreSQL" : databaseBackend;
  const vectorLabel =
    health.vector_backend === "pgvector" ? "PostgreSQL + pgvector" : "Local JSON index";

  $("help-db").textContent = databaseLabel;
  $("help-db-path").textContent = health.database_location || "vigil.db";
  $("help-vector").textContent = vectorLabel;
  $("help-vector-path").textContent = health.vector_location || "data/vector_store.json";
  $("help-policies").textContent = health.policies_location || "data/policies";

  // Sidebar runtime summary.
  $("sidebar-mode").textContent = offline ? "Offline" : backend;
  $("sidebar-dot").classList.toggle("hosted", !offline);
  $("sidebar-dot").classList.remove("error");
  $("sidebar-db").textContent = databaseBackend === "sqlite" ? "SQLite" : "Postgres";
  $("sidebar-vector").textContent = health.vector_backend === "pgvector" ? "pgvector" : "JSON index";

  // Bottom status bar.
  $("status-api").classList.remove("is-error");
  $("status-db").textContent = databaseBackend === "sqlite" ? "SQLite" : "PostgreSQL";
  $("status-vector").textContent = health.vector_backend === "pgvector" ? "pgvector" : "JSON index";
  $("status-detector").textContent = health.vision
    ? health.detector_model || "Detector ready"
    : "No detector";
  $("status-detector").title = health.vision ? "Local detector ready" : "Vision extras are not installed";
  $("status-mode").textContent = offline ? "Offline" : "Hosted LLM";
  $("status-version").textContent = health.version ? `v${health.version}` : "Vigil";

  const statusBody = $("status-body");
  clear(statusBody);
  const grid = el("dl", "status-grid");
  append(
    grid,
    statusRow("Reasoning", offline ? "Offline policy responder" : `${backend} · ${model}`, offline ? "off" : "good"),
    statusRow("External model calls", offline ? "None" : "Enabled", offline ? "off" : "good"),
    statusRow(
      "Embeddings",
      health.embedding_backend === "hash"
        ? "hash (local)"
        : `${health.embedding_backend} · ${health.embedding_model || ""}`,
    ),
    statusRow("Incident database", `${databaseLabel} · ${health.database_location || "vigil.db"}`),
    statusRow("Policy index", `${vectorLabel} · ${health.vector_location || "data/vector_store.json"}`),
    statusRow("Policy files", health.policies_location || "data/policies"),
    statusRow("Policy clauses", String(health.chunks ?? "—")),
    statusRow(
      "Detector",
      health.vision ? `${health.detector_model || "YOLO"} · ready` : "not installed",
      health.vision ? "good" : "",
    ),
    statusRow("Orchestration", health.langgraph ? "LangGraph" : "sequential runner"),
    statusRow("Environment", health.env || "—"),
    statusRow("Version", health.version || "—"),
  );
  statusBody.append(grid);

  const foot = $("status-foot");
  if (foot) {
    clear(foot);
    if (offline) {
      foot.append(
        "Offline mode is a deterministic responder — it makes no external model requests. Set ",
        el("code", null, "VIGIL_LLM_BACKEND"),
        " to ",
        el("code", null, "openai"),
        " or ",
        el("code", null, "anthropic"),
        " to use a hosted model.",
      );
    } else {
      foot.append(
        `Hosted reasoning is enabled with ${backend} (${model}). Calls leave this process and are billed by the provider.`,
      );
    }
  }
}

async function loadHealth() {
  try {
    const health = await api("/health");
    state.health = health;
    renderHealth(health);
  } catch (error) {
    const modePill = $("mode-pill");
    modePill.classList.remove("hosted");
    modePill.classList.add("error");
    $("mode-label").textContent = "API unavailable";
    $("policy-chunks").textContent = "—";
    $("status-api").classList.add("is-error");
    $("status-mode").textContent = "Unavailable";
    $("sidebar-mode").textContent = "Unavailable";
    $("sidebar-dot").classList.add("error");
    for (const id of ["help-db", "help-db-path", "help-vector", "help-vector-path", "help-policies"]) {
      $(id).textContent = "unavailable";
    }
    console.error(error);
  }
}

/* -------------------------------------------------------------------------- */
/* Statistics and review badge                                                 */
/* -------------------------------------------------------------------------- */

function statCard(label, value, sub, className = "") {
  const card = el("div", `stat-card ${className}`.trim());
  card.append(el("div", "stat-label", label), el("div", "stat-value", value), el("div", "stat-sub", sub));
  return card;
}

function renderStats() {
  const stats = state.stats;
  const grid = $("stats-grid");
  if (!grid) return;

  if (!stats) {
    grid.replaceChildren(
      statCard("Reports", "—", "Waiting for the API"),
      statCard("Grounded", "—", "Citation verification"),
      statCard("Review queue", "—", "Human decisions"),
      statCard("High / critical", "—", "Severity mix"),
    );
    const status = $("status-reports");
    if (status) status.textContent = "— reports";
    return;
  }

  const bySeverity = stats.by_severity || {};
  const highCritical = (bySeverity.high || 0) + (bySeverity.critical || 0);
  const rate = Number(stats.grounded_rate || 0);
  grid.replaceChildren(
    statCard("Reports", String(stats.reports ?? 0), "All recorded incidents"),
    statCard("Grounded", percent(rate), `${stats.grounded ?? 0} with verified citations`, "good"),
    statCard(
      "Review queue",
      String(stats.needs_review ?? 0),
      stats.needs_review ? "Awaiting a human decision" : "Nothing waiting",
      stats.needs_review ? "warn" : "",
    ),
    statCard("High / critical", String(highCritical), "Raised severity incidents", "bad"),
  );

  const badge = $("review-badge");
  if (badge) {
    const pending = Number(stats.needs_review || 0);
    badge.textContent = String(pending);
    badge.hidden = pending === 0;
  }

  const reportsStatus = $("status-reports");
  if (reportsStatus) {
    reportsStatus.textContent = `${stats.reports ?? 0} reports`;
  }
}

async function loadStats() {
  try {
    state.stats = await api("/stats");
    renderStats();
  } catch (error) {
    renderStats();
    console.error(error);
  }
}

/* -------------------------------------------------------------------------- */
/* Navigation                                                                  */
/* -------------------------------------------------------------------------- */

const VIEWS = ["analyze", "reports", "policies", "system"];
const VIEW_TITLES = {
  analyze: "Vigil — Frame check",
  reports: "Vigil — Incidents",
  policies: "Vigil — Policy library",
  system: "Vigil — System",
};
const VIEW_LABELS = {
  analyze: "Frame check",
  reports: "Incidents",
  policies: "Policy library",
  system: "System",
};

function readView() {
  const raw = window.location.hash.replace(/^#/, "").split("?")[0];
  return VIEWS.includes(raw) ? raw : "analyze";
}

function setSidebar(open) {
  document.body.classList.toggle("sidebar-open", open);
  const toggle = $("menu-toggle");
  if (toggle) toggle.setAttribute("aria-expanded", String(open));
  const backdrop = $("sidebar-backdrop");
  if (backdrop) backdrop.hidden = !open;
}

function updateSteps() {
  const frames = state.session.frames;
  const done = framesWithResults();
  const hasFrames = frames.length > 0;
  const mark = (id, current, complete) => {
    const node = $(id);
    if (!node) return;
    node.classList.toggle("is-current", Boolean(current));
    node.classList.toggle("is-done", Boolean(complete));
  };
  mark("step-upload", !hasFrames, hasFrames);
  mark("step-review", hasFrames && done.length === 0, done.length > 0);
  mark("step-followup", done.length > 0 && !state.session.reviewed, state.session.reviewed);
}

function showView(view) {
  state.view = view;
  for (const name of VIEWS) {
    const section = $(`view-${name}`);
    if (section) section.hidden = name !== view;
  }
  for (const tab of $$(".nav-item[data-view]")) {
    const active = tab.dataset.view === view;
    tab.classList.toggle("active", active);
    if (active) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  $("topbar-view").textContent = VIEW_LABELS[view] || VIEW_LABELS.analyze;
  document.title = VIEW_TITLES[view] || VIEW_TITLES.analyze;
  setSidebar(false);
  updateSteps();
  window.scrollTo({ top: 0, behavior: "auto" });

  if (view === "reports") {
    if (!state.reports.length && !state.stats) {
      $("report-list").replaceChildren(logEmpty("Loading the incident log…"));
    }
    loadReports();
  }
  if (view === "policies") {
    ensurePolicySearch();
  }
}

function navigate(view) {
  if (window.location.hash === `#${view}`) {
    showView(view);
  } else {
    window.location.hash = view;
  }
}

/* -------------------------------------------------------------------------- */
/* Analyze: frame session                                                      */
/* -------------------------------------------------------------------------- */

function framesWithResults() {
  return state.session.frames.filter((frame) => frame.status === "done" && frame.result);
}

function activeFrame() {
  return state.session.frames.find((frame) => frame.id === state.session.activeId) || null;
}

function setStatus(text, isError = false) {
  const node = $("status");
  node.textContent = text;
  node.classList.toggle("error", Boolean(isError));
}

function clearOverlay() {
  const canvas = $("overlay");
  canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
}

function renderSessionStatus() {
  const frames = state.session.frames;
  const active = activeFrame();
  if (!frames.length) {
    setStatus("");
    return;
  }

  const done = frames.filter((frame) => frame.status === "done");
  const failed = frames.filter((frame) => frame.status === "error");
  const running = frames.find((frame) => frame.status === "running");
  const queued = frames.filter((frame) => frame.status === "queued");

  if (active?.status === "error") {
    setStatus(active.error || "Analysis failed.", true);
    return;
  }

  if (running) {
    const index = frames.indexOf(running) + 1;
    setStatus(`Analyzing frame ${index} of ${frames.length} · ${running.name}`);
    return;
  }

  if (queued.length) {
    setStatus(`${plural(queued.length, "frame")} queued`);
    return;
  }

  const reports = done.reduce((total, frame) => total + (frame.result?.reports?.length || 0), 0);
  const elapsed = done.reduce((total, frame) => total + (frame.ms || 0), 0);
  const base = `${plural(done.length, "frame")} analyzed · ${plural(reports, "report")} · ${elapsed} ms`;
  if (failed.length) {
    setStatus(`${base} · ${failed.length} failed`, true);
  } else {
    setStatus(base);
  }
}

function labelColor(label) {
  if (label.startsWith("no-") || label.includes("violation")) return DETECTION_COLORS.negative;
  return DETECTION_COLORS[label] || DETECTION_COLORS.other;
}

function placeLabel(placed, x, top, width, height, bounds) {
  const clashes = (y) =>
    placed.some(
      (rect) => x < rect.x + rect.width && x + width > rect.x && y < rect.y + rect.height && y + height > rect.y,
    );

  let y = top;
  let guard = 0;
  while (clashes(y) && guard < 12) {
    y += height + 2;
    guard += 1;
  }
  y = Math.max(0, Math.min(y, bounds.height - height));
  placed.push({ x, y, width, height });
  return y;
}

function drawBoxes() {
  const frame = activeFrame();
  const result = frame?.result;
  const wrap = $("preview-wrap");
  if (!result || !$("preview").naturalWidth || wrap.hidden) return;

  const preview = $("preview");
  const overlay = $("overlay");
  const rect = preview.getBoundingClientRect();
  if (!rect.width) return;

  const dpr = window.devicePixelRatio || 1;
  overlay.width = Math.round(rect.width * dpr);
  overlay.height = Math.round(rect.height * dpr);

  const ctx = overlay.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, rect.width, rect.height);

  const area = (detection) =>
    (detection.bbox[2] - detection.bbox[0]) * (detection.bbox[3] - detection.bbox[1]);
  const ordered = [...result.detections].sort((a, b) => area(b) - area(a));

  for (const detection of ordered) {
    const [x1, y1, x2, y2] = detection.bbox;
    const x = x1 * rect.width;
    const y = y1 * rect.height;
    const w = (x2 - x1) * rect.width;
    const h = (y2 - y1) * rect.height;
    const color = labelColor(detection.label);
    const dashed = detection.label.startsWith("no-");

    ctx.strokeStyle = color;
    ctx.lineWidth = dashed ? 1.5 : 2;
    ctx.setLineDash(dashed ? [5, 4] : []);
    ctx.strokeRect(x, y, w, h);
    ctx.setLineDash([]);
  }

  const placed = [];
  ctx.font = "600 11px ui-monospace, Menlo, monospace";
  for (const detection of ordered) {
    const color = labelColor(detection.label);
    const text = `${detection.label} ${Math.round(detection.confidence * 100)}%`;
    const width = ctx.measureText(text).width + 10;
    const height = 16;
    const x = Math.min(detection.bbox[0] * rect.width, rect.width - width);
    const boxTop = detection.bbox[1] * rect.height;
    const top = placeLabel(
      placed,
      x,
      boxTop > height + 1 ? boxTop - height - 1 : boxTop + 1,
      width,
      height,
      rect,
    );

    ctx.globalAlpha = 0.92;
    ctx.fillStyle = color;
    ctx.fillRect(x, top, width, height);
    ctx.globalAlpha = 1;
    ctx.fillStyle = "#0b0d10";
    ctx.fillText(text, x + 5, top + 12);
  }
}

function renderDetectionSummary(detections) {
  const node = $("detection-summary");
  if (!detections.length) {
    node.hidden = true;
    return;
  }

  const counts = { person: 0, helmet: 0, vest: 0, negative: 0, other: 0 };
  for (const detection of detections) {
    if (detection.label in counts) counts[detection.label] += 1;
    else if (detection.label.startsWith("no-")) counts.negative += 1;
    else counts.other += 1;
  }

  node.replaceChildren();
  const entries = [
    ["person", "person", DETECTION_COLORS.person],
    ["helmet", "helmet", DETECTION_COLORS.helmet],
    ["vest", "vest", DETECTION_COLORS.vest],
    ["negative", "negative PPE", DETECTION_COLORS.negative],
    ["other", "other", DETECTION_COLORS.other],
  ];
  for (const [key, label, color] of entries) {
    if (!counts[key]) continue;
    const chip = el("span", "det-chip");
    const dot = el("i");
    dot.style.setProperty("--dot", color);
    chip.append(dot, el("span", null, `${counts[key]} ${label}`));
    node.append(chip);
  }
  node.hidden = false;
}

function renderActiveFrame() {
  const frame = activeFrame();
  const preview = $("preview");
  const wrap = $("preview-wrap");
  const drop = $("drop");
  const frameMeta = $("frame-meta");
  const detections = $("detections");

  if (!frame) {
    wrap.hidden = true;
    drop.hidden = false;
    preview.removeAttribute("src");
    frameMeta.textContent = "";
    detections.textContent = "";
    $("detection-summary").hidden = true;
    clearOverlay();
    return;
  }

  drop.hidden = true;
  wrap.hidden = false;

  if (preview.getAttribute("src") !== frame.url) {
    preview.src = frame.url;
    preview.alt = frame.name;
    preview.decode?.().then(drawBoxes).catch(() => {});
  }

  const result = frame.result;
  frameMeta.textContent = result
    ? `${frame.name} · ${result.frame.width}×${result.frame.height}`
    : frame.name;

  if (!result) {
    detections.textContent =
      frame.status === "error" ? "analysis failed" : frame.status === "running" ? "analyzing…" : "queued";
    $("detection-summary").hidden = true;
    clearOverlay();
    return;
  }

  detections.textContent = `${plural(result.detections.length, "detection")} · ${plural(
    result.events.length,
    "rule event",
  )} · ${frame.ms} ms`;
  renderDetectionSummary(result.detections);
  drawBoxes();
}

function renderQueue() {
  const queue = $("queue");
  const frames = state.session.frames;
  queue.hidden = frames.length < 2;
  queue.replaceChildren();

  for (const frame of frames) {
    const button = el("button", `thumb ${frame.status}${frame.id === state.session.activeId ? " active" : ""}`);
    button.type = "button";
    button.title = `${frame.name} — ${frame.status}`;
    button.setAttribute("aria-label", `Show ${frame.name}`);
    button.setAttribute("aria-pressed", frame.id === state.session.activeId ? "true" : "false");
    const image = el("img");
    image.src = frame.url;
    image.alt = "";
    const stateDot = el("span", "thumb-state");
    const label = el("span", "thumb-label", frame.name);
    button.append(image, stateDot, label);
    button.addEventListener("click", () => {
      state.session.activeId = frame.id;
      state.session.showAll = false;
      refreshAnalyze();
    });
    queue.append(button);
  }

  $("clear-session").hidden = frames.length === 0;
}

function severitySummary(reports) {
  const counts = {};
  for (const report of reports) {
    counts[report.severity] = (counts[report.severity] || 0) + 1;
  }
  return counts;
}

function renderSeverityStrip(reports) {
  const strip = $("session-severity");
  strip.replaceChildren();
  const counts = severitySummary(reports);
  const ordered = ["critical", "high", "medium", "low"];
  for (const severity of ordered) {
    if (!counts[severity]) continue;
    const chip = el("span", "sev-count");
    const dot = el("i");
    dot.style.setProperty("--sev", SEVERITY_COLORS[severity]);
    chip.append(dot, el("span", null, `${counts[severity]} ${severity}`));
    strip.append(chip);
  }
  strip.hidden = reports.length === 0;
}

function scopedReports() {
  const frames = framesWithResults();
  const active = activeFrame();
  const selected =
    state.session.showAll || !active ? frames : frames.filter((frame) => frame.id === active.id);
  return selected.flatMap((frame) =>
    (frame.result?.reports || []).map((report) => ({ report, frame })),
  );
}

function renderSessionReports() {
  const container = $("reports");
  const frames = state.session.frames;
  const done = framesWithResults();
  const scoped = scopedReports();
  const reports = scoped.map((item) => item.report);
  const summary = $("summary");
  const scopeToggle = $("scope-toggle");
  const exportButton = $("export-session");

  scopeToggle.hidden = frames.length < 2;
  scopeToggle.textContent = state.session.showAll ? "Show current frame" : "Show all frames";
  scopeToggle.classList.toggle("active", state.session.showAll);
  exportButton.disabled = done.length === 0;

  summary.textContent = frames.length
    ? `${plural(reports.length, "report")} · ${done.length}/${frames.length} frames`
    : "";

  renderSeverityStrip(reports);
  container.replaceChildren();

  if (!frames.length) {
    const empty = el("div", "empty-state");
    const icon = el("div", "empty-icon");
    icon.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M7 3h7l4 4v14H7z" stroke-linejoin="round"/><path d="M14 3v4h4M10 12h5M10 16h5" stroke-linecap="round"/></svg>';
    append(
      empty,
      icon,
      el("p", null, "Analyze a frame to generate cited incident reports."),
      el("p", "muted", "Detections, rule events, policy citations, and verification appear here."),
    );
    container.append(empty);
    return;
  }

  if (!scoped.length) {
    const active = activeFrame();
    let message = "No hazards found in this frame.";
    let detail = "The frame was analyzed and every applicable rule passed.";
    if (!done.length) {
      message = "Analyzing the frame…";
      detail = "YOLO is detecting objects, then the policy agent assesses each rule event.";
    } else if (active?.status === "error") {
      message = "This frame could not be analyzed.";
      detail = active.error || "Try another image.";
    } else if (frames.length > 1) {
      message = "No reports for the current frame.";
      detail = "Use “Show all frames” to see reports from the rest of the session.";
    }
    container.append(append(el("div", "empty-state"), el("p", null, message), el("p", "muted", detail)));
    return;
  }

  const sorted = [...reports].sort(
    (a, b) => (SEVERITY_ORDER[a.severity] ?? 9) - (SEVERITY_ORDER[b.severity] ?? 9),
  );
  for (const report of sorted) container.append(reportCard(report));
}

function reportCard(report) {
  const card = el("article", `report sev-${report.severity}`);
  const top = el("div", "report-top");
  top.append(
    el("span", `chip ${report.severity}`, report.severity),
    el("h3", null, report.hazard_label || HAZARDS[report.hazard] || report.hazard),
  );
  if (report.grounded) top.append(el("span", "badge grounded", "grounded"));
  if (report.needs_human_review) top.append(el("span", "badge review", "needs review"));

  const meta = el("div", "meta-row");
  meta.append(
    el("span", null, report.frame_ref),
    el("span", null, `conf ${percent(report.confidence)}`),
    el("span", null, `${report.latency_ms} ms`),
    el("span", null, prettyModel(report.model)),
  );

  card.append(top, el("p", "summary", report.summary), meta);

  if (report.rationale) {
    const why = el("details", "why");
    why.append(el("summary", null, "Why this severity"), el("p", null, report.rationale));
    card.append(why);
  }

  if (report.required_actions?.length) {
    const actions = el("ul", "actions");
    for (const action of report.required_actions) actions.append(el("li", null, action));
    card.append(actions);
  }

  const cites = el("div", "cites");
  if (report.citations?.length) {
    for (const citation of report.citations) {
      const details = el("details", "cite");
      const summary = el("summary");
      summary.append(
        el("code", null, citation.clause_id),
        el("span", null, citation.title || citation.source || "policy clause"),
      );
      details.append(summary);
      if (citation.quote) {
        details.append(el("blockquote", null, `“${citation.quote}”`));
      }
      cites.append(details);
    }
  } else {
    cites.append(el("span", "muted", "No verified citations returned."));
  }
  card.append(cites);

  const foot = el("div", "report-foot");
  const open = el("button", "report-link", "Open in incident log →");
  open.type = "button";
  open.addEventListener("click", () => {
    navigate("reports");
    openReport(report.event_id);
  });
  foot.append(open);
  card.append(foot);
  return card;
}

function refreshAnalyze() {
  renderQueue();
  renderActiveFrame();
  renderSessionReports();
  renderSessionStatus();
  updateSteps();
}

function addFiles(fileList) {
  const files = [...fileList];
  const accepted = files.filter(
    (file) => file.type.startsWith("image/") || /\.(jpe?g|png|webp)$/i.test(file.name),
  );
  const rejected = files.length - accepted.length;
  if (rejected) toast(`${plural(rejected, "file was", "files were")} not an image.`, true);
  if (!accepted.length) {
    if (!files.length) return;
    setStatus("Choose JPEG, PNG, or WebP images.", true);
    return;
  }

  for (const file of accepted) {
    const frame = {
      id: `frame-${++state.session.seq}`,
      name: file.name || `frame-${state.session.seq}.jpg`,
      file,
      url: URL.createObjectURL(file),
      status: "queued",
      result: null,
      error: null,
      ms: 0,
      controller: null,
    };
    state.session.frames.push(frame);
    if (!state.session.activeId) state.session.activeId = frame.id;
  }

  state.session.showAll = false;
  $("drop").hidden = true;
  refreshAnalyze();
  runQueue();
}

async function analyzeFrame(frame) {
  frame.status = "running";
  frame.controller = new AbortController();
  refreshAnalyze();

  const form = new FormData();
  form.append("file", frame.file, frame.name);
  const started = performance.now();
  try {
    const body = await api("/analyze/image", {
      method: "POST",
      body: form,
      signal: frame.controller.signal,
    });
    if (!state.session.frames.includes(frame)) return;
    frame.result = body;
    frame.ms = Math.round(performance.now() - started);
    frame.status = "done";
  } catch (error) {
    if (error.name === "AbortError") return;
    if (!state.session.frames.includes(frame)) return;
    frame.error = error.message || String(error);
    frame.status = "error";
  } finally {
    frame.controller = null;
    if (state.session.frames.includes(frame)) {
      refreshAnalyze();
      loadStats();
    }
  }
}

async function runQueue() {
  if (state.session.running) return;
  state.session.running = true;
  try {
    while (true) {
      const frame = state.session.frames.find((item) => item.status === "queued");
      if (!frame) break;
      await analyzeFrame(frame);
    }
  } finally {
    state.session.running = false;
    renderSessionStatus();
  }
}

async function loadSample() {
  const button = $("sample");
  button.disabled = true;
  setStatus("Loading the sample frame…");
  try {
    const response = await fetch("site-two-workers.jpg", { cache: "no-store" });
    if (!response.ok) throw new Error(`sample frame unavailable (${response.status})`);
    const blob = await response.blob();
    addFiles([new File([blob], "site-two-workers.jpg", { type: blob.type || "image/jpeg" })]);
  } catch (error) {
    setStatus(error.message || "Could not load the sample frame.", true);
  } finally {
    button.disabled = false;
  }
}

function clearSession() {
  for (const frame of state.session.frames) {
    frame.controller?.abort();
    URL.revokeObjectURL(frame.url);
  }
  state.session.frames = [];
  state.session.activeId = null;
  state.session.showAll = false;
  state.session.running = false;
  state.session.reviewed = false;
  $("drop").hidden = false;
  $("file").value = "";
  $("scope-toggle").hidden = true;
  refreshAnalyze();
  renderSessionReports();
}

/* -------------------------------------------------------------------------- */
/* Analyze: exports                                                            */
/* -------------------------------------------------------------------------- */

function reportMarkdown(report) {
  const lines = [
    `### ${report.hazard_label} — ${report.severity.toUpperCase()}`,
    "",
    `- Frame: \`${report.frame_ref}\``,
    `- Captured: ${formatTimestamp(report.captured_at)}`,
    `- Confidence: ${percent(report.confidence)}`,
    `- Grounded: ${report.grounded ? "yes" : "no"}`,
    `- Needs review: ${report.needs_human_review ? "yes" : "no"}`,
    `- Event: \`${report.event_id}\``,
    "",
    report.summary,
    "",
    "**Rationale**",
    "",
    report.rationale,
  ];

  if (report.required_actions?.length) {
    lines.push("", "**Required actions**", "");
    for (const action of report.required_actions) lines.push(`- ${action}`);
  }

  if (report.citations?.length) {
    lines.push("", "**Policy basis**", "");
    for (const citation of report.citations) {
      const quote = citation.quote ? ` — “${citation.quote}”` : "";
      lines.push(`- \`${citation.clause_id}\` ${citation.title}${quote}`);
    }
  }
  return lines.join("\n");
}

function sessionMarkdown() {
  const frames = framesWithResults();
  const lines = [
    "# Vigil analysis session",
    "",
    `Generated: ${formatTimestamp(new Date().toISOString())}`,
    `Frames: ${frames.length}`,
    "",
  ];
  for (const frame of frames) {
    const result = frame.result;
    lines.push(
      `## ${frame.name}`,
      "",
      `- Dimensions: ${result.frame.width}×${result.frame.height}`,
      `- Detections: ${result.detections.length}`,
      `- Rule events: ${result.events.length}`,
      `- End-to-end: ${frame.ms} ms`,
      "",
    );
    const reports = [...(result.reports || [])].sort(
      (a, b) => (SEVERITY_ORDER[a.severity] ?? 9) - (SEVERITY_ORDER[b.severity] ?? 9),
    );
    if (!reports.length) {
      lines.push("No hazards found.", "");
      continue;
    }
    for (const report of reports) lines.push(reportMarkdown(report), "");
  }
  return lines.join("\n");
}

/* -------------------------------------------------------------------------- */
/* Incident log                                                               */
/* -------------------------------------------------------------------------- */

function logEmpty(message) {
  return append(el("div", "log-empty"), el("p", null, message));
}

function matchesFilters(report) {
  const { query, severity, hazard, needsReview } = state.filters;
  if (severity && report.severity !== severity) return false;
  if (hazard && report.hazard !== hazard) return false;
  if (needsReview && !report.needs_human_review) return false;
  if (!query) return true;

  const haystack = [
    report.hazard_label,
    report.hazard,
    report.summary,
    report.rationale,
    report.frame_ref,
    report.camera_id,
    report.event_id,
    ...(report.citations || []).flatMap((citation) => [citation.clause_id, citation.title, citation.quote]),
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return haystack.includes(query);
}

function filteredReports() {
  return state.reports.filter(matchesFilters);
}

function renderReportList() {
  const list = $("report-list");
  const filtered = filteredReports();
  $("log-count").textContent = state.reports.length
    ? `${filtered.length} of ${state.reports.length} reports`
    : "";

  if (!filtered.length) {
    list.replaceChildren(
      logEmpty(
        state.reports.length
          ? "No reports match these filters."
          : "No reports yet. Analyze a frame to create the first audit entry.",
      ),
    );
    return;
  }

  list.replaceChildren();
  for (const report of filtered) {
    const row = el(
      "article",
      "log-row",
    );
    row.tabIndex = 0;
    row.setAttribute("role", "button");
    row.setAttribute("aria-label", `Open ${report.hazard_label} report`);

    const severity = el("div", "log-sev");
    severity.append(el("span", `chip ${report.severity}`, report.severity));

    const main = el("div", "log-main");
    const meta = el("div", "log-meta");
    meta.append(
      el("span", null, report.frame_ref),
      el("span", null, formatShortDate(report.captured_at)),
    );
    const citation = report.citations?.[0];
    if (citation) meta.append(el("span", null, citation.clause_id));
    main.append(el("h3", null, report.hazard_label), el("p", null, report.summary), meta);

    const confidence = el("div", "log-conf");
    const bar = el("div", "conf-bar");
    const fill = el("i");
    fill.style.width = `${Math.round((report.confidence || 0) * 100)}%`;
    bar.append(fill);
    confidence.append(bar, el("span", null, percent(report.confidence)));

    const badges = el("div", "log-badges");
    if (report.grounded) badges.append(el("span", "badge grounded", "grounded"));
    if (report.needs_human_review) badges.append(el("span", "badge review", "review"));
    else badges.append(el("span", "badge", "logged"));

    const open = () => openReport(report.event_id);
    row.addEventListener("click", open);
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });

    row.append(severity, main, confidence, badges, el("span", "log-chevron", "›"));
    list.append(row);
  }
}

async function loadReports() {
  try {
    const [reports, stats] = await Promise.all([
      api("/reports?limit=200"),
      api("/stats"),
    ]);
    state.reports = reports;
    state.stats = stats;
    renderStats();
    renderReportList();
  } catch (error) {
    $("log-count").textContent = "";
    $("report-list").replaceChildren(logEmpty(error.message || "Could not load the incident log."));
  }
}

function buildDetailMeta(report) {
  const grid = el("dl", "detail-meta");
  const entries = [
    ["Frame", report.frame_ref],
    ["Camera", report.camera_id],
    ["Captured", formatTimestamp(report.captured_at)],
    ["Confidence", percent(report.confidence)],
    ["Agent latency", `${report.latency_ms} ms`],
    ["Reasoning", prettyModel(report.model)],
    ["Attempts", String(report.attempts)],
    ["Event ID", report.event_id],
  ];
  for (const [label, value] of entries) {
    const cell = el("div");
    cell.append(el("dt", null, label), el("dd", null, value));
    grid.append(cell);
  }
  return grid;
}

function buildCitations(report) {
  const section = el("section", "detail-section");
  section.append(el("h3", null, "Policy basis"));
  if (!report.citations?.length) {
    section.append(el("p", "muted", "No verified citations returned for this report."));
    return section;
  }
  for (const citation of report.citations) {
    const block = el("div", "citation-block");
    const head = el("div", "citation-head");
    head.append(
      el("code", null, citation.clause_id),
      el("span", "citation-title", citation.title || citation.source || "policy clause"),
    );
    block.append(head);
    if (citation.quote) block.append(el("blockquote", null, `“${citation.quote}”`));
    section.append(block);
  }
  return section;
}

function buildReviewShell(report, reviews) {
  const shell = el("section", "review-shell");
  shell.append(el("h3", null, "Human review"));

  if (reviews.length) {
    const history = el("div", "review-history");
    for (const review of reviews) {
      const row = el("div", "review-item");
      row.append(
        el("strong", null, review.decision),
        el("span", null, review.reviewer),
        el("span", "muted", formatTimestamp(review.created_at)),
      );
      if (review.note) row.append(el("span", "muted", `— ${review.note}`));
      history.append(row);
    }
    shell.append(history);
  } else {
    shell.append(el("p", "muted", "No review recorded yet."));
  }

  const form = el("form", "review-form");
  form.style.marginTop = "10px";

  const reviewer = el("input");
  reviewer.id = "reviewer";
  reviewer.name = "reviewer";
  reviewer.placeholder = "Reviewer name";
  reviewer.autocomplete = "name";
  reviewer.setAttribute("aria-label", "Reviewer name");
  reviewer.value = localStorage.getItem(REVIEWER_STORAGE) || "";

  const note = el("textarea");
  note.id = "review-note";
  note.name = "note";
  note.placeholder = "Optional note for the audit trail";
  note.setAttribute("aria-label", "Review note");
  note.rows = 2;

  const actions = el("div", "review-actions");
  const decisions = [
    ["approved", "Approve", "btn btn-sm btn-success", "Approved"],
    ["rejected", "Reject", "btn btn-sm btn-outline-danger", "Rejected"],
    ["escalated", "Escalate", "btn btn-sm btn-outline-warning", "Escalated"],
  ];
  const buttons = [];
  for (const [decision, label, className, pastTense] of decisions) {
    const button = el("button", className, label);
    button.type = "button";
    button.addEventListener("click", async () => {
      const name = reviewer.value.trim() || "console reviewer";
      localStorage.setItem(REVIEWER_STORAGE, name);
      const noteText = note.value.trim();
      for (const item of buttons) item.disabled = true;
      try {
        const params = new URLSearchParams({ decision, reviewer: name, note: noteText });
        await api(`/reports/${encodeURIComponent(report.event_id)}/review?${params}`, {
          method: "POST",
        });
        state.session.reviewed = true;
        updateSteps();
        toast(`${pastTense} ${report.hazard_label}.`);
        await loadReports();
        await openReport(report.event_id, { keepOpen: true });
      } catch (error) {
        toast(error.message || "Could not record the review.", true);
      } finally {
        for (const item of buttons) item.disabled = false;
      }
    });
    buttons.push(button);
    actions.append(button);
  }

  form.append(reviewer, note, actions);
  form.addEventListener("submit", (event) => event.preventDefault());
  shell.append(form);
  return shell;
}

function renderReportDetail(body) {
  const { report, reviews = [] } = body;
  const chips = $("detail-chips");
  chips.replaceChildren(
    el("span", `chip ${report.severity}`, report.severity),
    el("span", "badge", report.hazard_label),
  );
  if (report.grounded) chips.append(el("span", "badge grounded", "grounded"));
  if (report.needs_human_review) chips.append(el("span", "badge review", "needs review"));

  const container = $("detail-body");
  container.replaceChildren();
  $("detail-title").textContent = report.hazard_label;
  const title = el("h2", "detail-heading", report.hazard_label);
  append(
    container,
    title,
    el("p", "detail-summary", report.summary),
    buildDetailMeta(report),
  );

  const rationale = el("section", "detail-section");
  rationale.append(el("h3", null, "Why this severity"), el("p", null, report.rationale));
  container.append(rationale);

  if (report.required_actions?.length) {
    const actions = el("section", "detail-section");
    actions.append(el("h3", null, "Required actions"));
    const list = el("ul");
    for (const action of report.required_actions) list.append(el("li", null, action));
    actions.append(list);
    container.append(actions);
  }

  container.append(buildCitations(report));

  const verification = el("section", "detail-section");
  verification.append(el("h3", null, "Verification"));
  const issues = report.trace?.issues || [];
  verification.append(
    el(
      "p",
      null,
      report.grounded
        ? "Every citation resolved to a retrieved clause and its quote was found verbatim."
        : "This report is not fully grounded and is flagged for human review.",
    ),
  );
  if (issues.length) {
    const list = el("ul");
    for (const issue of issues) list.append(el("li", null, issue));
    verification.append(list);
  }
  container.append(verification);

  container.append(buildReviewShell(report, reviews));
}

async function openReport(eventId, { keepOpen = false } = {}) {
  const dialog = $("report-dialog");
  if (!dialog.open) dialog.showModal();
  if (!keepOpen) {
    $("detail-chips").replaceChildren();
    $("detail-body").replaceChildren(
      append(el("div", "empty-state"), el("p", null, "Loading report…")),
    );
  }
  try {
    const body = await api(`/reports/${encodeURIComponent(eventId)}`);
    state.reportDetail = body;
    renderReportDetail(body);
  } catch (error) {
    $("detail-body").replaceChildren(
      append(el("div", "empty-state"), el("p", null, error.message || "Could not load the report.")),
    );
  }
}

/* -------------------------------------------------------------------------- */
/* Policy library                                                             */
/* -------------------------------------------------------------------------- */

function policyEmpty(message, detail = "") {
  const node = el("div", "empty-state");
  node.append(el("p", null, message));
  if (detail) node.append(el("p", "muted", detail));
  return node;
}

function renderPolicyResults(body) {
  state.policy.body = body;
  const container = $("policy-results");
  const chunks = body.chunks || [];
  container.classList.toggle("hide-scores", !$("show-scores").checked);
  $("policy-meta").textContent = chunks.length
    ? `${plural(chunks.length, "clause")} · ${body.backend}`
    : body.backend || "";
  container.replaceChildren();

  if (!chunks.length) {
    container.append(policyEmpty("No clauses matched that query.", "Try a shorter phrase or a clause topic."));
    return;
  }

  for (const chunk of chunks) {
    const card = el("article", "clause-card");
    const head = el("div", "clause-head");
    head.append(
      el("code", null, chunk.clause_id),
      el("span", "clause-score", Number(chunk.score || 0).toFixed(4)),
    );
    card.append(head, el("h3", null, chunk.title || "Untitled clause"));
    const clause = el("p", "clause-text");
    appendInlineMarkup(clause, chunk.text);
    card.append(clause);

    const meta = el("div", "clause-meta");
    meta.append(el("span", null, chunk.source || "policy"));
    if (chunk.section_path) meta.append(el("span", null, chunk.section_path));
    if (chunk.bm25_score !== null && chunk.bm25_score !== undefined) {
      meta.append(el("span", "score-detail", `BM25 ${Number(chunk.bm25_score).toFixed(2)}`));
    }
    if (chunk.vector_score !== null && chunk.vector_score !== undefined) {
      meta.append(el("span", "score-detail", `vector ${Number(chunk.vector_score).toFixed(3)}`));
    }
    card.append(meta);
    container.append(card);
  }
}

async function runPolicySearch(query) {
  const trimmed = query.trim();
  if (!trimmed) {
    $("policy-results").replaceChildren(policyEmpty("Enter a policy topic to search."));
    return;
  }

  state.policy.query = trimmed;
  state.policy.loaded = true;
  const token = ++state.policy.token;
  $("policy-meta").textContent = "Searching…";
  $("policy-results").replaceChildren(policyEmpty("Searching the policy corpus…"));

  try {
    const body = await api(`/search?q=${encodeURIComponent(trimmed)}&k=8`);
    if (token !== state.policy.token) return;
    renderPolicyResults(body);
  } catch (error) {
    if (token !== state.policy.token) return;
    $("policy-meta").textContent = "";
    $("policy-results").replaceChildren(
      policyEmpty(error.message || "Search failed.", "Check the API and try again."),
    );
  }
}

function ensurePolicySearch() {
  if (state.policy.loaded) return;
  const input = $("policy-query");
  input.value = "head protection";
  runPolicySearch(input.value);
}

function setHint(node, message, kind = "") {
  node.textContent = message;
  node.classList.remove("ok", "error");
  if (kind) node.classList.add(kind);
}

async function ingestPolicies(event) {
  event.preventDefault();
  const input = $("policy-files");
  const files = [...input.files];
  const result = $("ingest-result");
  if (!files.length) {
    setHint(result, "Choose at least one policy document.", "error");
    return;
  }
  const replace = $("ingest-replace").checked;
  if (replace && !window.confirm("Replace the entire policy index with these documents?")) return;

  const form = new FormData();
  for (const file of files) form.append("files", file, file.name);
  form.append("replace", replace ? "true" : "false");

  const button = $("ingest-form").querySelector('button[type="submit"]');
  const original = button.textContent;
  button.disabled = true;
  button.textContent = "Ingesting…";
  setHint(result, "Uploading and indexing documents…");

  try {
    const body = await api("/ingest", { method: "POST", body: form });
    setHint(
      result,
      `${plural(body.files, "file")} · ${plural(body.chunks, "clause")} · ${body.backend}`,
      "ok",
    );
    toast(`Indexed ${plural(body.chunks, "policy clause")}.`);
    input.value = "";
    $("ingest-replace").checked = false;
    await loadHealth();
    if (state.policy.query) await runPolicySearch(state.policy.query);
  } catch (error) {
    setHint(result, error.message || "Ingestion failed.", "error");
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

/* -------------------------------------------------------------------------- */
/* Exports                                                                    */
/* -------------------------------------------------------------------------- */

function reportsMarkdown(reports) {
  const lines = [
    "# Vigil incident log",
    "",
    `Generated: ${formatTimestamp(new Date().toISOString())}`,
    `Reports: ${reports.length}`,
    "",
  ];
  if (!reports.length) lines.push("No reports matched the current filters.", "");
  for (const report of reports) lines.push(reportMarkdown(report), "");
  return lines.join("\n");
}

function exportLog(format) {
  const reports = filteredReports();
  if (!reports.length) {
    toast("No reports to export.", true);
    return;
  }
  if (format === "json") {
    downloadFile(
      `vigil-incidents-${dateSlug()}.json`,
      JSON.stringify(reports, null, 2),
      "application/json",
    );
  } else {
    downloadFile(
      `vigil-incidents-${dateSlug()}.md`,
      reportsMarkdown(reports),
      "text/markdown",
    );
  }
  toast(`Exported ${plural(reports.length, "report")}.`);
}

/* -------------------------------------------------------------------------- */
/* Theme                                                                      */
/* -------------------------------------------------------------------------- */

function currentTheme() {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function syncThemeButton() {
  const button = $("theme-toggle");
  const icon = $("theme-icon");
  if (!button) return;
  const dark = currentTheme() === "dark";
  if (icon) icon.setAttribute("href", dark ? "#i-sun" : "#i-moon");
  button.setAttribute("aria-label", dark ? "Switch to light mode" : "Switch to dark mode");
  button.title = dark ? "Switch to light mode" : "Switch to dark mode";
}

function setTheme(theme) {
  document.documentElement.dataset.theme = theme === "dark" ? "dark" : "light";
  try {
    localStorage.setItem("vigil-theme", currentTheme());
  } catch {
    /* Theme persistence is optional. */
  }
  syncThemeButton();
}

function toggleTheme() {
  setTheme(currentTheme() === "dark" ? "light" : "dark");
}

/* -------------------------------------------------------------------------- */
/* Command menu                                                               */
/* -------------------------------------------------------------------------- */

const COMMAND_ITEMS = [
  {
    label: "Frame check",
    hint: "Run a photo through the safety check",
    icon: "#i-camera",
    run: () => navigate("analyze"),
  },
  {
    label: "Incidents",
    hint: "Search the audit trail and review reports",
    icon: "#i-clipboard-list",
    run: () => navigate("reports"),
  },
  {
    label: "Policy library",
    hint: "Search the grounding corpus",
    icon: "#i-book",
    run: () => navigate("policies"),
  },
  {
    label: "System",
    hint: "Runtime, storage, and scope",
    icon: "#i-settings",
    run: () => navigate("system"),
  },
  {
    label: "Analyze the sample photo",
    hint: "Action — runs the bundled site frame",
    icon: "#i-photo",
    run: () => {
      navigate("analyze");
      loadSample();
    },
  },
  {
    label: "Refresh incidents",
    hint: "Action — reload the audit trail",
    icon: "#i-refresh",
    run: () => {
      navigate("reports");
      loadReports();
    },
  },
  {
    label: "Toggle appearance",
    hint: "Switch between light and dark",
    icon: "#i-moon",
    run: toggleTheme,
  },
  {
    label: "Runtime details",
    hint: "Backends, storage, and version",
    icon: "#i-activity",
    run: openStatus,
  },
  {
    label: "Open API documentation",
    hint: "Opens /docs in this tab",
    icon: "#i-external",
    run: () => window.location.assign("/docs"),
  },
];

const commandState = { items: COMMAND_ITEMS, active: 0 };

function commandMatches(query) {
  const value = query.trim().toLowerCase();
  if (!value) return COMMAND_ITEMS;
  return COMMAND_ITEMS.filter((item) =>
    `${item.label} ${item.hint}`.toLowerCase().includes(value),
  );
}

function renderCommandMenu() {
  const list = $("command-list");
  if (!list) return;
  list.replaceChildren();
  const items = commandState.items;
  if (!items.length) {
    list.append(el("p", "command-empty", "No commands match that search."));
    return;
  }
  commandState.active = Math.min(commandState.active, items.length - 1);
  items.forEach((item, index) => {
    const button = el("button", "command-item");
    button.type = "button";
    button.id = `command-item-${index}`;
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(index === commandState.active));
    const icon = el("span", "command-icon");
    icon.innerHTML = `<svg class="icon"><use href="${item.icon}"></use></svg>`;
    const copy = el("span", "command-copy");
    copy.append(el("strong", null, item.label), el("span", null, item.hint));
    button.append(icon, copy);
    button.classList.toggle("active", index === commandState.active);
    button.addEventListener("mouseenter", () => {
      commandState.active = index;
      updateCommandActive();
    });
    button.addEventListener("click", () => runCommand(index));
    list.append(button);
  });
  updateCommandActive();
}

function updateCommandActive() {
  const list = $("command-list");
  if (!list) return;
  for (const item of $$(".command-item", list)) {
    const active = Number(item.id.replace("command-item-", "")) === commandState.active;
    item.classList.toggle("active", active);
    item.setAttribute("aria-selected", String(active));
  }
  $("command-input")?.setAttribute("aria-activedescendant", `command-item-${commandState.active}`);
}

function openCommandMenu() {
  const dialog = $("command-dialog");
  if (!dialog || dialog.open) return;
  const input = $("command-input");
  if (input) input.value = "";
  commandState.items = COMMAND_ITEMS;
  commandState.active = 0;
  renderCommandMenu();
  dialog.showModal();
  input?.focus();
}

function closeCommandMenu() {
  const dialog = $("command-dialog");
  if (dialog?.open) dialog.close();
}

function runCommand(index) {
  const item = commandState.items[index];
  if (!item) return;
  closeCommandMenu();
  item.run();
}

function wireCommandMenu() {
  const trigger = $("command-trigger");
  const input = $("command-input");
  const dialog = $("command-dialog");
  trigger?.addEventListener("click", openCommandMenu);
  $("command-mobile")?.addEventListener("click", openCommandMenu);
  input?.addEventListener("input", () => {
    commandState.items = commandMatches(input.value);
    commandState.active = 0;
    renderCommandMenu();
  });
  input?.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      commandState.active = (commandState.active + 1) % Math.max(commandState.items.length, 1);
      updateCommandActive();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      commandState.active =
        (commandState.active - 1 + Math.max(commandState.items.length, 1)) %
        Math.max(commandState.items.length, 1);
      updateCommandActive();
    } else if (event.key === "Enter") {
      event.preventDefault();
      runCommand(commandState.active);
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeCommandMenu();
    }
  });
  dialog?.addEventListener("click", (event) => {
    if (event.target === dialog) closeCommandMenu();
  });
  document.addEventListener("keydown", (event) => {
    const key = event.key.toLowerCase();
    if ((event.metaKey || event.ctrlKey) && key === "k") {
      event.preventDefault();
      if (dialog?.open) closeCommandMenu();
      else openCommandMenu();
    }
  });
  const shortcut = $("command-kbd");
  if (shortcut) shortcut.textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘ K" : "Ctrl K";
}

/* -------------------------------------------------------------------------- */
/* Event wiring                                                               */
/* -------------------------------------------------------------------------- */

function wireNavigation() {
  for (const tab of $$(".nav-item[data-view]")) {
    tab.addEventListener("click", (event) => {
      event.preventDefault();
      navigate(tab.dataset.view);
    });
  }
  const menu = $("menu-toggle");
  const close = $("sidebar-close");
  const backdrop = $("sidebar-backdrop");
  menu?.addEventListener("click", () => setSidebar(!document.body.classList.contains("sidebar-open")));
  close?.addEventListener("click", () => setSidebar(false));
  backdrop?.addEventListener("click", () => setSidebar(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && document.body.classList.contains("sidebar-open")) {
      setSidebar(false);
    }
  });
  window.addEventListener("resize", () => {
    if (window.innerWidth > 900) setSidebar(false);
  });
  window.addEventListener("hashchange", () => showView(readView()));
}

function wireAnalyze() {
  const input = $("file");
  const drop = $("drop");
  const upload = $("upload");
  const replace = $("replace");
  const sample = $("sample");
  const preview = $("preview");
  const previewWrap = $("preview-wrap");

  const openPicker = () => input.click();
  upload.addEventListener("click", openPicker);
  replace.addEventListener("click", openPicker);
  drop.addEventListener("click", (event) => {
    if (event.target.closest("button")) return;
    openPicker();
  });

  input.addEventListener("change", () => {
    addFiles(input.files || []);
    input.value = "";
  });

  function wireDropTarget(element) {
    let depth = 0;
    element.addEventListener("dragenter", (event) => {
      event.preventDefault();
      depth += 1;
      element.classList.add("over");
    });
    element.addEventListener("dragover", (event) => {
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
    });
    element.addEventListener("dragleave", () => {
      depth = Math.max(0, depth - 1);
      if (!depth) element.classList.remove("over");
    });
    element.addEventListener("drop", (event) => {
      event.preventDefault();
      event.stopPropagation();
      depth = 0;
      element.classList.remove("over");
      addFiles(event.dataTransfer?.files || []);
    });
  }

  wireDropTarget(drop);
  wireDropTarget(previewWrap);
  document.addEventListener("dragover", (event) => event.preventDefault());
  document.addEventListener("drop", (event) => event.preventDefault());

  sample.addEventListener("click", loadSample);
  $("clear-session").addEventListener("click", clearSession);
  $("scope-toggle").addEventListener("click", () => {
    state.session.showAll = !state.session.showAll;
    renderSessionReports();
  });
  $("export-session").addEventListener("click", () => {
    if (!framesWithResults().length) return;
    downloadFile(
      `vigil-session-${dateSlug()}.md`,
      sessionMarkdown(),
      "text/markdown",
    );
    toast("Session exported as Markdown.");
  });

  preview.addEventListener("load", drawBoxes);
  new ResizeObserver(() => drawBoxes()).observe(preview);
  window.addEventListener("beforeunload", () => {
    for (const frame of state.session.frames) URL.revokeObjectURL(frame.url);
  });
}

function wireReports() {
  const search = $("report-search");
  search.addEventListener("input", () => {
    state.filters.query = search.value.trim().toLowerCase();
    renderReportList();
  });
  $("severity-filter").addEventListener("change", (event) => {
    state.filters.severity = event.target.value;
    renderReportList();
  });
  $("hazard-filter").addEventListener("change", (event) => {
    state.filters.hazard = event.target.value;
    renderReportList();
  });
  $("review-only").addEventListener("change", (event) => {
    state.filters.needsReview = event.target.checked;
    renderReportList();
  });
  $("refresh-reports").addEventListener("click", loadReports);
  $("export-reports-json").addEventListener("click", () => exportLog("json"));
  $("export-reports-md").addEventListener("click", () => exportLog("markdown"));
}

function wirePolicies() {
  $("policy-form").addEventListener("submit", (event) => {
    event.preventDefault();
    runPolicySearch($("policy-query").value);
  });
  for (const button of $$(".suggestions button")) {
    button.addEventListener("click", () => {
      $("policy-query").value = button.dataset.query;
      runPolicySearch(button.dataset.query);
    });
  }
  $("show-scores").addEventListener("change", (event) => {
    $("policy-results").classList.toggle("hide-scores", !event.target.checked);
  });
  $("ingest-form").addEventListener("submit", ingestPolicies);
}

function openStatus() {
  const dialog = $("status-dialog");
  if (dialog && !dialog.open) dialog.showModal();
}

function wireDialogs() {
  for (const button of $$("[data-close]")) {
    button.addEventListener("click", () => {
      const dialog = $(button.dataset.close);
      dialog?.close();
    });
  }
  for (const dialog of $$("dialog")) {
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
  }
  $("mode-pill").addEventListener("click", openStatus);
  for (const button of $$("[data-open-status]")) {
    button.addEventListener("click", openStatus);
  }
}

function initAuth() {
  const field = $("api-key");
  field.value = sessionStorage.getItem(API_KEY_STORAGE) || "";
  field.addEventListener("input", () => {
    const value = field.value.trim();
    if (value) sessionStorage.setItem(API_KEY_STORAGE, value);
    else sessionStorage.removeItem(API_KEY_STORAGE);
  });
}

function init() {
  initAuth();
  wireNavigation();
  wireAnalyze();
  wireReports();
  wirePolicies();
  wireDialogs();
  wireCommandMenu();
  $("theme-toggle")?.addEventListener("click", toggleTheme);
  syncThemeButton();
  window.addEventListener("resize", () => {
    if (state.health) $("mode-label").textContent = modeLabelText(state.health);
  });

  loadHealth();
  loadStats();
  showView(readView());

  if (new URLSearchParams(window.location.search).has("sample")) {
    loadSample();
  }
}

init();
