"""Webex OAuth authorization-code flow with a loopback redirect.

Webex has no secret-free public client: every token-issuing call needs the
integration's client secret, so each user creates their own integration and
this module drives the browser half of it. PKCE is layered on top of the
secret (Cisco's own sample does the same) because it costs nothing and
blocks code interception.

Endpoint URLs derive from the configured API base, so the whole flow can be
exercised against a local mock in tests without ever reaching Webex.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, ClassVar

import httpx

logger = logging.getLogger(__name__)

#: Loopback port. The redirect URI is registered verbatim in the user's
#: integration, so this cannot be changed silently at runtime.
DEFAULT_REDIRECT_PORT = 6001
DEFAULT_REDIRECT_PATH = "/redirect"
LOOPBACK_HOST = "127.0.0.1"

#: How long to wait for the user to approve in the browser.
CALLBACK_TIMEOUT_SECONDS = 300.0


class OAuthError(RuntimeError):
    """Raised when the authorization flow cannot be completed."""


@dataclass
class TokenPair:
    """The result of a token exchange or refresh."""

    access_token: str
    refresh_token: str | None
    expires_in: float | None
    refresh_token_expires_in: float | None
    scopes: str | None

    @property
    def expires_at(self) -> float | None:
        return time.time() + self.expires_in if self.expires_in is not None else None

    @property
    def refresh_token_expires_at(self) -> float | None:
        if self.refresh_token_expires_in is None:
            return None
        return time.time() + self.refresh_token_expires_in


def redirect_uri(port: int = DEFAULT_REDIRECT_PORT) -> str:
    """The exact redirect URI the user must register on their integration."""
    return f"http://{LOOPBACK_HOST}:{port}{DEFAULT_REDIRECT_PATH}"


def authorize_url_base(api_base_url: str) -> str:
    return f"{api_base_url.rstrip('/')}/authorize"


def token_url(api_base_url: str) -> str:
    return f"{api_base_url.rstrip('/')}/access_token"


# ---------------------------------------------------------------------- #
# PKCE
# ---------------------------------------------------------------------- #
def make_pkce_pair() -> tuple[str, str]:
    """Return a (verifier, challenge) pair for PKCE S256."""
    verifier = secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_authorize_url(
    *,
    api_base_url: str,
    client_id: str,
    scopes: str,
    state: str,
    code_challenge: str,
    port: int = DEFAULT_REDIRECT_PORT,
) -> str:
    """Build the URL the user opens to approve the integration."""
    query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri(port),
            "scope": scopes,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{authorize_url_base(api_base_url)}?{query}"


# ---------------------------------------------------------------------- #
# Token requests (shared shape between the sync wizard and async client)
# ---------------------------------------------------------------------- #
def exchange_payload(
    *, client_id: str, client_secret: str, code: str, code_verifier: str,
    port: int = DEFAULT_REDIRECT_PORT,
) -> dict[str, str]:
    return {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "redirect_uri": redirect_uri(port),
        "code_verifier": code_verifier,
    }


def refresh_payload(
    *, client_id: str, client_secret: str, refresh_token: str
) -> dict[str, str]:
    return {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
    }


def parse_token_response(data: dict[str, Any]) -> TokenPair:
    """Turn a Webex token response into a TokenPair."""
    access_token = data.get("access_token")
    if not access_token:
        raise OAuthError(
            "The token endpoint returned no access token. "
            f"Response keys: {sorted(data)}"
        )
    return TokenPair(
        access_token=access_token,
        refresh_token=data.get("refresh_token"),
        expires_in=_as_float(data.get("expires_in")),
        refresh_token_expires_in=_as_float(data.get("refresh_token_expires_in")),
        scopes=data.get("scope"),
    )


def _as_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def describe_token_error(response: httpx.Response) -> str:
    """A plain-language explanation of a token-endpoint failure."""
    try:
        body = response.json()
    except ValueError:
        body = {}
    detail = body.get("error_description") or body.get("message") or response.text
    detail = (detail or "").strip()[:300]
    hints = {
        400: (
            "Check that the client ID, client secret, and redirect URI match "
            "the integration exactly (the redirect URI must be registered "
            "character-for-character)."
        ),
        401: (
            "The client ID or client secret was rejected. Regenerate the "
            "secret on the integration's page and run setup again."
        ),
    }
    hint = hints.get(response.status_code, "")
    return f"HTTP {response.status_code}: {detail} {hint}".strip()


def request_tokens(
    *, api_base_url: str, payload: dict[str, str], timeout: float = 30.0
) -> TokenPair:
    """POST to the token endpoint synchronously (used by the wizard)."""
    url = token_url(api_base_url)
    try:
        response = httpx.post(url, data=payload, timeout=timeout)
    except httpx.RequestError as e:
        raise OAuthError(f"Could not reach the Webex token endpoint ({e}).") from e
    if response.status_code >= 400:
        raise OAuthError(describe_token_error(response))
    try:
        return parse_token_response(response.json())
    except ValueError as e:
        raise OAuthError(f"The token endpoint returned invalid JSON: {e}") from e


# ---------------------------------------------------------------------- #
# Loopback callback
# ---------------------------------------------------------------------- #
_SUCCESS_PAGE = b"""<!doctype html><meta charset="utf-8">
<title>Signed in</title>
<style>body{font-family:system-ui,sans-serif;margin:4rem auto;max-width:32rem;
line-height:1.6;color:#101820}h1{font-size:1.4rem}</style>
<h1>Signed in to Webex</h1>
<p>You can close this tab and return to the terminal.</p>
"""

_FAILURE_PAGE = b"""<!doctype html><meta charset="utf-8">
<title>Sign-in failed</title>
<style>body{font-family:system-ui,sans-serif;margin:4rem auto;max-width:32rem;
line-height:1.6;color:#101820}h1{font-size:1.4rem}</style>
<h1>Sign-in did not complete</h1>
<p>Return to the terminal for details.</p>
"""


def port_is_free(port: int = DEFAULT_REDIRECT_PORT) -> bool:
    """True when the loopback port can be bound right now.

    Checked *before* the browser opens: the redirect URI is baked into the
    user's integration, so a busy port is an unrecoverable failure rather
    than something to silently work around.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((LOOPBACK_HOST, port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


class _CallbackHandler(BaseHTTPRequestHandler):
    """Answers exactly one redirect and records the query parameters."""

    result: ClassVar[dict[str, str]] = {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        type(self).result = params
        ok = "code" in params and "error" not in params
        body = _SUCCESS_PAGE if ok else _FAILURE_PAGE
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        # The page never echoes the authorization code back to the browser.
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        """Silence the default stderr access log."""


def wait_for_callback(
    *, state: str, port: int = DEFAULT_REDIRECT_PORT,
    timeout: float = CALLBACK_TIMEOUT_SECONDS,
) -> str:
    """Serve one request on the loopback port and return the auth code.

    Verifies the ``state`` parameter before returning, which is what stops a
    local process or a drive-by page from injecting its own code and binding
    this machine to somebody else's Webex account.
    """
    _CallbackHandler.result = {}
    try:
        server = HTTPServer((LOOPBACK_HOST, port), _CallbackHandler)
    except OSError as e:
        raise OAuthError(
            f"Could not listen on {LOOPBACK_HOST}:{port} ({e}). Close whatever "
            "is using that port and try again, or re-run with --no-browser."
        ) from e

    server.timeout = timeout
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    thread.join(timeout)
    server.server_close()

    params = _CallbackHandler.result
    _CallbackHandler.result = {}

    if not params:
        raise OAuthError(
            "Timed out waiting for the browser to complete sign-in. "
            "If the browser never opened, re-run with --no-browser."
        )
    if "error" in params:
        detail = params.get("error_description", params["error"])
        raise OAuthError(f"Webex refused the authorization: {detail}")
    if params.get("state") != state:
        raise OAuthError(
            "The sign-in response did not match this request (state mismatch). "
            "Nothing was saved. Run setup again."
        )
    code = params.get("code")
    if not code:
        raise OAuthError("The sign-in response contained no authorization code.")
    return code


def parse_redirect_input(text: str, *, state: str) -> str:
    """Extract and validate an auth code from a pasted redirect URL or code.

    The manual fallback for proxied, remote, or VDI sessions where the
    browser cannot reach this machine's loopback interface.
    """
    text = text.strip()
    if not text:
        raise OAuthError("Nothing was pasted.")
    if "?" in text or text.startswith("http"):
        query = urllib.parse.urlparse(text).query
        params = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        if "error" in params:
            raise OAuthError(
                f"Webex refused the authorization: "
                f"{params.get('error_description', params['error'])}"
            )
        if params.get("state") and params["state"] != state:
            raise OAuthError(
                "That URL is from a different sign-in attempt (state mismatch). "
                "Run setup again."
            )
        code = params.get("code")
        if not code:
            raise OAuthError("That URL contained no authorization code.")
        return code
    return text
