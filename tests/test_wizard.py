"""Wizard flows driven through the injectable Console seam.

No browser opens, no prompt blocks, and no request leaves the machine.
"""

import os
import time

import pytest

from mcp_webexcalling import credentials as c
from mcp_webexcalling import oauth, scopes, wizard


class FakeConsole(wizard.Console):
    """Records output and replays scripted answers."""

    def __init__(self, answers=None, secrets=None):
        self.lines: list[str] = []
        self.opened: list[str] = []
        self._answers = list(answers or [])
        self._secrets = list(secrets or [])
        super().__init__(
            write=self.lines.append,
            ask=self._next_answer,
            ask_secret=self._next_secret,
            open_browser=self._open,
        )

    def _next_answer(self, prompt: str) -> str:
        self.lines.append(prompt)
        return self._answers.pop(0) if self._answers else ""

    def _next_secret(self, prompt: str) -> str:
        self.lines.append(prompt)
        return self._secrets.pop(0) if self._secrets else ""

    def _open(self, url: str) -> bool:
        self.opened.append(url)
        return True

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture(autouse=True)
def allow_no_tty(monkeypatch):
    monkeypatch.setenv("MCP_WEBEX_ALLOW_NO_TTY", "1")


@pytest.fixture
def offline(monkeypatch):
    """Make the post-setup verification a no-op we can assert on."""

    async def fake_check(creds):
        return {
            "ok": True,
            "authenticatedAs": {"displayName": "Ada Lovelace"},
            "adminAccess": True,
        }

    monkeypatch.setattr(wizard, "_check_once", fake_check)


