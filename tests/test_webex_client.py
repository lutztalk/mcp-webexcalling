"""Tests for WebexClient HTTP behaviour: retries, pagination, errors.

These use httpx.MockTransport so no network access is required.
"""

import httpx
import pytest

from mcp_webexcalling.webex_client import WebexApiError, WebexClient


def make_client(handler, **kwargs):
    """Build a WebexClient wired to a mock transport."""
    client = WebexClient(access_token="test-token", retry_backoff=0.0, **kwargs)
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers=client.headers,
    )
    return client


@pytest.mark.asyncio
async def test_successful_get_returns_json():
    def handler(request):
        return httpx.Response(200, json={"displayName": "Ada"})

    client = make_client(handler)
    result = await client.get_my_info()
    assert result["displayName"] == "Ada"
    await client.aclose()


@pytest.mark.asyncio
async def test_retries_on_500_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler, max_retries=3)
    result = await client._request("GET", "/organizations")
    assert result == {"ok": True}
    assert calls["n"] == 3
    await client.aclose()


@pytest.mark.asyncio
async def test_retries_on_429_honors_retry_after():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"message": "slow down"})
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler, max_retries=2)
    result = await client._request("GET", "/people")
    assert result == {"ok": True}
    assert calls["n"] == 2
    await client.aclose()


@pytest.mark.asyncio
async def test_does_not_retry_on_400():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(400, json={"message": "bad input"})

    client = make_client(handler, max_retries=3)
    with pytest.raises(WebexApiError) as exc:
        await client._request("GET", "/people")
    assert exc.value.status_code == 400
    assert calls["n"] == 1  # no retries on client errors
    await client.aclose()


@pytest.mark.asyncio
async def test_exhausts_retries_then_raises():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(503, json={"message": "unavailable"})

    client = make_client(handler, max_retries=2)
    with pytest.raises(WebexApiError) as exc:
        await client._request("GET", "/organizations")
    assert exc.value.status_code == 503
    assert calls["n"] == 3  # initial + 2 retries
    await client.aclose()


@pytest.mark.asyncio
async def test_network_error_retried_then_raised():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        raise httpx.ConnectError("no route")

    client = make_client(handler, max_retries=2)
    with pytest.raises(WebexApiError):
        await client._request("GET", "/organizations")
    assert calls["n"] == 3
    await client.aclose()


@pytest.mark.asyncio
async def test_pagination_follows_link_header():
    def handler(request):
        request.url.params.get("page", "1")
        if "page" not in request.url.params and "cursor" not in str(request.url):
            # first page
            next_url = str(request.url.copy_set_param("page", "2"))
            return httpx.Response(
                200,
                json={"items": [{"id": 1}, {"id": 2}]},
                headers={"Link": f'<{next_url}>; rel="next"'},
            )
        # second page, no next link
        return httpx.Response(200, json={"items": [{"id": 3}]})

    client = make_client(handler)
    items = await client._get_items("/locations", {}, max_results=0)
    assert [i["id"] for i in items] == [1, 2, 3]
    await client.aclose()


@pytest.mark.asyncio
async def test_pagination_respects_max_results():
    def handler(request):
        next_url = str(request.url.copy_set_param("page", "2"))
        return httpx.Response(
            200,
            json={"items": [{"id": 1}, {"id": 2}, {"id": 3}]},
            headers={"Link": f'<{next_url}>; rel="next"'},
        )

    client = make_client(handler)
    items = await client._get_items("/locations", {}, max_results=2)
    assert len(items) == 2
    await client.aclose()


# ------------------------------------------------------------------ #
# Actionable error messages: status + API-provided message + hint
# ------------------------------------------------------------------ #
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "hint_fragment"),
    [
        (401, "check your access token"),
        (403, "admin access and required scopes"),
        (404, "may not exist or be available for your organization"),
    ],
)
async def test_status_error_message_has_status_api_message_and_hint(
    status, hint_fragment
):
    """401/403/404 errors must carry all three actionable parts."""

    def handler(request):
        return httpx.Response(status, json={"message": "api says no"})

    client = make_client(handler, max_retries=0)
    with pytest.raises(WebexApiError) as exc:
        await client._request("GET", "/people/p1")
    text = str(exc.value)
    assert f"HTTP {status}" in text  # the status code
    assert "api says no" in text  # the API's own message
    assert hint_fragment in text  # the actionable hint
    assert "/people/p1" in text  # which call failed
    assert exc.value.status_code == status
    await client.aclose()


