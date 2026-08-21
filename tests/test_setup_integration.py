"""End-to-end sign-in against a local mock Webex, with no stubbing.

The unit tests stub the token exchange; this one exercises the real HTTP
shape — form encoding, response parsing, storage, and the refresh that
follows — against a mock server on 127.0.0.1. It is the test that would
catch a wrong field name or a mis-encoded body.
"""

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mcp_webexcalling import credentials as c
from mcp_webexcalling import oauth, scopes, wizard
from tests.test_wizard import FakeConsole


class MockWebexAuth(BaseHTTPRequestHandler):
    """Implements just enough of the Webex token and identity endpoints."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode())
        payload = {k: v[0] for k, v in form.items()}
        self.server.exchanges.append(payload)

        if payload.get("grant_type") == "authorization_code":
            if payload.get("code") != "the-auth-code":
                self._json({"error_description": "bad code"}, status=400)
                return
            self._json({
                "access_token": "issued-access",
                "refresh_token": "issued-refresh",
                "expires_in": 1209600,
                "refresh_token_expires_in": 7776000,
                "scope": scopes.SCOPE_STRING,
            })
            return

        if payload.get("grant_type") == "refresh_token":
            self._json({
                "access_token": "renewed-access",
                "refresh_token": "rotated-refresh",
                "expires_in": 1209600,
                "refresh_token_expires_in": 7776000,
                "scope": scopes.SCOPE_STRING,
            })
            return

        self._json({"error_description": "unsupported"}, status=400)

    def do_GET(self):
        if self.path.endswith("/people/me"):
            self._json({
                "id": "person-1",
                "displayName": "Ada Lovelace",
                "orgId": "org-1",
            })
            return
        self._json({"items": [{"id": "org-1", "displayName": "Acme"}]})


@pytest.fixture
def mock_webex(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), MockWebexAuth)
    httpd.exchanges = []
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    monkeypatch.setenv("WEBEX_BASE_URL", base)
    monkeypatch.setenv("MCP_WEBEX_ALLOW_NO_TTY", "1")
    from mcp_webexcalling import config

    config.reset_settings_cache()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


def test_full_signin_stores_working_credentials(mock_webex, monkeypatch):
    """Approve in the browser, exchange the code, store, and verify."""
    monkeypatch.setattr(oauth, "port_is_free", lambda port=6001: True)
    monkeypatch.setattr(oauth, "wait_for_callback", lambda **kw: "the-auth-code")

    console = FakeConsole(answers=["my-client-id"], secrets=["my-client-secret"])
    assert wizard.cmd_setup(console=console, mode="oauth") == 0

    exchange = mock_webex.exchanges[0]
    assert exchange["grant_type"] == "authorization_code"
    assert exchange["client_id"] == "my-client-id"
    assert exchange["client_secret"] == "my-client-secret"
    assert exchange["redirect_uri"] == oauth.redirect_uri()
    assert exchange["code_verifier"], "PKCE verifier must reach the server"

    stored = c.load()
    assert stored.access_token == "issued-access"
    assert stored.refresh_token == "issued-refresh"
    assert stored.can_refresh
    assert stored.expires_at > time.time() + 1_000_000

    # The wizard verified the credentials before declaring success.
    assert "Ada Lovelace" in console.text
    assert "administrator access confirmed" in console.text


def test_a_stored_signin_renews_itself_against_the_real_endpoint(mock_webex):
    """The credential the wizard wrote can renew without any stubbing."""
    from mcp_webexcalling.webex_client import WebexClient

    c.save(
        c.Credentials(
            mode=c.MODE_OAUTH,
            access_token="about-to-expire",
            refresh_token="issued-refresh",
            client_id="cid",
            client_secret="sec",
            expires_at=time.time() + 30,  # inside the refresh margin
        )
    )

    async def run():
        client = WebexClient()
        try:
            await client._request("GET", "/people/me")
            return client.access_token
        finally:
            await client.aclose()

    import asyncio

    token = asyncio.run(run())

    assert token == "renewed-access"
    refreshes = [e for e in mock_webex.exchanges if e["grant_type"] == "refresh_token"]
    assert len(refreshes) == 1
    assert refreshes[0]["refresh_token"] == "issued-refresh"

    persisted = c.load()
    assert persisted.access_token == "renewed-access"
    assert persisted.refresh_token == "rotated-refresh"


def test_a_rejected_code_reports_the_servers_reason(mock_webex, monkeypatch):
    monkeypatch.setattr(oauth, "port_is_free", lambda port=6001: True)
    monkeypatch.setattr(oauth, "wait_for_callback", lambda **kw: "wrong-code")

    console = FakeConsole(answers=["cid"], secrets=["sec"])
    with pytest.raises(oauth.OAuthError, match="bad code"):
        wizard.cmd_setup(console=console, mode="oauth")
    assert c.load() is None, "nothing should be stored when the exchange fails"
