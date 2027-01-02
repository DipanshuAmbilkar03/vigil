const $ = (id) => document.getElementById(id);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const HAZARDS = {
  ppe_missing_helmet: "Missing head protection",
  ppe_missing_vest: "Missing hi-vis vest",
  ppe_missing_mask: "Missing face covering",
  unauthorized_zone: "Restricted zone entry",
  pedestrian_vehicle_proximity: "Worker–moving plant proximity",
};

const SEVERITY_ORDER = { critical: 0, high: 1, medium: 2, low: 3 };
const DETECTION_COLORS = {
  person: "#3f7e9c",
  helmet: "#3d8b68",
  vest: "#c58a2a",
  mask: "#6f7fb8",
  negative: "#c0543c",
  other: "#8f897e",
};
const REVIEWER_STORAGE = "vigil-reviewer";
const AUTH_SYNC_KEY = "vigil-auth-sync";
const MAX_UPLOAD_BYTES = 15 * 1024 * 1024;
const SUPPORTED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"];
const SUPPORTED_IMAGE_EXTENSIONS = /\.(jpe?g|png|webp)$/i;
const UNSUPPORTED_IMAGE_EXTENSIONS = /\.(heic|heif|gif|bmp|tiff?)$/i;

const state = {
  stats: null,
  statsError: 0,
  reports: [],
  view: "analyze",
  filters: { query: "", severity: "", hazard: "", needsReview: false },
  session: { frames: [], activeId: null, running: false, showAll: false, seq: 0 },
  policy: { query: "", loaded: false, token: 0, body: null, mode: "library", library: null },
  auth: {
    required: false,
    authenticated: false,
    admin: false,
    role: "visitor",
    email: "",
    method: "none",
    tab: "login",
  },
  sidebar: {
    policies: [],
    recents: [],
    policiesLoaded: false,
    recentsLoaded: false,
    recentsError: 0,
  },
  chat: { messages: [], pending: false, controller: null, seq: 0, suggestions: [] },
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
    if (response.status === 401) {
      const hadSession = state.auth.authenticated;
      if (hadSession) markSignedOut();
      if (!skipAuthDialog) {
        openAdminDialog(
          hadSession ? "Your session ended. Sign in to continue." : "Sign in to continue.",
          "login",
        );
      }
    }
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }

  return body;
}

/* -------------------------------------------------------------------------- */
/* Account access                                                             */
/* -------------------------------------------------------------------------- */

const AUTH_TABS = ["login", "register", "admin"];

function setAuthMessage(message, kind = "") {
  const node = $("auth-message");
  if (!node) return;
  node.textContent = message || "";
  node.classList.remove("ok", "error");
  if (kind) node.classList.add(kind);
  node.hidden = !message;
}

function setFormStatus(id, message, kind = "") {
  const node = $(id);
  if (!node) return;
  node.textContent = message || "";
  node.classList.remove("ok", "error");
  if (kind) node.classList.add(kind);
}

function setAdminStatus(message, kind = "") {
  setFormStatus("admin-status", message, kind);
}

function clearAuthForms() {
  for (const id of ["account-password", "register-password", "admin-password"]) {
    const field = $(id);
    if (field) field.value = "";
  }
  for (const id of ["account-status", "register-status", "admin-status"]) {
    setFormStatus(id, "");
  }
  setAuthMessage("");
}

function isOpenWorkspace(auth = state.auth) {
  return Boolean(auth.authenticated && auth.role === "admin" && auth.method === "none");
}

/* Visitors in an authenticated deployment must sign in before touching a
   photo at all: no file picker, no queue, no preview. Returns true when
   the caller should stop (and the sign-in dialog has been opened). */
function photoSignInRequired() {
  return Boolean(state.auth.required && !state.auth.authenticated);
}

function promptSignInForPhoto() {
  if (!photoSignInRequired()) return false;
  openAdminDialog("Sign in to analyze a photo.", "login");
  return true;
}

function showAuthForms() {
  return !state.auth.authenticated || isOpenWorkspace();
}

function renderAdminDialog() {
  const { authenticated, admin, method, role, email, tab } = state.auth;
  const tabs = $("auth-tabs");
  const session = $("admin-session");
  const note = $("admin-note");
  const form = $("admin-form");
  if (!tabs || !session || !form || !note) return;

  const authFormsVisible = showAuthForms();
  tabs.hidden = !authFormsVisible;
  session.hidden = !authenticated;

  if (authenticated) {
    const copy = $("account-session-copy");
    if (copy) {
      if (role === "user") {
        copy.textContent = `Signed in as ${email || "your account"}. Only your photos, findings, and chat are shown.`;
      } else if (method === "none") {
        copy.textContent =
          "Local workspace with open administrator access. Create or sign in to a normal account to keep data private.";
      } else {
        copy.textContent =
          "Signed in with administrator access. You can see the deployment-wide incident log and policies.";
      }
    }
    const addPolicies = $("admin-add-policies");
    if (addPolicies) addPolicies.hidden = !admin;
    const signout = $("admin-signout");
    if (signout) signout.hidden = role === "admin" && method === "none";
  }

  if (!authFormsVisible) {
    for (const panel of $$(".auth-panel")) panel.hidden = true;
    note.hidden = true;
    form.hidden = true;
    return;
  }

  const activeTab = AUTH_TABS.includes(tab) ? tab : "login";
  for (const button of $$("[data-auth-tab]")) {
    const active = button.dataset.authTab === activeTab;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", String(active));
  }
  for (const panel of $$(".auth-panel")) {
    panel.hidden = panel.id !== `auth-panel-${activeTab}`;
  }

  const adminReady = method === "password";
  form.hidden = !(activeTab === "admin" && adminReady);
  note.hidden = activeTab !== "admin" || adminReady;
  if (activeTab === "admin" && !adminReady) {
    if (method === "token") {
      note.textContent =
        "This deployment uses an API token for administrator actions. Send Authorization: Bearer <token> from your client. You can still use a normal account in the Sign in tab.";
    } else if (method === "none") {
      note.textContent =
        "This local deployment has no administrator credential, so admin actions are open.";
    } else {
      note.textContent =
        "Administrator password sign-in is not configured. Sign in with a normal account to use your private workspace.";
    }
  }
}

function openAdminDialog(message = "", tab = "") {
  if (AUTH_TABS.includes(tab)) state.auth.tab = tab;
  renderAdminDialog();
  setAuthMessage(message, message ? "error" : "");
  openDialog($("admin-dialog"));
  if (showAuthForms()) {
    const active = AUTH_TABS.includes(state.auth.tab) ? state.auth.tab : "login";
    const target =
      active === "admin" && state.auth.method === "password"
        ? $("admin-password")
        : active === "register"
          ? $("register-email")
          : active === "login"
            ? $("account-email")
            : null;
    setTimeout(() => target?.focus(), 60);
  }
}

function openAddPolicies() {
  if (!state.auth.admin) {
    openAdminDialog(
      "Administrator access is required to add or replace policy documents.",
      "admin",
    );
    return;
  }
  const adminDialog = $("admin-dialog");
  if (adminDialog?.open) closeDialog(adminDialog);
  setHint($("ingest-result"), "Markdown, plain text, or PDF.");
  openDialog($("ingest-dialog"));
  setTimeout(() => $("policy-files")?.focus(), 60);
}

function applyAuthUi() {
  const { admin, role, email, method } = state.auth;
  const label = $("api-access-label");
  if (label) {
    label.textContent =
      admin ? "Admin" : role === "user" ? email || "Account" : "Visitor";
  }
  const access = $("api-access");
  if (access) {
    access.title = admin
      ? method === "none"
        ? "Local open workspace"
        : "Administrator account"
      : role === "user"
        ? `Account: ${email || "signed in"}`
        : "Sign in or create an account";
  }
  const avatar = $("profile-avatar");
  if (avatar) {
    avatar.textContent = admin
      ? "A"
      : role === "user" && email
        ? email.charAt(0).toUpperCase()
        : "V";
  }
  access?.classList.toggle("is-admin", admin);
  access?.classList.toggle("is-user", role === "user");
  const accountStatus = $("settings-account-status");
  if (accountStatus) {
    accountStatus.textContent = admin
      ? method === "none"
        ? "Local open workspace"
        : "Signed in as administrator"
      : role === "user"
        ? `Signed in as ${email || "account"}`
        : "Not signed in";
  }
  for (const node of $$("[data-admin-only]")) node.hidden = !admin;
  const googleButton = $("google-signin");
  // Never offer Google sign-in to someone already signed in.
  if (googleButton) googleButton.hidden = !state.auth.google || state.auth.authenticated;
  renderAdminDialog();
}

function applyAuthStatus(status) {
  state.auth.required = Boolean(status.required);
  state.auth.authenticated = Boolean(status.authenticated);
  state.auth.role = status.role || (state.auth.authenticated ? "admin" : "visitor");
  state.auth.admin = state.auth.authenticated && state.auth.role === "admin";
  state.auth.email = status.email || "";
  state.auth.method = status.method || "none";
  state.auth.google = Boolean(status.google);
}

function authIdentity() {
  const { authenticated, role, email, method } = state.auth;
  return [authenticated ? "1" : "0", role, email || "", method].join("|");
}

async function loadAuth() {
  try {
    const status = await api("/auth/status", { skipAuthDialog: true });
    applyAuthStatus(status);
  } catch (error) {
    state.auth.required = false;
    state.auth.authenticated = false;
    state.auth.admin = false;
    state.auth.role = "visitor";
    state.auth.email = "";
    state.auth.method = "none";
    console.error(error);
  }
  applyAuthUi();
  return state.auth;
}

function clearPrivateData({ keepFrames = false } = {}) {
  state.reports = [];
  state.stats = null;
  state.statsError = 0;
  state.sidebar.recents = [];
  state.sidebar.recentsLoaded = false;
  state.sidebar.recentsError = 0;
  const detail = $("detail-body");
  detail?.replaceChildren();
  detail?.removeAttribute("data-event-id");
  const detailTitle = $("detail-title");
  if (detailTitle) detailTitle.textContent = "";
  $("detail-chips")?.replaceChildren();
  if ($("report-dialog")?.open) closeDialog($("report-dialog"));
  const list = $("report-list");
  if (list) list.replaceChildren();
  const count = $("log-count");
  if (count) count.textContent = "";
  if (!keepFrames && state.session.frames.length) clearSession();
  resetChat();
  try {
    localStorage.removeItem(REVIEWER_STORAGE);
  } catch {
    /* Clearing the reviewer hint is best effort. */
  }
  renderStats();
  renderSidebarRecents();
}

function markSignedOut() {
  if (!state.auth.authenticated) return;
  state.auth.authenticated = false;
  state.auth.admin = false;
  state.auth.role = "visitor";
  state.auth.email = "";
  clearPrivateData();
  applyAuthUi();
  announceAuthChange();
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
  if (savePreviews && state.auth.authenticated) await savePreviewFrames();
  await loadHealth();
  if (state.view === "reports") {
    await loadReports();
  } else {
    await Promise.all([loadStats(), loadSidebarRecents()]);
  }
  const detail = $("detail-body");
  if ($("report-dialog")?.open) {
    if (state.auth.authenticated && detail?.dataset.eventId) {
      await openReport(detail.dataset.eventId, { keepOpen: true });
    } else {
      detail?.removeAttribute("data-event-id");
      closeDialog($("report-dialog"));
    }
  }
}

let authChannel = null;
let authSyncInFlight = false;
let lastAuthSync = 0;
try {
  authChannel = "BroadcastChannel" in window ? new BroadcastChannel("vigil-auth") : null;
} catch {
  authChannel = null;
}

function announceAuthChange() {
  const stamp = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  if (authChannel) {
    try {
      authChannel.postMessage({ type: "auth-change", stamp });
    } catch {
      /* Cross-tab notification is best effort. */
    }
    return;
  }
  try {
    localStorage.setItem(AUTH_SYNC_KEY, stamp);
  } catch {
    /* Cross-tab notification is best effort. */
  }
}