@pytest.mark.asyncio
async def test_status_error_400_includes_request_url_and_params():
    def handler(request):
        return httpx.Response(400, json={"message": "bad startTime"})

    client = make_client(handler, max_retries=0)
    with pytest.raises(WebexApiError) as exc:
        await client._request("GET", "/cdr_feed", params={"startTime": "nope"})
    text = str(exc.value)
    assert "HTTP 400" in text
    assert "bad startTime" in text
    assert "Request URL:" in text
    assert "startTime=nope" in text
    assert "Bad Request" in text
    await client.aclose()


@pytest.mark.asyncio
async def test_status_error_429_mentions_rate_limit():
    def handler(request):
        return httpx.Response(
            429, headers={"Retry-After": "0"}, json={"message": "slow down"}
        )

    client = make_client(handler, max_retries=0)
    with pytest.raises(WebexApiError) as exc:
        await client._request("GET", "/people")
    text = str(exc.value)
    assert "HTTP 429" in text
    assert "slow down" in text
    assert "Rate limit exceeded" in text
    await client.aclose()


@pytest.mark.asyncio
async def test_status_error_with_non_json_body_still_actionable():
    def handler(request):
        return httpx.Response(401, text="<html>nope</html>")

    client = make_client(handler, max_retries=0)
    with pytest.raises(WebexApiError) as exc:
        await client._request("GET", "/people/me")
    text = str(exc.value)
    assert "HTTP 401" in text
    assert "<html>nope</html>" in text  # raw body is surfaced
    assert "check your access token" in text
    await client.aclose()


@pytest.mark.asyncio
async def test_204_returns_empty_dict():
    def handler(request):
        return httpx.Response(204)

    client = make_client(handler)
    result = await client._request("DELETE", "/devices/123")
    assert result == {}
    await client.aclose()


@pytest.mark.asyncio
async def test_create_device_by_mac_normalizes_and_validates():
    captured = {}

    def handler(request):
        import json
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "dev1"})

    client = make_client(handler)
    await client.create_device_by_mac(
        "aa:bb:cc:dd:ee:ff", "Cisco 8841", person_id="person-1"
    )
    assert captured["body"]["mac"] == "AABBCCDDEEFF"
    assert captured["body"]["personId"] == "person-1"

    with pytest.raises(ValueError):
        await client.create_device_by_mac("ZZZZ", "Cisco 8841", person_id="person-1")

    # POST /devices requires an owner: exactly one of person_id/workspace_id.
    with pytest.raises(ValueError):
        await client.create_device_by_mac("aa:bb:cc:dd:ee:ff", "Cisco 8841")
    with pytest.raises(ValueError):
        await client.create_device_by_mac(
            "aa:bb:cc:dd:ee:ff", "Cisco 8841",
            person_id="person-1", workspace_id="ws-1",
        )
    await client.aclose()


@pytest.mark.asyncio
async def test_test_connection_reports_ok():
    def handler(request):
        if request.url.path.endswith("/people/me"):
            return httpx.Response(200, json={"displayName": "Ada", "id": "x", "orgId": "o"})
        if request.url.path.endswith("/organizations"):
            return httpx.Response(200, json={"items": [{"id": "o", "displayName": "Acme"}]})
        return httpx.Response(404)

    client = make_client(handler)
    result = await client.test_connection()
    assert result["ok"] is True
    assert result["authenticatedAs"]["displayName"] == "Ada"
    assert result["adminAccess"] is True
    await client.aclose()


@pytest.mark.asyncio
async def test_test_connection_handles_bad_token():
    def handler(request):
        return httpx.Response(401, json={"message": "invalid token"})

    client = make_client(handler, max_retries=0)
    result = await client.test_connection()
    assert result["ok"] is False
    assert result["status_code"] == 401
    assert "hint" in result
    await client.aclose()


