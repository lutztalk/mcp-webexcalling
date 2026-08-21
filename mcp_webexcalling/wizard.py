"""Interactive setup, diagnosis, and sign-out for the Webex Calling server.

These commands are terminal-only. The server's stdout is the MCP protocol
channel, so anything interactive refuses to run when it is not attached to a
real terminal — otherwise a misconfigured client would receive prompts as
unparseable protocol garbage.

Nothing here ever prints token or secret material, not even truncated.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import secrets
import sys
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import credentials as cred_store
from . import oauth, scopes
from .config import get_settings, resolve_auth

PORTAL_APPS_URL = "https://developer.webex.com/my-apps"
PORTAL_TOKEN_URL = "https://developer.webex.com/docs/getting-your-personal-access-token"

TICK = "✓"
CROSS = "✗"
WARN = "!"


class WizardError(RuntimeError):
    """A problem the user needs to act on; printed without a traceback."""


@dataclass
class Console:
    """Injectable I/O seam so the flows can be driven in tests."""

    write: Callable[[str], None] = print
    ask: Callable[[str], str] = input
    ask_secret: Callable[[str], str] = getpass.getpass
    open_browser: Callable[[str], bool] = webbrowser.open

    def blank(self) -> None:
        self.write("")

    def rule(self, title: str = "") -> None:
        self.write(f"\n── {title} " + "─" * max(0, 56 - len(title)) if title else "─" * 60)

    def step(self, number: int, text: str) -> None:
        self.write(f"  {number}. {text}")

    def ok(self, text: str) -> None:
        self.write(f"  {TICK} {text}")

    def bad(self, text: str) -> None:
        self.write(f"  {CROSS} {text}")

    def warn(self, text: str) -> None:
        self.write(f"  {WARN} {text}")


def require_tty(console: Console, command: str) -> None:
    """Refuse to run interactively when stdout is the MCP channel."""
    if os.environ.get("MCP_WEBEX_ALLOW_NO_TTY") == "1":
        return
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise WizardError(
            f"'{command}' is an interactive command and needs a terminal.\n"
            "It looks like it was started by an MCP client instead. Remove the "
            f"'{command}' argument from your client configuration — the server "
            "is started with no arguments — and run this in a terminal."
        )


# ---------------------------------------------------------------------- #
# setup
# ---------------------------------------------------------------------- #
def cmd_setup(
    *,
    console: Console | None = None,
    no_browser: bool = False,
    mode: str | None = None,
) -> int:
    """Guide the user to working credentials."""
    console = console or Console()
    require_tty(console, "setup")

    console.write("\nWebex Calling MCP server — setup")
    console.write("=" * 60)

    existing = _existing_credentials()
    if existing is not None:
        choice = _handle_existing(console, existing)
        if choice == "keep":
            return 0

    chosen = mode or _choose_mode(console)
    creds = (
        _run_trial_flow(console)
        if chosen == "trial"
        else _run_oauth_flow(console, no_browser=no_browser)
    )

    cred_store.save(creds)
    console.blank()
    console.ok(f"Credentials saved to {cred_store.credentials_path()}")

    _verify_and_report(console, creds)
    _print_client_config(console)
    return 0


def _existing_credentials() -> cred_store.Credentials | None:
    try:
        return cred_store.load()
    except cred_store.CredentialError:
        return None


def _handle_existing(console: Console, creds: cred_store.Credentials) -> str:
    console.blank()
    console.write("You already have credentials stored.")
    label = "a sign-in that refreshes itself" if creds.can_refresh else "a pasted token"
    console.write(f"  Current: {label} ({creds.mode} mode)")
    remaining = creds.expires_in
    if remaining is not None:
        console.write(f"  Access token valid for: {_duration(remaining)}")
    console.blank()
    console.write("  [k] Keep them and exit")
    console.write("  [r] Replace them by signing in again")
    answer = console.ask("Choice [k/r]: ").strip().lower()
    if answer.startswith("r"):
        return "replace"
    console.write("Keeping the existing credentials. Nothing changed.")
    return "keep"


def _choose_mode(console: Console) -> str:
    console.blank()
    console.write("How do you want to connect?")
    console.blank()
    console.write("  [1] Sign in properly (recommended)")
    console.write("      You create a private Webex app once — about 5 minutes —")
    console.write("      and this server keeps itself signed in from then on.")
    console.blank()
    console.write("  [2] Quick trial")
    console.write("      Paste a token from the Webex developer site. Fastest way")
    console.write("      to look around, but it stops working after 12 hours.")
    console.blank()
    answer = console.ask("Choice [1/2]: ").strip()
    return "trial" if answer.startswith("2") else "oauth"


def _run_trial_flow(console: Console) -> cred_store.Credentials:
    console.rule("Quick trial")
    console.write("A personal access token is tied to your own Webex account, so")
    console.write("the admin tools work if you are an organization administrator.")
    console.blank()
    console.step(1, "Opening the Webex token page in your browser.")
    console.step(2, "Sign in, then copy the token shown there.")
    console.step(3, "Paste it below (it stays hidden as you type).")
    console.blank()
    console.write(f"If the browser does not open, go to:\n    {PORTAL_TOKEN_URL}")
    console.open_browser(PORTAL_TOKEN_URL)
    console.blank()

    token = console.ask_secret("Paste your access token: ").strip()
    if not token:
        raise WizardError("No token was entered. Nothing was saved.")
    console.blank()
    console.warn("This token expires about 12 hours from when it was created.")
    console.write("    Run 'mcp-webexcalling setup' again and choose option 1 to")
    console.write("    set up a sign-in that renews itself.")
    return cred_store.Credentials(mode=cred_store.MODE_TRIAL, access_token=token)


def _run_oauth_flow(console: Console, *, no_browser: bool = False) -> cred_store.Credentials:
    settings = get_settings(require_token=False)
    api_base = settings.webex_base_url
    port = oauth.DEFAULT_REDIRECT_PORT
    uri = oauth.redirect_uri(port)

    console.rule("Create your Webex app")
    console.write("Webex does not let a shared app sign in on your behalf, so you")
    console.write("create a private one. It belongs to your organization, it takes")
    console.write("a few minutes, and you only ever do it once.")
    console.blank()
    console.step(1, "Opening developer.webex.com in your browser. Sign in there.")
    console.step(2, "Choose 'Create a New App', then 'Create an Integration'.")
    console.step(3, "Give it any name and description (for example: 'Webex MCP').")
    console.step(4, f"For 'Redirect URI(s)', paste exactly:\n         {uri}")
    console.step(5, "In the scope list, tick these — use the filter box to find them:")
    console.blank()
    for group in scopes.SCOPE_GROUPS:
        console.write(f"       {group.label}: {', '.join(group.scopes)}")
        if group.note:
            console.write(f"         ({group.note})")
    console.blank()
    console.step(6, "Save the integration.")
    console.blank()
    console.warn("The Client Secret is shown only once, right after you save.")
    console.write("    Copy it before leaving the page. If you miss it, you can")
    console.write("    regenerate a new one from the same page.")
    console.blank()
    console.write(f"If the browser does not open, go to:\n    {PORTAL_APPS_URL}")
    if not no_browser:
        console.open_browser(PORTAL_APPS_URL)
    console.blank()

    client_id = console.ask("Paste the Client ID: ").strip()
    if not client_id:
        raise WizardError("No client ID was entered. Nothing was saved.")
    client_secret = console.ask_secret("Paste the Client Secret: ").strip()
    if not client_secret:
        raise WizardError("No client secret was entered. Nothing was saved.")

    state = secrets.token_urlsafe(32)
    verifier, challenge = oauth.make_pkce_pair()
    auth_url = oauth.build_authorize_url(
        api_base_url=api_base,
        client_id=client_id,
        scopes=scopes.SCOPE_STRING,
        state=state,
        code_challenge=challenge,
        port=port,
    )

    console.rule("Approve the app")
    if no_browser:
        code = _manual_code_exchange(console, auth_url, state)
    else:
        code = _loopback_code_exchange(console, auth_url, state, port)

    console.blank()
    console.write("  Exchanging the approval for a token…")
    pair = oauth.request_tokens(
        api_base_url=api_base,
        payload=oauth.exchange_payload(
            client_id=client_id,
            client_secret=client_secret,
            code=code,
            code_verifier=verifier,
            port=port,
        ),
    )

    missing = scopes.missing_scopes(pair.scopes)
    if missing:
        console.blank()
        console.warn("Some scopes were not granted:")
        for scope in missing:
            console.write(f"      - {scope}")
        console.write("    Tools needing those will report a permission error.")
        console.write("    Re-run setup and tick them to fix it.")

    return cred_store.Credentials(
        mode=cred_store.MODE_OAUTH,
        access_token=pair.access_token,
        expires_at=pair.expires_at,
        refresh_token=pair.refresh_token,
        refresh_token_expires_at=pair.refresh_token_expires_at,
        client_id=client_id,
        client_secret=client_secret,
        scopes=pair.scopes,
    )


def _loopback_code_exchange(
    console: Console, auth_url: str, state: str, port: int
) -> str:
    if not oauth.port_is_free(port):
        raise WizardError(
            f"Port {port} on this machine is already in use, and the sign-in "
            "has to arrive there because that address is registered in your "
            "Webex app.\n"
            "Close whatever is using it and run setup again, or run "
            "'mcp-webexcalling setup --no-browser' to paste the result "
            "manually instead."
        )

    console.write("Your browser will open so you can approve the app.")
    console.write("Sign in as an administrator of the organization you manage.")
    console.blank()
    console.warn(
        "Windows may ask whether to allow Python to accept connections — "
        "click Allow."
    )
    console.write("    That is this command listening on your own machine for the")
    console.write("    sign-in result. Nothing is exposed to the network.")
    console.blank()
    console.write(f"If the browser does not open, paste this into it:\n    {auth_url}")
    console.open_browser(auth_url)
    console.blank()
    console.write("  Waiting for you to approve in the browser…")
    try:
        return oauth.wait_for_callback(state=state, port=port)
    except oauth.OAuthError as e:
        raise WizardError(_explain_authorization_failure(str(e))) from e


def _manual_code_exchange(console: Console, auth_url: str, state: str) -> str:
    console.write("Open this address in any browser and approve the app:")
    console.blank()
    console.write(f"    {auth_url}")
    console.blank()
    console.write("Your browser will then land on an address that will not load —")
    console.write("that is expected. Copy that address from the address bar and")
    console.write("paste the whole thing below.")
    console.blank()
    pasted = console.ask("Paste the address you landed on: ")
    try:
        return oauth.parse_redirect_input(pasted, state=state)
    except oauth.OAuthError as e:
        raise WizardError(_explain_authorization_failure(str(e))) from e


def _explain_authorization_failure(detail: str) -> str:
    """Add the two organizational causes people actually hit."""
    return (
        f"{detail}\n\n"
        "Two common causes:\n"
        "  • Your organization blocks new apps. A full administrator can allow "
        "it in Control Hub under Management > Apps.\n"
        "  • You are not an administrator of the organization. Ask a full or "
        "read-only administrator to run this setup, or send them the sign-in "
        "address printed above so they can approve it."
    )


# ---------------------------------------------------------------------- #
# doctor
# ---------------------------------------------------------------------- #
def cmd_doctor(*, console: Console | None = None) -> int:
    """Diagnose the installation, credentials, and permissions."""
    console = console or Console()
    console.write("\nWebex Calling MCP server — diagnosis")
    console.write("=" * 60)

    failures = 0
    console.blank()
    console.write("Installation")
    console.ok(f"version {_version()}")
    console.ok(f"python {sys.version.split()[0]}")
    console.ok(f"config directory {cred_store.config_dir()}")

    console.blank()
    console.write("Credentials")
    try:
        auth = resolve_auth()
    except cred_store.CredentialError as e:
        console.bad(str(e))
        return 1

    if not auth.access_token:
        console.bad("no credentials found")
        console.write("    Fix: run 'mcp-webexcalling setup'")
        return 1

    source_labels = {
        "env": "WEBEX_ACCESS_TOKEN environment variable",
        "store": "credential store (written by setup)",
        "dotenv": ".env file",
    }
    console.ok(f"using the {source_labels.get(auth.source, auth.source)}")

    stored = _existing_credentials()
    if auth.source == "env" and stored is not None:
        console.warn(
            "an environment token is set AND credentials are stored — "
            "the environment one wins"
        )
        console.write("    If sign-in seems not to work, remove WEBEX_ACCESS_TOKEN")
        console.write("    from your MCP client's env block and restart it.")

    creds = auth.credentials
    if creds is not None:
        if creds.can_refresh:
            console.ok("this sign-in renews itself — no re-authorization needed")
        else:
            console.warn("this token cannot renew itself (pasted token)")
        remaining = creds.expires_in
        if remaining is not None:
            (console.ok if remaining > 0 else console.bad)(
                f"access token {'valid for ' + _duration(remaining) if remaining > 0 else 'has expired'}"
            )
        refresh_remaining = creds.refresh_expires_in
        if refresh_remaining is not None and refresh_remaining > 0:
            console.ok(f"sign-in valid for {_duration(refresh_remaining)} if unused")
        if creds.auth_error:
            failures += 1
            console.bad(f"last renewal failed: {creds.auth_error}")
            console.write("    Fix: run 'mcp-webexcalling setup' to sign in again")
        missing = scopes.missing_scopes(creds.scopes)
        if creds.scopes and missing:
            failures += 1
            console.bad(f"{len(missing)} permission(s) were not granted:")
            for scope in missing:
                console.write(f"      - {scope}")
            console.write("    Fix: re-run setup and tick them in the scope list")
        elif creds.scopes:
            console.ok("all required permissions granted")
        else:
            console.warn(
                "granted permissions cannot be checked for a pasted token"
            )

    console.blank()
    console.write("Connection")
    failures += asyncio.run(_live_checks(console))

    console.blank()
    if failures:
        console.write(f"{failures} problem(s) found — see the fixes above.")
        return 1
    console.write("Everything checks out.")
    return 0


async def _live_checks(console: Console) -> int:
    """Talk to Webex and report identity, admin rights, and scope coverage."""
    from .webex_client import WebexClient  # imported late: heavy module

    failures = 0
    client = WebexClient()
    try:
        result = await client.test_connection()
        if not result.get("ok"):
            console.bad(f"could not authenticate: {result.get('error', 'unknown')}")
            hint = result.get("hint")
            if hint:
                console.write(f"    {hint}")
            return 1

        who = result.get("authenticatedAs", {})
        console.ok(f"signed in as {who.get('displayName', 'unknown')}")
        if who.get("orgId"):
            console.ok(f"organization {who['orgId']}")
        if result.get("adminAccess"):
            console.ok("administrator access confirmed")
        else:
            failures += 1
            console.bad("no administrator access — most tools will not work")
            note = result.get("adminAccessNote")
            if note:
                console.write(f"    {note}")

        for group in scopes.SCOPE_GROUPS:
            if not group.probe:
                continue
            try:
                await client._request(  # internal probe: scope coverage
                    "GET", group.probe, group.probe_params or None
                )
                console.ok(f"{group.label.lower()} tools reachable")
            except Exception as e:  # every failure is reported, never raised
                status = getattr(e, "status_code", None)
                if status == 403:
                    failures += 1
                    console.bad(
                        f"{group.label.lower()} tools denied — missing "
                        f"{' or '.join(group.scopes)}"
                    )
                elif status == 404:
                    console.warn(f"{group.label.lower()}: not available for this org")
                else:
                    console.warn(f"{group.label.lower()}: {str(e)[:100]}")
    finally:
        await client.aclose()
    return failures


# ---------------------------------------------------------------------- #
# logout
# ---------------------------------------------------------------------- #
def cmd_logout(*, console: Console | None = None) -> int:
    """Remove stored credentials and explain server-side revocation."""
    console = console or Console()
    creds = _existing_credentials()
    removed = cred_store.delete()

    if removed:
        console.write(f"\n{TICK} Removed {cred_store.credentials_path()}")
    else:
        console.write("\nNo stored credentials to remove.")

    console.blank()
    console.write("Important: deleting the local file does not cancel the")
    console.write("permission you granted in Webex. Webex has no public")
    console.write("revoke endpoint, so to fully revoke access:")
    console.blank()
    console.write(f"  • Go to {PORTAL_APPS_URL} and delete (or regenerate the")
    console.write("    secret of) the integration you created.")
    if creds is not None and creds.client_id:
        console.write(f"    The one this used had Client ID: {creds.client_id}")
    console.write("  • Or, as an administrator: Control Hub > Management > Apps,")
    console.write("    find the integration and remove its authorization.")
    console.blank()
    console.write("Do this whenever a laptop is lost or someone leaves the team.")
    return 0


# ---------------------------------------------------------------------- #
# print-config
# ---------------------------------------------------------------------- #
def cmd_print_config(*, console: Console | None = None) -> int:
    """Print ready-to-paste MCP client configuration."""
    console = console or Console()
    _print_client_config(console)
    return 0


def _server_command() -> list[str]:
    """The command an MCP client should launch, as an absolute path.

    Desktop clients are launched by the window manager and do not inherit a
    login shell's PATH, so a bare command name is the most common cause of
    "server disconnected". Resolving it here avoids that entirely.
    """
    script = os.path.join(os.path.dirname(sys.executable), "mcp-webexcalling")
    if os.path.exists(script):
        return [script]
    return [sys.executable, "-m", "mcp_webexcalling.server"]


def _print_client_config(console: Console) -> None:
    command = _server_command()
    entry: dict[str, Any] = {"command": command[0]}
    if len(command) > 1:
        entry["args"] = command[1:]

    console.rule("Connect your MCP client")
    console.write("Claude Desktop — add this inside \"mcpServers\" in")
    console.write(f"  {_desktop_config_path()}")
    console.blank()
    console.write(json.dumps({"webex-calling": entry}, indent=2))
    console.blank()
    console.write("Then restart Claude Desktop.")
    console.blank()
    console.write("Claude Code — run:")
    console.write(f"  claude mcp add webex-calling -- {' '.join(command)}")
    console.blank()
    console.write("No token goes in the configuration: credentials live in")
    console.write(f"  {cred_store.credentials_path()}")


def _desktop_config_path() -> str:
    if sys.platform == "darwin":
        return "~/Library/Application Support/Claude/claude_desktop_config.json"
    if sys.platform == "win32":
        return r"%APPDATA%\Claude\claude_desktop_config.json"
    return "~/.config/Claude/claude_desktop_config.json"


# ---------------------------------------------------------------------- #
# Shared helpers
# ---------------------------------------------------------------------- #
def _verify_and_report(console: Console, creds: cred_store.Credentials) -> None:
    """Prove the credentials work before declaring success."""
    console.blank()
    console.write("  Checking the connection…")
    try:
        result = asyncio.run(_check_once(creds))
    except Exception as e:  # a failed check is a warning, not a fatal error
        console.warn(f"could not verify right now: {str(e)[:150]}")
        console.write("    Run 'mcp-webexcalling doctor' to check again.")
        return

    if not result.get("ok"):
        console.bad(f"the token was not accepted: {result.get('error', 'unknown')}")
        hint = result.get("hint")
        if hint:
            console.write(f"    {hint}")
        return

    who = result.get("authenticatedAs", {})
    name = who.get("displayName", "your account")
    console.ok(f"connected as {name}")
    if result.get("adminAccess"):
        console.ok("administrator access confirmed — all tools available")
    else:
        console.warn("no administrator access detected")
        console.write("    Most tools need a full or read-only administrator.")


async def _check_once(creds: cred_store.Credentials) -> dict[str, Any]:
    from .webex_client import WebexClient

    client = WebexClient(access_token=creds.access_token)
    try:
        return await client.test_connection()
    finally:
        await client.aclose()


def _duration(seconds: float) -> str:
    """Human-readable duration, largest sensible unit only."""
    seconds = max(0.0, seconds)
    if seconds >= 86400:
        days = seconds / 86400
        return f"{days:.0f} day{'s' if round(days) != 1 else ''}"
    if seconds >= 3600:
        hours = seconds / 3600
        return f"{hours:.0f} hour{'s' if round(hours) != 1 else ''}"
    minutes = max(1, round(seconds / 60))
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def _version() -> str:
    from . import __version__

    return __version__


__all__ = [
    "Console",
    "WizardError",
    "cmd_doctor",
    "cmd_logout",
    "cmd_print_config",
    "cmd_setup",
]