async function syncAuthFromServer({ announce = false, force = false } = {}) {
  if (authSyncInFlight) return;
  if (!force && Date.now() - lastAuthSync < 1500) return;
  authSyncInFlight = true;
  lastAuthSync = Date.now();
  try {
    const before = authIdentity();
    const status = await api("/auth/status", { skipAuthDialog: true });
    applyAuthStatus(status);
    if (before !== authIdentity()) {
      clearPrivateData();
      applyAuthUi();
      await afterAdminChange();
      if (announce) toast("Account changed in another tab.");
    } else {
      applyAuthUi();
    }
  } catch (error) {
    console.error(error);
  } finally {
    authSyncInFlight = false;
  }
}

function initAuthSync() {
  if (authChannel) {
    authChannel.onmessage = (event) => {
      if (event.data?.type === "auth-change") {
        void syncAuthFromServer({ announce: true, force: true });
      }
    };
  } else {
    window.addEventListener("storage", (event) => {
      if (event.key === AUTH_SYNC_KEY) {
        void syncAuthFromServer({ announce: true, force: true });
      }
    });
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") void syncAuthFromServer();
  });
  window.addEventListener("focus", () => void syncAuthFromServer());
}

async function onSignedIn(status, message) {
  const hadSession = state.auth.authenticated;
  state.auth.authenticated = Boolean(status.authenticated);
  state.auth.required = true;
  state.auth.role = status.role || "admin";
  state.auth.admin = state.auth.authenticated && state.auth.role === "admin";
  state.auth.email = status.email || "";
  state.auth.tab = "login";
  clearAuthForms();
  if (hadSession) clearPrivateData();
  else clearPrivateData({ keepFrames: true });
  applyAuthUi();
  closeDialog($("admin-dialog"));
  toast(message);
  announceAuthChange();
  await loadAuth();
  await afterAdminChange({ savePreviews: true });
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
  setAuthMessage("");
  setAdminStatus("Signing in…");
  try {
    const body = await api("/auth/login", {
      method: "POST",
      body: JSON.stringify({ password }),
      skipAuthDialog: true,
    });
    field.value = "";
    setAdminStatus("");
    await onSignedIn(body, "Administrator access granted.");
  } catch (error) {
    setAdminStatus(error.message || "Sign-in failed.", "error");
    field.select();
  } finally {
    button.disabled = false;
  }
}

async function signInAccount(event) {
  event.preventDefault();
  const button = $("account-signin");
  const emailField = $("account-email");
  const passwordField = $("account-password");
  const email = emailField.value.trim();
  const password = passwordField.value;
  if (!email || !password) {
    setFormStatus("account-status", "Enter your email and password.", "error");
    (email ? passwordField : emailField).focus();
    return;
  }

  button.disabled = true;
  setAuthMessage("");
  setFormStatus("account-status", "Signing in…");
  try {
    const body = await api("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
      skipAuthDialog: true,
    });
    passwordField.value = "";
    setFormStatus("account-status", "");
    await onSignedIn(body, "Signed in.");
  } catch (error) {
    setFormStatus("account-status", error.message || "Sign-in failed.", "error");
    passwordField.select();
  } finally {
    button.disabled = false;
  }
}

async function registerAccount(event) {
  event.preventDefault();
  const button = $("register-create");
  const emailField = $("register-email");
  const passwordField = $("register-password");
  const email = emailField.value.trim();
  const password = passwordField.value;
  if (!email || password.length < 8) {
    setFormStatus(
      "register-status",
      "Enter an email and a password of at least 8 characters.",
      "error",
    );
    (email ? passwordField : emailField).focus();
    return;
  }

  button.disabled = true;
  setAuthMessage("");
  setFormStatus("register-status", "Creating your account…");
  try {
    const body = await api("/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password }),
      skipAuthDialog: true,
    });
    emailField.value = "";
    passwordField.value = "";
    setFormStatus("register-status", "");
    await onSignedIn(body, "Account created. Your workspace is private.");
  } catch (error) {
    setFormStatus("register-status", error.message || "Could not create the account.", "error");
    passwordField.select();
  } finally {
    button.disabled = false;
  }
}

async function signOut() {
  const button = $("admin-signout");
  button.disabled = true;
  setAuthMessage("");
  try {
    await api("/auth/logout", { method: "POST", skipAuthDialog: true });
    state.auth.authenticated = false;
    state.auth.admin = false;
    state.auth.role = "visitor";
    state.auth.email = "";
    clearPrivateData();
    applyAuthUi();
    announceAuthChange();
    await loadAuth();
    closeDialog($("admin-dialog"));
    toast("Signed out.");
    await afterAdminChange();
  } catch (error) {
    setAuthMessage(error.message || "Could not sign out.", "error");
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
    if (summary) {
      if (state.auth.required && !state.auth.authenticated) {
        summary.textContent = "Sign in to view saved incidents.";
      } else if (state.statsError) {
        summary.textContent = "Could not load the incident summary.";
      } else {
        summary.textContent = "Loading incidents…";
      }
    }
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
    state.stats = await api("/stats", { skipAuthDialog: true });
    state.statsError = 0;
  } catch (error) {
    state.stats = null;
    state.statsError = error.status || -1;
  }
  renderStats();
}

/* -------------------------------------------------------------------------- */
/* Sidebar lists                                                              */
/* -------------------------------------------------------------------------- */

function renderSidebarPinned() {
  const container = $("sidebar-pinned");
  if (!container) return;
  container.replaceChildren();
  if (!state.sidebar.policiesLoaded) {
    container.append(
      el("div", "sidebar-skeleton"),
      el("div", "sidebar-skeleton short"),
    );
    return;
  }
  const documents = state.sidebar.policies.slice(0, 3);
  if (!documents.length) {
    container.append(el("p", "sidebar-empty", "No policies"));
    return;
  }
  for (const document of documents) {
    const title = document.title || sourceLabel(document.source);
    const label = document.source ? sourceLabel(document.source) : title;
    const button = el("button", "sidebar-item sidebar-policy");
    button.type = "button";
    button.title = title;
    button.append(
      svgIcon("#i-file"),
      el("span", "sidebar-item-label", label),
    );
    button.addEventListener("click", () => openPinnedPolicy(document.source, title));
    container.append(button);
  }
}

async function loadSidebarPolicies() {
  try {
    const body = await api("/policies");
    state.sidebar.policies = body.documents || [];
  } catch (error) {
    state.sidebar.policies = [];
    console.error(error);
  }
  state.sidebar.policiesLoaded = true;
  renderSidebarPinned();
}

function renderSidebarRecents() {
  const container = $("sidebar-recents");
  if (!container) return;
  container.replaceChildren();
  if (!state.sidebar.recentsLoaded) {
    container.append(
      el("div", "sidebar-skeleton"),
      el("div", "sidebar-skeleton medium"),
      el("div", "sidebar-skeleton short"),
    );
    return;
  }
  const reports = state.sidebar.recents.slice(0, 5);
  if (!reports.length) {
    const locked = state.auth.required && !state.auth.authenticated;
    container.append(
      el("p", "sidebar-empty", locked ? "Sign in to view saved checks" : "No checks yet"),
    );
    return;
  }
  for (const report of reports) {
    const button = el("button", "sidebar-item sidebar-recent");
    button.type = "button";
    button.title = `${report.hazard_label} — ${formatShortDate(report.captured_at)}`;
    button.append(
      el("span", `recent-dot ${report.severity || ""}`),
      el("span", "sidebar-item-label", report.hazard_label || report.hazard || "Incident"),
    );
    button.addEventListener("click", () => openRecentReport(report.event_id));
    container.append(button);
  }
}

async function loadSidebarRecents() {
  try {
    state.sidebar.recents = await api("/reports?limit=6", { skipAuthDialog: true });
    state.sidebar.recentsError = 0;
  } catch (error) {
    state.sidebar.recents = [];
    state.sidebar.recentsError = error.status || -1;
  }
  state.sidebar.recentsLoaded = true;
  renderSidebarRecents();
}

function openRecentReport(eventId) {
  if (!eventId) return;
  navigate("reports");
  openReport(eventId);
}

async function openPinnedPolicy(source, title) {
  navigate("policies");
  if (!state.policy.loaded || state.policy.mode !== "library") await loadPolicyLibrary();
  let cards = $$("#policy-results .doc-card");
  for (let attempt = 0; !cards.length && attempt < 30; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, 60));
    cards = $$("#policy-results .doc-card");
  }
  const match = cards.find((card) => card.dataset.source === source) || cards[0];
  if (!match) return;
  match.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
  match.classList.add("is-highlighted");
  setTimeout(() => match.classList.remove("is-highlighted"), 1800);
  const heading = match.querySelector("h3");
  if (heading) heading.title = title;
}

function setSidebarCollapsed(collapsed) {
  document.body.classList.toggle("sidebar-collapsed", collapsed);
  const expand = $("sidebar-expand");
  if (expand) {
    expand.hidden = !collapsed;
    expand.setAttribute("aria-expanded", String(!collapsed));
  }
  try {
    localStorage.setItem("vigil-sidebar-collapsed", collapsed ? "1" : "0");
  } catch {
    /* Collapse persistence is optional. */
  }
  syncNavIndicator();
}

/* -------------------------------------------------------------------------- */
/* Navigation                                                                  */
/* -------------------------------------------------------------------------- */

const VIEWS = ["analyze", "reports", "policies", "admin"];
const VIEW_TITLES = {
  analyze: "ClearCite - Frame check",
  reports: "ClearCite - Incidents",
  policies: "ClearCite - Policy library",
  admin: "ClearCite - Admin monitoring",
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
    ensurePolicyLibrary();
  }
  if (view === "admin") {
    loadAdminMonitoring();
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

  // Completion is visible in the report itself; only failures get a line.
  if (failed.length) {
    setStatus(`${plural(failed.length, "photo")} failed`, true);
  } else {
    setStatus("");
  }
}

const DETECTION_LABELS = {
  person: "Person",
  worker: "Person",
  helmet: "Helmet",
  hardhat: "Helmet",
  "hard hat": "Helmet",
  "safety helmet": "Helmet",
  vest: "Hi-vis vest",
  "safety vest": "Hi-vis vest",
  "hi-vis": "Hi-vis vest",
  mask: "Face covering",
  "face mask": "Face covering",
  "face covering": "Face covering",
  respirator: "Face covering",
  machinery: "Plant",
  vehicle: "Vehicle",
  forklift: "Forklift",
  truck: "Truck",
  excavator: "Excavator",
  loader: "Loader",
  crane: "Crane",
  plant: "Plant",
  cone: "Safety cone",
  "safety cone": "Safety cone",
  "no-hardhat": "No head protection",
  "no-helmet": "No head protection",
  no_helmet: "No head protection",
  no_hardhat: "No head protection",
  "no-safety vest": "No hi-vis vest",
  "no-vest": "No hi-vis vest",
  no_vest: "No hi-vis vest",
  no_safety_vest: "No hi-vis vest",
  "no-mask": "No face covering",
  no_mask: "No face covering",
};

const NEGATIVE_DETECTIONS = new Set([
  "no-hardhat",
  "no-helmet",
  "no_helmet",
  "no_hardhat",
  "no-safety vest",
  "no-vest",
  "no_vest",
  "no_safety_vest",
  "no-mask",
  "no_mask",
]);

const HELMET_LABELS = new Set(["helmet", "hardhat", "hard hat", "safety helmet"]);
const VEST_LABELS = new Set(["vest", "safety vest", "hi-vis", "hi_vis"]);
const MASK_LABELS = new Set(["mask", "face mask", "face_mask", "face covering", "respirator"]);
const PLANT_LABELS = new Set([
  "machinery",
  "vehicle",
  "forklift",
  "truck",
  "excavator",
  "loader",
  "crane",
  "plant",
  "telehandler",
]);
const CONE_LABELS = new Set(["cone", "safety cone", "traffic cone"]);

function detectionName(label) {
  return DETECTION_LABELS[label] || String(label).replace(/[-_]/g, " ");
}