# ------------------------------------------------------------------ #
# API-contract regression tests: real endpoint paths and filters
# ------------------------------------------------------------------ #
@pytest.mark.asyncio
async def test_queue_details_uses_location_scoped_path():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        return httpx.Response(200, json={"id": "q1", "name": "Support"})

    client = make_client(handler)
    await client.get_call_queue_details("loc1", "q1")
    assert seen["path"].endswith("/telephony/config/locations/loc1/queues/q1")
    await client.aclose()


@pytest.mark.asyncio
async def test_hunt_group_add_member_uses_agents_id_objects():
    seen = {}

    def handler(request):
        seen.setdefault("paths", []).append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={
                "id": "hg1", "name": "HG", "locationId": "loc1",
                "agents": [{"id": "existing", "firstName": "A"}],
            })
        import json
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={})

    client = make_client(handler)
    await client.add_member_to_hunt_group("loc1", "hg1", "new-person")
    assert any(
        m == "PUT" and p.endswith("/telephony/config/locations/loc1/huntGroups/hg1")
        for m, p in seen["paths"]
    )
    # Agents are {"id": ...} objects (no invented "members" field), and the
    # read-only locationId is not echoed back.
    assert seen["body"]["agents"] == [{"id": "existing"}, {"id": "new-person"}]
    assert "members" not in seen["body"]
    assert "locationId" not in seen["body"]
    await client.aclose()


@pytest.mark.asyncio
async def test_simultaneous_ring_uses_telephony_config_path():
    """Person simultaneous ring is NOT a /people/{id}/features/* resource;
    the real endpoint is /telephony/config/people/{id}/simultaneousRing
    (wxc_sdk endpoint map / Webex API reference)."""
    seen = {"calls": []}

    def handler(request):
        seen["calls"].append((request.method, request.url.path))
        return httpx.Response(200, json={"enabled": True, "phoneNumbers": []})

    client = make_client(handler)
    await client.update_simultaneous_ring_settings(
        "p1", enabled=False, phone_numbers=["+12125550100"]
    )
    assert [m for m, _p in seen["calls"]] == ["GET", "PUT"]
    for _method, path in seen["calls"]:
        assert path.endswith("/telephony/config/people/p1/simultaneousRing")
        assert "/features/" not in path
    await client.aclose()


@pytest.mark.asyncio
async def test_simultaneous_ring_put_body_strips_read_only_and_uses_documented_keys():
    """The modify simultaneousRing API accepts only enabled /
    doNotRingIfOnCallEnabled / criteriasEnabled / phoneNumbers (Webex API
    reference via wxc_sdk: SimRing.update() excludes the criteria list, which
    is managed by the dedicated criteria endpoints). The merge must strip the
    read-only criteria list and write numbers under the documented
    ``phoneNumbers`` key — not the invented ``numbers`` key, which the real
    API would silently ignore."""
    import json

    seen = {}

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={
                "enabled": True,
                "doNotRingIfOnCallEnabled": True,
                "criteriasEnabled": True,
                "phoneNumbers": [
                    {"phoneNumber": "+19995550000", "answerConfirmationEnabled": True}
                ],
                "criteria": [{"id": "crit-1", "scheduleName": "workday"}],
                "criterias": [{"id": "crit-1"}],
            })
        seen["put_body"] = json.loads(request.content)
        return httpx.Response(200, json={})

    client = make_client(handler)
    await client.update_simultaneous_ring_settings(
        "p1", enabled=False, phone_numbers=["+12125550100", "+12125550101"]
    )
    body = seen["put_body"]
    # Read-only criteria list(s) never echoed back on PUT.
    assert "criteria" not in body
    assert "criterias" not in body
    # Numbers land under the documented key in the documented shape.
    assert body["phoneNumbers"] == [
        {"phoneNumber": "+12125550100", "answerConfirmationEnabled": False},
        {"phoneNumber": "+12125550101", "answerConfirmationEnabled": False},
    ]
    assert "numbers" not in body
    # Writable settings from GET are preserved by the merge; enabled updated.
    assert body["enabled"] is False
    assert body["doNotRingIfOnCallEnabled"] is True
    assert body["criteriasEnabled"] is True
    await client.aclose()


