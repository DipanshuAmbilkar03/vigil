const $ = (id) => document.getElementById(id);

const drop = $("drop");
const fileInput = $("file");
const sampleBtn = $("sample");
const resetBtn = $("reset");
const preview = $("preview");
const overlay = $("overlay");
const previewWrap = $("preview-wrap");
const statusEl = $("status");
const reportsEl = $("reports");
const summaryEl = $("summary");
const frameMeta = $("frame-meta");
const detectionsEl = $("detections");

const HAZARDS = {
  ppe_missing_helmet: "Missing head protection",
  ppe_missing_vest: "Missing hi-vis vest",
  unauthorized_zone: "Unauthorized zone entry",
  pedestrian_vehicle_proximity: "Worker–vehicle proximity",
};

const COLORS = {
  person: "#60a5fa",
  helmet: "#34d399",
  vest: "#fbbf24",
};

const SEVERITY_ORDER = { critical: 0, high: 1, medium: 2, low: 3 };

let lastDetections = [];
let objectUrl = null;
let requestToken = 0;

function setStatus(text, isError = false) {
  statusEl.textContent = text;
  statusEl.classList.toggle("error", Boolean(isError));
}

function empty(text) {
  const p = document.createElement("p");
  p.className = "empty";
  p.textContent = text;
  return p;
}

function span(text, className) {
  const node = document.createElement("span");
  if (className) node.className = className;
  node.textContent = text;
  return node;
}

const API_KEY_STORAGE = "vigil-api-key";

function apiKey() {
  const field = $("api-key");
  return (field?.value || sessionStorage.getItem(API_KEY_STORAGE) || "").trim();
}

function authHeaders() {
  const key = apiKey();
  return key ? { Authorization: `Bearer ${key}` } : {};
}

const keyField = $("api-key");
if (keyField) {
  keyField.value = sessionStorage.getItem(API_KEY_STORAGE) || "";
  keyField.addEventListener("input", () => {
    const value = keyField.value.trim();
    if (value) sessionStorage.setItem(API_KEY_STORAGE, value);
    else sessionStorage.removeItem(API_KEY_STORAGE);
  });
}

function labelColor(label) {
  if (label.startsWith("no-") || label.includes("violation")) return "#f87171";
  return COLORS[label] || "#94a3b8";
}