function labelColor(label) {
  if (NEGATIVE_DETECTIONS.has(label) || label.includes("violation")) {
    return DETECTION_COLORS.negative;
  }
  if (HELMET_LABELS.has(label)) return DETECTION_COLORS.helmet;
  if (VEST_LABELS.has(label)) return DETECTION_COLORS.vest;
  if (MASK_LABELS.has(label)) return DETECTION_COLORS.mask;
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

const ISSUE_SHORT_LABELS = {
  ppe_missing_helmet: "No helmet",
  ppe_missing_vest: "No hi-vis vest",
  ppe_missing_mask: "No face covering",
  unauthorized_zone: "Restricted zone",
  pedestrian_vehicle_proximity: "Too close to plant",
};

/* Map person bbox -> short issue labels from the frame's events. A person
   with no entry is compliant (wearing required PPE / no hazard) and gets
   no box at all — only people actually in violation are boxed. */
function personIssueMap(result) {
  const map = new Map();
  for (const event of result?.events || []) {
    if (!event.subject_bbox) continue;
    const key = event.subject_bbox.join(",");
    const labels = map.get(key) || [];
    const label = ISSUE_SHORT_LABELS[event.hazard] || event.hazard_label || event.hazard;
    if (label && !labels.includes(label)) labels.push(label);
    map.set(key, labels);
  }
  return map;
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
  const issuesByPerson = personIssueMap(result);
  const isPerson = (detection) => detection.label === "person" || detection.label === "worker";
  const isViolationPerson = (detection) =>
    isPerson(detection) && issuesByPerson.has(detection.bbox.join(","));
  // Only people actually in violation are boxed. Compliant people (wearing
  // their PPE) and positive PPE detections are not drawn — they are simply
  // counted in the summary line under the photo.
  const ordered = [...result.detections]
    .filter(
      (detection) =>
        DETECTION_LABELS[detection.label] &&
        (isViolationPerson(detection) ||
          NEGATIVE_DETECTIONS.has(detection.label) ||
          PLANT_LABELS.has(detection.label) ||
          CONE_LABELS.has(detection.label)),
    )
    .sort((a, b) => area(b) - area(a));

  for (const detection of ordered) {
    const [x1, y1, x2, y2] = detection.bbox;
    const x = x1 * rect.width;
    const y = y1 * rect.height;
    const w = (x2 - x1) * rect.width;
    const h = (y2 - y1) * rect.height;
    const color = isViolationPerson(detection) ? "#e5534b" : labelColor(detection.label);
    const dashed = NEGATIVE_DETECTIONS.has(detection.label);

    ctx.strokeStyle = color;
    ctx.lineWidth = isPerson(detection) ? 2 : 1.5;
    ctx.setLineDash(dashed ? [5, 4] : []);
    ctx.strokeRect(x, y, w, h);
    ctx.setLineDash([]);
  }

  const placed = [];
  const labelSize = rect.width < 420 ? 10 : 11;
  const labelHeight = labelSize + 8;
  ctx.font = `600 ${labelSize}px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`;
  for (const detection of ordered) {
    if (!isViolationPerson(detection) && !NEGATIVE_DETECTIONS.has(detection.label)) continue;

    const color = isViolationPerson(detection) ? "#e5534b" : labelColor(detection.label);
    const confidence = Math.round(detection.confidence * 100);
    const text = isViolationPerson(detection)
      ? (issuesByPerson.get(detection.bbox.join(",")) || []).join(" · ")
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

function renderDetectionSummary(detections, events = []) {
  const node = $("detection-summary");
  if (!detections.length) {
    node.hidden = true;
    return;
  }

  const counts = {
    person: 0,
    helmet: 0,
    vest: 0,
    mask: 0,
    plant: 0,
    cone: 0,
    negative: 0,
  };
  for (const detection of detections) {
    const label = detection.label;
    if (label === "person" || label === "worker") counts.person += 1;
    else if (HELMET_LABELS.has(label)) counts.helmet += 1;
    else if (VEST_LABELS.has(label)) counts.vest += 1;
    else if (MASK_LABELS.has(label)) counts.mask += 1;
    else if (PLANT_LABELS.has(label)) counts.plant += 1;
    else if (CONE_LABELS.has(label)) counts.cone += 1;
    else if (NEGATIVE_DETECTIONS.has(label)) counts.negative += 1;
  }

  const parts = [];
  if (counts.person) {
    parts.push(`${plural(counts.person, "person", "people")} detected`);
    const issuePersons = personIssueMap({ events }).size;
    if (issuePersons) parts.push(`${issuePersons} with issues`);
    const compliant = counts.person - issuePersons;
    if (compliant > 0) parts.push(`${compliant} compliant (no issue)`);
    else if (!issuePersons) parts.push("no issues found");
  }
  if (counts.helmet) parts.push(plural(counts.helmet, "helmet"));
  if (counts.vest) parts.push(plural(counts.vest, "hi-vis vest"));
  if (counts.mask) parts.push(plural(counts.mask, "face covering"));
  if (counts.plant) parts.push(plural(counts.plant, "plant item"));
  if (counts.cone) parts.push(plural(counts.cone, "safety cone"));

  node.hidden = parts.length === 0;
  node.textContent = parts.join(" · ");
}

function renderActiveFrame() {
  const frame = activeFrame();
  const preview = $("preview");
  const wrap = $("preview-wrap");
  const drop = $("drop");
  const frameMeta = $("frame-meta");
  const frameWarnings = $("frame-warnings");

  frameWarnings.hidden = true;
  frameWarnings.textContent = "";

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
  const shortName = frame.name.length > 28 ? `${frame.name.slice(0, 25)}…` : frame.name;
  frameMeta.textContent = result
    ? `${shortName} · ${result.frame.width}×${result.frame.height}`
    : shortName;
  frameMeta.title = frame.name;

  if (!result) {
    $("detection-summary").hidden = true;
    clearOverlay();
    return;
  }

  const warnings = result.image?.warnings || result.warnings || [];
  if (warnings.length) {
    frameWarnings.textContent = warnings.join(" ");
    frameWarnings.hidden = false;
  }

  renderDetectionSummary(result.detections, result.events || []);
  // Fresh analysis always starts with boxes visible over the original photo.
  const overlay = $("overlay");
  const toggle = $("overlay-toggle");
  if (overlay) overlay.style.display = "";
  if (toggle) {
    toggle.textContent = "Hide boxes";
    toggle.setAttribute("aria-pressed", "true");
  }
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
    el("p", null, saved ? `${scope}.` : `${scope} · not saved (sign in to save).`),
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

function setReportOpen(open) {
  const toggle = $("report-toggle");
  const body = $("report-body");
  if (!toggle || !body) return;
  body.hidden = !open;
  toggle.classList.toggle("is-open", open);
  toggle.setAttribute("aria-expanded", String(open));
  const label = $("report-reveal-label");
  if (label) label.textContent = open ? "Hide report" : "Show report";
}

function renderReportReveal(reports, done, scoped) {
  const node = $("report-reveal-summary");
  if (!node) return;
  const frames = state.session.frames;
  const active = activeFrame();
  const running = frames.find((frame) => frame.status === "running");
  const queued = frames.filter((frame) => frame.status === "queued");
  let text = "Findings appear here after a photo is checked.";

  if (frames.length) {
    if (running) {
      text = `Checking ${running.name}…`;
    } else if (queued.length && !done.length) {
      text = `${plural(queued.length, "photo")} queued`;
    } else if (!reports.length) {
      if (active?.status === "error") {
        text = "This photo could not be analyzed.";
      } else if (!done.length) {
        text = "Analyzing the photo…";
      } else if (!scoped.length && frames.length > 1) {
        text = "No findings for the current photo.";
      } else {
        text = "No hazards found. Every applicable rule passed.";
      }
    } else {
      const counts = severitySummary(reports);
      const bits = [plural(reports.length, "finding")];
      for (const severity of ["critical", "high", "medium", "low"]) {
        if (counts[severity]) bits.push(`${counts[severity]} ${severity}`);
      }
      const pending = reports.filter((report) => report.needs_human_review).length;
      if (pending) bits.push(`${pending} need${pending === 1 ? "s" : ""} review`);
      if (done.some((frame) => frame.result?.saved === false)) bits.push("preview only");
      text = bits.join(" · ");
    }
  }
  node.textContent = text;
}

function renderSessionReports() {
  renderChatContext();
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

  renderReportReveal(reports, done, scoped);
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
      el("p", null, "Add a site photo to check for hazards."),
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
      detail =
        "Hazards are checked against the safety rules and cited policy. With the AI model this can take up to a minute.";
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
  // Group by hazard: with many people in a photo, show one compact row per
  // issue type (count + Do now + clause) instead of dozens of full cards.
  // With few findings (<= 3) keep the familiar full cards.
  if (sorted.length > 3) {
    container.append(findingsGroups(sorted));
  } else {
    for (const { report, frame } of sorted) {
      container.append(reportCard(report, frame.result?.saved !== false));
    }
  }
  revealList(
    container,
    `reports:${sorted.map(({ report }) => report.event_id || report.frame_ref).join("|")}`,
  );
}

/* Grouped findings for crowded photos: one row per hazard type with the
   count, the immediate precaution and the top clause; expanding a group
   reveals one compact line per affected person. */
function findingsGroups(sorted) {
  const wrap = el("div", "findings-groups");
  const groups = new Map();
  for (const item of sorted) {
    const key = item.report.hazard;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  for (const [hazard, items] of groups) {
    const first = items[0].report;
    const group = el("details", "findings-group");
    const summary = el("summary", "findings-group-head");
    const left = el("span", "findings-group-main");
    left.append(
      el("span", `chip ${first.severity}`, first.severity),
      el("span", "findings-group-title", first.hazard_label || HAZARDS[hazard] || hazard),
      el("span", "findings-group-count", `× ${items.length}`),
    );
    const right = el("span", "findings-group-side");
    const topCitation = first.citations?.find((c) => c.applicable) || first.citations?.[0];
    if (topCitation) right.append(el("code", "findings-group-clause", topCitation.clause_id));
    if (items.some(({ report }) => report.needs_human_review)) {
      right.append(el("span", "badge review", "Needs review"));
    }
    summary.append(left, right);
    group.append(summary);

    const body = el("div", "findings-group-body");
    if (first.required_actions?.[0]) {
      const next = el("p", "report-next-step");
      next.append(
        el("strong", null, "Do now: "),
        document.createTextNode(first.required_actions[0]),
      );
      body.append(next);
    }
    for (const { report, frame } of items) {
      const row = el("button", "findings-person-row");
      row.type = "button";
      const citation = report.citations?.find((c) => c.applicable) || report.citations?.[0];
      row.append(
        el("span", "findings-person-title", report.hazard_label || report.hazard),
        el("span", "muted", `${percent(report.confidence)} certainty`),
      );
      if (citation) row.append(el("code", null, citation.clause_id));
      row.append(el("span", "findings-person-open", "Details ›"));
      row.addEventListener("click", () => openReport(report.event_id));
      body.append(row);
    }
    group.append(body);
    wrap.append(group);
  }
  return wrap;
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

function svgIcon(href) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", href);
  svg.append(use);
  return svg;
}

function citationCard(citation, { compact = false } = {}) {
  const card = el(
    "article",
    `citation-card ${citation.verified ? "is-verified" : "is-unverified"}${compact ? " compact" : ""}`,
  );

  const head = el("div", "citation-card-head");
  const identity = el("div", "citation-card-id");
  identity.append(el("code", "clause-id", citation.clause_id || "—"));
  identity.append(el("h4", "citation-card-title", citation.title || citation.source || "Policy clause"));
  head.append(identity);

  const flags = el("div", "citation-flags");
  if (citation.verified) flags.append(el("span", "flag verified", "Verified"));
  else if (citation.text) flags.append(el("span", "flag failed", "Unverified"));
  if (citation.quote_verified) flags.append(el("span", "flag quote", "Verbatim quote"));
  if (citation.applicable) flags.append(el("span", "flag applicable", "Applicable clause"));
  else if (citation.text) flags.append(el("span", "flag warn", "Topic not matched"));
  if (citation.synthetic) flags.append(el("span", "flag synthetic", "Synthetic demo corpus"));
  if (flags.childNodes.length) head.append(flags);
  card.append(head);

  const docBits = [citation.document_title || sourceLabel(citation.source)];
  if (citation.document_owner) docBits.push(citation.document_owner);
  if (citation.document_revision) docBits.push(citation.document_revision);
  if (citation.document_status) docBits.push(citation.document_status);
  card.append(el("p", "citation-doc", docBits.filter(Boolean).join(" · ")));
  if (citation.section_path) card.append(el("p", "citation-section", `Section: ${citation.section_path}`));

  if (citation.quote) {
    const quote = el("blockquote", "citation-quote");
    quote.append(
      el("span", "quote-mark", "“"),
      document.createTextNode(citation.quote),
      el("span", "quote-mark", "”"),
    );
    card.append(quote);
  }

  if (citation.text) {
    const full = el("div", "citation-text");
    full.append(el("span", "citation-text-label", "Full clause text"));
    const paragraph = el("p");
    appendInlineMarkup(paragraph, citation.text);
    full.append(paragraph);
    if (compact) {
      const more = el("details", "citation-more");
      more.append(el("summary", null, "Read full clause text"), full);
      card.append(more);
    } else {
      card.append(full);
    }
  } else if (!citation.quote) {
    card.append(el("p", "muted", "No clause text was available for this citation."));
  }
  return card;
}

const RULE_STATUS_LABELS = { pass: "Pass", warn: "Review", fail: "Fail" };
const RULE_STATUS_ICONS = { pass: "#i-check", warn: "#i-alert", fail: "#i-x" };

/* Plain-English version of each server check. The server's detailed
   wording stays available as the item's title (audit detail); users see
   one short line they can act on. */
function friendlyRuleCheck(check) {
  const status = RULE_STATUS_LABELS[check.status] ? check.status : "warn";
  const detail = String(check.detail || "");
  switch (check.id) {
    case "citation_resolution":
      return status === "pass"
        ? ["Policy clause found", "The cited clause exists in the policy library."]
        : ["Policy clause not found", "That clause was not in the retrieved policy — it was removed."];
    case "quote_verbatim":
      return status === "pass"
        ? ["Quote matches exactly", "The quoted words are copied word-for-word from the clause."]
        : ["Quote does not match", "The quoted words were not found in the clause."];
    case "clause_applicability":
      return status === "pass"
        ? ["Relevant to this hazard", "The clause is about this type of issue."]
        : ["Relevance unclear", "The clause may not be about this hazard — a person should check."];
    case "severity_floor":
      return status === "pass"
        ? ["Severity is correct", "Meets the minimum severity required for this hazard."]
        : ["Severity adjusted", "Raised to the minimum severity required for this hazard."];
    case "human_review": {
      if (status === "pass") return ["No human review needed", "Safe to log without a second check."];
      const lower = detail.toLowerCase();
      let reason = "A person should check this before action is taken.";
      if (lower.includes("confidence")) reason = "The AI was not confident enough — a person must check.";
      else if (lower.includes("critical")) reason = "Critical severity always needs a competent person.";
      else if (lower.includes("unavailable")) reason = "Automatic assessment was unavailable — manual review needed.";
      else if (lower.includes("not grounded") || lower.includes("invalid citation"))
        reason = "The policy citation could not be verified.";
      else if (lower.includes("severity raised")) reason = "Severity was raised to the policy minimum.";
      else if (lower.includes("applicable clause")) reason = "No clearly applicable clause was found.";
      return ["Needs human review", reason];
    }
    default:
      return [check.label || check.id || "Check", detail];
  }
}

function ruleChecksList(checks) {
  const list = el("ul", "rule-checks");
  for (const check of checks) {
    const status = RULE_STATUS_LABELS[check.status] ? check.status : "warn";
    const [title, shortDetail] = friendlyRuleCheck(check);
    const item = el("li", `rule-check ${status}`);
    if (check.detail) item.title = check.detail;
    const pill = el("span", `rule-status ${status}`);
    pill.append(svgIcon(RULE_STATUS_ICONS[status]), document.createTextNode(RULE_STATUS_LABELS[status]));
    const copy = el("div", "rule-copy");
    copy.append(el("strong", null, title), el("span", null, shortDetail));
    item.append(pill, copy);
    list.append(item);
  }
  return list;
}

function reportCard(report, saved = true) {
  const card = el("article", `report sev-${report.severity}`);
  const top = el("div", "report-top");
  top.append(
    el("span", `chip ${report.severity}`, report.severity),
    el("h3", null, report.hazard_label || HAZARDS[report.hazard] || report.hazard),
  );
  if (report.needs_human_review) top.append(el("span", "badge review", "Needs review"));

  card.append(top);

  if (report.required_actions?.length) {
    const next = el("p", "report-next-step");
    next.append(el("strong", null, "Do now: "), document.createTextNode(report.required_actions[0]));
    card.append(next);
  }

  if (report.citations?.length) {
    const basis = el("div", "report-basis");
    for (const citation of report.citations.slice(0, 2)) {
      const row = el("div", "report-basis-row");
      row.append(
        el("code", null, citation.clause_id),
        el("span", "report-basis-title", citation.title || "Policy clause"),
      );
      if (citation.verified) row.append(el("span", "flag verified", "Verified"));
      else row.append(el("span", "flag failed", "Unverified"));
      basis.append(row);
    }
    card.append(basis);
  }

  const details = el("details", "report-details");
  const summary = el("summary");
  const counts = [];
  if (report.required_actions?.length) {
    counts.push(plural(report.required_actions.length, "action"));
  }
  if (report.citations?.length) {
    counts.push(plural(report.citations.length, "policy citation"));
  }
  if (report.rule_checks?.length) {
    counts.push(plural(report.rule_checks.length, "rule check"));
  }
  summary.append(
    el("span", "report-details-label", "Evidence & next steps"),
    el("span", "report-details-count", counts.join(" · ") || "Details"),
  );
  details.append(summary);

  const body = el("div", "report-details-body");

  if (report.required_actions?.length) {
    const actions = el("div", "report-detail-block");
    actions.append(el("h4", null, "What to do now"));
    const list = el("ol", "actions numbered-actions");
    for (const action of report.required_actions) list.append(el("li", null, action));
    actions.append(list);
    body.append(actions);
  }

  const checks = el("div", "report-detail-block");
  checks.append(el("h4", null, "Safety checks"));
  if (report.rule_checks?.length) {
    checks.append(ruleChecksList(report.rule_checks));
  } else {
    checks.append(el("p", "muted", "No rule checks were recorded for this finding."));
  }
  body.append(checks);

  const cites = el("div", "report-detail-block");
  cites.append(el("h4", null, "Policy rule"));
  if (report.citations?.length) {
    for (const citation of report.citations) cites.append(citationCard(citation, { compact: true }));
  } else {
    cites.append(el("p", "muted", "No verified citations returned."));
  }
  body.append(cites);

  if (report.rationale) {
    const why = el("div", "report-detail-block");
    why.append(el("h4", null, "Why this severity"), el("p", null, report.rationale));
    body.append(why);
  }

  details.append(body);
  card.append(details);

  const foot = el("div", "report-foot");
  const open = el("button", "report-link", saved ? "Open incident →" : "Sign in to save →");
  open.type = "button";
  open.addEventListener("click", () => {
    if (!saved) {
      if (state.auth.authenticated) {
        toast("Saving this preview…");
        savePreviewFrames();
      } else {
        openAdminDialog(
          "Sign in to save this finding to your private workspace.",
          "login",
        );
      }
      return;
    }
    navigate("reports");
    openReport(report.event_id);
  });
  foot.append(open);
  if (!saved) {
    card.append(
      el("p", "muted preview-note", "Preview only — sign in to save this finding to your account."),
    );
  }
  card.append(foot);
  return card;
}

/* -------------------------------------------------------------------------- */
/* Policy chat                                                                */
/* -------------------------------------------------------------------------- */

const CHAT_WELCOME = "Ask about this photo, these findings, or the indexed policy.";
const CHAT_IMAGE_MAX_SIDE = 1024;
const CHAT_IMAGE_QUALITY = 0.82;
const CHAT_IMAGE_MAX_CHARS = 2500000;

function chatFindings() {
  return scopedReports().map(({ report }) => report);
}

function chatFrame() {
  const active = activeFrame();
  if (active?.result) return active;
  return scopedReports()[0]?.frame || active || null;
}

function chatDetectionSummary(detections, limit = 8) {
  const counts = new Map();
  for (const detection of detections || []) {
    const label = detectionName(detection.label);
    counts.set(label, (counts.get(label) || 0) + 1);
  }
  return [...counts.entries()]
    .slice(0, limit)
    .map(([label, count]) => `${count} ${label}`)
    .join(", ");
}

function chatDescription(frame, reports) {
  if (!frame?.result) return "";
  const result = frame.result;
  const width = result.frame?.width || result.image?.width || "?";
  const height = result.frame?.height || result.image?.height || "?";
  const bits = [`Photo ${frame.name} (${width}x${height}).`];
  const detections = result.detections || [];
  if (detections.length) {
    const summary = chatDetectionSummary(detections);
    bits.push(`${plural(detections.length, "detection")}: ${summary || "unlabeled objects"}.`);
  }
  if (reports.length) {
    const findingBits = reports.slice(0, 12).map((report) => {
      const label = report.hazard_label || HAZARDS[report.hazard] || report.hazard;
      const review = report.needs_human_review ? ", human review" : "";
      return `${label} (${report.severity}${review})`;
    });
    bits.push(`Findings: ${findingBits.join("; ")}.`);
  } else {
    bits.push("No hazards were flagged in this photo.");
  }
  const warnings = result.image?.warnings || result.warnings || [];
  if (warnings.length) bits.push(`Image notes: ${warnings.join(" ")}`);
  return bits.join(" ").slice(0, 1500);
}

function chatContextPayload() {
  const reports = chatFindings();
  const frame = chatFrame();
  return {
    frame_ref: String(frame?.name || frame?.result?.frame?.frame_ref || "").slice(0, 256),
    description: chatDescription(frame, reports),
    findings: reports.slice(0, 12).map((report) => {
      const clauseIds = [];
      for (const citation of report.citations || []) {
        const clauseId = String(citation.clause_id || "").slice(0, 32);
        if (clauseId && !clauseIds.includes(clauseId) && clauseIds.length < 8) {
          clauseIds.push(clauseId);
        }
      }
      return {
        hazard: String(report.hazard || "").slice(0, 64),
        hazard_label: String(report.hazard_label || HAZARDS[report.hazard] || "").slice(0, 160),
        severity: String(report.severity || "").slice(0, 16),
        summary: incidentSummary(report).slice(0, 600),
        required_actions: (report.required_actions || [])
          .slice(0, 8)
          .map((action) => String(action).slice(0, 240)),
        clause_ids: clauseIds,
        needs_human_review: Boolean(report.needs_human_review),
      };
    }),
  };
}

function loadChatImage(url) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("Could not load the photo for chat."));
    image.src = url;
  });
}

async function renderChatImage(frame) {
  if (!frame?.url) return "";
  const image = await loadChatImage(frame.url);
  const width = image.naturalWidth || image.width;
  const height = image.naturalHeight || image.height;
  if (!width || !height) return "";
  let scale = Math.min(1, CHAT_IMAGE_MAX_SIDE / Math.max(width, height));
  let quality = CHAT_IMAGE_QUALITY;
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    const context = canvas.getContext("2d");
    if (!context) return "";
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    const dataUrl = canvas.toDataURL("image/jpeg", quality);
    if (
      dataUrl.startsWith("data:image/jpeg;base64,") &&
      dataUrl.length <= CHAT_IMAGE_MAX_CHARS
    ) {
      return dataUrl;
    }
    scale *= 0.75;
    quality = Math.max(0.55, quality - 0.1);
  }
  return "";
}