# ---------------------------------------------------------------- TTY guard
def test_interactive_commands_refuse_to_run_without_a_terminal(monkeypatch):
    """stdout is the MCP channel — prompts must never go down it."""
    monkeypatch.delenv("MCP_WEBEX_ALLOW_NO_TTY", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(wizard.WizardError, match="needs a terminal"):
        wizard.require_tty(FakeConsole(), "setup")


# ------------------------------------------------------------- trial flow
def test_trial_flow_stores_token_and_warns_about_expiry(offline):
    console = FakeConsole(secrets=["pasted-token"])
    assert wizard.cmd_setup(console=console, mode="trial") == 0

    stored = c.load()
    assert stored.access_token == "pasted-token"
    assert stored.mode == c.MODE_TRIAL
    assert stored.can_refresh is False
    assert "12 hours" in console.text
    assert "Ada Lovelace" in console.text


def test_trial_flow_never_prints_the_token(offline):
    console = FakeConsole(secrets=["super-secret-token"])
    wizard.cmd_setup(console=console, mode="trial")
    assert "super-secret-token" not in console.text


def test_trial_flow_rejects_an_empty_paste():
    console = FakeConsole(secrets=[""])
    with pytest.raises(wizard.WizardError, match="No token"):
        wizard.cmd_setup(console=console, mode="trial")
    assert c.load() is None


# ------------------------------------------------------------- oauth flow
@pytest.fixture
def fake_oauth(monkeypatch):
    """Stub the browser round-trip and the token exchange."""
    state = {}

    monkeypatch.setattr(oauth, "port_is_free", lambda port=6001: True)
    monkeypatch.setattr(
        oauth, "wait_for_callback", lambda **kw: state.setdefault("code", "auth-code")
    )

    def fake_tokens(*, api_base_url, payload, timeout=30.0):
        state["payload"] = payload
        return oauth.TokenPair(
            access_token="oauth-access",
            refresh_token="oauth-refresh",
            expires_in=1209600,
            refresh_token_expires_in=7776000,
            scopes=scopes.SCOPE_STRING,
        )

    monkeypatch.setattr(oauth, "request_tokens", fake_tokens)
    return state


def test_oauth_flow_stores_a_refreshable_credential(offline, fake_oauth):
    console = FakeConsole(answers=["client-id-123"], secrets=["client-secret-abc"])
    assert wizard.cmd_setup(console=console, mode="oauth") == 0

    stored = c.load()
    assert stored.mode == c.MODE_OAUTH
    assert stored.access_token == "oauth-access"
    assert stored.can_refresh is True
    assert stored.refresh_token_expires_at > time.time()
    assert fake_oauth["payload"]["grant_type"] == "authorization_code"
    assert fake_oauth["payload"]["code_verifier"], "PKCE verifier must be sent"


def test_oauth_flow_never_prints_the_client_secret(offline, fake_oauth):
    console = FakeConsole(answers=["cid"], secrets=["the-secret-value"])
    wizard.cmd_setup(console=console, mode="oauth")
    assert "the-secret-value" not in console.text


def test_oauth_flow_shows_the_exact_redirect_uri_and_scopes(offline, fake_oauth):
    console = FakeConsole(answers=["cid"], secrets=["sec"])
    wizard.cmd_setup(console=console, mode="oauth")
    assert oauth.redirect_uri() in console.text
    assert "shown only once" in console.text
    for group in scopes.SCOPE_GROUPS:
        assert group.scopes[0] in console.text


def test_oauth_flow_reports_scopes_the_user_forgot_to_tick(offline, monkeypatch):
    monkeypatch.setattr(oauth, "port_is_free", lambda port=6001: True)
    monkeypatch.setattr(oauth, "wait_for_callback", lambda **kw: "code")
    monkeypatch.setattr(
        oauth, "request_tokens",
        lambda **kw: oauth.TokenPair(
            access_token="a", refresh_token="r", expires_in=100,
            refresh_token_expires_in=200,
            scopes="spark-admin:organizations_read",  # only one of them
        ),
    )
    console = FakeConsole(answers=["cid"], secrets=["sec"])
    wizard.cmd_setup(console=console, mode="oauth")
    assert "were not granted" in console.text
    assert "spark-admin:telephony_config_read" in console.text


def test_busy_port_fails_before_opening_the_browser(monkeypatch):
    monkeypatch.setattr(oauth, "port_is_free", lambda port=6001: False)
    console = FakeConsole(answers=["cid"], secrets=["sec"])
    with pytest.raises(wizard.WizardError, match="already in use"):
        wizard.cmd_setup(console=console, mode="oauth")
    assert not any("/authorize" in url for url in console.opened), (
        "the browser must not open when the callback cannot be received"
    )


def test_authorization_failure_explains_org_policy_and_handoff(monkeypatch):
    monkeypatch.setattr(oauth, "port_is_free", lambda port=6001: True)

    def refuse(**kwargs):
        raise oauth.OAuthError("Webex refused the authorization: blocked")

    monkeypatch.setattr(oauth, "wait_for_callback", refuse)
    console = FakeConsole(answers=["cid"], secrets=["sec"])
    with pytest.raises(wizard.WizardError) as exc:
        wizard.cmd_setup(console=console, mode="oauth")
    message = str(exc.value)
    assert "Control Hub" in message
    assert "administrator" in message


def test_no_browser_mode_accepts_a_pasted_redirect(offline, monkeypatch):
    monkeypatch.setattr(
        oauth, "request_tokens",
        lambda **kw: oauth.TokenPair(
            access_token="a", refresh_token="r", expires_in=1,
            refresh_token_expires_in=2, scopes=scopes.SCOPE_STRING,
        ),
    )
    captured = {}
    real_parse = oauth.parse_redirect_input

    def spy(text, *, state):
        captured["state"] = state
        return real_parse(text, state=state)

    monkeypatch.setattr(oauth, "parse_redirect_input", spy)

    console = FakeConsole(
        answers=["cid", "http://127.0.0.1:6001/redirect?code=pasted-code"],
        secrets=["sec"],
    )
    assert wizard.cmd_setup(console=console, mode="oauth", no_browser=True) == 0
    assert captured["state"], "state must still be verified in manual mode"
    assert c.load().access_token == "a"


# ------------------------------------------------------------- re-runs
def test_rerun_offers_to_keep_existing_credentials(offline):
    c.save(c.Credentials(mode=c.MODE_TRIAL, access_token="original"))
    console = FakeConsole(answers=["k"])
    assert wizard.cmd_setup(console=console) == 0
    assert c.load().access_token == "original", "keeping must not overwrite"
    assert "Keeping the existing" in console.text


def test_rerun_can_replace_existing_credentials(offline):
    c.save(c.Credentials(mode=c.MODE_TRIAL, access_token="original"))
    console = FakeConsole(answers=["r", "2"], secrets=["replacement"])
    assert wizard.cmd_setup(console=console) == 0
    assert c.load().access_token == "replacement"


# ------------------------------------------------------------- logout
def test_logout_removes_the_store_and_explains_revocation():
    c.save(c.Credentials(mode=c.MODE_OAUTH, access_token="a", client_id="cid-xyz"))
    console = FakeConsole()
    assert wizard.cmd_logout(console=console) == 0
    assert c.load() is None
    assert "does not cancel" in console.text
    assert "cid-xyz" in console.text, "name the app so an admin can revoke it"
    assert "Control Hub" in console.text


def test_logout_is_safe_when_nothing_is_stored():
    console = FakeConsole()
    assert wizard.cmd_logout(console=console) == 0
    assert "No stored credentials" in console.text


# ------------------------------------------------------------- print-config
def test_print_config_emits_an_absolute_command_and_no_token():
    c.save(c.Credentials(mode=c.MODE_OAUTH, access_token="secret-token"))
    console = FakeConsole()
    assert wizard.cmd_print_config(console=console) == 0
    assert "webex-calling" in console.text
    assert "secret-token" not in console.text
    assert "claude mcp add" in console.text

    # The command must be an absolute path: desktop clients are launched by
    # the window manager and do not inherit a shell PATH. Checked with
    # os.path.isabs rather than looking for a separator, so this holds on
    # Windows too, where absolute paths look like C:\\...\\python.exe.
    command = wizard._server_command()[0]
    assert os.path.isabs(command), f"not an absolute path: {command}"
    assert command.replace("\\", "\\\\") in console.text