@pytest.mark.asyncio
async def test_simultaneous_ring_merge_keeps_existing_numbers_when_not_given():
    """Updating only ``enabled`` must not clobber the configured numbers."""
    import json

    seen = {}
    existing = [{"phoneNumber": "+19995550000", "answerConfirmationEnabled": True}]

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={
                "enabled": False,
                "phoneNumbers": existing,
                "criteria": [{"id": "crit-1"}],
            })
        seen["put_body"] = json.loads(request.content)
        return httpx.Response(200, json={})

    client = make_client(handler)
    await client.update_simultaneous_ring_settings("p1", enabled=True)
    body = seen["put_body"]
    assert body["enabled"] is True
    assert body["phoneNumbers"] == existing
    assert "criteria" not in body
    await client.aclose()


@pytest.mark.asyncio
async def test_voicemail_messages_use_real_path():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        return httpx.Response(200, json={"items": [{"id": "m1"}]})

    client = make_client(handler)
    result = await client.list_voicemail_messages(max_results=5)
    assert seen["path"].endswith("/telephony/voiceMessages")
    assert result == [{"id": "m1"}]
    await client.aclose()


@pytest.mark.asyncio
async def test_list_phone_numbers_sends_phoneNumber_filter():
    seen = {}

    def handler(request):
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"items": []})

    client = make_client(handler)
    await client.list_phone_numbers(number="+12125550100")
    assert seen["params"]["phoneNumber"] == "+12125550100"
    assert "number" not in seen["params"]
    await client.aclose()


@pytest.mark.asyncio
async def test_assign_license_uses_patch_licenses_users():
    seen = {}

    def handler(request):
        import json
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={})

    client = make_client(handler)
    await client.assign_license_to_user("p1", "lic1")
    assert seen["method"] == "PATCH"
    assert seen["path"].endswith("/licenses/users")
    assert seen["body"]["licenses"] == [{"operation": "add", "id": "lic1"}]
    await client.aclose()