function chatImageDataUrl(frame) {
  if (!frame?.url) return Promise.resolve("");
  if (frame.chatImageDataUrl) return Promise.resolve(frame.chatImageDataUrl);
  if (!frame.chatImagePromise) {
    frame.chatImagePromise = renderChatImage(frame)
      .then((value) => {
        frame.chatImageDataUrl = value;
        return value;
      })
      .catch(() => "")
      .finally(() => {
        frame.chatImagePromise = null;
      });
  }
  return frame.chatImagePromise;
}

function defaultChatSuggestions() {
  if (chatFindings().length) {
    return [
      "What is happening in this photo?",
      "What should I do first?",
      "Which clauses apply to these findings?",
    ];
  }
  return [
    "What PPE is required?",
    "Face covering rules",
    "Restricted-zone rules",
  ];
}

function renderChatContext() {
  const node = $("chat-context");
  if (!node) return;
  const reports = chatFindings();
  const frame = chatFrame();
  node.replaceChildren();

  if (reports.length) {
    const pill = el("span", "chat-context-pill live");
    pill.append(
      el("span", "context-dot"),
      document.createTextNode(`${frame?.name || "Current photo"} · ${plural(reports.length, "finding")}`),
    );
    const counts = severitySummary(reports);
    const order = Object.entries(counts).sort(
      (a, b) => (SEVERITY_ORDER[a[0]] ?? 9) - (SEVERITY_ORDER[b[0]] ?? 9),
    );
    node.append(pill);
    if (order.length) {
      node.append(
        el("span", "chat-context-note", order.map(([severity, count]) => `${count} ${severity}`).join(" · ")),
      );
    }
  } else if (frame) {
    const analyzing = frame.status !== "done" && frame.status !== "error";
    const pill = el("span", `chat-context-pill${analyzing ? " live" : ""}`);
    const label = analyzing ? `${frame.name} · checking` : `${frame.name} · no findings`;
    pill.append(el("span", "context-dot"), document.createTextNode(label));
    node.append(pill);
  } else {
    const pill = el("span", "chat-context-pill");
    pill.append(el("span", "context-dot"), document.createTextNode("Policy only"));
    node.append(pill);
  }

  if (state.chat.messages.length === 0 && !state.chat.pending) {
    state.chat.suggestions = defaultChatSuggestions();
    renderChatSuggestions();
  }
}

