from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from vigil.api.main import create_app
from vigil.config import Settings


@pytest.fixture
def client(settings: Settings) -> TestClient:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def test_app_page_is_served(client: TestClient) -> None:
    page = client.get("/app/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert "ClearCite" in page.text
    assert "Vigil" not in page.text
    assert "Add a site photo" in page.text
    assert "Policy library" in page.text
    assert 'id="upload"' in page.text
    assert 'id="replace"' in page.text
    assert page.text.count('for="file"') >= 2
    assert 'id="session-summary"' in page.text
    assert 'id="theme-toggle"' in page.text
    assert 'id="ingest-dialog"' in page.text
    assert 'id="admin-dialog"' in page.text
    assert 'id="admin-password"' in page.text
    assert 'id="policy-notice"' in page.text
    assert 'id="policy-results-title"' in page.text
    assert 'value="ppe_missing_mask"' in page.text
    assert 'id="view-system"' not in page.text
    assert 'class="app-statusbar"' not in page.text
    assert "Where your data lives" not in page.text


def test_visitor_photo_entry_points_prompt_sign_in(client: TestClient) -> None:
    """Visitors get the sign-in dialog from every photo entry point — the
    file picker never opens and nothing is queued for them."""
    script = client.get("/app/app.js").text
    assert "function photoSignInRequired()" in script
    assert "function promptSignInForPhoto()" in script
    assert 'openAdminDialog("Sign in to analyze a photo.", "login")' in script
    # Home cards (upload / camera / sample) check before acting.
    assert "if (promptSignInForPhoto()) return;" in script
    # Backstop for drop/paste/change, and the sample loader.
    assert "async function loadSample()" in script
    # Label/photo controls prevent the picker opening for visitors.
    assert "if (promptSignInForPhoto()) event.preventDefault();" in script


def test_report_detail_uses_plain_language(client: TestClient) -> None:
    """The opened report speaks plainly: short check wording, simple meta
    labels, and the full clause text collapsed behind a details toggle."""
    script = client.get("/app/app.js").text
    assert "function friendlyRuleCheck(check)" in script
    for friendly in (
        "Policy clause found",
        "Quote matches exactly",
        "Relevant to this hazard",
        "Severity is correct",
        "Needs human review",
        "AI certainty",
        "Policy verified",
        "Report ID",
        '"Safety checks"',
        "function buildDetailVerdict(report)",
        "Needs a human check",
        "Verified against policy",
        '"What to do now"',
        "numbered-actions",
        '"Policy rule"',
    ):
        assert friendly in script, friendly
    assert "citationCard(citation, { compact: true })" in script
    styles = client.get("/app/styles.css").text
    assert ".detail-verdict" in styles
    assert ".numbered-actions li::before" in styles
    # Overlay: only violating people are boxed (labelled with the issue);
    # compliant people are counted in words, not boxed.
    assert "function personIssueMap(result)" in script
    assert "compliant (no issue)" in script
    assert "with issues" in script
    assert "report-next-step" in script
    assert ".report-next-step" in styles
    # Chat column stays centered in chat-only mode; workspace hides the
    # welcome bubble + starter chips; original photo can be unboxed.
    assert ".view-analyze.is-chatting .chat-card" in styles
    assert "welcome: true, content: CHAT_WELCOME" not in script
    assert 'id="overlay-toggle"' in client.get("/app/").text
    assert "Hide boxes" in script and "Show boxes" in script


def test_settings_has_account_access_and_no_corner_lock(client: TestClient) -> None:
    page = client.get("/app/").text
    script = client.get("/app/app.js").text
    styles = client.get("/app/styles.css").text
    assert "<title>ClearCite - Frame check</title>" in page
    assert "ClearCite —" not in page
    script = client.get("/app/app.js").text
    assert "ClearCite —" not in script
    assert 'id="settings-account-button"' in page
    assert 'id="settings-account-status"' in page
    assert "settings-account-button" in script
    # Google button disappears once signed in.
    assert "googleButton.hidden = !state.auth.google || state.auth.authenticated" in script
    assert ".settings-account-row" in styles
    assert "analyze-corner" not in page
    assert "analyze-corner" not in styles


def test_root_redirects_to_app(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code in {302, 307, 308}
    assert response.headers["location"] == "/app/"


def test_legacy_demo_urls_redirect_to_app(client: TestClient) -> None:
    page = client.get("/demo/", follow_redirects=False)
    assert page.status_code == 308
    assert page.headers["location"] == "/app/"

    sample = client.get("/demo/?sample=1", follow_redirects=False)
    assert sample.headers["location"] == "/app/?sample=1"

    asset = client.get("/demo/app.js", follow_redirects=False)
    assert asset.headers["location"] == "/app/app.js"


def test_app_assets_are_available(client: TestClient) -> None:
    for path in (
        "/app/styles.css",
        "/app/app.js",
        "/app/favicon.svg",
        "/app/site-two-workers.jpg",
        "/app/vendor/tabler/tabler.min.css",
        "/app/vendor/fonts/inter-400-normal.woff2",
        "/app/vendor/fonts/newsreader-400-normal.woff2",
    ):
        assert client.get(path).status_code == 200, path


def test_app_signs_in_with_the_session_cookie(client: TestClient) -> None:
    """The console signs in with a password, not a pasted bearer token."""
    page = client.get("/app/").text
    assert 'id="admin-password"' in page
    assert 'id="admin-signout"' in page
    script = client.get("/app/app.js").text
    assert "/auth/login" in script
    assert 'credentials: "same-origin"' in script
    assert 'set("Authorization"' not in script
    assert "sessionStorage" not in script


def test_app_supports_paste_and_camera_capture(client: TestClient) -> None:
    page = client.get("/app/").text
    script = client.get("/app/app.js").text
    assert 'id="camera-file"' in page
    assert 'capture="environment"' in page
    assert 'id="camera"' in page
    assert 'id="frame-warnings"' in page
    assert 'accept="image/jpeg,image/png,image/webp"' in page
    assert 'addEventListener("paste"' in script
    assert "clipboardData" in script


def test_app_renders_readable_policy_library_and_rule_checks(client: TestClient) -> None:
    """Regulations are readable cards: full clause, metadata, quote and checks."""
    script = client.get("/app/app.js").text
    styles = client.get("/app/styles.css").text
    assert 'api("/policies")' in script
    assert "citationCard" in script
    assert "ruleChecksList" in script
    assert "report.rule_checks" in script
    assert "clauseCard" in script
    assert "Full clause text" in script
    assert "Synthetic demo corpus" in script
    assert "@font-face" in styles
    assert "Newsreader" in styles
    assert "Inter" in styles


def test_app_renders_a_grounded_policy_chat_below_photo_and_report(
    client: TestClient,
) -> None:
    page = client.get("/app/").text
    script = client.get("/app/app.js").text
    styles = client.get("/app/styles.css").text
    for hook in (
        'id="policy-chat"',
        'id="chat-title"',
        'id="chat-context"',
        'id="chat-messages"',
        'id="chat-form"',
        'id="chat-input"',
        'id="chat-send"',
        'id="chat-clear"',
        'id="chat-suggestions"',
    ):
        assert hook in page, hook
    assert 'api("/chat"' in script
    assert "image_data_url" in script
    assert "chatImageDataUrl" in script
    assert "canvas.toDataURL" in script
    assert "citationCard" in script
    assert "chat-context" in styles
    assert ".chat-composer" in styles


def test_workspace_scrolls_photo_and_report_above_a_pinned_policy_chat(
    client: TestClient,
) -> None:
    """The workspace is one continuous chat column: photo, report and chat
    answers share a single scroller, with the composer sticky at its bottom."""
    page = client.get("/app/").text
    script = client.get("/app/app.js").text
    styles = client.get("/app/styles.css").text
    assert "grid-template-columns: minmax(0, 1fr) minmax(380px, 420px);" not in styles
    assert (
        page.index('class="card app-card frame-card"')
        < page.index('class="card app-card results-card"')
        < page.index('id="policy-chat"')
    )
    for hook in (
        'id="report-toggle"',
        'aria-controls="report-body"',
        'aria-expanded="false"',
        'id="report-body" class="results-body report-body" hidden',
        'id="report-reveal-summary"',
        'id="report-reveal-label"',
        ">Show report<",
    ):
        assert hook in page, hook

    def rule(selector: str) -> str:
        start = styles.index(selector)
        return styles[start : styles.index("}", start)]

    workspace_grid = rule(".view-analyze.is-workspace .analyze-grid")
    assert "flex-direction: column;" in workspace_grid
    # One scroll for everything: the grid scrolls photo + report + chat.
    assert "overflow-y: auto;" in workspace_grid
    assert "min-height: 0;" in workspace_grid
    workspace_main = rule(".view-analyze.is-workspace .analyze-main")
    assert "overflow: visible;" in workspace_main
    assert "overflow-y: auto;" not in workspace_main
    workspace_chat = rule(".view-analyze.is-workspace .chat-card")
    # Wrapper dissolves so messages/composer are direct items of the
    # single scrolling column (nested sticky fails to pin).
    assert "display: contents;" in workspace_chat
    workspace_scroll = rule(".view-analyze.is-workspace .chat-scroll")
    assert "overflow: visible;" in workspace_scroll
    assert "border: 0;" in workspace_scroll
    workspace_compose = rule(".view-analyze.is-workspace .chat-compose-wrap")
    assert "position: sticky;" in workspace_compose
    assert "bottom: 16px;" in workspace_compose
    assert "flex-shrink: 0;" in workspace_compose
    assert "chat-citations-head" in styles
    assert ".view-analyze.is-workspace .chat-card > *" in styles
    assert "max-width: 780px;" in styles
    assert "function chatScroller()" in script
    assert "function findingsGroups(sorted)" in script
    assert 'classList.toggle("has-conversation"' in script

    assert ".report-reveal" in styles
    assert ".report-reveal.is-open" in styles
    assert "report-body" in styles
    assert "setReportOpen" in script
    assert "renderReportReveal" in script
    assert "setReportOpen(false)" in script
    assert 'setReportOpen($("report-body").hidden)' in script
    assert '"Hide report"' in script
    assert '"Show report"' in script


def test_app_defaults_to_graphite_dark_theme_with_flat_sidebar_layout_and_policy_action(
    client: TestClient,
) -> None:
    """The console defaults to Graphite dark with a quiet sidebar, composer, and Add policies."""
    page = client.get("/app/").text
    script = client.get("/app/app.js").text
    styles = client.get("/app/styles.css").text
    assert 'stored === "light" ? "light" : "dark"' in page
    assert page.index("vigil-theme-palette") < page.index('href="styles.css"')
    assert page.count("data-add-policies") >= 2
    assert "Add policies" in page
    assert "Reset chat" in page
    for copied in (
        "New chat",
        "ChatGPT",
        "Ask ChatGPT",
        "Where should we begin",
        "Sol High",
        "Pinned",
        "Projects",
        "Recents",
        "Plugins",
    ):
        assert copied not in page
    assert "--bg: #131619;" in styles
    assert "--sidebar-bg: #0e1114;" in styles
    assert "--surface: #1a1e22;" in styles
    assert "--surface-2: #20262b;" in styles
    assert "--line: #313a42;" in styles
    assert "--ink: #f3f5f7;" in styles
    assert "--muted: #9ba5ae;" in styles
    assert "--composer-bg: #1d2227;" in styles
    assert "--composer-border: #36404a;" in styles
    assert "background: var(--sidebar-bg);" in styles
    assert "linear-gradient(var(--grid-line)" not in styles
    assert ".chat-messages.is-empty" in styles
    assert ".chat-hero-title" in styles
    assert "border-radius: 30px;" in styles
    for hook in (
        'id="sidebar-search"',
        'id="sidebar-collapse"',
        'id="sidebar-expand"',
        'id="sidebar-pinned"',
        'id="sidebar-recents"',
        'id="profile-avatar"',
        'id="chat-quick-actions"',
        'id="new-image"',
        'id="admin-add-policies"',
    ):
        assert hook in page, hook
    assert "New image" in page
    assert "Add policies" in page
    assert 'id="sidebar-add-policies"' not in page
    assert "startNewImageSpace" in script
    assert "Check a site photo for safety risks" in script
    assert "Try sample photo" in script
    assert "home-action" in script
    assert ".home-actions" in styles
    assert "border-radius: 999px;" in styles
    assert "--high: #ff7b86;" in styles
    assert "--medium: #b49cff;" in styles
    assert "#7cb4ff" in styles
    assert "#a9ccff" in styles
    assert "#16253d" in styles
    assert "chatHeroElement" in script
    assert "loadSidebarRecents" in script
    assert "setSidebarCollapsed" in script
    assert "openAddPolicies" in script
    assert '$$("[data-add-policies]")' in script


def test_app_settings_expose_dark_palettes_and_light_mode(client: TestClient) -> None:
    page = client.get("/app/").text
    script = client.get("/app/app.js").text
    styles = client.get("/app/styles.css").text
    for hook in (
        'id="settings-toggle"',
        'id="settings-dialog"',
        'id="theme-options"',
        'id="settings-light-theme"',
        'id="settings-appearance-title"',
    ):
        assert hook in page, hook
    assert page.count('name="theme-palette"') == 5
    for palette, label in (
        ("graphite", "Graphite"),
        ("midnight", "Midnight Navy"),
        ("pine", "Deep Pine"),
        ("espresso", "Warm Espresso"),
        ("black", "Black"),
    ):
        assert f'value="{palette}"' in page
        assert f'data-palette-option="{palette}"' in page
        assert f">{label}<" in page
    for palette in ("midnight", "pine", "espresso", "black"):
        assert f':root[data-theme="dark"][data-palette="{palette}"]' in styles
    assert "Light mode" in page
    assert 'role="switch"' in page
    for palette, bg, sidebar in (
        ("midnight", "#081120", "#060d18"),
        ("pine", "#0a1813", "#07130f"),
        ("espresso", "#18120d", "#120d09"),
        ("black", "#000000", "#000000"),
    ):
        block_start = styles.index(f':root[data-theme="dark"][data-palette="{palette}"]')
        block = styles[block_start : styles.index("}", block_start)]
        assert f"--bg: {bg};" in block
        assert f"--sidebar-bg: {sidebar};" in block
    assert "--swatch-bg: #081120;" in styles
    assert "--swatch-bg: #0a1813;" in styles
    assert "--swatch-bg: #18120d;" in styles
    assert "--swatch-bg: #000000;" in styles
    assert "THEME_PALETTES" in script
    assert '"graphite", "midnight", "pine", "espresso", "black"' in script
    assert '"vigil-theme-palette"' in script
    assert "setPalette" in script
    assert "syncThemeSettings" in script
    assert "wireTheme" in script
    assert "Settings" in page


def test_app_account_access_and_private_state_reset_contract(client: TestClient) -> None:
    page = client.get("/app/").text
    script = client.get("/app/app.js").text
    for hook in (
        'id="admin-session"',
        'id="account-session-copy"',
        'id="auth-tabs"',
        'id="auth-tab-login"',
        'id="auth-tab-register"',
        'id="auth-tab-admin"',
        'id="account-form"',
        'id="register-form"',
        'id="account-email"',
        'id="account-password"',
        'id="register-email"',
        'id="register-password"',
        'id="admin-signout"',
    ):
        assert hook in page, hook
    assert 'api("/auth/login"' in script
    assert 'api("/auth/register"' in script
    assert 'api("/auth/logout"' in script
    assert "clearPrivateData" in script
    assert "state.session.frames" in script
    assert "clearSession" in script
    assert "resetChat" in script
    assert "localStorage.removeItem(REVIEWER_STORAGE)" in script
    assert 'new BroadcastChannel("vigil-auth")' in script
    assert "onSignedIn" in script
    assert "markSignedOut" in script
    assert "isOpenWorkspace" in script
    assert 'credentials: "same-origin"' in script
    assert 'set("Authorization"' not in script
    # Clearing on sign-in/out also drops the previous account's frames and reports.
    assert "if (hadSession) clearPrivateData();" in script


def test_new_ui_contracts_keep_accessibility_hooks(client: TestClient) -> None:
    page = client.get("/app/").text
    assert 'id="upload"' in page
    assert 'id="replace"' in page
    assert 'id="session-summary"' in page
    assert 'id="theme-toggle"' in page
    assert 'id="policy-clear"' in page
    assert 'id="show-scores"' in page