@pytest.mark.asyncio
async def test_cdr_single_request_sends_full_params_and_resolves_location_name():
    """The CDR call must send the full filter set on its one and only
    attempt, with the location resolved to its NAME (not the raw ID)."""
    seen = {"cdr_calls": 0}

    def handler(request):
        if request.url.path.endswith("/locations/loc-id-1"):
            return httpx.Response(200, json={"id": "loc-id-1", "name": "HQ Office"})
        if request.url.path.endswith("/cdr_feed"):
            seen["cdr_calls"] += 1
            seen["params"] = dict(request.url.params)
            return httpx.Response(200, json={"items": []})
        return httpx.Response(404, json={"message": "nope"})

    client = make_client(handler)
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    start = (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    end = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    await client.get_call_detail_records(
        start_time=start, end_time=end, location_id="loc-id-1"
    )
    assert seen["cdr_calls"] == 1  # no parameter-guessing loop
    assert seen["params"]["locations"] == "HQ Office"
    assert seen["params"]["startTime"] == start
    assert seen["params"]["endTime"] == end
    await client.aclose()


@pytest.mark.asyncio
async def test_cdr_person_filter_matches_user_uuid_from_hydra_id():
    """person_id (base64 Hydra ID) must match CDR records by 'User UUID'."""
    import base64

    uuid = "52f4c6cb-c169-4d57-8574-600b7b9de54f"
    hydra = base64.b64encode(
        f"ciscospark://us/PEOPLE/{uuid}".encode()
    ).decode().rstrip("=")

    def handler(request):
        if request.url.path.endswith("/cdr_feed"):
            return httpx.Response(200, json={"items": [
                {"User UUID": uuid.upper(), "Duration": "30"},
                {"User UUID": "someone-else", "Duration": "60"},
            ]})
        return httpx.Response(404)

    client = make_client(handler)
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    records = await client.get_call_detail_records(
        start_time=(now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        end_time=(now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        person_id=hydra,
    )
    assert len(records) == 1
    assert records[0]["User UUID"] == uuid.upper()
    await client.aclose()


@pytest.mark.asyncio
async def test_user_call_statistics_scoped_to_person():
    """get_user_call_statistics must actually filter by the person."""
    uuid = "52f4c6cb-c169-4d57-8574-600b7b9de54f"
    import base64
    hydra = base64.b64encode(
        f"ciscospark://us/PEOPLE/{uuid}".encode()
    ).decode().rstrip("=")

    def handler(request):
        if request.url.path.endswith("/cdr_feed"):
            return httpx.Response(200, json={"items": [
                {"User UUID": uuid, "Duration": "120"},
                {"User UUID": "other-user", "Duration": "999"},
            ]})
        return httpx.Response(404)

    client = make_client(handler)
    stats = await client.get_user_call_statistics(hydra, "", "")
    assert stats["totalCalls"] == 1
    assert stats["totalSeconds"] == 120  # the other user's call is excluded
    await client.aclose()


@pytest.mark.asyncio
async def test_get_voicemail_message_early_exits_pagination():
    """The per-message lookup must stop fetching pages once the id is found."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        next_url = str(request.url.copy_set_param("page", str(calls["n"] + 1)))
        return httpx.Response(
            200,
            json={"items": [{"id": f"m{calls['n']}"}]},
            headers={"Link": f'<{next_url}>; rel="next"'},
        )

    client = make_client(handler)
    message = await client.get_voicemail_message("m2")
    assert message["id"] == "m2"
    assert calls["n"] == 2  # found on page 2; page 3 was never fetched
    await client.aclose()


@pytest.mark.asyncio
async def test_get_voicemail_message_not_found_raises_404():
    def handler(request):
        return httpx.Response(200, json={"items": [{"id": "other"}]})

    client = make_client(handler)
    with pytest.raises(WebexApiError) as exc:
        await client.get_voicemail_message("missing")
    assert exc.value.status_code == 404
    assert "missing" in str(exc.value)
    assert "capped" not in str(exc.value)  # mailbox was fully scanned
    await client.aclose()


@pytest.mark.asyncio
async def test_get_voicemail_message_scan_is_page_capped():
    """A mailbox that paginates forever must not make the lookup unbounded."""
    from mcp_webexcalling.webex_client import _VOICEMAIL_SEARCH_MAX_PAGES

    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        next_url = str(request.url.copy_set_param("page", str(calls["n"] + 1)))
        return httpx.Response(
            200,
            json={"items": [{"id": f"m{calls['n']}"}]},
            headers={"Link": f'<{next_url}>; rel="next"'},  # always a next page
        )

    client = make_client(handler)
    with pytest.raises(WebexApiError) as exc:
        await client.get_voicemail_message("never-there")
    assert calls["n"] == _VOICEMAIL_SEARCH_MAX_PAGES
    assert exc.value.status_code == 404
    assert "capped" in str(exc.value)
    await client.aclose()


@pytest.mark.asyncio
async def test_get_items_retries_transient_errors_per_hop():
    """Paginated GETs must go through the retry machinery."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={})
        return httpx.Response(200, json={"items": [{"id": "1"}]})

    client = make_client(handler, max_retries=2)
    items = await client._get_items("/locations", {}, max_results=10)
    assert items == [{"id": "1"}]
    assert calls["n"] == 2  # one 429 retried, then success
    await client.aclose()


@pytest.mark.asyncio
async def test_download_recording_follows_metadata_link():
    def handler(request):
        if request.url.path.endswith("/convergedRecordings/r1"):
            return httpx.Response(200, json={
                "id": "r1",
                "temporaryDirectDownloadLinks": {
                    "audioDownloadLink": "https://testserver/download/r1.mp3",
                },
            })
        if request.url.path.endswith("/download/r1.mp3"):
            return httpx.Response(200, content=b"AUDIOBYTES")
        return httpx.Response(404)

    client = make_client(handler)
    data = await client.download_call_recording("r1")
    assert data == b"AUDIOBYTES"
    await client.aclose()
