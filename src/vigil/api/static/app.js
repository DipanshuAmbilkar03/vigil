const $ = (id) => document.getElementById(id);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const HAZARDS = {
  ppe_missing_helmet: "Missing head protection",
  ppe_missing_vest: "Missing hi-vis vest",
  unauthorized_zone: "Restricted zone entry",
  pedestrian_vehicle_proximity: "Worker–vehicle proximity",
};

const SEVERITY_ORDER = { critical: 0, high: 1, medium: 2, low: 3 };
const DETECTION_COLORS = {
  person: "#60a5fa",
  helmet: "#34d399",
  vest: "#fbbf24",
  negative: "#f87171",
  other: "#94a3b8",
};
const REVIEWER_STORAGE = "vigil-reviewer";

const state = {
  stats: null,
  reports: [],
  view: "analyze",
  filters: { query: "", severity: "", hazard: "", needsReview: false },
  session: { frames: [], activeId: null, running: false, showAll: false, seq: 0 },
  policy: { query: "", loaded: false, token: 0, body: null },
  auth: { required: false, admin: false, method: "none" },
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

const reducedMotionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
const prefersReducedMotion = () => reducedMotionQuery.matches;

/**
 * Play the staggered entry animation once per distinct list state.
 * Re-rendering identical content stays still, so filter keystrokes and
 * analysis status updates do not make the interface twitch.
 */
function revealList(container, key) {
  if (!container) return;
  const signature = String(key ?? "");
  if (container.dataset.revealKey === signature) return;
  container.dataset.revealKey = signature;
  if (prefersReducedMotion()) return;

  [...container.children].forEach((child, index) => {
    child.style.setProperty("--enter-index", String(Math.min(index, 5)));
  });
  container.classList.remove("is-entering");
  void container.offsetWidth;
  container.classList.add("is-entering");
  clearTimeout(container._enterTimer);
  container._enterTimer = setTimeout(() => container.classList.remove("is-entering"), 520);
}

function softRefresh(node) {
  if (!node || prefersReducedMotion()) return;
  node.classList.remove("is-refreshing");
  void node.offsetWidth;
  node.classList.add("is-refreshing");
  clearTimeout(node._refreshTimer);
  node._refreshTimer = setTimeout(() => node.classList.remove("is-refreshing"), 260);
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

function sourceLabel(value) {
  const base = String(value || "policy")
    .split("/")
    .pop()
    .replace(/\.(md|txt|pdf)$/i, "")
    .replace(/[-_]+/g, " ")
    .trim();
  return base.replace(/\b\w/g, (letter) => letter.toUpperCase());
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
let toastExitTimer = null;

function hideToast() {
  const node = $("toast");
  if (!node || node.hidden || node.classList.contains("leaving")) return;
  if (prefersReducedMotion()) {
    node.hidden = true;
    return;
  }
  node.classList.add("leaving");
  toastExitTimer = setTimeout(() => {
    node.hidden = true;
    node.classList.remove("leaving");
  }, 180);
}

function toast(message, isError = false) {
  const node = $("toast");
  clearTimeout(toastTimer);
  clearTimeout(toastExitTimer);
  node.classList.remove("leaving");
  node.textContent = message;
  node.classList.toggle("error", isError);
  node.hidden = false;
  toastTimer = setTimeout(hideToast, 4200);
}

/* -------------------------------------------------------------------------- */
/* API                                                                        */
/* -------------------------------------------------------------------------- */

async function api(path, options = {}) {
  const { skipAuthDialog = false, ...init } = options;
  const headers = new Headers(init.headers || {});
  headers.set("Accept", "application/json");
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(path, {
    ...init,
    headers,
    credentials: "same-origin",
  });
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
    const detail = body && typeof body === "object" ? body.detail : null;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? "The request was not valid."
          : `Request failed (${response.status})`;
    if (response.status === 401 && !skipAuthDialog) {
      openAdminDialog("Administrator access required. Sign in to continue.");
    }
    throw new Error(message);
  }

  return body;
}

/* -------------------------------------------------------------------------- */
/* Administrator access                                                       */
/* -------------------------------------------------------------------------- */

function setAdminStatus(message, kind = "") {
  const node = $("admin-status");
  if (!node) return;
  node.textContent = message;
  node.classList.remove("ok", "error");
  if (kind) node.classList.add(kind);
}

function renderAdminDialog() {
  const { admin, method } = state.auth;
  const form = $("admin-form");
  const session = $("admin-session");
  const note = $("admin-note");
  if (!form || !session || !note) return;

  form.hidden = admin || method !== "password";
  session.hidden = !admin;
  note.hidden = admin || method === "password";
  if (!admin && method === "token") {
    note.textContent =
      "This deployment uses an API token rather than a browser sign-in. Send Authorization: Bearer <token> from your client.";
  } else if (!admin && method === "none") {
    note.textContent =
      "This local deployment has no administrator credential, so admin actions are open.";
  }
}

function openAdminDialog(message = "") {
  renderAdminDialog();
  if (message) setAdminStatus(message, "error");
  openDialog($("admin-dialog"));
  if (!state.auth.admin && state.auth.method === "password") {
    setTimeout(() => $("admin-password")?.focus(), 60);
  }
}

function applyAuthUi() {
  const admin = state.auth.admin;
  const label = $("api-access-label");
  if (label) label.textContent = admin ? "Admin connected" : "Admin sign in";
  $("api-access")?.classList.toggle("is-admin", admin);
  for (const node of $$("[data-admin-only]")) node.hidden = !admin;
  renderAdminDialog();
}

async function loadAuth() {
  try {
    const status = await api("/auth/status");
    state.auth.required = Boolean(status.required);
    state.auth.admin = Boolean(status.authenticated);
    state.auth.method = status.method || "none";
  } catch (error) {
    state.auth.admin = false;
    console.error(error);
  }
  applyAuthUi();
  return state.auth;
}

function savePreviewFrames() {
  const pending = state.session.frames.filter(
    (frame) => frame.status === "done" && frame.result && frame.result.saved === false,
  );
  if (!pending.length) return Promise.resolve();
  for (const frame of pending) frame.status = "queued";
  refreshAnalyze();
  return runQueue();
}

async function afterAdminChange({ savePreviews = false } = {}) {
  if (savePreviews) await savePreviewFrames();
  await loadHealth();
  if (state.view === "reports") await loadReports();
  const detail = $("detail-body");
  if ($("report-dialog")?.open && detail?.dataset.eventId) {
    await openReport(detail.dataset.eventId, { keepOpen: true });
  }
}

async function signIn(event) {
  event.preventDefault();
  const button = $("admin-signin");
  const field = $("admin-password");
  const password = field.value;
  if (!password) {
    setAdminStatus("Enter the administrator password.", "error");
    field.focus();
    return;
  }

  button.disabled = true;
  setAdminStatus("Signing in…");
  try {
    await api("/auth/login", {
      method: "POST",
      body: JSON.stringify({ password }),
      skipAuthDialog: true,
    });
    state.auth.admin = true;
    state.auth.method = "password";
    field.value = "";
    applyAuthUi();
    setAdminStatus("");
    closeDialog($("admin-dialog"));
    toast("Administrator access granted.");
    await afterAdminChange({ savePreviews: true });
  } catch (error) {
    state.auth.admin = false;
    applyAuthUi();
    setAdminStatus(error.message || "Sign-in failed.", "error");
    field.select();
  } finally {
    button.disabled = false;
  }
}

async function signOut() {
  const button = $("admin-signout");
  button.disabled = true;
  try {
    await api("/auth/logout", { method: "POST", skipAuthDialog: true });
    state.auth.admin = false;
    applyAuthUi();
    closeDialog($("admin-dialog"));
    toast("Signed out.");
    await afterAdminChange();
  } catch (error) {
    setAdminStatus(error.message || "Could not sign out.", "error");
  } finally {
    button.disabled = false;
  }
}

/* -------------------------------------------------------------------------- */
/* Policy health                                                              */
/* -------------------------------------------------------------------------- */

function renderHealth(health) {
  const chunks = $("policy-chunks");
  if (chunks) chunks.textContent = String(health.chunks ?? "—");
}

async function loadHealth() {
  try {
    const health = await api("/health");
    renderHealth(health);
  } catch (error) {
    const chunks = $("policy-chunks");
    if (chunks) chunks.textContent = "—";
    console.error(error);
  }
}

/* -------------------------------------------------------------------------- */
/* Statistics and review badge                                                 */
/* -------------------------------------------------------------------------- */

function renderStats() {
  const stats = state.stats;
  const summary = $("incident-summary");
  const badge = $("review-badge");

  if (!stats) {
    if (summary) summary.textContent = "Loading incidents…";
    if (badge) badge.hidden = true;
    return;
  }

  const reports = Number(stats.reports || 0);
  const pending = Number(stats.needs_review || 0);
  const bySeverity = stats.by_severity || {};
  const highCritical = (bySeverity.high || 0) + (bySeverity.critical || 0);

  if (summary) {
    if (!reports) {
      summary.textContent = "No incidents recorded yet.";
    } else {
      const parts = [plural(reports, "incident")];
      if (pending) parts.push(`${pending} need review`);
      if (highCritical) parts.push(`${highCritical} high or critical`);
      summary.textContent = parts.join(" · ");
    }
  }

  if (badge) {
    badge.textContent = String(pending);
    badge.hidden = pending === 0;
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

const VIEWS = ["analyze", "reports", "policies"];
const VIEW_TITLES = {
  analyze: "Vigil — Frame check",
  reports: "Vigil — Incidents",
  policies: "Vigil — Policy library",
};

function readView() {
  const raw = window.location.hash.replace(/^#/, "").split("?")[0];
  return VIEWS.includes(raw) ? raw : "analyze";
}

let sidebarTimer = null;

function syncNavIndicator() {
  const indicator = $("nav-indicator");
  if (!indicator) return;
  const active = document.querySelector(".nav-item.active");
  if (!active) {
    indicator.hidden = true;
    return;
  }
  indicator.hidden = false;
  indicator.style.height = `${active.offsetHeight}px`;
  indicator.style.transform = `translateY(${active.offsetTop}px)`;
}

function setSidebar(open) {
  const backdrop = $("sidebar-backdrop");
  const toggle = $("menu-toggle");
  clearTimeout(sidebarTimer);
  if (backdrop && open) {
    backdrop.hidden = false;
    void backdrop.offsetWidth;
  }
  document.body.classList.toggle("sidebar-open", open);
  if (toggle) toggle.setAttribute("aria-expanded", String(open));
  if (backdrop && !open && !backdrop.hidden) {
    sidebarTimer = setTimeout(() => {
      if (!document.body.classList.contains("sidebar-open")) backdrop.hidden = true;
    }, 260);
  }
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
  syncNavIndicator();
  document.title = VIEW_TITLES[view] || VIEW_TITLES.analyze;
  setSidebar(false);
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
/* Analyze: photo session                                                      */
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
  const progress = $("analysis-progress");
  if (!frames.length) {
    if (progress) progress.hidden = true;
    setStatus("");
    return;
  }

  const done = frames.filter((frame) => frame.status === "done");
  const failed = frames.filter((frame) => frame.status === "error");
  const running = frames.find((frame) => frame.status === "running");
  const queued = frames.filter((frame) => frame.status === "queued");
  if (progress) progress.hidden = !running && queued.length === 0;

  if (active?.status === "error") {
    setStatus(active.error || "Analysis failed.", true);
    return;
  }

  if (running) {
    const index = frames.indexOf(running) + 1;
    setStatus(`Analyzing photo ${index} of ${frames.length} · ${running.name}`);
    return;
  }

  if (queued.length) {
    setStatus(`${plural(queued.length, "photo")} queued`);
    return;
  }

  const reports = done.reduce((total, frame) => total + (frame.result?.reports?.length || 0), 0);
  const previewOnly = done.some((frame) => frame.result?.saved === false);
  const base = `${plural(done.length, "photo")} analyzed · ${plural(reports, "finding")}`;
  if (failed.length) {
    setStatus(`${base} · ${failed.length} failed`, true);
  } else {
    setStatus(`${base}${previewOnly ? " · preview only" : ""}`);
  }
}

const DETECTION_LABELS = {
  person: "Person",
  helmet: "Helmet",
  hardhat: "Helmet",
  "hard hat": "Helmet",
  vest: "Hi-vis vest",
  "safety vest": "Hi-vis vest",
  "no-hardhat": "No head protection",
  "no-helmet": "No head protection",
  "no-safety vest": "No hi-vis vest",
  "no-vest": "No hi-vis vest",
};

const NEGATIVE_DETECTIONS = new Set([
  "no-hardhat",
  "no-helmet",
  "no-safety vest",
  "no-vest",
]);

function detectionName(label) {
  return DETECTION_LABELS[label] || label.replace(/[-_]/g, " ");
}

function labelColor(label) {
  if (NEGATIVE_DETECTIONS.has(label) || label.includes("violation")) {
    return DETECTION_COLORS.negative;
  }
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
  const ordered = [...result.detections]
    .filter((detection) => DETECTION_LABELS[detection.label])
    .sort((a, b) => area(b) - area(a));

  for (const detection of ordered) {
    const [x1, y1, x2, y2] = detection.bbox;
    const x = x1 * rect.width;
    const y = y1 * rect.height;
    const w = (x2 - x1) * rect.width;
    const h = (y2 - y1) * rect.height;
    const color = labelColor(detection.label);
    const dashed = NEGATIVE_DETECTIONS.has(detection.label);

    ctx.strokeStyle = color;
    ctx.lineWidth = detection.label === "person" ? 2 : 1.5;
    ctx.setLineDash(dashed ? [5, 4] : []);
    ctx.strokeRect(x, y, w, h);
    ctx.setLineDash([]);
  }

  const placed = [];
  const labelSize = rect.width < 420 ? 10 : 11;
  const labelHeight = labelSize + 8;
  ctx.font = `600 ${labelSize}px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`;
  for (const detection of ordered) {
    if (detection.label !== "person" && !NEGATIVE_DETECTIONS.has(detection.label)) continue;

    const color = labelColor(detection.label);
    const confidence = Math.round(detection.confidence * 100);
    const text =
      detection.label === "person"
        ? `${detectionName(detection.label)} ${confidence}%`
        : `${detectionName(detection.label)} · ${confidence}%`;
    const width = ctx.measureText(text).width + 12;
    const x = Math.max(0, Math.min(detection.bbox[0] * rect.width, rect.width - width));
    const boxTop = detection.bbox[1] * rect.height;
    const top = placeLabel(
      placed,
      x,
      boxTop > labelHeight + 1 ? boxTop - labelHeight - 1 : boxTop + 1,
      width,
      labelHeight,
      rect,
    );

    ctx.fillStyle = color;
    ctx.fillRect(x, top, width, labelHeight);
    ctx.fillStyle = "#ffffff";
    ctx.fillText(text, x + 6, top + labelSize + 2);
  }
}

function renderDetectionSummary(detections) {
  const node = $("detection-summary");
  if (!detections.length) {
    node.hidden = true;
    return;
  }

  const counts = { person: 0, helmet: 0, vest: 0, negative: 0 };
  for (const detection of detections) {
    if (detection.label === "person") counts.person += 1;
    else if (detection.label === "helmet" || detection.label === "hardhat" || detection.label === "hard hat") {
      counts.helmet += 1;
    } else if (detection.label === "vest" || detection.label === "safety vest") {
      counts.vest += 1;
    } else if (NEGATIVE_DETECTIONS.has(detection.label)) {
      counts.negative += 1;
    }
  }

  const parts = [];
  if (counts.person) parts.push(plural(counts.person, "person", "people"));
  if (counts.helmet) parts.push(plural(counts.helmet, "helmet"));
  if (counts.vest) parts.push(plural(counts.vest, "hi-vis vest"));
  if (counts.negative) parts.push(`${counts.negative} PPE ${counts.negative === 1 ? "issue" : "issues"}`);

  node.hidden = parts.length === 0;
  node.textContent = parts.join(" · ");
}

function renderActiveFrame() {
  const frame = activeFrame();
  const preview = $("preview");
  const wrap = $("preview-wrap");
  const drop = $("drop");
  const frameMeta = $("frame-meta");

  if (!frame) {
    wrap.hidden = true;
    drop.hidden = false;
    preview.removeAttribute("src");
    frameMeta.textContent = "";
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
    $("detection-summary").hidden = true;
    clearOverlay();
    return;
  }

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
    const statusLabel = {
      queued: "Queued",
      running: "Analyzing",
      done: "Analyzed",
      error: "Could not analyze",
    }[frame.status] || frame.status;
    button.title = `${frame.name} — ${statusLabel}`;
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

function scopedReports() {
  const frames = framesWithResults();
  const active = activeFrame();
  const selected =
    state.session.showAll || !active ? frames : frames.filter((frame) => frame.id === active.id);
  return selected.flatMap((frame) =>
    (frame.result?.reports || []).map((report) => ({ report, frame })),
  );
}

function renderSessionSummary(reports, done) {
  const node = $("session-summary");
  if (!node) return;

  if (!reports.length) {
    node.hidden = true;
    node.replaceChildren();
    delete node.dataset.summaryKey;
    return;
  }

  const counts = severitySummary(reports);
  const pending = reports.filter((report) => report.needs_human_review).length;
  const critical = counts.critical || 0;
  const high = counts.high || 0;
  const urgent = critical + high;
  const saved = done.every((frame) => frame.result?.saved !== false);

  let kicker = "No urgent findings";
  let headline = saved
    ? `${plural(reports.length, "finding")} recorded for the audit trail`
    : `${plural(reports.length, "finding")} found in this preview`;
  if (critical && high) {
    kicker = "Action needed";
    headline = `${plural(urgent, "critical or high-severity finding")} need attention`;
  } else if (critical) {
    kicker = "Action needed";
    headline = `${plural(critical, "critical finding")} ${critical === 1 ? "needs" : "need"} immediate attention`;
  } else if (high) {
    kicker = "Action needed";
    headline = `${plural(high, "high-severity finding")} ${high === 1 ? "needs" : "need"} attention`;
  } else if (pending) {
    kicker = "Review recommended";
    headline = `${plural(pending, "finding")} ${pending === 1 ? "needs" : "need"} a human decision`;
  }

  const copy = el("div", "session-summary-copy");
  const scope = `${plural(reports.length, "finding")} in ${plural(done.length, "photo")}`;
  copy.append(
    el("span", `session-kicker${urgent ? " urgent" : ""}`, kicker),
    el("h3", null, headline),
    el("p", null, saved ? `${scope}.` : `${scope} · not saved (admin sign-in required).`),
  );

  const side = el("div", "session-summary-side");
  const tallies = el("div", "severity-tallies");
  for (const severity of ["critical", "high", "medium", "low"]) {
    if (!counts[severity]) continue;
    const tally = el("span", `severity-tally ${severity}`);
    tally.append(el("strong", null, String(counts[severity])), el("span", null, severity));
    tallies.append(tally);
  }
  side.append(tallies);
  side.append(
    pending
      ? el("span", "badge review", `${pending} need${pending === 1 ? "s" : ""} review`)
      : el("span", "badge grounded", "No review pending"),
  );

  const key = [
    reports.length,
    done.length,
    critical,
    high,
    counts.medium || 0,
    counts.low || 0,
    pending,
    saved ? 1 : 0,
  ].join(":");
  node.replaceChildren(copy, side);
  node.hidden = false;
  if (node.dataset.summaryKey !== key) {
    node.dataset.summaryKey = key;
    softRefresh(node);
  }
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
  scopeToggle.textContent = state.session.showAll ? "Show current photo" : "Show all photos";
  scopeToggle.classList.toggle("active", state.session.showAll);
  exportButton.disabled = done.length === 0;
  summary.textContent = frames.length > 1 ? `${done.length}/${frames.length} photos` : "";

  renderSessionSummary(reports, done);
  container.replaceChildren();

  if (!frames.length) {
    const empty = el("div", "empty-state");
    const icon = el("div", "empty-icon");
    icon.innerHTML =
      '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><use href="#i-camera"></use></svg>';
    append(
      empty,
      icon,
      el("h3", null, "No findings yet"),
      el("p", null, "Add a site photo to see hazards, severity, and the policy behind each finding."),
    );
    container.append(empty);
    revealList(container, "empty:none");
    return;
  }

  if (!scoped.length) {
    const active = activeFrame();
    let message = "No hazards found in this photo.";
    let detail = "The photo was checked and every applicable rule passed.";
    if (!done.length) {
      message = "Analyzing the photo…";
      detail = "Hazards are checked against the safety rules and cited policy.";
    } else if (active?.status === "error") {
      message = "This photo could not be analyzed.";
      detail = active.error || "Try another image.";
    } else if (frames.length > 1) {
      message = "No findings for the current photo.";
      detail = "Use “Show all photos” to see findings from the rest of the session.";
    }
    container.append(
      append(el("div", "empty-state"), el("h3", null, message), el("p", null, detail)),
    );
    revealList(container, `empty:${message}`);
    return;
  }

  const sorted = [...scoped].sort(
    (a, b) => (SEVERITY_ORDER[a.report.severity] ?? 9) - (SEVERITY_ORDER[b.report.severity] ?? 9),
  );
  for (const { report, frame } of sorted) {
    container.append(reportCard(report, frame.result?.saved !== false));
  }
  revealList(
    container,
    `reports:${sorted.map(({ report }) => report.event_id || report.frame_ref).join("|")}`,
  );
}

function incidentSummary(report) {
  const label = report.hazard_label || HAZARDS[report.hazard] || report.hazard || "";
  let text = String(report.summary || "")
    .replace(/\s*Assessed severity:.*$/i, "")
    .trim();
  if (label && text.toLowerCase().startsWith(label.toLowerCase())) {
    text = text.slice(label.length).replace(/^[\s.,;:—-]+/, "");
    text = text.charAt(0).toUpperCase() + text.slice(1);
  }
  return text;
}

function reportCard(report, saved = true) {
  const card = el("article", `report sev-${report.severity}`);
  const top = el("div", "report-top");
  top.append(
    el("span", `chip ${report.severity}`, report.severity),
    el("h3", null, report.hazard_label || HAZARDS[report.hazard] || report.hazard),
  );
  if (report.needs_human_review) top.append(el("span", "badge review", "Needs review"));

  const meta = el("div", "meta-row");
  meta.append(
    el("span", null, report.frame_ref),
    el("span", null, `${percent(report.confidence)} confidence`),
    el(
      "span",
      report.grounded ? "verified" : "unverified",
      report.grounded ? "Policy verified" : "Not verified",
    ),
  );

  card.append(top, el("p", "summary", incidentSummary(report)), meta);

  const details = el("details", "report-details");
  const summary = el("summary");
  const counts = [];
  if (report.required_actions?.length) {
    counts.push(plural(report.required_actions.length, "action"));
  }
  if (report.citations?.length) {
    counts.push(plural(report.citations.length, "policy citation"));
  }
  summary.append(
    el("span", "report-details-label", "Evidence & next steps"),
    el("span", "report-details-count", counts.join(" · ") || "Details"),
  );
  details.append(summary);

  const body = el("div", "report-details-body");
  if (report.rationale) {
    const why = el("div", "report-detail-block");
    why.append(el("h4", null, "Why this severity"), el("p", null, report.rationale));
    body.append(why);
  }

  if (report.required_actions?.length) {
    const actions = el("div", "report-detail-block");
    actions.append(el("h4", null, "Required actions"));
    const list = el("ul", "actions");
    for (const action of report.required_actions) list.append(el("li", null, action));
    actions.append(list);
    body.append(actions);
  }

  const cites = el("div", "report-detail-block");
  cites.append(el("h4", null, "Policy basis"));
  if (report.citations?.length) {
    for (const citation of report.citations) {
      const cite = el("div", "report-cite");
      const head = el("div", "report-cite-head");
      head.append(
        el("code", null, citation.clause_id),
        el("span", null, citation.title || citation.source || "policy clause"),
      );
      cite.append(head);
      if (citation.quote) cite.append(el("blockquote", null, `“${citation.quote}”`));
      cites.append(cite);
    }
  } else {
    cites.append(el("p", "muted", "No verified citations returned."));
  }
  body.append(cites);

  details.append(body);
  card.append(details);

  const foot = el("div", "report-foot");
  const open = el("button", "report-link", saved ? "Open incident →" : "Admin sign in to save →");
  open.type = "button";
  open.addEventListener("click", () => {
    if (!saved) {
      if (state.auth.admin) {
        toast("Saving this preview…");
        savePreviewFrames();
      } else {
        openAdminDialog("Sign in to save this preview.");
      }
      return;
    }
    navigate("reports");
    openReport(report.event_id);
  });
  foot.append(open);
  if (!saved) {
    card.append(el("p", "muted preview-note", "Preview only — this finding is not in the incident log."));
  }
  card.append(foot);
  return card;
}

function refreshAnalyze() {
  renderQueue();
  renderActiveFrame();
  renderSessionReports();
  renderSessionStatus();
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
  setStatus("Loading the sample photo…");
  try {
    const response = await fetch("site-two-workers.jpg", { cache: "no-store" });
    if (!response.ok) throw new Error(`sample photo unavailable (${response.status})`);
    const blob = await response.blob();
    addFiles([new File([blob], "site-two-workers.jpg", { type: blob.type || "image/jpeg" })]);
  } catch (error) {
    setStatus(error.message || "Could not load the sample photo.", true);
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

function renderReportList({ animate = false } = {}) {
  const list = $("report-list");
  const filtered = filteredReports();
  $("log-count").textContent = state.reports.length
    ? filtered.length === state.reports.length
      ? plural(state.reports.length, "incident")
      : `${filtered.length} of ${state.reports.length} shown`
    : "";

  if (!filtered.length) {
    const message = state.reports.length
      ? "No incidents match these filters."
      : "No incidents yet. Check a photo to create the first record.";
    list.replaceChildren(logEmpty(message));
    if (animate) revealList(list, `empty:${message}`);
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
    row.setAttribute("aria-label", `Open ${report.hazard_label} incident`);

    const severity = el("div", "log-sev");
    severity.append(el("span", `sev-text ${report.severity}`, report.severity));

    const main = el("div", "log-main");
    const meta = el("div", "log-meta");
    meta.append(
      el("span", null, report.frame_ref),
      el("span", null, formatShortDate(report.captured_at)),
    );
    const citation = report.citations?.[0];
    if (citation) meta.append(el("span", null, citation.clause_id));
    main.append(el("h3", null, report.hazard_label), el("p", null, incidentSummary(report)), meta);

    const confidence = el("div", "log-conf");
    confidence.append(el("span", null, percent(report.confidence)));

    const status = el("div", "log-status");
    if (report.needs_human_review) status.append(el("span", "log-state review", "Needs review"));
    else status.append(el("span", "log-state logged", "Logged"));

    const open = () => openReport(report.event_id);
    row.addEventListener("click", open);
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });

    row.append(severity, main, confidence, status, el("span", "log-chevron", "›"));
    list.append(row);
  }
  if (animate) revealList(list, `rows:${filtered.map((report) => report.event_id).join("|")}`);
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
    renderReportList({ animate: true });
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
    ["Policy check", report.grounded ? "Verified" : "Not verified"],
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
    section.append(el("p", "muted", "No verified citations for this incident."));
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

const DECISION_LABELS = {
  approved: "Approved",
  rejected: "Rejected",
  escalated: "Escalated",
};

function buildReviewStatus(report, reviews) {
  const latest = reviews[reviews.length - 1];
  const queueState = report.needs_human_review ? "in review queue" : "optional review";
  const status = el("div", "review-status");
  const copy = el("div", "review-status-copy");
  copy.append(
    el("span", "review-status-kicker", "Review status"),
    el(
      "strong",
      `review-state ${latest ? latest.decision : "pending"}`,
      latest ? DECISION_LABELS[latest.decision] || latest.decision : "Awaiting decision",
    ),
  );
  copy.append(
    el(
      "span",
      "review-status-meta",
      latest
        ? `${latest.reviewer} · ${formatTimestamp(latest.created_at)}`
        : `No decision recorded yet · ${queueState}`,
    ),
  );
  status.append(copy, el("span", "review-level", "Single level"));
  return status;
}

function buildReviewShell(report, reviews) {
  const shell = el("section", "review-shell");
  shell.append(el("h3", null, "Review decision"), buildReviewStatus(report, reviews));
  shell.append(
    el(
      "p",
      "review-explain",
      "This log records a single decision per incident. Approve or reject closes the finding; escalate hands it to a higher-level reviewer outside this log.",
    ),
  );

  if (!state.auth.admin) {
    const locked = el("div", "review-locked");
    const copy = el("p", null, "Review decisions are restricted to the administrator. Sign in to approve, reject, or escalate this finding.");
    const unlock = el("button", "btn btn-secondary btn-sm", "Admin sign in");
    unlock.type = "button";
    unlock.addEventListener("click", () => openAdminDialog());
    locked.append(copy, unlock);
    shell.append(locked);
    return shell;
  }

  const form = el("form", "review-form");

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

  const buttons = [];
  const decisionButton = (decision, label, className, pastTense) => {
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
    return button;
  };

  const closeGroup = el("div", "review-group");
  const closeActions = el("div", "review-actions");
  closeActions.append(
    decisionButton("approved", "Approve finding", "btn btn-sm btn-success", "Approved"),
    decisionButton("rejected", "Reject finding", "btn btn-sm btn-outline-danger", "Rejected"),
  );
  closeGroup.append(
    el("span", "review-group-label", "Close the finding"),
    el(
      "p",
      "review-group-hint",
      "Approve accepts the finding and its required actions. Reject dismisses it — add a note explaining why.",
    ),
    closeActions,
  );

  const handoffGroup = el("div", "review-group review-group-handoff");
  const handoffActions = el("div", "review-actions");
  handoffActions.append(
    decisionButton("escalated", "Escalate to higher level", "btn btn-sm btn-outline-warning", "Escalated"),
  );
  handoffGroup.append(
    el("span", "review-group-label", "Hand off"),
    el(
      "p",
      "review-group-hint",
      "Escalate keeps the incident open for a higher-level decision this console does not record.",
    ),
    handoffActions,
  );

  form.append(reviewer, note, closeGroup, handoffGroup);
  form.addEventListener("submit", (event) => event.preventDefault());
  shell.append(form);

  if (reviews.length) {
    const history = el("div", "review-history");
    history.append(el("h4", "review-history-title", "Decision history"));
    for (const review of reviews) {
      const row = el("div", `review-item ${review.decision}`);
      row.append(
        el("strong", null, DECISION_LABELS[review.decision] || review.decision),
        el("span", null, review.reviewer),
        el("span", "muted", formatTimestamp(review.created_at)),
      );
      if (review.note) row.append(el("span", "review-item-note", `“${review.note}”`));
      history.append(row);
    }
    shell.append(history);
  }

  return shell;
}

function renderReportDetail(body) {
  const { report, reviews = [] } = body;
  const chips = $("detail-chips");
  chips.replaceChildren(el("span", `chip ${report.severity}`, report.severity));
  if (report.needs_human_review) chips.append(el("span", "badge review", "Needs review"));

  const container = $("detail-body");
  container.replaceChildren();
  container.dataset.eventId = report.event_id;
  $("detail-title").textContent = report.hazard_label;
  const title = el("h2", "detail-heading", report.hazard_label);
  append(
    container,
    title,
    el("p", "detail-summary", incidentSummary(report)),
    buildDetailMeta(report),
  );

  const rationale = el("section", "detail-section");
  rationale.append(el("h3", null, "Why this severity"), el("p", null, report.rationale));

  if (report.required_actions?.length) {
    const actions = el("section", "detail-section");
    actions.append(el("h3", null, "Required actions"));
    const list = el("ul");
    for (const action of report.required_actions) list.append(el("li", null, action));
    actions.append(list);
    container.append(actions);
  }

  const verification = el("section", "detail-section");
  verification.append(el("h3", null, "Verification"));
  const issues = report.trace?.issues || [];
  verification.append(
    el(
      "p",
      null,
      report.grounded
        ? "Every citation resolved to a retrieved clause and its quote was found verbatim."
        : "This incident is not fully grounded and is flagged for human review.",
    ),
  );
  if (issues.length) {
    const list = el("ul");
    for (const issue of issues) list.append(el("li", null, issue));
    verification.append(list);
  }

  const evidence = el("details", "detail-evidence");
  const evidenceSummary = el("summary");
  evidenceSummary.append(
    el("span", null, "Evidence & verification"),
    el(
      "span",
      "detail-evidence-count",
      [
        report.citations?.length ? plural(report.citations.length, "policy citation") : null,
        issues.length ? plural(issues.length, "issue") : null,
      ]
        .filter(Boolean)
        .join(" · ") || "Rationale and policy",
    ),
  );
  evidence.append(evidenceSummary);
  const evidenceBody = el("div", "detail-evidence-body");
  evidenceBody.append(rationale, buildCitations(report), verification);
  evidence.append(evidenceBody);
  container.append(evidence);

  container.append(buildReviewShell(report, reviews));
  softRefresh(container);
}

async function openReport(eventId, { keepOpen = false } = {}) {
  const dialog = $("report-dialog");
  openDialog(dialog);
  if (!keepOpen) {
    $("detail-chips").replaceChildren();
    $("detail-body").replaceChildren(
      append(el("div", "empty-state"), el("p", null, "Loading incident…")),
    );
  }
  try {
    const body = await api(`/reports/${encodeURIComponent(eventId)}`);
    renderReportDetail(body);
  } catch (error) {
    $("detail-body").replaceChildren(
      append(el("div", "empty-state"), el("p", null, error.message || "Could not load the incident.")),
    );
  }
}

/* -------------------------------------------------------------------------- */
/* Policy library                                                             */
/* -------------------------------------------------------------------------- */

function policyEmpty(message, detail = "") {
  const node = el("div", "empty-state");
  node.append(el("h3", null, message));
  if (detail) node.append(el("p", null, detail));
  return node;
}

function renderPolicyResults(body) {
  state.policy.body = body;
  const container = $("policy-results");
  const chunks = body.chunks || [];
  container.classList.toggle("hide-scores", !$("show-scores").checked);
  $("policy-meta").textContent = chunks.length ? plural(chunks.length, "clause") : "";
  container.replaceChildren();

  if (!chunks.length) {
    container.append(policyEmpty("No clauses matched that query.", "Try a shorter phrase or a clause topic."));
    revealList(container, `empty:${state.policy.query}`);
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
    meta.append(el("span", null, sourceLabel(chunk.source)));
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
  revealList(
    container,
    `chunks:${state.policy.query}:${chunks.map((chunk) => chunk.clause_id).join("|")}`,
  );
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
    toast(`Indexed ${plural(body.chunks, "policy clause")} from ${plural(body.files, "file")}.`);
    input.value = "";
    $("ingest-replace").checked = false;
    closeDialog($("ingest-dialog"));
    setHint(result, "Markdown, plain text, or PDF. New clauses become citable immediately.");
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
/* Dialog motion                                                              */
/* -------------------------------------------------------------------------- */

function openDialog(dialog) {
  if (!dialog) return;
  dialog._cancelDialogClose?.();
  dialog.classList.remove("is-closing");
  if (!dialog.open) dialog.showModal();
}

function closeDialog(dialog) {
  if (!dialog || !dialog.open || dialog.classList.contains("is-closing")) return;
  if (prefersReducedMotion()) {
    dialog.classList.remove("is-closing");
    dialog.close();
    return;
  }

  let timer = 0;
  const cleanup = () => {
    dialog.removeEventListener("animationend", onEnd);
    clearTimeout(timer);
    dialog.classList.remove("is-closing");
    if (dialog._cancelDialogClose === cleanup) dialog._cancelDialogClose = null;
  };
  const finish = () => {
    cleanup();
    if (dialog.open) dialog.close();
  };
  const onEnd = (event) => {
    if (event.target === dialog) finish();
  };

  dialog._cancelDialogClose = cleanup;
  dialog.classList.add("is-closing");
  dialog.addEventListener("animationend", onEnd);
  timer = setTimeout(finish, 260);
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
    syncNavIndicator();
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

  // The two photo controls are <label for="file"> elements so the browser
  // opens the picker itself. Only keyboard activation and the dropzone
  // background need help.
  const openPicker = () => input.click();
  for (const control of [upload, replace]) {
    control.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      openPicker();
    });
  }
  drop.addEventListener("click", (event) => {
    if (event.target.closest("button, label, a, input")) return;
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

function wireDialogs() {
  for (const button of $$("[data-close]")) {
    button.addEventListener("click", () => closeDialog($(button.dataset.close)));
  }
  for (const button of $$("[data-open-dialog]")) {
    button.addEventListener("click", () => openDialog($(button.dataset.openDialog)));
  }
  for (const dialog of $$("dialog")) {
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) closeDialog(dialog);
    });
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      closeDialog(dialog);
    });
    dialog.addEventListener("close", () => {
      dialog._cancelDialogClose?.();
      dialog.classList.remove("is-closing");
    });
  }
}

function initAuth() {
  $("api-access")?.addEventListener("click", () => openAdminDialog());
  $("admin-form")?.addEventListener("submit", signIn);
  $("admin-signout")?.addEventListener("click", signOut);
  $("admin-password")?.addEventListener("input", () => setAdminStatus(""));
}

function init() {
  initAuth();
  wireNavigation();
  wireAnalyze();
  wireReports();
  wirePolicies();
  wireDialogs();
  $("theme-toggle")?.addEventListener("click", toggleTheme);
  syncThemeButton();

  loadAuth();
  loadHealth();
  loadStats();
  showView(readView());

  if (new URLSearchParams(window.location.search).has("sample")) {
    loadSample();
  }
}

init();