function renderChatAnswer(container, text) {
  const lines = String(text || "").split("\n");
  let list = null;
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      list = null;
      continue;
    }
    if (line.startsWith("- ")) {
      if (!list) {
        list = el("ul", "chat-list");
        container.append(list);
      }
      const item = el("li");
      appendInlineMarkup(item, line.slice(2));
      list.append(item);
      continue;
    }
    list = null;
    const paragraph = el("p");
    appendInlineMarkup(paragraph, line);
    container.append(paragraph);
  }
}

function chatAssistantRow(bodyChildren) {
  const row = el("div", "chat-message assistant");
  const avatar = el("span", "chat-avatar");
  avatar.append(svgIcon("#i-shield-check"));
  const body = el("div", "chat-body");
  body.append(...bodyChildren);
  row.append(avatar, body);
  return row;
}

function chatFollowUps(reply) {
  const asked = new Set(
    state.chat.messages
      .filter((message) => message.role === "user")
      .map((message) => String(message.content || "").trim().toLowerCase()),
  );
  const seen = new Set();
  const questions = [];
  for (const raw of reply?.follow_up_questions || []) {
    const question = String(raw || "").trim().slice(0, 120);
    const key = question.toLowerCase();
    if (!question || asked.has(key) || seen.has(key)) continue;
    seen.add(key);
    questions.push(question);
    if (questions.length === 3) break;
  }
  return questions;
}

function chatFollowUpRow(questions) {
  const row = el("div", "chat-followups");
  row.setAttribute("aria-label", "Suggested follow-up questions");
  for (const question of questions) {
    const button = el("button", "chat-suggestion chat-followup", question);
    button.type = "button";
    button.dataset.question = question;
    button.disabled = state.chat.pending;
    row.append(button);
  }
  return row;
}

function chatMessageElement(message, { latest = false } = {}) {
  if (message.role === "user") {
    const row = el("div", "chat-message user");
    row.append(el("div", "chat-bubble", message.content));
    return row;
  }

  if (message.welcome) {
    const bubble = el("div", "chat-bubble");
    renderChatAnswer(bubble, message.content);
    return chatAssistantRow([bubble]);
  }

  if (message.pending) {
    const bubble = el("div", "chat-bubble");
    const pending = el("div", "chat-pending");
    const dots = el("span", "typing-dots");
    for (let index = 0; index < 3; index += 1) dots.append(el("span"));
    pending.append(dots, el("span", null, "Checking policy…"));
    bubble.append(pending);
    return chatAssistantRow([bubble]);
  }

  if (message.error) {
    return chatAssistantRow([
      el("div", "chat-error", message.content || "The policy chat is unavailable right now."),
    ]);
  }

  const reply = message.reply;
  if (!reply) {
    const bubble = el("div", "chat-bubble");
    renderChatAnswer(bubble, message.content);
    return chatAssistantRow([bubble]);
  }

  const bubble = el("div", "chat-bubble");
  renderChatAnswer(bubble, reply.answer || message.content);
  const children = [bubble];

  const metaRow = el("div", "chat-meta-row");
  const mode = el(
    "span",
    `chat-mode${reply.mode === "model" ? " model" : ""}`,
    reply.mode === "model" ? "Model-assisted" : "Local policy responder",
  );
  mode.title = reply.model ? `Responder: ${reply.model}` : "";
  metaRow.append(mode);
  if (reply.grounded) metaRow.append(el("span", "badge grounded", "Grounded"));
  else if (!reply.citations?.length) metaRow.append(el("span", "badge", "No clause matched"));
  else metaRow.append(el("span", "badge review", "Check citations"));
  children.push(metaRow);

  if (reply.notice) children.push(el("div", "chat-notice", reply.notice));

  if (reply.citations?.length) {
    // Title dropdown: collapsed by default so answers stay scannable;
    // expands to the full citation cards.
    const citations = el("details", "chat-citations");
    const head = el("summary", "chat-citations-head");
    head.append(
      el("span", "chat-citations-label", `Citations · ${reply.citations.length}`),
      el("span", "chat-citations-chevron", "›"),
    );
    citations.append(head);
    const list = el("div", "chat-citations-list");
    for (const citation of reply.citations) list.append(citationCard(citation, { compact: true }));
    citations.append(list);
    children.push(citations);
  }

  if (latest) {
    const followUps = chatFollowUps(reply);
    if (followUps.length) children.push(chatFollowUpRow(followUps));
  }

  return chatAssistantRow(children);
}

function renderChatSuggestions() {
  const node = $("chat-suggestions");
  if (!node) return;
  node.replaceChildren();
  const showStarters = state.chat.messages.length === 0;
  node.hidden = !showStarters;
  if (!showStarters) return;
  const suggestions = state.chat.suggestions?.length
    ? state.chat.suggestions
    : defaultChatSuggestions();
  for (const question of suggestions.slice(0, 3)) {
    const button = el("button", "chat-suggestion", question);
    button.type = "button";
    button.dataset.question = question;
    button.disabled = state.chat.pending;
    node.append(button);
  }
}

function chatHeroElement() {
  const wrap = el("div", "chat-hero");
  wrap.append(el("h2", "chat-hero-title", "Check a site photo for safety risks"));
  const actions = el("div", "home-actions");
  const cards = [
    {
      key: "upload",
      icon: "#i-upload",
      title: "Upload photo",
      hint: "Choose, drop or paste an image",
    },
    {
      key: "camera",
      icon: "#i-camera",
      title: "Take site photo",
      hint: "Use this device's camera",
    },
    {
      key: "sample",
      icon: "#i-photo",
      title: "Try sample photo",
      hint: "See a check on a demo frame",
    },
  ];
  for (const card of cards) {
    const button = el("button", "home-action");
    button.type = "button";
    button.dataset.homeAction = card.key;
    const icon = el("span", "home-action-icon");
    icon.append(svgIcon(card.icon));
    const copy = el("span", "home-action-copy");
    copy.append(
      el("strong", "home-action-title", card.title),
      el("span", "home-action-hint", card.hint),
    );
    button.append(icon, copy);
    button.addEventListener("click", () => {
      if (promptSignInForPhoto()) return;
      if (card.key === "upload") $("file")?.click();
      else if (card.key === "camera") $("camera-file")?.click();
      else loadSample();
    });
    actions.append(button);
  }
  wrap.append(actions);
  return wrap;
}

/* The element that actually scrolls the conversation. In the workspace the
   photo, report and chat share one column, so the analyze grid scrolls;
   in chat-only mode the chat pane scrolls itself. */
function chatScroller() {
  // One scroll for everything: in the workspace the grid scrolls (photo,
  // report, chat and sticky composer together); chat-only mode scrolls
  // its own pane.
  const view = $("view-analyze");
  if (view?.classList.contains("is-workspace")) {
    return view.querySelector(".analyze-grid") || $("chat-scroll");
  }
  return $("chat-scroll");
}

function renderChat({ scroll = false } = {}) {
  const container = $("chat-messages");
  if (!container) return;
  const empty = state.chat.messages.length === 0 && !state.chat.pending;
  const hasFrames = state.session.frames.length > 0;
  container.replaceChildren();
  container.classList.toggle("is-empty", empty);
  container.classList.toggle("is-hero", empty && !hasFrames);
  $("policy-chat")?.classList.toggle("has-conversation", !empty);
  if (empty) {
    // Home shows the hero; in the workspace the photo + report speak for
    // themselves — no welcome bubble above the conversation.
    if (!hasFrames) container.append(chatHeroElement());
  }
  for (let index = 0; index < state.chat.messages.length; index += 1) {
    const message = state.chat.messages[index];
    const latest = index === state.chat.messages.length - 1 && !state.chat.pending;
    container.append(chatMessageElement(message, { latest }));
  }
  if (state.chat.pending) {
    container.append(chatMessageElement({ role: "assistant", pending: true }));
  }
  syncAnalyzeLayout();
  renderChatSuggestions();
  if (scroll) {
    requestAnimationFrame(() => {
      const scroller = chatScroller();
      if (!scroller) return;
      if (state.chat.pending) {
        scroller.scrollTop = scroller.scrollHeight;
        return;
      }
      const replies = scroller.querySelectorAll("#chat-messages .chat-message.assistant");
      const latest = replies[replies.length - 1];
      const tall = latest && latest.getBoundingClientRect().height > scroller.clientHeight * 0.8;
      if (tall) {
        const top =
          latest.getBoundingClientRect().top -
          scroller.getBoundingClientRect().top +
          scroller.scrollTop;
        scroller.scrollTop = Math.max(0, top - 4);
      } else {
        scroller.scrollTop = scroller.scrollHeight;
      }
    });
  }
}

function resizeChatInput() {
  const input = $("chat-input");
  if (!input) return;
  input.style.height = "auto";
  input.style.height = `${Math.min(Math.max(input.scrollHeight, 42), 126)}px`;
}

function updateChatSendState() {
  const send = $("chat-send");
  const input = $("chat-input");
  if (!send || !input) return;
  send.disabled = state.chat.pending || !input.value.trim();
}

async function sendChatMessage(text) {
  const input = $("chat-input");
  const raw = String(text ?? input?.value ?? "").trim();
  if (!raw || state.chat.pending) return;
  if (raw.length > 1000) {
    toast("Keep chat questions under 1,000 characters.", true);
    return;
  }

  const history = state.chat.messages
    .filter((message) => !message.error && message.content)
    .slice(-8)
    .map((message) => ({
      role: message.role,
      content: String(message.content).slice(0, 2000),
    }));
  const contextFrame = chatFrame();
  const payload = {
    message: raw,
    history,
    context: chatContextPayload(),
  };

  const token = ++state.chat.seq;
  state.chat.messages.push({ role: "user", content: raw });
  state.chat.pending = true;
  state.chat.controller = new AbortController();
  if (input) {
    input.value = "";
    resizeChatInput();
  }
  updateChatSendState();
  renderChat({ scroll: true });

  try {
    const imageDataUrl = await chatImageDataUrl(contextFrame);
    if (token !== state.chat.seq) return;
    if (imageDataUrl) payload.context.image_data_url = imageDataUrl;
    const reply = await api("/chat", {
      method: "POST",
      body: JSON.stringify(payload),
      signal: state.chat.controller.signal,
      skipAuthDialog: true,
    });
    if (token !== state.chat.seq) return;
    state.chat.messages.push({
      role: "assistant",
      content: reply.answer || "",
      reply,
    });
  } catch (error) {
    if (error.name === "AbortError" || token !== state.chat.seq) return;
    state.chat.messages.push({
      role: "assistant",
      error: true,
      content: error.message || "I couldn't reach the policy chat service. Please try again.",
    });
  } finally {
    if (token === state.chat.seq) {
      state.chat.pending = false;
      state.chat.controller = null;
      updateChatSendState();
      renderChat({ scroll: true });
      input?.focus();
    }
  }
}