function placeLabel(placed, x, top, width, height, bounds) {
  const clashes = (y) =>
    placed.some(
      (r) => x < r.x + r.width && x + width > r.x && y < r.y + r.height && y + height > r.y,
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
  if (!lastDetections.length || !preview.naturalWidth || previewWrap.hidden) return;
  const rect = preview.getBoundingClientRect();
  if (!rect.width) return;

  const dpr = window.devicePixelRatio || 1;
  overlay.width = Math.round(rect.width * dpr);
  overlay.height = Math.round(rect.height * dpr);

  const ctx = overlay.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, rect.width, rect.height);

  const area = (d) => (d.bbox[2] - d.bbox[0]) * (d.bbox[3] - d.bbox[1]);
  const ordered = [...lastDetections].sort((a, b) => area(b) - area(a));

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

function prettyModel(model) {
  if (!model) return "unknown model";
  if (model === "fake-policy-responder") return "offline policy responder";
  return model;
}

function reportCard(report) {
  const card = document.createElement("article");
  card.className = `report sev-${report.severity}`;

  const top = document.createElement("div");
  top.className = "report-top";

  const chip = span(report.severity, `chip ${report.severity}`);
  const title = document.createElement("h3");
  title.textContent = report.hazard_label || HAZARDS[report.hazard] || report.hazard;
  top.append(chip, title);

  if (report.grounded) top.append(span("grounded", "badge"));
  if (report.needs_human_review) top.append(span("needs review", "badge"));

  const summary = document.createElement("p");
  summary.className = "summary";
  summary.textContent = report.summary;

  const meta = document.createElement("div");
  meta.className = "meta-row";
  meta.append(
    span(`${report.camera_id} · ${report.frame_ref}`),
    span(`conf ${Math.round(report.confidence * 100)}%`),
    span(`${report.latency_ms} ms`),
    span(prettyModel(report.model)),
  );

  card.append(top, summary, meta);

  if (report.rationale) {
    const why = document.createElement("details");
    why.className = "why";
    const label = document.createElement("summary");
    label.textContent = "Why this severity";
    const text = document.createElement("p");
    text.textContent = report.rationale;
    why.append(label, text);
    card.append(why);
  }

  if (report.required_actions?.length) {
    const actions = document.createElement("ul");
    actions.className = "actions";
    for (const action of report.required_actions) {
      const item = document.createElement("li");
      item.textContent = action;
      actions.append(item);
    }
    card.append(actions);
  }

  const cites = document.createElement("div");
  cites.className = "cites";
  if (report.citations?.length) {
    for (const citation of report.citations) {
      const row = document.createElement("div");
      row.className = "cite";
      const code = document.createElement("code");
      code.textContent = citation.clause_id;
      row.append(code, span(citation.title || citation.source || "policy clause"));
      cites.append(row);
    }
  } else {
    cites.append(span("no citations returned", "muted"));
  }
  card.append(cites);

  return card;
}

function renderReports(body, elapsedMs) {
  const detections = body.detections || [];
  const events = body.events || [];
  const reports = (body.reports || []).slice();
  const frame = body.frame || {};

  summaryEl.textContent = `${reports.length} report${reports.length === 1 ? "" : "s"}`;
  frameMeta.textContent = frame.camera_id
    ? `${frame.camera_id} · ${frame.width}×${frame.height}`
    : "";
  detectionsEl.textContent = `${detections.length} detections · ${events.length} rule events · ${Math.round(elapsedMs)} ms`;

  reportsEl.replaceChildren();
  if (!reports.length) {
    reportsEl.append(empty("No hazards found in this frame."));
    return;
  }

  reports.sort(
    (a, b) => (SEVERITY_ORDER[a.severity] ?? 9) - (SEVERITY_ORDER[b.severity] ?? 9),
  );
  for (const report of reports) reportsEl.append(reportCard(report));
}

async function analyze(file) {
  if (!file) return;
  if (!file.type.startsWith("image/")) {
    setStatus("Choose an image file (JPEG or PNG).", true);
    return;
  }

  if (objectUrl) URL.revokeObjectURL(objectUrl);
  objectUrl = URL.createObjectURL(file);
  preview.src = objectUrl;
  previewWrap.hidden = false;
  drop.hidden = true;
  lastDetections = [];
  overlay.getContext("2d").clearRect(0, 0, overlay.width, overlay.height);
  reportsEl.replaceChildren(empty("Analysing…"));
  summaryEl.textContent = "";
  frameMeta.textContent = "";
  detectionsEl.textContent = "";
  setStatus("Running YOLO11s and the policy agent…");

  const token = ++requestToken;
  const started = performance.now();

  try {
    const form = new FormData();
    form.append("file", file, file.name || "frame.jpg");
    const response = await fetch("/analyze/image", {
      method: "POST",
      headers: authHeaders(),
      body: form,
    });
    const body = await response.json().catch(() => ({}));
    if (token !== requestToken) return;
    if (response.status === 401) {
      throw new Error(
        "This deployment requires an API key. Open “API key” in the header and paste it.",
      );
    }
    if (!response.ok) throw new Error(body.detail || `request failed (${response.status})`);

    lastDetections = body.detections || [];
    await preview.decode?.().catch(() => {});
    drawBoxes();
    renderReports(body, performance.now() - started);
    const count = (body.reports || []).length;
    setStatus(
      `${count} grounded report${count === 1 ? "" : "s"} in ${Math.round(performance.now() - started)} ms`,
    );
  } catch (error) {
    if (token !== requestToken) return;
    lastDetections = [];
    reportsEl.replaceChildren(empty("No report."));
    setStatus(error.message || String(error), true);
  }
}

function choose(file) {
  if (file) analyze(file);
}

drop.addEventListener("click", () => fileInput.click());
drop.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    fileInput.click();
  }
});

fileInput.addEventListener("change", () => {
  const file = fileInput.files?.[0];
  fileInput.value = "";
  choose(file);
});

for (const name of ["dragenter", "dragover"]) {
  drop.addEventListener(name, (event) => {
    event.preventDefault();
    drop.classList.add("over");
  });
}
for (const name of ["dragleave", "drop"]) {
  drop.addEventListener(name, (event) => {
    event.preventDefault();
    drop.classList.remove("over");
  });
}
drop.addEventListener("drop", (event) => choose(event.dataTransfer?.files?.[0]));

document.addEventListener("dragover", (event) => event.preventDefault());
document.addEventListener("drop", (event) => event.preventDefault());

sampleBtn.addEventListener("click", async (event) => {
  event.stopPropagation();
  setStatus("Loading the sample frame…");
  try {
    const response = await fetch("site-two-workers.jpg", { cache: "no-store" });
    if (!response.ok) throw new Error(`sample frame unavailable (${response.status})`);
    const blob = await response.blob();
    choose(new File([blob], "site-two-workers.jpg", { type: blob.type || "image/jpeg" }));
  } catch (error) {
    setStatus(error.message || "Could not load the sample frame.", true);
  }
});

resetBtn.addEventListener("click", () => {
  requestToken += 1;
  lastDetections = [];
  if (objectUrl) URL.revokeObjectURL(objectUrl);
  objectUrl = null;
  preview.removeAttribute("src");
  previewWrap.hidden = true;
  drop.hidden = false;
  overlay.getContext("2d").clearRect(0, 0, overlay.width, overlay.height);
  reportsEl.replaceChildren(empty("Upload a frame to generate cited reports."));
  summaryEl.textContent = "";
  frameMeta.textContent = "";
  detectionsEl.textContent = "";
  setStatus("");
});

new ResizeObserver(() => drawBoxes()).observe(preview);

// /demo/?sample=1 runs the bundled frame on load — handy for screenshots and
// for a walkthrough that starts with a populated screen.
if (new URLSearchParams(window.location.search).has("sample")) {
  sampleBtn.click();
}
