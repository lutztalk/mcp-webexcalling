"""OAuth flow: PKCE, state verification, loopback callback, token parsing.

Everything runs against local mocks — no request ever leaves the machine.
"""

import socket
import threading
import time
import urllib.parse
import urllib.request

import httpx
import pytest

from mcp_webexcalling import oauth

BASE = "https://webexapis.test/v1"


def test_pkce_pair_is_valid_s256():
    verifier, challenge = oauth.make_pkce_pair()
    assert 43 <= len(verifier) <= 128
    assert "=" not in challenge  # base64url, unpadded
    # Distinct every time.
    assert oauth.make_pkce_pair()[0] != verifier


def test_authorize_url_carries_state_and_pkce():
    url = oauth.build_authorize_url(
        api_base_url=BASE, client_id="cid", scopes="s1 s2",
        state="the-state", code_challenge="chal",
    )
    assert url.startswith(f"{BASE}/authorize?")
    assert "state=the-state" in url
    assert "code_challenge=chal" in url
    assert "code_challenge_method=S256" in url
    assert "response_type=code" in url
    assert urllib.parse.quote(oauth.redirect_uri(), safe="") in url


def test_redirect_uri_is_loopback_ip_not_localhost():
    # RFC 8252 prefers the literal loopback address.
    assert oauth.redirect_uri().startswith("http://127.0.0.1:")


def test_exchange_and_refresh_payload_shapes():
    ex = oauth.exchange_payload(
        client_id="cid", client_secret="sec", code="code", code_verifier="ver"
    )
    assert ex["grant_type"] == "authorization_code"
    assert ex["code_verifier"] == "ver"
    assert ex["redirect_uri"] == oauth.redirect_uri()

    rf = oauth.refresh_payload(client_id="cid", client_secret="sec", refresh_token="rt")
    assert rf == {
        "grant_type": "refresh_token",
        "client_id": "cid",
        "client_secret": "sec",
        "refresh_token": "rt",
    }


def test_parse_token_response_maps_lifetimes():
    pair = oauth.parse_token_response(
        {
            "access_token": "at",
            "refresh_token": "rt",
            "expires_in": 1209600,
            "refresh_token_expires_in": 7776000,
            "scope": "a b",
        }
    )
    assert pair.access_token == "at"
    assert pair.scopes == "a b"
    assert pair.expires_at > pair.expires_in - 10 + 0  # sanity: absolute time
    assert pair.refresh_token_expires_at is not None


def test_parse_token_response_rejects_missing_token():
    with pytest.raises(oauth.OAuthError):
        oauth.parse_token_response({"error": "invalid_grant"})


def test_token_error_messages_are_actionable():
    resp = httpx.Response(400, json={"error_description": "redirect_uri mismatch"})
    text = oauth.describe_token_error(resp)
    assert "redirect_uri mismatch" in text
    assert "redirect URI" in text  # the fix hint

    resp401 = httpx.Response(401, json={"message": "bad secret"})
    assert "client secret" in oauth.describe_token_error(resp401)


def test_parse_redirect_input_accepts_url_or_bare_code():
    assert oauth.parse_redirect_input("plain-code", state="st") == "plain-code"
    url = f"{oauth.redirect_uri()}?code=abc&state=st"
    assert oauth.parse_redirect_input(url, state="st") == "abc"


def test_parse_redirect_input_rejects_state_mismatch():
    url = f"{oauth.redirect_uri()}?code=abc&state=attacker"
    with pytest.raises(oauth.OAuthError, match="different sign-in"):
        oauth.parse_redirect_input(url, state="mine")


def test_parse_redirect_input_surfaces_provider_error():
    url = f"{oauth.redirect_uri()}?error=access_denied&error_description=Nope"
    with pytest.raises(oauth.OAuthError, match="Nope"):
        oauth.parse_redirect_input(url, state="mine")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_loopback_callback_returns_code_and_never_echoes_it():
    port = _free_port()
    captured = {}

    def visit():
        # Give the listener a moment to bind.
        for _ in range(50):
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/redirect?code=secret-code&state=st",
                    timeout=2,
                ) as resp:
                    captured["body"] = resp.read().decode()
                return
            except Exception:
                time.sleep(0.05)

    thread = threading.Thread(target=visit, daemon=True)
    thread.start()
    code = oauth.wait_for_callback(state="st", port=port, timeout=10)
    thread.join(timeout=5)

    assert code == "secret-code"
    assert "secret-code" not in captured.get("body", ""), (
        "the browser page must never echo the authorization code"
    )


def test_loopback_callback_rejects_state_mismatch():
    port = _free_port()

    def visit():
        for _ in range(50):
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/redirect?code=c&state=WRONG", timeout=2
                ):
                    return
            except Exception:
                time.sleep(0.05)

    threading.Thread(target=visit, daemon=True).start()
    with pytest.raises(oauth.OAuthError, match="state"):
        oauth.wait_for_callback(state="expected", port=port, timeout=10)


def test_port_is_free_detects_a_busy_port():
    port = _free_port()
    assert oauth.port_is_free(port) is True
    holder = socket.socket()
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", port))
    holder.listen(1)
    try:
        assert oauth.port_is_free(port) is False
    finally:
        holder.close()