function resetChat() {
  state.chat.controller?.abort();
  state.chat.seq += 1;
  // Also forget the server-side memory for signed-in users (best effort).
  if (state.auth.role === "user") {
    api("/chat/reset", { method: "POST", skipAuthDialog: true }).catch(() => {});
  }
  state.chat.messages = [];
  state.chat.pending = false;
  state.chat.controller = null;
  state.chat.suggestions = defaultChatSuggestions();
  const input = $("chat-input");
  if (input) {
    input.value = "";
    resizeChatInput();
  }
  const scroller = chatScroller();
  if (scroller) scroller.scrollTop = 0;
  updateChatSendState();
  renderChat();
  renderChatContext();
}

function wireChat() {
  const form = $("chat-form");
  const input = $("chat-input");
  if (!form || !input) return;
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    sendChatMessage();
  });
  input.addEventListener("input", () => {
    resizeChatInput();
    updateChatSendState();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    sendChatMessage();
  });
  $("chat-clear")?.addEventListener("click", resetChat);
  $("chat-suggestions")?.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-question]");
    if (button) sendChatMessage(button.dataset.question);
  });
  $("chat-messages")?.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-question]");
    if (button && !button.disabled) sendChatMessage(button.dataset.question);
  });
}

function initChat() {
  wireChat();
  state.chat.suggestions = defaultChatSuggestions();
  renderChat();
  renderChatContext();
  resizeChatInput();
  updateChatSendState();
}

function syncAnalyzeLayout() {
  const view = $("view-analyze");
  if (!view) return;
  const hasFrames = state.session.frames.length > 0;
  const chatting = state.chat.messages.length > 0 || state.chat.pending;
  view.classList.toggle("is-workspace", hasFrames);
  view.classList.toggle("is-chatting", !hasFrames && chatting);
  view.classList.toggle("is-home", !hasFrames && !chatting);
}

function refreshAnalyze() {
  const view = $("view-analyze");
  const hadFrames = Boolean(view?.classList.contains("is-workspace"));
  syncAnalyzeLayout();
  renderQueue();
  renderActiveFrame();
  renderSessionReports();
  renderSessionStatus();
  if (view && hadFrames !== (state.session.frames.length > 0)) renderChat();
}

function addFiles(fileList) {
  // Backstop for drop/paste/change entry points: visitors never queue a photo.
  if (promptSignInForPhoto()) return;
  const files = [...fileList];
  if (!files.length) return;

  const accepted = [];
  let notImages = 0;
  let unsupported = 0;
  let tooLarge = 0;
  for (const file of files) {
    const type = String(file.type || "").toLowerCase();
    const name = String(file.name || "");
    const typeOk = SUPPORTED_IMAGE_TYPES.includes(type);
    const extOk = SUPPORTED_IMAGE_EXTENSIONS.test(name);
    if (!typeOk && !extOk) {
      if (type.startsWith("image/") || UNSUPPORTED_IMAGE_EXTENSIONS.test(name)) unsupported += 1;
      else notImages += 1;
      continue;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      tooLarge += 1;
      continue;
    }
    accepted.push(file);
  }

  const problems = [];
  if (notImages) problems.push(`${plural(notImages, "file was", "files were")} not an image`);
  if (unsupported) problems.push("HEIC and other formats are not supported — export as JPEG, PNG, or WebP");
  if (tooLarge) problems.push(`${plural(tooLarge, "photo is", "photos are")} over the 15 MB upload limit`);
  if (problems.length) toast(`${problems.join(". ")}.`, true);
  if (!accepted.length) {
    if (!problems.length) setStatus("Choose JPEG, PNG, or WebP images.", true);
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
      if (frame.status === "done" && frame.result?.saved !== false) loadSidebarRecents();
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
  if (promptSignInForPhoto()) return;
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
  setReportOpen(false);
  refreshAnalyze();
  renderSessionReports();
}

/**
 * Start a fresh check: clear the active photo session, reset the conversation,
 * and open the home canvas ready for a new image or question.
 */
function startNewImageSpace() {
  navigate("analyze");
  if (state.session.frames.length) clearSession();
  resetChat();
  syncAnalyzeLayout();
  renderChat();
  renderChatContext();
  if (window.innerWidth > 900) {
    setTimeout(() => $("chat-input")?.focus(), 40);
  }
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

  if (report.rule_checks?.length) {
    lines.push("", "**Rule checks**", "");
    for (const check of report.rule_checks) {
      lines.push(`- ${check.label}: ${check.status.toUpperCase()} — ${check.detail}`);
    }
  }

  if (report.citations?.length) {
    lines.push("", "**Policy basis**", "");
    for (const citation of report.citations) {
      const document = [
        citation.document_title || citation.source,
        citation.document_owner,
        citation.document_revision,
      ]
        .filter(Boolean)
        .join(", ");
      const status = citation.verified ? "verified" : "unverified";
      lines.push(
        `- \`${citation.clause_id}\` ${citation.title} — ${document} (${status})`,
      );
      if (citation.quote) lines.push("", `  > ${citation.quote}`, "");
      if (citation.text) lines.push(`  Full clause: ${citation.text}`);
      if (citation.synthetic) lines.push("  Note: synthetic demonstration corpus, not statutory text.");
    }
  }
  return lines.join("\n");
}

function sessionMarkdown() {
  const frames = framesWithResults();
  const lines = [
    "# ClearCite analysis session",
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
    const imageWarnings = result.image?.warnings || result.warnings || [];
    if (imageWarnings.length) lines.push(`- Image notice: ${imageWarnings.join(" ")}`, "");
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

function logEmpty(message, actionLabel = "", onAction = null) {
  const node = append(el("div", "log-empty"), el("p", null, message));
  if (actionLabel && onAction) {
    const button = el("button", "btn btn-secondary btn-sm", actionLabel);
    button.type = "button";
    button.addEventListener("click", onAction);
    node.append(button);
  }
  return node;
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
    ...(report.citations || []).flatMap((citation) => [
      citation.clause_id,
      citation.title,
      citation.quote,
      citation.document_title,
    ]),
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
      api("/reports?limit=200", { skipAuthDialog: true }),
      api("/stats", { skipAuthDialog: true }),
    ]);
    state.reports = reports;
    state.stats = stats;
    state.statsError = 0;
    state.sidebar.recents = reports.slice(0, 5);
    state.sidebar.recentsLoaded = true;
    state.sidebar.recentsError = 0;
    renderStats();
    renderSidebarRecents();
    renderReportList({ animate: true });
  } catch (error) {
    const locked = error.status === 401 || error.status === 403;
    state.reports = [];
    if (locked) {
      state.stats = null;
      state.statsError = error.status;
      state.sidebar.recents = [];
      state.sidebar.recentsLoaded = true;
      state.sidebar.recentsError = error.status;
      renderStats();
      renderSidebarRecents();
    }
    $("log-count").textContent = "";
    $("report-list").replaceChildren(
      locked && state.auth.required && !state.auth.authenticated
        ? logEmpty(
            "Sign in to view the incident log.",
            "Sign in",
            () => openAdminDialog("", "login"),
          )
        : logEmpty(error.message || "Could not load the incident log."),
    );
  }
}

/* -------------------------------------------------------------------------- */
/* Admin monitoring (administrators only; server enforces require_admin)       */
/* -------------------------------------------------------------------------- */
const ACTIVITY_KIND_LABELS = {
  login: "Sign-in",
  login_failed: "Failed sign-in",
  register: "Registration",
  logout: "Sign-out",
  analyze: "Photo analysis",
  analyze_denied: "Blocked analysis",
  chat: "Chat",
  review: "Review",
  ingest: "Ingest",
};

function activityRow(item) {
  const row = el("div", "activity-row");
  const main = el("div", "activity-main");
  main.append(
    el("span", `activity-kind kind-${item.kind}`, ACTIVITY_KIND_LABELS[item.kind] || item.kind),
    el("span", "activity-detail", item.detail || ""),
  );
  const side = el("div", "activity-side");
  side.append(
    el("span", "activity-actor", item.actor || "unknown"),
    el("span", "activity-time", formatTimestamp(item.created_at)),
  );
  row.append(main, side);
  return row;
}

function renderAdminActivity(items) {
  const node = $("admin-activity");
  if (!node) return;
  node.replaceChildren();
  if (!items?.length) {
    node.append(el("p", "muted", "No activity recorded yet."));
    return;
  }
  for (const item of items) node.append(activityRow(item));
}

function renderAdminUsers(users) {
  const node = $("admin-users");
  if (!node) return;
  $("admin-users-count").textContent = users.length ? plural(users.length, "user") : "";
  node.replaceChildren();
  if (!users.length) {
    node.append(el("p", "muted", "No user accounts yet."));
    return;
  }
  const table = el("table", "admin-table");
  const head = el("tr");
  for (const label of ["User", "Joined", "Findings", "Needs review", "Chats", "Last active", ""]) {
    head.append(el("th", null, label));
  }
  table.append(el("thead", null, head));
  const body = el("tbody");
  for (const user of users) {
    const row = el("tr", "admin-user-row");
    row.tabIndex = 0;
    row.setAttribute("role", "button");
    row.setAttribute("aria-label", `Monitor ${user.email}`);
    row.append(
      el("td", "admin-user-email", user.email),
      el("td", null, formatShortDate(user.created_at)),
      el("td", null, String(user.reports ?? user.findings ?? 0)),
      el("td", null, String(user.needs_review ?? 0)),
      el("td", null, String(user.chats ?? 0)),
      el("td", null, user.last_activity_at ? formatTimestamp(user.last_activity_at) : "—"),
      el("td", null, "View ›"),
    );
    const open = () => loadAdminUserDetail(user.id);
    row.addEventListener("click", open);
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });
    body.append(row);
  }
  table.append(body);
  node.append(table);
}

function renderAdminStats(users, activity) {
  const node = $("admin-stats");
  if (!node) return;
  const totalReports = users.reduce((sum, u) => sum + (u.reports ?? u.findings ?? 0), 0);
  const totalChats = users.reduce((sum, u) => sum + (u.chats ?? 0), 0);
  const failed = activity.filter((item) => item.kind === "login_failed").length;
  const cards = [
    ["Users", users.length],
    ["Reports", totalReports],
    ["Needs review", users.reduce((sum, u) => sum + (u.needs_review ?? 0), 0)],
    ["Chats (stored)", totalChats],
    ["Failed sign-ins (shown)", failed],
  ];
  node.replaceChildren();
  for (const [label, value] of cards) {
    const card = el("div", "admin-stat-card");
    card.append(el("span", "admin-stat-value", String(value)), el("span", "admin-stat-label", label));
    node.append(card);
  }
}

async function loadAdminMonitoring() {
  if (!state.auth.admin) {
    const node = $("admin-activity");
    if (node) node.replaceChildren(el("p", "muted", "Administrator access required."));
    return;
  }
  try {
    const kind = $("admin-kind-filter")?.value || "";
    const query = kind ? `?kind=${encodeURIComponent(kind)}&limit=100` : "?limit=100";
    const [usersBody, activityBody] = await Promise.all([
      api("/admin/users"),
      api(`/admin/activity${query}`),
    ]);
    const users = usersBody.users || [];
    const activity = activityBody.activity || [];
    renderAdminUsers(users);
    renderAdminStats(users, activity);
    renderAdminActivity(activity);
  } catch (error) {
    const node = $("admin-activity");
    if (node) node.replaceChildren(el("p", "muted", error.message || "Could not load monitoring data."));
  }
}

async function loadAdminUserDetail(userId) {
  try {
    const detail = await api(`/admin/users/${userId}`);
    renderAdminUserDetail(detail);
  } catch (error) {
    toast(error.message || "Could not load user detail.", true);
  }
}

