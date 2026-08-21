"""Automatic token refresh inside WebexClient.

The refresh endpoint is stubbed at ``oauth.request_tokens`` so nothing
leaves the machine; the credential store is the real one, isolated to a
temp directory by conftest.
"""

import asyncio
import time

import httpx
import pytest

from mcp_webexcalling import credentials as c
from mcp_webexcalling import oauth
from mcp_webexcalling.webex_client import WebexApiError, WebexClient


def make_client(handler, **kwargs):
    client = WebexClient(retry_backoff=0.0, **kwargs)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


def stub_tokens(monkeypatch, *, access="new-access", refresh="new-refresh", calls=None):
    def fake(*, api_base_url, payload, timeout=30.0):
        if calls is not None:
            calls.append(payload)
        return oauth.TokenPair(
            access_token=access,
            refresh_token=refresh,
            expires_in=1209600,
            refresh_token_expires_in=7776000,
            scopes="a b",
        )

    monkeypatch.setattr(oauth, "request_tokens", fake)


@pytest.mark.asyncio
async def test_expiring_token_is_refreshed_before_the_request(monkeypatch, stored_credentials):
    stored_credentials(access_token="old-access", expires_at=time.time() + 30)
    calls = []
    stub_tokens(monkeypatch, calls=calls)
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler)
    await client._request("GET", "/organizations")
    assert calls, "a refresh should have been attempted"
    assert calls[0]["grant_type"] == "refresh_token"
    assert seen["auth"] == "Bearer new-access", "the request must use the new token"
    await client.aclose()


@pytest.mark.asyncio
async def test_fresh_token_is_not_refreshed(monkeypatch, stored_credentials):
    stored_credentials(access_token="good", expires_at=time.time() + 86400)
    calls = []
    stub_tokens(monkeypatch, calls=calls)

    client = make_client(lambda r: httpx.Response(200, json={"ok": True}))
    await client._request("GET", "/organizations")
    assert calls == [], "a valid token must not trigger a refresh"
    await client.aclose()


@pytest.mark.asyncio
async def test_401_triggers_exactly_one_refresh_then_retries(monkeypatch, stored_credentials):
    stored_credentials(access_token="stale", expires_at=time.time() + 86400)
    calls = []
    stub_tokens(monkeypatch, calls=calls)
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        if request.headers.get("Authorization") == "Bearer stale":
            return httpx.Response(401, json={"message": "expired"})
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler)
    result = await client._request("GET", "/people")
    assert result == {"ok": True}
    assert len(calls) == 1, "exactly one refresh attempt"
    assert attempts["n"] == 2, "original request plus one retry"
    await client.aclose()


@pytest.mark.asyncio
async def test_refresh_failure_is_recorded_and_not_retried_forever(monkeypatch, stored_credentials):
    stored_credentials(access_token="stale", expires_at=time.time() + 86400)
    calls = []

    def failing(*, api_base_url, payload, timeout=30.0):
        calls.append(payload)
        raise oauth.OAuthError("refresh token revoked")

    monkeypatch.setattr(oauth, "request_tokens", failing)

    client = make_client(lambda r: httpx.Response(401, json={"message": "nope"}))
    with pytest.raises(WebexApiError):
        await client._request("GET", "/people")

    assert len(calls) == 1, "one failed refresh per request, never a loop"
    stored = c.load()
    assert stored.auth_error and "revoked" in stored.auth_error
    assert stored.auth_error_at is not None
    await client.aclose()


@pytest.mark.asyncio
async def test_a_pasted_token_never_attempts_refresh(monkeypatch):
    c.save(c.Credentials(mode=c.MODE_TRIAL, access_token="pasted"))
    calls = []
    stub_tokens(monkeypatch, calls=calls)

    client = make_client(lambda r: httpx.Response(401, json={"message": "expired"}))
    with pytest.raises(WebexApiError):
        await client._request("GET", "/people")
    assert calls == [], "there is nothing to refresh with"
    await client.aclose()


@pytest.mark.asyncio
async def test_rotated_refresh_token_is_persisted(monkeypatch, stored_credentials):
    stored_credentials(access_token="old", refresh_token="old-refresh",
                       expires_at=time.time() + 30)
    stub_tokens(monkeypatch, access="rotated-access", refresh="rotated-refresh")

    client = make_client(lambda r: httpx.Response(200, json={"ok": True}))
    await client._request("GET", "/organizations")

    stored = c.load()
    assert stored.access_token == "rotated-access"
    assert stored.refresh_token == "rotated-refresh", (
        "Webex rotates the refresh token; the new one must be saved"
    )
    await client.aclose()


@pytest.mark.asyncio
async def test_concurrent_calls_refresh_only_once(monkeypatch, stored_credentials):
    """Ten simultaneous tool calls must not mint ten refreshes."""
    stored_credentials(access_token="old", expires_at=time.time() + 30)
    calls = []
    stub_tokens(monkeypatch, calls=calls)

    client = make_client(lambda r: httpx.Response(200, json={"ok": True}))
    await asyncio.gather(*(client._request("GET", "/organizations") for _ in range(10)))
    assert len(calls) == 1, f"expected a single refresh, got {len(calls)}"
    await client.aclose()


@pytest.mark.asyncio
async def test_refresh_defers_to_another_process_that_already_rotated(
    monkeypatch, stored_credentials
):
    """If a sibling process refreshed first, adopt its token rather than
    burning our own (now stale) refresh token."""
    stored_credentials(access_token="old", expires_at=time.time() + 30)
    calls = []
    stub_tokens(monkeypatch, calls=calls)

    client = make_client(lambda r: httpx.Response(200, json={"ok": True}))

    # Simulate the sibling writing a fresh credential set before we take the lock.
    c.save(
        c.Credentials(
            mode=c.MODE_OAUTH, access_token="sibling-access",
            refresh_token="sibling-refresh", client_id="cid", client_secret="sec",
            expires_at=time.time() + 86400,
        )
    )
    await client._refresh_credentials()

    assert calls == [], "should have adopted the sibling's token, not refreshed"
    assert client.access_token == "sibling-access"
    await client.aclose()