function renderAdminUserDetail(detail) {
  const card = $("admin-user-detail-card");
  const body = $("admin-user-detail");
  if (!card || !body) return;
  const { user, activity = [], reports = [], chats = [] } = detail;
  $("admin-user-detail-title").textContent = user.email;
  body.replaceChildren();

  const summary = el("p", "muted");
  summary.textContent =
    `Joined ${formatTimestamp(user.created_at)} · ${user.reports} reports · ` +
    `${user.needs_review} needing review · ${user.chats} chat turns stored`;
  body.append(summary);

  const activitySection = el("div", "admin-detail-block");
  activitySection.append(el("h4", null, "Recent activity"));
  if (activity.length) {
    for (const item of activity.slice(0, 20)) activitySection.append(activityRow(item));
  } else {
    activitySection.append(el("p", "muted", "No recorded activity for this user yet."));
  }
  body.append(activitySection);

  const reportsSection = el("div", "admin-detail-block");
  reportsSection.append(el("h4", null, "Recent reports"));
  if (reports.length) {
    for (const report of reports) {
      const row = el("button", "admin-report-row");
      row.type = "button";
      row.append(
        el("span", `chip ${report.severity}`, report.severity),
        el("span", "admin-report-title", report.hazard_label || report.hazard),
        el("span", "muted", formatShortDate(report.captured_at)),
      );
      if (report.needs_human_review) row.append(el("span", "badge review", "Needs review"));
      row.addEventListener("click", () => openReport(report.event_id));
      reportsSection.append(row);
    }
  } else {
    reportsSection.append(el("p", "muted", "No reports yet."));
  }
  body.append(reportsSection);

  const chatsSection = el("div", "admin-detail-block");
  chatsSection.append(el("h4", null, "Recent chat"));
  if (chats.length) {
    for (const turn of chats.slice(-20)) {
      const line = el("p", `admin-chat-line ${turn.role}`);
      line.append(el("strong", null, turn.role === "user" ? "User: " : "Assistant: "));
      line.append(document.createTextNode(String(turn.content || "").slice(0, 300)));
      chatsSection.append(line);
    }
  } else {
    chatsSection.append(el("p", "muted", "No stored chat turns for this user."));
  }
  body.append(chatsSection);
  card.hidden = false;
  card.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
}

function buildDetailMeta(report) {
  const grid = el("dl", "detail-meta");
  const entries = [
    ["Photo", report.frame_ref],
    ["Source", report.camera_id],
    ["Date & time", formatTimestamp(report.captured_at)],
    ["AI certainty", percent(report.confidence)],
    ["Policy verified", report.grounded ? "Yes" : "No"],
    ["Report ID", report.event_id],
  ];
  for (const [label, value] of entries) {
    const cell = el("div");
    cell.append(el("dt", null, label), el("dd", null, value));
    grid.append(cell);
  }
  return grid;
}

function detailSection(title, subtitle) {
  const section = el("section", "detail-section");
  section.append(el("h3", null, title));
  if (subtitle) section.append(el("p", "detail-section-sub", subtitle));
  return section;
}

/* One-glance verdict at the top of the opened report: can this finding be
   trusted as-is, or does a person need to check it first? */
function buildDetailVerdict(report) {
  const needsReview = Boolean(report.needs_human_review);
  const grounded = Boolean(report.grounded);
  const state = needsReview ? "is-review" : grounded ? "is-ok" : "is-warn";
  const icon = needsReview || !grounded ? "#i-alert" : "#i-shield-check";
  const title = needsReview
    ? "Needs a human check"
    : grounded
      ? "Verified against policy"
      : "Not fully verified";
  const text = needsReview
    ? "Do not act on this finding alone — a competent person should confirm it first."
    : grounded
      ? "Policy citations are verified. You can act on the required actions below."
      : "Some policy citations could not be verified — treat this finding with caution.";
  const box = el("div", `detail-verdict ${state}`);
  const iconWrap = el("span", "detail-verdict-icon");
  iconWrap.append(svgIcon(icon));
  const copy = el("div", "detail-verdict-copy");
  copy.append(el("strong", null, title), el("p", null, text));
  box.append(iconWrap, copy);
  return box;
}

function buildCitations(report) {
  const section = detailSection("Policy rule", "Exact words from the safety manual.");
  if (!report.citations?.length) {
    section.append(el("p", "muted", "No verified citations for this incident."));
    return section;
  }
  for (const citation of report.citations) {
    // Quote stays visible; the long full-clause paragraph starts collapsed.
    section.append(citationCard(citation, { compact: true }));
  }
  return section;
}

function buildRuleChecks(report) {
  const section = detailSection(
    "Safety checks",
    "Automatic checks done before this report can be trusted.",
  );
  if (report.rule_checks?.length) section.append(ruleChecksList(report.rule_checks));
  else section.append(el("p", "muted", "No rule checks were recorded for this incident."));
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

  if (!state.auth.authenticated) {
    const locked = el("div", "review-locked");
    const copy = el(
      "p",
      null,
      "Sign in to review findings in your workspace. Each account can only open and review its own incidents.",
    );
    const unlock = el("button", "btn btn-secondary btn-sm", "Sign in");
    unlock.type = "button";
    unlock.addEventListener("click", () => openAdminDialog("", "login"));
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
  const sessionEmail = state.auth.role === "user" ? state.auth.email : "";
  reviewer.value = sessionEmail || localStorage.getItem(REVIEWER_STORAGE) || "";
  if (sessionEmail) {
    reviewer.readOnly = true;
    reviewer.title = "Reviews are recorded against your signed-in account.";
  }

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
      const name = sessionEmail || reviewer.value.trim() || "console reviewer";
      if (!sessionEmail) localStorage.setItem(REVIEWER_STORAGE, name);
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
    buildDetailVerdict(report),
    buildDetailMeta(report),
  );

  container.append(buildRuleChecks(report));

  if (report.required_actions?.length) {
    const actions = detailSection(
      "What to do now",
      "Follow these steps to close this finding.",
    );
    const list = el("ol", "actions numbered-actions");
    for (const action of report.required_actions) list.append(el("li", null, action));
    actions.append(list);
    container.append(actions);
  }

  container.append(buildCitations(report));

  const rationale = detailSection(
    "Why this severity",
    "How the severity level was decided.",
  );
  rationale.append(el("p", null, report.rationale));
  container.append(rationale);

  const issues = report.trace?.issues || [];
  if (issues.length || !report.grounded) {
    const verification = el("section", "detail-section verification-note");
    verification.append(el("h3", null, "Verification notes"));
    if (!report.grounded) {
      verification.append(
        el(
          "p",
          null,
          "This incident is not fully grounded and is flagged for human review.",
        ),
      );
    }
    if (issues.length) {
      const list = el("ul");
      for (const issue of issues) list.append(el("li", null, issue));
      verification.append(list);
    }
    container.append(verification);
  }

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
    const body = await api(`/reports/${encodeURIComponent(eventId)}`, {
      skipAuthDialog: true,
    });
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

function renderPolicyNotice(library) {
  const notice = $("policy-notice");
  if (!notice) return;
  if (!library?.notice) {
    notice.hidden = true;
    notice.replaceChildren();
    return;
  }
  const copy = el("div", "notice-copy");
  copy.append(
    el("strong", null, "Synthetic demonstration corpus"),
    el("span", null, library.notice),
  );
  notice.replaceChildren(svgIcon("#i-alert"), copy);
  notice.hidden = false;
}

function clauseCard(clause, options = {}) {
  const card = el("article", "clause-card");
  const head = el("div", "clause-head");
  const identity = el("div", "clause-identity");
  identity.append(
    el("code", "clause-id", clause.clause_id || "—"),
    el("h4", null, clause.title || "Untitled clause"),
  );
  head.append(identity);
  if (options.score !== undefined && options.score !== null) {
    head.append(el("span", "clause-score", Number(options.score).toFixed(4)));
  }
  card.append(head);

  const text = el("p", "clause-text");
  appendInlineMarkup(text, clause.text || "");
  card.append(text);

  if (options.hazards?.length) {
    const tags = el("div", "clause-tags");
    for (const hazard of options.hazards) {
      tags.append(el("span", "tag", HAZARDS[hazard] || String(hazard).replace(/_/g, " ")));
    }
    card.append(tags);
  }

  const meta = el("div", "clause-meta");
  const docBits = [];
  if (clause.document_title) docBits.push(clause.document_title);
  if (clause.document_owner) docBits.push(clause.document_owner);
  if (clause.document_revision) docBits.push(clause.document_revision);
  if (clause.document_status) docBits.push(clause.document_status);
  if (!docBits.length) docBits.push(sourceLabel(clause.source));
  meta.append(el("span", "clause-source", docBits.join(" · ")));
  if (clause.synthetic ?? options.synthetic) {
    meta.append(el("span", "flag synthetic", "Synthetic demo corpus"));
  }
  if (options.bm25_score !== null && options.bm25_score !== undefined) {
    meta.append(el("span", "score-detail", `BM25 ${Number(options.bm25_score).toFixed(2)}`));
  }
  if (options.vector_score !== null && options.vector_score !== undefined) {
    meta.append(el("span", "score-detail", `vector ${Number(options.vector_score).toFixed(3)}`));
  }
  card.append(meta);
  return card;
}

function renderPolicyLibrary(body) {
  state.policy.library = body;
  state.policy.mode = "library";
  state.policy.query = "";
  state.sidebar.policies = body.documents || [];
  state.sidebar.policiesLoaded = true;
  renderSidebarPinned();
  renderPolicyNotice(body);
  const container = $("policy-results");
  const toggle = $("show-scores")?.closest(".check");
  if (toggle) toggle.hidden = true;
  $("policy-results-title").textContent = "Policy library";
  $("policy-clear").hidden = true;
  $("policy-meta").textContent = body.clause_count
    ? `${plural(body.clause_count, "clause")} · ${plural(body.documents?.length || 0, "document")}`
    : "";
  container.classList.add("hide-scores");
  container.replaceChildren();

  if (!body.documents?.length) {
    container.append(
      policyEmpty("No policy documents indexed yet.", "Add a document to build the policy library."),
    );
    revealList(container, "empty:library");
    return;
  }

  for (const document of body.documents) {
    const section = el("section", "doc-card");
    section.dataset.source = document.source || "";
    const head = el("header", "doc-head");
    const titleGroup = el("div", "doc-title");
    titleGroup.append(el("h3", null, document.title || sourceLabel(document.source)));
    const meta = el("p", "doc-meta");
    const metaBits = [];
    if (document.owner) metaBits.push(document.owner);
    if (document.revision) metaBits.push(document.revision);
    if (document.status) metaBits.push(document.status);
    metaBits.push(plural(document.clause_count || document.clauses?.length || 0, "clause"));
    meta.append(el("span", null, metaBits.join(" · ")));
    if (document.synthetic) meta.append(el("span", "flag synthetic", "Synthetic demo corpus"));
    titleGroup.append(meta);
    head.append(titleGroup);
    section.append(head);

    const list = el("div", "doc-clauses");
    for (const clause of document.clauses || []) {
      list.append(clauseCard(clause, { hazards: clause.hazards, synthetic: clause.synthetic }));
    }
    section.append(list);
    container.append(section);
  }
  revealList(
    container,
    `library:${body.documents.map((document) => document.source).join("|")}:${body.clause_count}`,
  );
}

function renderPolicyResults(body) {
  state.policy.body = body;
  state.policy.mode = "search";
  const container = $("policy-results");
  const chunks = body.chunks || [];
  const toggle = $("show-scores")?.closest(".check");
  if (toggle) toggle.hidden = false;
  $("policy-results-title").textContent = "Search results";
  $("policy-clear").hidden = false;
  container.classList.toggle("hide-scores", !$("show-scores").checked);
  $("policy-meta").textContent = chunks.length
    ? `${plural(chunks.length, "clause")} matching “${state.policy.query}”`
    : "";
  container.replaceChildren();

  if (!chunks.length) {
    container.append(policyEmpty("No clauses matched that query.", "Try a shorter phrase or a clause topic."));
    revealList(container, `empty:${state.policy.query}`);
    return;
  }

  for (const chunk of chunks) {
    container.append(
      clauseCard(chunk, {
        score: chunk.score,
        bm25_score: chunk.bm25_score,
        vector_score: chunk.vector_score,
        synthetic: chunk.synthetic,
      }),
    );
  }
  revealList(
    container,
    `chunks:${state.policy.query}:${chunks.map((chunk) => chunk.clause_id).join("|")}`,
  );
}

async function loadPolicyLibrary() {
  const token = ++state.policy.token;
  state.policy.mode = "library";
  state.policy.query = "";
  const input = $("policy-query");
  if (input) input.value = "";
  $("policy-results-title").textContent = "Policy library";
  $("policy-clear").hidden = true;
  $("policy-meta").textContent = "Loading…";
  try {
    const body = await api("/policies");
    if (token !== state.policy.token) return;
    state.policy.loaded = true;
    renderPolicyLibrary(body);
  } catch (error) {
    if (token !== state.policy.token) return;
    $("policy-meta").textContent = "";
    $("policy-results").replaceChildren(
      policyEmpty(error.message || "Could not load the policy library.", "Check the API and try again."),
    );
  }
}

async function runPolicySearch(query) {
  const trimmed = query.trim();
  if (!trimmed) {
    await loadPolicyLibrary();
    return;
  }

  state.policy.query = trimmed;
  state.policy.loaded = true;
  state.policy.mode = "search";
  const token = ++state.policy.token;
  $("policy-results-title").textContent = "Search results";
  $("policy-clear").hidden = false;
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

function ensurePolicyLibrary() {
  if (state.policy.loaded) return;
  loadPolicyLibrary();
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
    const activeQuery = state.policy.mode === "search" ? state.policy.query : "";
    await loadPolicyLibrary();
    if (activeQuery) {
      $("policy-query").value = activeQuery;
      await runPolicySearch(activeQuery);
    }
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
    "# ClearCite incident log",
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
      `clearcite-incidents-${dateSlug()}.json`,
      JSON.stringify(reports, null, 2),
      "application/json",
    );
  } else {
    downloadFile(
      `clearcite-incidents-${dateSlug()}.md`,
      reportsMarkdown(reports),
      "text/markdown",
    );
  }
  toast(`Exported ${plural(reports.length, "report")}.`);
}

/* -------------------------------------------------------------------------- */
/* Theme                                                                      */
/* -------------------------------------------------------------------------- */

const THEME_PALETTES = ["graphite", "midnight", "pine", "espresso", "black"];

function currentTheme() {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

function currentPalette() {
  const palette = document.documentElement.dataset.palette;
  return THEME_PALETTES.includes(palette) ? palette : "graphite";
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

function syncThemeSettings() {
  const palette = currentPalette();
  for (const option of $$(".theme-option[data-palette-option]")) {
    const input = option.querySelector('input[name="theme-palette"]');
    const selected = option.dataset.paletteOption === palette;
    option.classList.toggle("is-selected", selected);
    if (input) input.checked = selected;
  }
  const light = $("settings-light-theme");
  if (light) light.checked = currentTheme() === "light";
}

function setTheme(theme) {
  document.documentElement.dataset.theme = theme === "dark" ? "dark" : "light";
  try {
    localStorage.setItem("vigil-theme", currentTheme());
  } catch {
    /* Theme persistence is optional. */
  }
  syncThemeButton();
  syncThemeSettings();
}

function setPalette(palette) {
  const next = THEME_PALETTES.includes(palette) ? palette : "graphite";
  document.documentElement.dataset.palette = next;
  try {
    localStorage.setItem("vigil-theme-palette", next);
  } catch {
    /* Theme persistence is optional. */
  }
  if (currentTheme() !== "dark") {
    setTheme("dark");
  } else {
    syncThemeSettings();
  }
}

function toggleTheme() {
  setTheme(currentTheme() === "dark" ? "light" : "dark");
}

function wireTheme() {
  $("theme-toggle")?.addEventListener("click", toggleTheme);
  $("settings-toggle")?.addEventListener("click", () => {
    syncThemeSettings();
    openDialog($("settings-dialog"));
  });
  $("settings-account-button")?.addEventListener("click", () => {
    closeDialog($("settings-dialog"));
    openAdminDialog("", state.auth.authenticated ? "" : "login");
  });
  $("admin-refresh")?.addEventListener("click", () => loadAdminMonitoring());
  $("admin-kind-filter")?.addEventListener("change", () => loadAdminMonitoring());
  for (const input of $$('input[name="theme-palette"]')) {
    input.addEventListener("change", () => setPalette(input.value));
    input.addEventListener("click", () => {
      if (currentTheme() === "light") setPalette(input.value);
    });
  }
  $("settings-light-theme")?.addEventListener("change", (event) => {
    setTheme(event.target.checked ? "light" : "dark");
  });
  syncThemeButton();
  syncThemeSettings();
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
  $("sidebar-collapse")?.addEventListener("click", () => setSidebarCollapsed(true));
  $("sidebar-expand")?.addEventListener("click", () => setSidebarCollapsed(false));
  $("new-image")?.addEventListener("click", startNewImageSpace);
  $("sidebar-search")?.addEventListener("click", () => {
    setSidebar(false);
    navigate("policies");
    setTimeout(() => {
      const input = $("policy-query");
      input?.focus();
      input?.select();
    }, 80);
  });
  if (window.innerWidth <= 900) {
    try {
      if (localStorage.getItem("vigil-sidebar-collapsed") === "1") {
        document.body.classList.remove("sidebar-collapsed");
      }
    } catch {
      /* Ignore storage failures. */
    }
  } else {
    try {
      if (localStorage.getItem("vigil-sidebar-collapsed") === "1") setSidebarCollapsed(true);
    } catch {
      /* Ignore storage failures. */
    }
  }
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
  const cameraInput = $("camera-file");
  const drop = $("drop");
  const upload = $("upload");
  const replace = $("replace");
  const sample = $("sample");
  const preview = $("preview");
  const previewWrap = $("preview-wrap");

  // Photo controls are <label for=...> elements so the browser opens the
  // picker itself. Only keyboard activation and the dropzone background need
  // help.
  for (const [control, picker] of [
    [upload, input],
    [replace, input],
    [$("camera"), cameraInput],
    [$("camera-replace"), cameraInput],
  ]) {
    if (!control) continue;
    control.addEventListener("click", (event) => {
      if (promptSignInForPhoto()) event.preventDefault();
    });
    control.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      if (promptSignInForPhoto()) return;
      picker.click();
    });
  }
  drop.addEventListener("click", (event) => {
    if (event.target.closest("button, label, a, input")) return;
    if (promptSignInForPhoto()) return;
    input.click();
  });

  input.addEventListener("change", () => {
    addFiles(input.files || []);
    input.value = "";
  });
  cameraInput.addEventListener("change", () => {
    addFiles(cameraInput.files || []);
    cameraInput.value = "";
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

  // The home canvas has no visible dropzone, so accept photos dropped anywhere
  // on the analyze view in addition to the workspace dropzone/preview targets.
  const analyzeView = $("view-analyze");
  let dragDepth = 0;
  const hasFiles = (event) => Array.from(event.dataTransfer?.types || []).includes("Files");
  window.addEventListener("dragenter", (event) => {
    if (state.view !== "analyze" || !hasFiles(event)) return;
    dragDepth += 1;
    analyzeView?.classList.add("is-drag-over");
  });
  window.addEventListener("dragleave", (event) => {
    if (state.view !== "analyze" || !hasFiles(event)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) analyzeView?.classList.remove("is-drag-over");
  });
  window.addEventListener("drop", (event) => {
    dragDepth = 0;
    analyzeView?.classList.remove("is-drag-over");
    if (state.view !== "analyze") return;
    const files = [...(event.dataTransfer?.files || [])];
    if (!files.length) return;
    event.preventDefault();
    addFiles(files);
  });

  document.addEventListener("paste", (event) => {
    if (state.view !== "analyze") return;
    const target = event.target;
    if (target instanceof HTMLElement && target.closest("input, textarea, [contenteditable='true']")) {
      return;
    }
    const clipboard = event.clipboardData;
    if (!clipboard) return;
    const pasted = [...(clipboard.files || [])];
    if (!pasted.length) {
      for (const item of clipboard.items || []) {
        if (item.kind !== "file" || !String(item.type).startsWith("image/")) continue;
        const file = item.getAsFile();
        if (file) pasted.push(file);
      }
    }
    if (!pasted.length) return;
    event.preventDefault();
    addFiles(pasted);
  });

  $("overlay-toggle")?.addEventListener("click", () => {
    const overlay = $("overlay");
    const toggle = $("overlay-toggle");
    if (!overlay || !toggle) return;
    const hide = overlay.style.display !== "none";
    overlay.style.display = hide ? "none" : "";
    toggle.textContent = hide ? "Show boxes" : "Hide boxes";
    toggle.setAttribute("aria-pressed", String(!hide));
  });
  sample.addEventListener("click", loadSample);
  $("dropzone-pick")?.addEventListener("click", () => {
    if (!promptSignInForPhoto()) input.click();
  });
  $("add-frames")?.addEventListener("click", () => {
    if (!promptSignInForPhoto()) input.click();
  });
  $("clear-session").addEventListener("click", clearSession);
  $("report-toggle").addEventListener("click", () => {
    setReportOpen($("report-body").hidden);
  });
  $("scope-toggle").addEventListener("click", () => {
    state.session.showAll = !state.session.showAll;
    renderSessionReports();
  });
  $("export-session").addEventListener("click", () => {
    if (!framesWithResults().length) return;
    downloadFile(
      `clearcite-session-${dateSlug()}.md`,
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
  $("policy-clear")?.addEventListener("click", loadPolicyLibrary);
  $("ingest-form").addEventListener("submit", ingestPolicies);
}

function wireDialogs() {
  for (const button of $$("[data-close]")) {
    button.addEventListener("click", () => closeDialog($(button.dataset.close)));
  }
  for (const button of $$("[data-open-dialog]")) {
    button.addEventListener("click", () => openDialog($(button.dataset.openDialog)));
  }
  for (const button of $$("[data-add-policies]")) {
    button.addEventListener("click", openAddPolicies);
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
  $("account-form")?.addEventListener("submit", signInAccount);
  $("register-form")?.addEventListener("submit", registerAccount);
  $("admin-signout")?.addEventListener("click", signOut);
  $("google-signin")?.addEventListener("click", () => {
    window.location.href = "/auth/google/login";
  });
  $("admin-password")?.addEventListener("input", () => setAdminStatus(""));
  $("account-password")?.addEventListener("input", () => setFormStatus("account-status", ""));
  $("account-email")?.addEventListener("input", () => setFormStatus("account-status", ""));
  $("register-password")?.addEventListener("input", () => setFormStatus("register-status", ""));
  $("register-email")?.addEventListener("input", () => setFormStatus("register-status", ""));
  for (const tab of $$("[data-auth-tab]")) {
    tab.addEventListener("click", () => {
      const next = tab.dataset.authTab;
      if (!AUTH_TABS.includes(next)) return;
      state.auth.tab = next;
      setAuthMessage("");
      renderAdminDialog();
      const target =
        next === "register"
          ? $("register-email")
          : next === "admin" && state.auth.method === "password"
            ? $("admin-password")
            : next === "login"
              ? $("account-email")
              : null;
      target?.focus();
    });
  }
}

async function init() {
  wireTheme();
  initAuth();
  initAuthSync();
  wireNavigation();
  wireAnalyze();
  wireReports();
  wirePolicies();
  wireDialogs();
  initChat();

  await loadAuth();
  loadHealth();
  loadStats();
  loadSidebarPolicies();
  loadSidebarRecents();
  syncAnalyzeLayout();
  showView(readView());

  if (new URLSearchParams(window.location.search).has("sample")) {
    loadSample();
  }

  if (new URLSearchParams(window.location.search).get("auth_error") === "google") {
    openAdminDialog(
      "Google sign-in failed or was cancelled. Please try again or sign in with your email.",
      "login",
    );
    history.replaceState(null, "", window.location.pathname + window.location.hash);
  }
}

init();
