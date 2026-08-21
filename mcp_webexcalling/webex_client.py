"""Webex API Client for interacting with Webex Calling APIs"""

import asyncio
import base64
import binascii
import logging
import random
import time
import urllib.parse
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any

import httpx

from . import credentials as cred_store
from . import oauth
from .config import MISSING_TOKEN_MESSAGE, get_settings, resolve_auth

logger = logging.getLogger("mcp_webexcalling")


def _hydra_uuid(hydra_id: str) -> str | None:
    """Extract the bare UUID from a base64 Hydra ID.

    People API IDs are base64 of ``ciscospark://us/PEOPLE/<uuid>`` while CDR
    records carry the bare ``User UUID``. Returns the lowercase UUID, the
    input lowercased if it already looks like a bare UUID, or ``None``.
    """
    if not hydra_id:
        return None
    candidate = hydra_id.strip()
    try:
        padded = candidate + "=" * (-len(candidate) % 4)
        decoded = base64.b64decode(padded).decode("utf-8", errors="strict")
        if "://" in decoded:
            return decoded.rsplit("/", 1)[-1].lower() or None
    except (binascii.Error, UnicodeDecodeError, ValueError):
        pass
    # Already a bare UUID (or at least not a Hydra ID) — compare as-is.
    return candidate.lower() or None


# HTTP status codes that are worth retrying (transient server / throttling).
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Page size cap enforced by the Webex APIs. Requests for more than this are
# satisfied by following pagination ``Link`` headers.
_WEBEX_PAGE_LIMIT = 100

# The voicemail API has no per-message GET, so a single-message lookup scans
# the mailbox list. Cap the scan so a pathological mailbox (or a mock that
# paginates forever) cannot make the lookup unbounded.
_VOICEMAIL_SEARCH_MAX_PAGES = 20

# Read-only fields in the simultaneousRing GET body that the modify (PUT) API
# does not accept: schedule criteria are managed via the dedicated
# .../simultaneousRing/criteria endpoints. The documented key is ``criteria``;
# ``criterias`` covers the idiosyncratic plural Webex uses in sibling keys
# (``criteriasEnabled``) and older payloads. Verified against the Webex API
# reference mirror in wxc_sdk (SimRing.update() excludes ``criteria``; the
# generated Modify-Simultaneous-Ring request model has no criteria list).
_SIM_RING_READ_ONLY_FIELDS = ("criteria", "criterias")


class WebexApiError(Exception):
    """Raised when the Webex API returns an error response.

    Carries the HTTP ``status_code`` (when available) so callers can branch on
    it without parsing the message string.
    """

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class WebexClient:
    """Client for interacting with Webex APIs.

    A single :class:`httpx.AsyncClient` is created lazily and reused across
    requests for connection pooling. Call :meth:`aclose` (or use the client as
    an async context manager) to release the connection pool.
    """

    def __init__(
        self,
        access_token: str | None = None,
        base_url: str | None = None,
        *,
        timeout: float | None = None,
        max_retries: int | None = None,
        retry_backoff: float | None = None,
    ):
        # Only consult settings for values the caller did not supply. This lets
        # ``WebexClient(access_token="...")`` work without a .env file.
        settings = get_settings(require_token=False)

        #: Credentials loaded from the store, when that is where the token
        #: came from. Present means this client can renew itself.
        self._credentials: cred_store.Credentials | None = None

        if access_token:
            self.access_token = access_token
        else:
            resolved = resolve_auth(settings)
            if not resolved.access_token:
                raise ValueError(MISSING_TOKEN_MESSAGE)
            self.access_token = resolved.access_token
            self._credentials = resolved.credentials

        # Serialises refreshes inside this process; a lockfile in the
        # credential store serialises them across processes.
        self._refresh_lock = asyncio.Lock()

        self.base_url = (base_url or settings.webex_base_url).rstrip("/")
        self.analytics_base_url = settings.webex_analytics_base_url.rstrip("/")
        self.timeout = timeout if timeout is not None else settings.webex_request_timeout
        self.max_retries = (
            max_retries if max_retries is not None else settings.webex_max_retries
        )
        self.retry_backoff = (
            retry_backoff if retry_backoff is not None else settings.webex_retry_backoff
        )
        self._max_connections = settings.webex_max_connections

        self._client: httpx.AsyncClient | None = None

    @property
    def headers(self) -> dict[str, str]:
        """Request headers for the current access token.

        A property rather than a snapshot: after a refresh rotates the token,
        every subsequent request must carry the new one.
        """
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }

    # ------------------------------------------------------------------ #
    # Connection lifecycle
    # ------------------------------------------------------------------ #
    def _get_http_client(self) -> httpx.AsyncClient:
        """Return the shared httpx client, creating it on first use."""
        if self._client is None or self._client.is_closed:
            limits = httpx.Limits(
                max_connections=self._max_connections,
                max_keepalive_connections=self._max_connections,
            )
            # Auth is sent per-request, not baked in here: a refresh rotates
            # the access token and the pooled client must pick it up.
            self._client = httpx.AsyncClient(timeout=self.timeout, limits=limits)
        return self._client

    # ------------------------------------------------------------------ #
    # Token refresh
    # ------------------------------------------------------------------ #
    def _can_refresh(self) -> bool:
        """True when stored credentials can renew themselves unattended."""
        return self._credentials is not None and self._credentials.can_refresh

    async def _ensure_token_fresh(self) -> None:
        """Refresh proactively when the access token is close to expiring."""
        if self._credentials is None or not self._credentials.needs_refresh():
            return
        await self._refresh_credentials()

    async def _refresh_credentials(self, *, stale_token: str | None = None) -> bool:
        """Renew the access token. Returns True when a usable new token exists.

        ``stale_token`` is the token that just failed (or was about to
        expire). If the current token already differs, another coroutine
        refreshed while this one waited for the lock and there is nothing
        left to do — without that check, ten concurrent tool calls would
        mint ten refreshes and nine of them would burn a rotated token.

        Refresh is serialised twice over: an ``asyncio.Lock`` stops concurrent
        tool calls in this process from refreshing at once, and a lockfile in
        the credential store stops sibling server processes (Claude Desktop
        and Claude Code each spawn their own) from doing the same. Webex
        rotates the refresh token when it is redeemed, so an unsynchronised
        double refresh would leave one process persisting a dead credential.
        """
        if self._credentials is None:
            return False

        async with self._refresh_lock:
            creds = self._credentials
            if creds is None:  # pragma: no cover - narrowed for type checkers
                return False

            if stale_token is not None and self.access_token != stale_token:
                # A concurrent refresh already replaced the failing token.
                return True
            if stale_token is None and not creds.needs_refresh():
                # A concurrent refresh already renewed it.
                return False

            before = creds.access_token
            try:
                refreshed = await asyncio.to_thread(self._refresh_blocking)
            except Exception as e:  # recorded, then surfaced on the next call
                self._record_auth_error(str(e))
                logger.error("Webex token refresh failed: %s", e)
                return False
            if refreshed is None:
                return False
            self._credentials = refreshed
            self.access_token = refreshed.access_token
            return refreshed.access_token != before

    def _refresh_blocking(self) -> "cred_store.Credentials | None":
        """Do the refresh under the cross-process lock (runs off-loop)."""
        creds = self._credentials
        if creds is None:  # pragma: no cover - guarded by the caller
            return None

        with cred_store.refresh_lock() as acquired:
            if not acquired:
                # Another process held the lock for the whole timeout; it has
                # almost certainly refreshed already, so use whatever it wrote.
                logger.warning("Timed out waiting for the credential lock")
                return cred_store.load()

            # Re-read inside the lock: a sibling process may have rotated the
            # token while we were waiting, in which case there is nothing to do.
            current = cred_store.load()
            if (
                current is not None
                and current.access_token != creds.access_token
                and not current.needs_refresh()
            ):
                logger.info("Another process refreshed the token; using it")
                return current

            source = current if current is not None else creds
            if not source.can_refresh:
                return None

            pair = oauth.request_tokens(
                api_base_url=self.base_url,
                payload=oauth.refresh_payload(
                    client_id=source.client_id or "",
                    client_secret=source.client_secret or "",
                    refresh_token=source.refresh_token or "",
                ),
                timeout=self.timeout,
            )
            updated = cred_store.Credentials(
                mode=source.mode,
                access_token=pair.access_token,
                expires_at=pair.expires_at,
                # Webex may return the same refresh token or a rotated one.
                refresh_token=pair.refresh_token or source.refresh_token,
                refresh_token_expires_at=(
                    pair.refresh_token_expires_at or source.refresh_token_expires_at
                ),
                client_id=source.client_id,
                client_secret=source.client_secret,
                scopes=pair.scopes or source.scopes,
                org_id=source.org_id,
            )
            cred_store.save(updated)
            logger.info("Refreshed the Webex access token")
            return updated

    def _record_auth_error(self, message: str) -> None:
        """Persist a refresh failure so later calls fail fast, not loudly.

        Without this the server would re-attempt a doomed refresh on every
        tool call, hammering the token endpoint and filling the org's audit
        log. With it, the next call explains what to do instead.
        """
        if self._credentials is None:
            return
        self._credentials.auth_error = message[:500]
        self._credentials.auth_error_at = time.time()
        try:
            cred_store.save(self._credentials)
        except OSError as e:  # pragma: no cover - store may be read-only
            logger.debug("Could not record auth error: %s", e)

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    async def __aenter__(self) -> "WebexClient":
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ #
    # Core request helper
    # ------------------------------------------------------------------ #
    @staticmethod
    def _retry_after_seconds(response: httpx.Response) -> float | None:
        """Parse a ``Retry-After`` header (seconds form) if present."""
        value = response.headers.get("Retry-After")
        if not value:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    async def _request_raw(
        self,
        method: str,
        endpoint: str,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> httpx.Response:
        """Make an HTTP request to the Webex API with retries and backoff.

        Returns the successful :class:`httpx.Response` (so callers can read
        headers such as pagination ``Link``). Retries transient failures
        (429/5xx and network errors) up to ``self.max_retries`` times using
        exponential backoff with jitter, honouring a ``Retry-After`` header
        when the server sends one.

        ``base_url`` overrides the default host for a single call (used for the
        analytics/CDR endpoints) without mutating shared client state, which
        keeps concurrent requests safe.

        ``endpoint`` may also be an absolute URL (``http(s)://...``) — used for
        pagination ``Link`` hops and API-provided download links — in which
        case it is requested as-is.
        """
        if endpoint.startswith(("http://", "https://")):
            url = endpoint
        else:
            root = (base_url or self.base_url).rstrip("/")
            url = f"{root}{endpoint}"
        client = self._get_http_client()

        await self._ensure_token_fresh()

        attempt = 0
        last_exc: Exception | None = None
        refreshed_on_401 = False

        while attempt <= self.max_retries:
            try:
                headers = self.headers
                token_used = self.access_token
                response = await client.request(
                    method=method,
                    url=url,
                    params=params,
                    json=json_data,
                    headers=headers,
                )
                response.raise_for_status()
                return response

            except httpx.HTTPStatusError as e:
                status = e.response.status_code
                if status == 401 and not refreshed_on_401 and self._can_refresh():
                    # The token expired mid-session (or the server restarted
                    # with a stale one). Exactly one refresh attempt, then the
                    # request is retried once — never a loop.
                    refreshed_on_401 = True
                    if await self._refresh_credentials(stale_token=token_used):
                        continue
                if status in _RETRYABLE_STATUS and attempt < self.max_retries:
                    delay = self._retry_after_seconds(e.response)
                    if delay is None:
                        delay = self.retry_backoff * (2 ** attempt) + random.uniform(
                            0, self.retry_backoff
                        )
                    logger.warning(
                        "Webex %s %s -> HTTP %s; retrying in %.2fs (attempt %d/%d)",
                        method, endpoint, status, delay, attempt + 1, self.max_retries,
                    )
                    await asyncio.sleep(delay)
                    attempt += 1
                    last_exc = e
                    continue
                raise self._build_status_error(e, method, endpoint, url, params) from e

            except httpx.RequestError as e:
                # Network / timeout errors are transient — retry.
                if attempt < self.max_retries:
                    delay = self.retry_backoff * (2 ** attempt) + random.uniform(
                        0, self.retry_backoff
                    )
                    logger.warning(
                        "Webex %s %s network error (%s); retrying in %.2fs (attempt %d/%d)",
                        method, endpoint, type(e).__name__, delay,
                        attempt + 1, self.max_retries,
                    )
                    await asyncio.sleep(delay)
                    attempt += 1
                    last_exc = e
                    continue
                raise WebexApiError(
                    f"Request failed for {method} {endpoint} after "
                    f"{self.max_retries + 1} attempts: {e}"
                ) from e

        # Loop exhausted on a retryable status error.
        if isinstance(last_exc, httpx.HTTPStatusError):
            raise self._build_status_error(
                last_exc, method, endpoint, url, params
            ) from last_exc
        raise WebexApiError(
            f"Request failed for {method} {endpoint}: {last_exc}"
        )

    async def _request(
        self,
        method: str,
        endpoint: str,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> Any:
        """Make a request via :meth:`_request_raw` and parse the JSON body."""
        response = await self._request_raw(
            method, endpoint, params, json_data, base_url=base_url
        )
        if response.status_code == 204 or not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            # Non-JSON success body (rare) — return raw text.
            return {"raw": response.text}

    @staticmethod
    def _build_status_error(
        e: httpx.HTTPStatusError,
        method: str,
        endpoint: str,
        url: str,
        params: dict[str, Any] | None,
    ) -> WebexApiError:
        """Build a rich, actionable error from an HTTP status error."""
        status = e.response.status_code
        error_msg = f"HTTP {status} error for {method} {endpoint}"

        try:
            error_body = e.response.json()
            full_error = str(error_body)
            if isinstance(error_body, dict) and "message" in error_body:
                error_msg += f": {error_body['message']}"
            elif isinstance(error_body, dict) and "errors" in error_body:
                error_msg += f": {error_body['errors']}"
            elif isinstance(error_body, dict) and "error" in error_body:
                error_msg += f": {error_body['error']}"
            elif isinstance(error_body, dict) and "description" in error_body:
                error_msg += f": {error_body['description']}"
            else:
                error_msg += f": {full_error[:500]}"
        except ValueError:
            error_msg += f": {e.response.text[:500]}"

        if status == 400:
            if params:
                query_string = urllib.parse.urlencode(params)
                error_msg += f"\n   Request URL: {url}?{query_string}"
            else:
                error_msg += f"\n   Request URL: {url}"
            error_msg += " (Bad Request - check parameter formats, especially date/time formats)"
        elif status == 401:
            error_msg += " (Authentication failed - check your access token; personal tokens expire after 12 hours)"
        elif status == 403:
            error_msg += " (Permission denied - ensure you have admin access and required scopes)"
        elif status == 404:
            error_msg += f" (Endpoint not found - {endpoint} may not exist or be available for your organization)"
        elif status == 429:
            error_msg += " (Rate limit exceeded - automatic retries were exhausted)"

        return WebexApiError(error_msg, status_code=status)

    # ------------------------------------------------------------------ #
    # Pagination helper
    # ------------------------------------------------------------------ #
    async def _iter_item_pages(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        *,
        page_size: int = _WEBEX_PAGE_LIMIT,
        base_url: str | None = None,
        items_key: str = "items",
    ) -> "AsyncIterator[list[dict[str, Any]]]":
        """Async-iterate a collection endpoint one page at a time.

        Each yield is one page's item list. The first hop is host-relative;
        subsequent hops follow the absolute ``rel="next"`` Link URL, which
        already encodes its params. Every hop goes through ``_request_raw`` so
        the retry/backoff machinery applies to all pages. Callers that stop
        early simply break out — no further pages are fetched.
        """
        params = dict(params or {})
        params["max"] = page_size

        next_url: str | None = endpoint
        next_params: dict[str, Any] | None = params

        while next_url:
            response = await self._request_raw(
                "GET", next_url, params=next_params, base_url=base_url
            )

            body = response.json() if response.content else {}
            yield body.get(items_key, []) if isinstance(body, dict) else []

            next_link = response.links.get("next")
            next_url = next_link.get("url") if next_link else None
            next_params = None  # absolute Link URLs carry their own query

    async def _get_items(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        *,
        max_results: int = 100,
        base_url: str | None = None,
        items_key: str = "items",
    ) -> list[dict[str, Any]]:
        """GET a collection endpoint, transparently following pagination.

        Webex caps each page at ~100 items and returns a ``Link`` header with a
        ``rel="next"`` URL. This walks those links until ``max_results`` items
        are collected (or the data is exhausted). Pass ``max_results=0`` to
        fetch every available item.
        """
        unlimited = max_results in (0, None)
        page_size = _WEBEX_PAGE_LIMIT if unlimited else min(max_results, _WEBEX_PAGE_LIMIT)

        collected: list[dict[str, Any]] = []
        async with aclosing(
            self._iter_item_pages(
                endpoint, params, page_size=page_size,
                base_url=base_url, items_key=items_key,
            )
        ) as pages:
            async for page_items in pages:
                collected.extend(page_items)
                if not unlimited and len(collected) >= max_results:
                    return collected[:max_results]

        return collected

    async def get_organization_info(self) -> dict[str, Any]:
        """Get information about the organization"""
        return await self._request("GET", "/organizations")

    async def get_my_info(self) -> dict[str, Any]:
        """Get information about the authenticated user"""
        return await self._request("GET", "/people/me")

    async def test_connection(self) -> dict[str, Any]:
        """Validate the access token and report connectivity status.

        Returns a structured health-check result rather than raising, so it can
        be surfaced as a friendly diagnostic. Confirms the token works, who it
        belongs to, and whether organization-level (admin) access is available.
        """
        result: dict[str, Any] = {
            "ok": False,
            "base_url": self.base_url,
            "analytics_base_url": self.analytics_base_url,
        }
        try:
            me = await self.get_my_info()
            result["ok"] = True
            result["authenticatedAs"] = {
                "displayName": me.get("displayName"),
                "emails": me.get("emails"),
                "id": me.get("id"),
                "orgId": me.get("orgId"),
                "type": me.get("type"),
            }
        except WebexApiError as e:
            result["error"] = str(e)
            result["status_code"] = e.status_code
            if e.status_code == 401:
                result["hint"] = (
                    "Token is invalid or expired. Personal access tokens expire "
                    "after 12 hours; generate a new one, or use an OAuth "
                    "integration/service app with admin scopes for long-lived "
                    "access (bot tokens cannot use Calling admin APIs)."
                )
            return result
        except Exception as e:  # network etc.
            result["error"] = str(e)
            return result

        # Probe admin scope (non-fatal).
        try:
            orgs = await self.get_organization_info()
            result["adminAccess"] = True
            items = orgs.get("items") if isinstance(orgs, dict) else None
            if items:
                result["organization"] = {
                    "id": items[0].get("id"),
                    "displayName": items[0].get("displayName"),
                }
        except WebexApiError as e:
            result["adminAccess"] = False
            result["adminAccessNote"] = (
                f"Organization-level access unavailable ({e.status_code}). "
                "Admin/telephony tools may not work with this token."
            )
        return result

    async def list_locations(
        self, org_id: str | None = None, max_results: int = 100
    ) -> list[dict[str, Any]]:
        """List all locations in the organization"""
        params = {"max": max_results}
        if org_id:
            params["orgId"] = org_id

        return await self._get_items("/locations", params, max_results=max_results)

    async def get_location_details(self, location_id: str) -> dict[str, Any]:
        """Get detailed information about a specific location"""
        return await self._request("GET", f"/locations/{location_id}")

    async def list_users(
        self,
        org_id: str | None = None,
        location_id: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """List users in the organization"""
        params = {"max": max_results}
        if org_id:
            params["orgId"] = org_id
        if location_id:
            params["locationId"] = location_id
            # The locationId filter is only honoured with calling data.
            params["callingData"] = "true"

        return await self._get_items("/people", params, max_results=max_results)

    async def get_user_details(self, person_id: str) -> dict[str, Any]:
        """Get detailed information about a specific user"""
        return await self._request("GET", f"/people/{person_id}")

    async def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        """Get user information by email address"""
        params = {"email": email}
        response = await self._request("GET", "/people", params=params)
        items = response.get("items", [])
        return items[0] if items else None

    async def get_user_calling_settings(self, person_id: str) -> dict[str, Any]:
        """Get calling settings for a user including extension data

        Uses GET /people/{personId} with callingData=true parameter
        See: https://developer.webex.com/calling/docs/api/v1/people/get-person-details
        """
        return await self._request(
            "GET",
            f"/people/{person_id}",
            params={"callingData": "true"}
        )

    async def list_call_queues(
        self, location_id: str | None = None, max_results: int = 100
    ) -> list[dict[str, Any]]:
        """List all call queues"""
        params = {"max": max_results}
        if location_id:
            params["locationId"] = location_id

        return await self._get_items("/telephony/config/queues", params, max_results=max_results)

    async def get_call_queue_details(
        self, location_id: str, queue_id: str
    ) -> dict[str, Any]:
        """Get details about a specific call queue.

        The Webex API only exposes queue details location-scoped:
        GET /telephony/config/locations/{locationId}/queues/{queueId}
        """
        return await self._request(
            "GET", f"/telephony/config/locations/{location_id}/queues/{queue_id}"
        )

    async def list_auto_attendants(
        self, location_id: str | None = None, max_results: int = 100
    ) -> list[dict[str, Any]]:
        """List all auto attendants"""
        params = {"max": max_results}
        if location_id:
            params["locationId"] = location_id

        return await self._get_items("/telephony/config/autoAttendants", params, max_results=max_results)

    async def get_auto_attendant_details(
        self, location_id: str, auto_attendant_id: str
    ) -> dict[str, Any]:
        """Get details about a specific auto attendant.

        The Webex API only exposes auto attendant details location-scoped:
        GET /telephony/config/locations/{locationId}/autoAttendants/{autoAttendantId}
        """
        return await self._request(
            "GET",
            f"/telephony/config/locations/{location_id}/autoAttendants/{auto_attendant_id}",
        )

    async def get_call_history(
        self,
        person_id: str | None = None,
        location_id: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """Get call history - uses the same endpoint as get_call_detail_records.

        The tool schema documents ``start_time``/``end_time`` as optional, so
        default them to the largest window the CDR API accepts (48 hours ago
        to 5 minutes ago, with a small safety margin) when omitted.
        """
        from datetime import datetime, timedelta, timezone

        if not start_time or not end_time:
            now = datetime.now(timezone.utc)
            if not end_time:
                end_time = (now - timedelta(minutes=6)).strftime(
                    "%Y-%m-%dT%H:%M:%S.000Z"
                )
            if not start_time:
                start_time = (now - timedelta(hours=47, minutes=55)).strftime(
                    "%Y-%m-%dT%H:%M:%S.000Z"
                )
        return await self.get_call_detail_records(
            start_time=start_time,
            end_time=end_time,
            person_id=person_id,
            location_id=location_id,
            max_results=max_results,
        )

    async def search_users(
        self, query: str, org_id: str | None = None, max_results: int = 100
    ) -> list[dict[str, Any]]:
        """Search for users by display name or email"""
        params: dict[str, Any] = {"displayName": query}
        if org_id:
            params["orgId"] = org_id

        by_name = await self._get_items("/people", params, max_results=max_results)
        # Also try searching by email
        by_email = await self._get_items(
            "/people", {"email": query}, max_results=max_results
        )

        # Combine and deduplicate results
        results = {}
        for item in by_name:
            results[item.get("id")] = item
        for item in by_email:
            results[item.get("id")] = item

        return list(results.values())[:max_results] if max_results else list(results.values())

    # ========== License Management ==========

    async def list_licenses(
        self, org_id: str | None = None, max_results: int = 100
    ) -> list[dict[str, Any]]:
        """List all licenses in the organization"""
        params = {"max": max_results}
        if org_id:
            params["orgId"] = org_id

        return await self._get_items("/licenses", params, max_results=max_results)

    async def get_license_details(self, license_id: str) -> dict[str, Any]:
        """Get details about a specific license"""
        return await self._request("GET", f"/licenses/{license_id}")

    async def list_user_licenses(
        self, person_id: str
    ) -> list[dict[str, Any]]:
        """List licenses assigned to a user.

        There is no ``/people/{id}/licenses`` endpoint in the Webex API; a
        person's licenses are the ``licenses`` ID array on the person record,
        hydrated here via GET /licenses/{licenseId}.
        """
        person = await self.get_user_details(person_id)
        license_ids = person.get("licenses") or []
        licenses: list[dict[str, Any]] = []
        for license_id in license_ids:
            try:
                licenses.append(await self.get_license_details(license_id))
            except WebexApiError:
                # Keep the ID visible even if the detail lookup fails.
                licenses.append({"id": license_id})
        return licenses

    async def assign_license_to_user(
        self, person_id: str, license_id: str
    ) -> dict[str, Any]:
        """Assign a license to a user.

        Uses the Licenses API "Assign Licenses to Users" operation:
        PATCH /licenses/users with an ``add`` operation.
        """
        return await self._request(
            "PATCH",
            "/licenses/users",
            json_data={
                "personId": person_id,
                "licenses": [{"operation": "add", "id": license_id}],
            },
        )

    async def remove_license_from_user(
        self, person_id: str, license_id: str
    ) -> dict[str, Any]:
        """Remove a license from a user via PATCH /licenses/users."""
        return await self._request(
            "PATCH",
            "/licenses/users",
            json_data={
                "personId": person_id,
                "licenses": [{"operation": "remove", "id": license_id}],
            },
        )

    # ========== Device Management ==========

    async def list_devices(
        self,
        person_id: str | None = None,
        location_id: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """List devices"""
        params = {"max": max_results}
        if person_id:
            params["personId"] = person_id
        if location_id:
            params["locationId"] = location_id

        return await self._get_items("/devices", params, max_results=max_results)

    async def get_device_details(self, device_id: str) -> dict[str, Any]:
        """Get details about a specific device"""
        return await self._request("GET", f"/devices/{device_id}")

    # ========== Phone Numbers ==========

    async def list_phone_numbers(
        self,
        location_id: str | None = None,
        org_id: str | None = None,
        number: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """List phone numbers"""
        params = {"max": max_results}
        if location_id:
            params["locationId"] = location_id
        if org_id:
            params["orgId"] = org_id
        if number:
            # The API's filter parameter is "phoneNumber" (an unknown "number"
            # param would be silently ignored, returning the unfiltered list).
            params["phoneNumber"] = number

        return await self._get_items("/telephony/config/numbers", params, max_results=max_results)

    async def get_phone_number_details(self, phone_number: str) -> dict[str, Any]:
        """Get details about a specific phone number.

        Numbers have no per-ID resource endpoint in the Webex API; the org
        numbers list is filtered by ``phoneNumber`` instead and the matching
        entry returned.
        """
        matches = await self._get_items(
            "/telephony/config/numbers",
            {"phoneNumber": phone_number},
            max_results=100,
        )
        for item in matches:
            if item.get("phoneNumber") == phone_number:
                return item
        if matches:
            return matches[0]
        raise WebexApiError(
            f"Phone number {phone_number} not found in this organization",
            status_code=404,
        )

    # ========== User Extension Management ==========

    # Read-only People API fields that must not be echoed back in a PUT body.
    _PERSON_READ_ONLY_KEYS = frozenset(
        {"created", "lastModified", "lastActivity", "status", "invitePending",
         "loginEnabled", "type", "sipAddresses", "xmppFederationJid"}
    )

    async def update_user_extension(
        self,
        person_id: str,
        extension: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        phone_number: str | None = None,
        mobile_number: str | None = None,
        location_id: str | None = None,
    ) -> dict[str, Any]:
        """Update a user's calling extension and related settings.

        Update-a-Person is a full-record update, so the current record is
        fetched with ``callingData=true``, the changes merged in, and the full
        object PUT back — also with ``callingData=true``, without which the
        People API silently ignores calling fields (extension, locationId,
        phoneNumbers) while still returning 200.
        """
        current = await self.get_user_calling_settings(person_id)
        update_data = {
            k: v for k, v in current.items()
            if k not in self._PERSON_READ_ONLY_KEYS
        }

        if extension is not None:
            update_data["extension"] = extension
        if first_name is not None:
            update_data["firstName"] = first_name
        if last_name is not None:
            update_data["lastName"] = last_name
        if location_id is not None:
            update_data["locationId"] = location_id

        if phone_number is not None or mobile_number is not None:
            phone_numbers = [dict(p) for p in current.get("phoneNumbers", [])]

            def _set_number(number_type: str, value: str, primary: bool) -> None:
                for entry in phone_numbers:
                    if entry.get("type") == number_type:
                        entry["value"] = value
                        return
                phone_numbers.append(
                    {"type": number_type, "value": value, "primary": primary}
                )

            if phone_number is not None:
                _set_number("work", phone_number, primary=True)
            if mobile_number is not None:
                _set_number("mobile", mobile_number, primary=False)
            update_data["phoneNumbers"] = phone_numbers

        return await self._request(
            "PUT",
            f"/people/{person_id}",
            params={"callingData": "true"},
            json_data=update_data,
        )

    async def assign_phone_number_to_user(
        self, person_id: str, phone_number: str
    ) -> dict[str, Any]:
        """Assign a phone number to a user as their work number.

        Merges the number into the person's ``phoneNumbers`` and PUTs the full
        record back with ``callingData=true`` (there is no per-number PUT
        endpoint in the Webex API).
        """
        current = await self.get_user_calling_settings(person_id)
        update_data = {
            k: v for k, v in current.items()
            if k not in self._PERSON_READ_ONLY_KEYS
        }

        phone_numbers = [dict(p) for p in current.get("phoneNumbers", [])]
        for entry in phone_numbers:
            if entry.get("type") == "work":
                entry["value"] = phone_number
                break
        else:
            phone_numbers.append(
                {"type": "work", "value": phone_number, "primary": True}
            )
        update_data["phoneNumbers"] = phone_numbers

        return await self._request(
            "PUT",
            f"/people/{person_id}",
            params={"callingData": "true"},
            json_data=update_data,
        )

    async def update_user_calling_features(
        self,
        person_id: str,
        call_forwarding_enabled: bool | None = None,
        voicemail_enabled: bool | None = None,
        call_recording_enabled: bool | None = None,
        call_waiting_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Update user calling features via the real per-feature endpoints.

        Each provided flag is routed to its own Webex Calling person settings
        resource (``/people/{personId}/features/...``) — there is no bulk
        "features" object in the Webex API. Forwarding uses the ``always``
        rule's enabled flag.
        """
        results: dict[str, Any] = {"personId": person_id, "updated": []}

        if call_waiting_enabled is not None:
            await self._request(
                "PUT",
                f"/people/{person_id}/features/callWaiting",
                json_data={"enabled": call_waiting_enabled},
            )
            results["updated"].append({"callWaiting": call_waiting_enabled})

        if voicemail_enabled is not None:
            current = await self._request(
                "GET", f"/people/{person_id}/features/voicemail"
            )
            current["enabled"] = voicemail_enabled
            await self._request(
                "PUT", f"/people/{person_id}/features/voicemail", json_data=current
            )
            results["updated"].append({"voicemail": voicemail_enabled})

        if call_recording_enabled is not None:
            current = await self._request(
                "GET", f"/people/{person_id}/features/callRecording"
            )
            current["enabled"] = call_recording_enabled
            await self._request(
                "PUT",
                f"/people/{person_id}/features/callRecording",
                json_data=current,
            )
            results["updated"].append({"callRecording": call_recording_enabled})

        if call_forwarding_enabled is not None:
            current = await self._request(
                "GET", f"/people/{person_id}/features/callForwarding"
            )
            forwarding = current.get("callForwarding", {})
            always = forwarding.get("always", {})
            always["enabled"] = call_forwarding_enabled
            forwarding["always"] = always
            current["callForwarding"] = forwarding
            await self._request(
                "PUT",
                f"/people/{person_id}/features/callForwarding",
                json_data=current,
            )
            results["updated"].append({"callForwarding": call_forwarding_enabled})

        if not results["updated"]:
            results["note"] = "No feature flags were provided; nothing was changed."
        return results

    # ========== Reporting and Analytics ==========

    @staticmethod
    def _format_cdr_time(date_val: Any) -> str:
        """Normalize a time value to the CDR API's required format.

        The detailed-call-history API requires ISO 8601 UTC with milliseconds:
        ``YYYY-MM-DDTHH:MM:SS.mmmZ``. Accepts ISO strings (with or without
        milliseconds / offsets) and datetime objects; unparseable strings are
        returned as-is so the API can produce its own validation error.
        """
        from datetime import datetime, timezone

        if isinstance(date_val, str):
            cleaned = date_val.strip()
            try:
                dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
            except ValueError:
                return cleaned
        else:
            dt = date_val
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
        return dt.strftime(f"%Y-%m-%dT%H:%M:%S.{dt.microsecond // 1000:03d}Z")

    async def get_call_detail_records(
        self,
        start_time: str | None = None,
        end_time: str | None = None,
        person_id: str | None = None,
        location_id: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """Get call detail records (CDRs) for reporting.

        Uses the Webex Calling detailed call history endpoint
        (GET {analytics_base_url}/cdr_feed), following pagination. Requires
        the "Webex Calling Detailed Call History API access" role, and the
        API only accepts times between 48 hours and 5 minutes ago.

        ``location_id`` is resolved to the location's *name* because the
        feed's ``locations`` filter matches names as shown in Control Hub.
        ``person_id`` is applied as a post-filter against each record's
        ``User UUID`` (the feed has no person query parameter).
        """
        if not start_time:
            raise ValueError("start_time is required for call detail records")
        if not end_time:
            raise ValueError("end_time is required for call detail records")

        start_time_iso_ms = self._format_cdr_time(start_time)
        end_time_iso_ms = self._format_cdr_time(end_time)

        params: dict[str, Any] = {
            "startTime": start_time_iso_ms,
            "endTime": end_time_iso_ms,
        }

        if location_id:
            # The cdr_feed "locations" parameter expects location NAMES (as in
            # Control Hub), not IDs — resolve the ID unless we were already
            # given something that does not look like a Hydra ID.
            location_name = location_id
            try:
                location = await self.get_location_details(location_id)
                location_name = location.get("name") or location_id
            except WebexApiError:
                logger.warning(
                    "Could not resolve location %s to a name; passing the raw "
                    "value to the CDR locations filter", location_id,
                )
            params["locations"] = location_name

        endpoint = "/cdr_feed"
        analytics_base_url = self.analytics_base_url

        try:
            records = await self._get_items(
                endpoint,
                params,
                max_results=max_results,
                base_url=analytics_base_url,
            )
        except WebexApiError as e:
            error_msg = str(e)
            if e.status_code == 400:
                error_msg += self._describe_cdr_range_problems(
                    start_time_iso_ms, end_time_iso_ms
                )
                raise WebexApiError(
                    f"Failed to retrieve call detail records: {error_msg}",
                    status_code=e.status_code,
                ) from e
            if e.status_code == 403:
                raise WebexApiError(
                    "Access denied (403 Forbidden). You need the 'Webex Calling "
                    "Detailed Call History API access' role. This role must be "
                    "assigned by another administrator - you cannot assign it to "
                    "yourself. Contact your Webex administrator to assign this "
                    f"role to your account. Original error: {error_msg}",
                    status_code=e.status_code,
                ) from e
            if e.status_code == 401:
                raise WebexApiError(
                    "Authentication failed. Check your access token and ensure "
                    f"it has the required scopes. Original error: {error_msg}",
                    status_code=e.status_code,
                ) from e
            if e.status_code == 404:
                raise WebexApiError(
                    f"Endpoint not found (404). Using endpoint: "
                    f"{analytics_base_url}{endpoint}. Verify your organization "
                    "has Webex Calling enabled and the endpoint is available. "
                    f"Original error: {error_msg}",
                    status_code=e.status_code,
                ) from e
            raise

        # Filter by person if requested. CDR records identify users via the
        # bare "User UUID" while the People API uses base64 Hydra IDs, so the
        # ID is decoded before comparing (case-insensitively).
        if person_id and records:
            person_uuid = _hydra_uuid(person_id)
            filtered_records = []
            for record in records:
                record_uuid = str(
                    record.get("User UUID") or record.get("userUuid") or ""
                ).lower()
                if person_uuid and record_uuid == person_uuid:
                    filtered_records.append(record)
                    continue
                # Legacy/mock shapes that carry an explicit personId.
                from_person = (
                    record.get("from", {}).get("personId")
                    if isinstance(record.get("from"), dict) else None
                )
                to_person = (
                    record.get("to", {}).get("personId")
                    if isinstance(record.get("to"), dict) else None
                )
                if person_id in (from_person, to_person, record.get("personId")):
                    filtered_records.append(record)
            records = filtered_records

        return records

    @staticmethod
    def _describe_cdr_range_problems(start_iso: str, end_iso: str) -> str:
        """Explain date-range violations for a CDR 400 error (or '')."""
        from datetime import datetime, timedelta, timezone

        try:
            start_dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        except ValueError:
            return (
                "\nDates must be ISO 8601 UTC with milliseconds "
                "(YYYY-MM-DDTHH:MM:SS.mmmZ)."
            )

        now = datetime.now(timezone.utc)
        min_time = now - timedelta(hours=48)
        max_time = now - timedelta(minutes=5)
        issues = []
        if start_dt < min_time:
            issues.append(f"startTime ({start_iso}) is more than 48 hours ago")
        if start_dt > max_time:
            issues.append(f"startTime ({start_iso}) is less than 5 minutes ago")
        if end_dt < min_time:
            issues.append(f"endTime ({end_iso}) is more than 48 hours ago")
        if end_dt > max_time:
            issues.append(f"endTime ({end_iso}) is less than 5 minutes ago")
        if start_dt > end_dt:
            issues.append("startTime must be before endTime")
        if not issues:
            return ""
        joined = "\n".join(f"  - {issue}" for issue in issues)
        return (
            f"\nDate range validation failed:\n{joined}\n"
            "API requires: startTime and endTime must be between 5 minutes "
            "ago and 48 hours ago."
        )

    @staticmethod
    def _cdr_duration(call: dict[str, Any]) -> int:
        """Duration of a CDR in seconds, coercing string values safely."""
        raw = call.get("Duration", call.get("duration", 0))
        try:
            return int(str(raw or 0).strip() or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _cdr_answered(call: dict[str, Any]) -> bool:
        """Whether a CDR represents an answered/completed call."""
        answered = call.get("Answered")
        if answered is not None:
            return str(answered).strip().lower() == "true"
        outcome = call.get("Call outcome")
        if outcome is not None:
            return str(outcome).strip().lower() == "success"
        # Legacy/mock shapes.
        return call.get("status") == "completed"

    async def get_call_analytics(
        self,
        start_time: str,
        end_time: str,
        location_id: str | None = None,
    ) -> dict[str, Any]:
        """Get call analytics aggregated from call detail records.

        Metrics come from the real cdr_feed fields: ``Answered`` /
        ``Call outcome`` for completion and ``Duration`` (seconds) for talk
        time.
        """
        call_history = await self.get_call_detail_records(
            start_time=start_time,
            end_time=end_time,
            location_id=location_id,
            max_results=1000
        )

        total_calls = len(call_history)
        completed_calls = sum(1 for call in call_history if self._cdr_answered(call))
        missed_calls = total_calls - completed_calls
        total_duration = sum(self._cdr_duration(call) for call in call_history)

        return {
            "totalCalls": total_calls,
            "completedCalls": completed_calls,
            "missedCalls": missed_calls,
            "totalDuration": total_duration,
            "averageDuration": total_duration / completed_calls if completed_calls > 0 else 0,
            "callHistory": call_history[:100],  # Return first 100 for details
        }

    async def get_queue_analytics(
        self,
        location_id: str,
        queue_id: str,
        start_time: str,
        end_time: str,
    ) -> dict[str, Any]:
        """Get analytics for a specific call queue.

        CDRs carry no ``queueId`` field; queue involvement is matched via the
        queue's phone number/extension appearing as a called/redirecting party
        or a ``CallQueue`` related/redirect reason.
        """
        queue_details = await self.get_call_queue_details(location_id, queue_id)
        queue_number = str(queue_details.get("phoneNumber") or "")
        queue_extension = str(queue_details.get("extension") or "")

        call_history = await self.get_call_detail_records(
            start_time=start_time,
            end_time=end_time,
            max_results=1000
        )

        def _involves_queue(call: dict[str, Any]) -> bool:
            reasons = " ".join(
                str(call.get(key) or "")
                for key in ("Related reason", "Redirect reason", "Transfer related reason")
            ).lower()
            if "callqueue" in reasons.replace(" ", ""):
                return True
            candidates = [
                str(call.get(key) or "")
                for key in (
                    "Called number", "Calling number", "Redirecting number",
                    "Transfer related calling number", "Dialed digits",
                )
            ]
            for value in candidates:
                if queue_number and queue_number in value:
                    return True
                if queue_extension and value.strip() == queue_extension:
                    return True
            return False

        queue_calls = [call for call in call_history if _involves_queue(call)]

        return {
            "queueId": queue_id,
            "locationId": location_id,
            "queueName": queue_details.get("name"),
            "totalCalls": len(queue_calls),
            "calls": queue_calls[:100],
        }

    # ========== Additional Data Retrieval ==========

    async def list_trunk_groups(
        self, location_name: str | None = None, max_results: int = 100
    ) -> list[dict[str, Any]]:
        """List local gateway trunks.

        GET /telephony/config/premisePstn/trunks (there is no
        ``/telephony/config/trunkGroups`` endpoint in the Webex API). The
        trunks list filters by ``locationName``, not location ID.
        """
        params: dict[str, Any] = {"max": max_results}
        if location_name:
            params["locationName"] = location_name

        return await self._get_items(
            "/telephony/config/premisePstn/trunks", params, max_results=max_results
        )

    async def get_trunk_group_details(self, trunk_group_id: str) -> dict[str, Any]:
        """Get details about a specific local gateway trunk"""
        return await self._request(
            "GET", f"/telephony/config/premisePstn/trunks/{trunk_group_id}"
        )

    async def list_hunt_groups(
        self, location_id: str | None = None, max_results: int = 100
    ) -> list[dict[str, Any]]:
        """List hunt groups"""
        params = {"max": max_results}
        if location_id:
            params["locationId"] = location_id

        return await self._get_items("/telephony/config/huntGroups", params, max_results=max_results)

    async def get_hunt_group_details(
        self, location_id: str, hunt_group_id: str
    ) -> dict[str, Any]:
        """Get details about a specific hunt group.

        The Webex API only exposes hunt group details location-scoped:
        GET /telephony/config/locations/{locationId}/huntGroups/{huntGroupId}
        """
        return await self._request(
            "GET",
            f"/telephony/config/locations/{location_id}/huntGroups/{hunt_group_id}",
        )

    async def list_call_park_extensions(
        self, location_id: str | None = None, max_results: int = 100
    ) -> list[dict[str, Any]]:
        """List call park extensions.

        GET /telephony/config/callParkExtensions (the flat
        ``/telephony/config/callPark`` path does not exist).
        """
        params = {"max": max_results}
        if location_id:
            params["locationId"] = location_id

        return await self._get_items(
            "/telephony/config/callParkExtensions", params, max_results=max_results
        )

    async def get_location_features(self, location_id: str) -> dict[str, Any]:
        """Summarize calling features configured at a location.

        The Locations API has no ``features`` field, so this aggregates the
        real per-feature list endpoints filtered to the location.
        """
        location = await self.get_location_details(location_id)
        queues = await self.list_call_queues(location_id=location_id, max_results=100)
        hunt_groups = await self.list_hunt_groups(
            location_id=location_id, max_results=100
        )
        auto_attendants = await self.list_auto_attendants(
            location_id=location_id, max_results=100
        )
        call_park_extensions = await self.list_call_park_extensions(
            location_id=location_id, max_results=100
        )
        return {
            "locationId": location_id,
            "locationName": location.get("name"),
            "callQueues": queues,
            "huntGroups": hunt_groups,
            "autoAttendants": auto_attendants,
            "callParkExtensions": call_park_extensions,
        }

    # ========== Enhanced Device Management ==========

    async def associate_device_to_user(
        self, device_id: str, person_id: str
    ) -> dict[str, Any]:
        """Re-home a device to a different user.

        The Devices API has no PUT to reassign a device, so this performs the
        documented flow: DELETE the device, then generate an activation code
        for the new owner (the device is re-onboarded with that code).
        """
        await self._request("DELETE", f"/devices/{device_id}")
        activation = await self._request(
            "POST", "/devices/activationCode", json_data={"personId": person_id}
        )
        return {
            "deletedDeviceId": device_id,
            "personId": person_id,
            "activation": activation,
            "note": (
                "The Webex API cannot reassign a device in place. The device "
                "was removed; enter the returned activation code on the device "
                "to register it to the new user."
            ),
        }

    async def unassociate_device(self, device_id: str) -> dict[str, Any]:
        """Remove a device (the only way the Webex API detaches a device).

        DELETE /devices/{deviceId}; re-add it later with an activation code
        or by MAC address.
        """
        await self._request("DELETE", f"/devices/{device_id}")
        return {"deviceId": device_id, "deleted": True}

    async def provision_device(
        self,
        person_id: str,
        mac_address: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Provision a device for a user.

        With ``mac_address`` and ``model``: POST /devices (create by MAC,
        associated to the person). Otherwise: POST /devices/activationCode
        for manual onboarding.
        """
        if mac_address and model:
            return await self.create_device_by_mac(
                mac_address, model, person_id=person_id
            )
        if mac_address or model:
            raise ValueError(
                "Provide both mac_address and model to create by MAC, or "
                "neither to generate an activation code."
            )
        return await self.generate_activation_code(person_id)

    async def activate_device(self, person_id: str) -> dict[str, Any]:
        """Generate an activation code to activate a device for a user.

        The Devices API has no /devices/{id}/activate action; activation is
        done by entering a code from POST /devices/activationCode.
        """
        return await self.generate_activation_code(person_id)

    async def generate_activation_code(
        self, person_id: str
    ) -> dict[str, Any]:
        """Generate an activation code for a new device

        Generates an activation code for phone registration using POST /devices/activationCode.
        Only requires personId - no MAC address or device creation needed.

        See: https://developer.webex.com/calling/docs/api/v1/devices/create-a-device-activation-code

        Args:
            person_id: The user ID to associate the device with
        """
        # Use the official endpoint: POST /devices/activationCode
        # Only personId is required per documentation
        activation_request = {
            "personId": person_id
        }

        return await self._request(
            "POST",
            "/devices/activationCode",
            json_data=activation_request
        )

    async def create_device_by_mac(
        self,
        mac_address: str,
        model: str,
        person_id: str | None = None,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        """Create/provision a device by MAC address.

        POST /devices requires an owner: exactly one of ``person_id`` or
        ``workspace_id``. The MAC address must be 12 hex digits.
        """
        # Validate MAC address format (12 hex digits)
        mac_clean = mac_address.replace(":", "").replace("-", "").upper()
        if len(mac_clean) != 12 or not all(c in "0123456789ABCDEF" for c in mac_clean):
            raise ValueError("MAC address must be 12 hexadecimal digits (e.g., 'AABBCCDDEEFF')")

        if bool(person_id) == bool(workspace_id):
            raise ValueError(
                "Exactly one of person_id or workspace_id is required — the "
                "Webex API associates a device with an owner at creation time."
            )

        device_data: dict[str, Any] = {
            "mac": mac_clean,
            "model": model,
        }
        if person_id:
            device_data["personId"] = person_id
        if workspace_id:
            device_data["workspaceId"] = workspace_id

        return await self._request(
            "POST",
            "/devices",
            json_data=device_data
        )

    async def deactivate_device(self, device_id: str) -> dict[str, Any]:
        """Deactivate (remove) a device.

        The Devices API has no deactivate action; the supported operation is
        DELETE /devices/{deviceId}. The device can be re-onboarded later with
        an activation code.
        """
        await self._request("DELETE", f"/devices/{device_id}")
        return {"deviceId": device_id, "deleted": True}

    async def get_device_associations(self, device_id: str) -> dict[str, Any]:
        """Get device associations and status"""
        device = await self.get_device_details(device_id)
        return {
            "deviceId": device_id,
            "personId": device.get("personId"),
            "workspaceId": device.get("workspaceId"),
            "locationId": device.get("locationId"),
            # The Devices API exposes connection state as "connectionStatus".
            "connectionStatus": device.get("connectionStatus"),
            "product": device.get("product"),
            "tags": device.get("tags", []),
        }

    async def list_user_devices(self, person_id: str) -> list[dict[str, Any]]:
        """List all devices associated with a user"""
        return await self.list_devices(person_id=person_id)

    # ========== Location CRUD Operations ==========

    async def create_location(
        self,
        name: str,
        address: dict[str, Any],
        time_zone: str,
        preferred_language: str,
        announcement_language: str | None = None,
        org_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a new location.

        POST /locations requires ``name``, ``address``, ``timeZone`` and
        ``preferredLanguage``.
        """
        data: dict[str, Any] = {
            "name": name,
            "address": address,
            "timeZone": time_zone,
            "preferredLanguage": preferred_language,
        }
        if announcement_language:
            data["announcementLanguage"] = announcement_language
        if org_id:
            data["orgId"] = org_id

        return await self._request("POST", "/locations", json_data=data)

    async def update_location(
        self,
        location_id: str,
        name: str | None = None,
        address: dict[str, Any] | None = None,
        time_zone: str | None = None,
        preferred_language: str | None = None,
    ) -> dict[str, Any]:
        """Update a location"""
        current = await self.get_location_details(location_id)
        update_data = {k: v for k, v in current.items() if k != "id"}

        if name:
            update_data["name"] = name
        if address:
            update_data["address"] = address
        if time_zone:
            update_data["timeZone"] = time_zone
        if preferred_language:
            update_data["preferredLanguage"] = preferred_language

        return await self._request("PUT", f"/locations/{location_id}", json_data=update_data)

    async def delete_location(self, location_id: str) -> dict[str, Any]:
        """Delete a location"""
        return await self._request("DELETE", f"/locations/{location_id}")

    # ========== User CRUD Operations ==========

    async def create_user(
        self,
        emails: list[str],
        display_name: str,
        first_name: str | None = None,
        last_name: str | None = None,
        org_id: str | None = None,
        location_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a new user"""
        data = {
            "emails": emails,
            "displayName": display_name,
        }
        if first_name:
            data["firstName"] = first_name
        if last_name:
            data["lastName"] = last_name
        if org_id:
            data["orgId"] = org_id
        if location_id:
            data["locationId"] = location_id

        # callingData=true is required for the People API to apply calling
        # fields such as locationId (omitting it silently drops them).
        params = {"callingData": "true"} if location_id else None
        return await self._request("POST", "/people", params=params, json_data=data)

    async def update_user(
        self,
        person_id: str,
        display_name: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        emails: list[str] | None = None,
        location_id: str | None = None,
    ) -> dict[str, Any]:
        """Update a user (full-record merge; callingData applied when needed)."""
        params = {"callingData": "true"} if location_id else None
        current = await self._request(
            "GET", f"/people/{person_id}", params=params
        )
        update_data = {
            k: v for k, v in current.items()
            if k not in self._PERSON_READ_ONLY_KEYS
        }

        if display_name:
            update_data["displayName"] = display_name
        if first_name:
            update_data["firstName"] = first_name
        if last_name:
            update_data["lastName"] = last_name
        if emails:
            update_data["emails"] = emails
        if location_id:
            update_data["locationId"] = location_id

        return await self._request(
            "PUT", f"/people/{person_id}", params=params, json_data=update_data
        )

    async def delete_user(self, person_id: str) -> dict[str, Any]:
        """Delete a user"""
        return await self._request("DELETE", f"/people/{person_id}")

    # ========== Call Queue Management ==========

    # Keys the GET detail endpoints return that must not be echoed back in a
    # PUT body (server-generated / read-only).
    _READ_ONLY_KEYS = frozenset({"id", "locationId", "locationName", "tollFreeNumber"})

    @classmethod
    def _updatable(cls, resource: dict[str, Any]) -> dict[str, Any]:
        """Return a copy of ``resource`` without read-only keys."""
        return {k: v for k, v in resource.items() if k not in cls._READ_ONLY_KEYS}

    @staticmethod
    def _normalize_agents(agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Reduce rich agent objects from a GET to the update shape.

        Queue/hunt-group agents are written as objects keyed by ``id`` (the
        person/workspace/virtual-line ID), optionally with ``weight``.
        """
        normalized = []
        for agent in agents:
            entry: dict[str, Any] = {"id": agent.get("id") or agent.get("personId")}
            if agent.get("weight") is not None:
                entry["weight"] = agent["weight"]
            normalized.append(entry)
        return [a for a in normalized if a["id"]]

    async def create_call_queue(
        self,
        name: str,
        location_id: str,
        call_policies: dict[str, Any],
        queue_settings: dict[str, Any],
        agents: list[dict[str, Any]],
        phone_number: str | None = None,
        extension: str | None = None,
    ) -> dict[str, Any]:
        """Create a new call queue.

        POST /telephony/config/locations/{locationId}/queues. The API requires
        ``callPolicies``, ``queueSettings``, ``agents`` and at least one of
        ``phoneNumber`` or ``extension``.
        """
        data: dict[str, Any] = {
            "name": name,
            "callPolicies": call_policies,
            "queueSettings": queue_settings,
            "agents": agents,
        }
        if phone_number:
            data["phoneNumber"] = phone_number
        if extension:
            data["extension"] = extension

        return await self._request(
            "POST",
            f"/telephony/config/locations/{location_id}/queues",
            json_data=data,
        )

    async def update_call_queue(
        self,
        location_id: str,
        queue_id: str,
        name: str | None = None,
        phone_number: str | None = None,
        extension: str | None = None,
        call_policies: dict[str, Any] | None = None,
        queue_settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update a call queue (location-scoped PUT with merged settings)."""
        current = await self.get_call_queue_details(location_id, queue_id)
        update_data = self._updatable(current)
        if isinstance(update_data.get("agents"), list):
            update_data["agents"] = self._normalize_agents(update_data["agents"])

        if name:
            update_data["name"] = name
        if phone_number:
            update_data["phoneNumber"] = phone_number
        if extension:
            update_data["extension"] = extension
        if call_policies:
            update_data["callPolicies"] = call_policies
        if queue_settings:
            update_data["queueSettings"] = queue_settings

        return await self._request(
            "PUT",
            f"/telephony/config/locations/{location_id}/queues/{queue_id}",
            json_data=update_data,
        )

    async def delete_call_queue(
        self, location_id: str, queue_id: str
    ) -> dict[str, Any]:
        """Delete a call queue"""
        return await self._request(
            "DELETE", f"/telephony/config/locations/{location_id}/queues/{queue_id}"
        )

    async def add_agent_to_queue(
        self, location_id: str, queue_id: str, person_id: str
    ) -> dict[str, Any]:
        """Add an agent to a call queue.

        Agents are written as ``{"id": <person/workspace/virtual-line id>}``
        objects merged into the queue's existing agent list via the
        location-scoped PUT.
        """
        queue = await self.get_call_queue_details(location_id, queue_id)
        agents = self._normalize_agents(queue.get("agents", []))
        if not any(agent["id"] == person_id for agent in agents):
            agents.append({"id": person_id})

        update_data = self._updatable(queue)
        update_data["agents"] = agents
        return await self._request(
            "PUT",
            f"/telephony/config/locations/{location_id}/queues/{queue_id}",
            json_data=update_data,
        )

    async def remove_agent_from_queue(
        self, location_id: str, queue_id: str, person_id: str
    ) -> dict[str, Any]:
        """Remove an agent from a call queue"""
        queue = await self.get_call_queue_details(location_id, queue_id)
        agents = [
            agent
            for agent in self._normalize_agents(queue.get("agents", []))
            if agent["id"] != person_id
        ]

        update_data = self._updatable(queue)
        update_data["agents"] = agents
        return await self._request(
            "PUT",
            f"/telephony/config/locations/{location_id}/queues/{queue_id}",
            json_data=update_data,
        )

    async def list_queue_agents(
        self, location_id: str, queue_id: str
    ) -> list[dict[str, Any]]:
        """List all agents in a call queue"""
        queue = await self.get_call_queue_details(location_id, queue_id)
        return queue.get("agents", [])

    # ========== Auto Attendant CRUD Operations ==========

    async def create_auto_attendant(
        self,
        name: str,
        location_id: str,
        business_schedule: str,
        business_hours_menu: dict[str, Any],
        after_hours_menu: dict[str, Any],
        phone_number: str | None = None,
        extension: str | None = None,
    ) -> dict[str, Any]:
        """Create a new auto attendant.

        POST /telephony/config/locations/{locationId}/autoAttendants. The API
        requires ``businessSchedule`` (the name of a schedule defined at the
        location), ``businessHoursMenu``, ``afterHoursMenu`` and at least one
        of ``phoneNumber`` or ``extension``.
        """
        data: dict[str, Any] = {
            "name": name,
            "businessSchedule": business_schedule,
            "businessHoursMenu": business_hours_menu,
            "afterHoursMenu": after_hours_menu,
        }
        if phone_number:
            data["phoneNumber"] = phone_number
        if extension:
            data["extension"] = extension

        return await self._request(
            "POST",
            f"/telephony/config/locations/{location_id}/autoAttendants",
            json_data=data,
        )

    async def update_auto_attendant(
        self,
        location_id: str,
        auto_attendant_id: str,
        name: str | None = None,
        phone_number: str | None = None,
        extension: str | None = None,
        business_schedule: str | None = None,
        business_hours_menu: dict[str, Any] | None = None,
        after_hours_menu: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update an auto attendant (location-scoped PUT with merged settings)."""
        current = await self.get_auto_attendant_details(location_id, auto_attendant_id)
        update_data = self._updatable(current)

        if name:
            update_data["name"] = name
        if phone_number:
            update_data["phoneNumber"] = phone_number
        if extension:
            update_data["extension"] = extension
        if business_schedule:
            update_data["businessSchedule"] = business_schedule
        if business_hours_menu:
            update_data["businessHoursMenu"] = business_hours_menu
        if after_hours_menu:
            update_data["afterHoursMenu"] = after_hours_menu

        return await self._request(
            "PUT",
            f"/telephony/config/locations/{location_id}/autoAttendants/{auto_attendant_id}",
            json_data=update_data,
        )

    async def delete_auto_attendant(
        self, location_id: str, auto_attendant_id: str
    ) -> dict[str, Any]:
        """Delete an auto attendant"""
        return await self._request(
            "DELETE",
            f"/telephony/config/locations/{location_id}/autoAttendants/{auto_attendant_id}",
        )

    # ========== Hunt Group CRUD Operations ==========

    async def create_hunt_group(
        self,
        name: str,
        location_id: str,
        call_policies: dict[str, Any],
        agents: list[dict[str, Any]],
        phone_number: str | None = None,
        extension: str | None = None,
    ) -> dict[str, Any]:
        """Create a new hunt group.

        POST /telephony/config/locations/{locationId}/huntGroups. The API
        requires ``callPolicies`` (including the ring policy), ``agents`` and
        at least one of ``phoneNumber`` or ``extension``.
        """
        data: dict[str, Any] = {
            "name": name,
            "callPolicies": call_policies,
            "agents": agents,
        }
        if phone_number:
            data["phoneNumber"] = phone_number
        if extension:
            data["extension"] = extension

        return await self._request(
            "POST",
            f"/telephony/config/locations/{location_id}/huntGroups",
            json_data=data,
        )

    async def update_hunt_group(
        self,
        location_id: str,
        hunt_group_id: str,
        name: str | None = None,
        phone_number: str | None = None,
        extension: str | None = None,
        call_policies: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update a hunt group (location-scoped PUT with merged settings)."""
        current = await self.get_hunt_group_details(location_id, hunt_group_id)
        update_data = self._updatable(current)
        if isinstance(update_data.get("agents"), list):
            update_data["agents"] = self._normalize_agents(update_data["agents"])

        if name:
            update_data["name"] = name
        if phone_number:
            update_data["phoneNumber"] = phone_number
        if extension:
            update_data["extension"] = extension
        if call_policies:
            update_data["callPolicies"] = call_policies

        return await self._request(
            "PUT",
            f"/telephony/config/locations/{location_id}/huntGroups/{hunt_group_id}",
            json_data=update_data,
        )

    async def delete_hunt_group(
        self, location_id: str, hunt_group_id: str
    ) -> dict[str, Any]:
        """Delete a hunt group"""
        return await self._request(
            "DELETE",
            f"/telephony/config/locations/{location_id}/huntGroups/{hunt_group_id}",
        )

    async def add_member_to_hunt_group(
        self, location_id: str, hunt_group_id: str, person_id: str
    ) -> dict[str, Any]:
        """Add a member (agent) to a hunt group.

        Hunt group members live in the ``agents`` array as ``{"id": ...}``
        objects; there is no ``members`` field in the Webex API.
        """
        group = await self.get_hunt_group_details(location_id, hunt_group_id)
        agents = self._normalize_agents(group.get("agents", []))
        if not any(agent["id"] == person_id for agent in agents):
            agents.append({"id": person_id})

        update_data = self._updatable(group)
        update_data["agents"] = agents
        return await self._request(
            "PUT",
            f"/telephony/config/locations/{location_id}/huntGroups/{hunt_group_id}",
            json_data=update_data,
        )

    async def remove_member_from_hunt_group(
        self, location_id: str, hunt_group_id: str, person_id: str
    ) -> dict[str, Any]:
        """Remove a member (agent) from a hunt group"""
        group = await self.get_hunt_group_details(location_id, hunt_group_id)
        agents = [
            agent
            for agent in self._normalize_agents(group.get("agents", []))
            if agent["id"] != person_id
        ]

        update_data = self._updatable(group)
        update_data["agents"] = agents
        return await self._request(
            "PUT",
            f"/telephony/config/locations/{location_id}/huntGroups/{hunt_group_id}",
            json_data=update_data,
        )

    # ========== Enhanced Phone Number Management ==========

    async def unassign_phone_number(self, phone_number: str) -> dict[str, Any]:
        """Unassign a phone number from the person who owns it.

        There is no per-number PUT endpoint; the number's owner is looked up
        via the org numbers list and the number removed from that person's
        ``phoneNumbers`` with a full-record People update (callingData=true).
        """
        number = await self.get_phone_number_details(phone_number)
        owner = number.get("owner") or {}
        owner_id = owner.get("id")
        owner_type = (owner.get("type") or "").upper()

        if not owner_id:
            return {
                "phoneNumber": phone_number,
                "changed": False,
                "note": "Number has no owner; nothing to unassign.",
            }
        if owner_type not in ("", "PEOPLE", "PERSON"):
            raise WebexApiError(
                f"Number {phone_number} is owned by a {owner_type or 'non-person'} "
                "entity; unassign it from that feature (e.g. the queue or "
                "auto attendant) instead."
            )

        current = await self.get_user_calling_settings(owner_id)
        update_data = {
            k: v for k, v in current.items()
            if k not in self._PERSON_READ_ONLY_KEYS
        }
        update_data["phoneNumbers"] = [
            entry for entry in current.get("phoneNumbers", [])
            if entry.get("value") != phone_number
        ]
        await self._request(
            "PUT",
            f"/people/{owner_id}",
            params={"callingData": "true"},
            json_data=update_data,
        )
        return {"phoneNumber": phone_number, "changed": True, "previousOwner": owner}

    async def assign_phone_number_to_location(
        self, phone_number: str, location_id: str
    ) -> dict[str, Any]:
        """Add a phone number to a location.

        POST /telephony/config/locations/{locationId}/numbers — the real
        operation for putting numbers in a location (numbers cannot be moved
        between locations with a simple update).
        """
        await self._request(
            "POST",
            f"/telephony/config/locations/{location_id}/numbers",
            json_data={"phoneNumbers": [phone_number]},
        )
        return {"phoneNumber": phone_number, "locationId": location_id, "added": True}

    async def search_available_phone_numbers(
        self,
        location_id: str,
        area_code: str | None = None,
        state: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """Search unassigned phone numbers the organization already owns.

        GET /telephony/config/numbers with ``available=true`` (there is no
        org-level ``availableNumbers`` endpoint). ``area_code`` and ``state``
        are applied as local post-filters.
        """
        params: dict[str, Any] = {"locationId": location_id, "available": "true"}
        numbers = await self._get_items(
            "/telephony/config/numbers", params, max_results=max_results
        )

        if area_code:
            from .area_codes import extract_area_code

            numbers = [
                n for n in numbers
                if extract_area_code(str(n.get("phoneNumber") or "")) == str(area_code)
            ]
        if state:
            numbers = [
                n for n in numbers
                if str(n.get("state") or "").lower() == str(state).lower()
            ]
        return numbers

    # ========== Voicemail Management ==========

    async def get_user_voicemail_settings(self, person_id: str) -> dict[str, Any]:
        """Get voicemail settings for a user.

        GET /people/{personId}/features/voicemail — the person object itself
        carries no ``voicemail`` key.
        """
        return await self._request("GET", f"/people/{person_id}/features/voicemail")

    async def update_user_voicemail_settings(
        self,
        person_id: str,
        enabled: bool | None = None,
        settings: dict[str, Any] | None = None,
        pin: str | None = None,
    ) -> dict[str, Any]:
        """Update voicemail settings for a user.

        Merges changes into GET/PUT /people/{personId}/features/voicemail.
        ``settings`` is merged verbatim into the documented voicemail schema
        (sendAllCalls, sendBusyCalls, messageStorage, ...). The PIN is set via
        the separate passcode endpoint.
        """
        result: dict[str, Any] = {"personId": person_id}
        if enabled is not None or settings:
            current = await self.get_user_voicemail_settings(person_id)
            update_data = {**current, **(settings or {})}
            if enabled is not None:
                update_data["enabled"] = enabled
            await self._request(
                "PUT",
                f"/people/{person_id}/features/voicemail",
                json_data=update_data,
            )
            result["voicemail"] = update_data
        if pin:
            await self._request(
                "PUT",
                f"/telephony/config/people/{person_id}/voicemail/passcode",
                json_data={"passcode": pin},
            )
            result["passcodeUpdated"] = True
        if len(result) == 1:
            result["note"] = "No changes were provided; nothing was updated."
        return result

    async def list_voicemail_messages(
        self,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """List voicemail messages for the authenticated user.

        GET /telephony/voiceMessages. The API is me-scoped — it cannot list
        another user's mailbox.
        """
        return await self._get_items(
            "/telephony/voiceMessages", {}, max_results=max_results
        )

    async def get_voicemail_message(self, message_id: str) -> dict[str, Any]:
        """Get a specific voicemail message for the authenticated user.

        The API has no per-message GET; the message list is scanned page by
        page, returning as soon as the id is found. The scan is capped at
        ``_VOICEMAIL_SEARCH_MAX_PAGES`` pages so it stays bounded even for a
        pathological mailbox.
        """
        pages_scanned = 0
        capped = False
        async with aclosing(
            self._iter_item_pages("/telephony/voiceMessages")
        ) as pages:
            async for page_items in pages:
                for message in page_items:
                    if message.get("id") == message_id:
                        return message
                pages_scanned += 1
                if pages_scanned >= _VOICEMAIL_SEARCH_MAX_PAGES:
                    capped = True
                    break
        detail = (
            f" (scan capped at {_VOICEMAIL_SEARCH_MAX_PAGES * _WEBEX_PAGE_LIMIT} "
            "messages)"
            if capped
            else ""
        )
        raise WebexApiError(
            f"Voicemail message {message_id} not found in the authenticated "
            f"user's mailbox{detail}",
            status_code=404,
        )

    async def delete_voicemail_message(self, message_id: str) -> dict[str, Any]:
        """Delete a voicemail message (authenticated user's mailbox)."""
        return await self._request("DELETE", f"/telephony/voiceMessages/{message_id}")

    # ========== Call Recording Management ==========

    async def list_call_recordings(
        self,
        start_time: str | None = None,
        end_time: str | None = None,
        person_id: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """List Webex Calling recordings.

        Uses the Converged Recordings API (GET /convergedRecordings) with
        ``from``/``to`` time bounds. When ``person_id`` is given the admin
        variant is used with an ``ownerId`` filter.
        """
        params: dict[str, Any] = {}
        if start_time:
            params["from"] = start_time
        if end_time:
            params["to"] = end_time

        if person_id:
            params["ownerId"] = person_id
            return await self._get_items(
                "/admin/convergedRecordings", params, max_results=max_results
            )
        return await self._get_items(
            "/convergedRecordings", params, max_results=max_results
        )

    async def get_call_recording(self, recording_id: str) -> dict[str, Any]:
        """Get details (metadata) about a call recording."""
        return await self._request("GET", f"/convergedRecordings/{recording_id}")

    async def download_call_recording(self, recording_id: str) -> bytes:
        """Download a call recording (returns raw bytes).

        Recording downloads use the temporary download links included in the
        recording metadata — there is no ``/download`` sub-path.
        """
        metadata = await self.get_call_recording(recording_id)
        links = metadata.get("temporaryDirectDownloadLinks") or {}
        download_url = (
            links.get("audioDownloadLink")
            or links.get("recordingDownloadLink")
            or metadata.get("downloadUrl")
        )
        if not download_url:
            raise WebexApiError(
                f"Recording {recording_id} has no download link in its "
                "metadata (it may still be processing)."
            )
        response = await self._request_raw("GET", download_url)
        return response.content

    # ========== Enhanced Reporting & Analytics ==========

    async def export_call_records(
        self,
        start_time: str,
        end_time: str,
        format: str = "csv",
        location_id: str | None = None,
    ) -> dict[str, Any]:
        """Export call detail records as CSV or JSON.

        There is no server-side export endpoint in the Webex API; this
        aggregates the cdr_feed data and renders it locally.
        """
        records = await self.get_call_detail_records(
            start_time=start_time,
            end_time=end_time,
            location_id=location_id,
            max_results=0,
        )
        if format.lower() == "json":
            return {"format": "json", "recordCount": len(records), "records": records}

        import csv
        import io

        fieldnames: list[str] = []
        for record in records:
            for key in record:
                if key not in fieldnames:
                    fieldnames.append(key)
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
        return {
            "format": "csv",
            "recordCount": len(records),
            "csv": buffer.getvalue(),
        }

    async def get_real_time_call_metrics(
        self, location_id: str | None = None
    ) -> dict[str, Any]:
        """Get near-real-time call metrics derived from recent CDRs.

        Webex has no public real-time metrics endpoint; this aggregates the
        most recent available detailed-call-history window (the feed lags by
        at least 5 minutes).
        """
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        end_time = (now - timedelta(minutes=6)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        start_time = (now - timedelta(hours=1, minutes=6)).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z"
        )
        records = await self.get_call_detail_records(
            start_time=start_time,
            end_time=end_time,
            location_id=location_id,
            max_results=1000,
        )
        answered = sum(1 for call in records if self._cdr_answered(call))
        return {
            "asOf": end_time,
            "window": {"startTime": start_time, "endTime": end_time},
            "totalCalls": len(records),
            "answeredCalls": answered,
            "unansweredCalls": len(records) - answered,
            "totalDurationSeconds": sum(self._cdr_duration(c) for c in records),
            "note": (
                "Derived from the detailed-call-history feed, which lags real "
                "time by at least 5 minutes; Webex has no public real-time "
                "metrics API."
            ),
        }

    @staticmethod
    def _cdr_window(
        start_time: str | None, end_time: str | None
    ) -> tuple[str, str]:
        """Resolve/clamp a time range to the CDR API's accepted window.

        The API requires both bounds to fall between 48 hours and 5 minutes
        ago. Missing or unparseable values default to (24h-before-end .. 1h
        ago); provided values are clamped into the window.
        """
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)

        def _parse(value: Any) -> datetime | None:
            if value is None:
                return None
            if isinstance(value, datetime):
                return value
            text = str(value).strip()
            if not text:
                return None
            try:
                return datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None

        end_time_dt = _parse(end_time) or (now - timedelta(hours=1))
        start_time_dt = _parse(start_time) or (end_time_dt - timedelta(hours=24))

        min_end_time = now - timedelta(minutes=5)
        max_start_time = now - timedelta(hours=48)
        end_time_dt = min(end_time_dt, min_end_time)
        start_time_dt = max(start_time_dt, max_start_time)
        if start_time_dt >= end_time_dt:
            start_time_dt = max(end_time_dt - timedelta(hours=24), max_start_time)

        return (
            start_time_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            end_time_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        )

    async def get_call_statistics_from_cdr(
        self,
        person_id: str | None = None,
        location_id: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
    ) -> dict[str, Any]:
        """Get call statistics for a person or location from call detail records

        Calculates total minutes and seconds from all call detail records.

        If start_time or end_time are not provided, automatically calculates a range
        within the last 48 hours (API requirement: dates must be between 5 minutes and 48 hours ago).
        """
        start_time_str, end_time_str = self._cdr_window(start_time, end_time)

        # Get call detail records
        try:
            call_records = await self.get_call_detail_records(
                person_id=person_id,
                location_id=location_id,
                start_time=start_time_str,
                end_time=end_time_str,
                max_results=1000
            )
        except WebexApiError as e:
            if e.status_code == 429 or "429" in str(e):
                raise WebexApiError(
                    "Rate limit exceeded (429). Please wait a few minutes "
                    f"before retrying. Original error: {e}",
                    status_code=429,
                ) from e
            raise

        # Calculate statistics for all calls
        total_seconds = 0
        completed_calls = []

        for call in call_records:
            call_duration = self._cdr_duration(call)  # in seconds
            # Count all calls with duration > 0 (completed calls)
            if call_duration > 0:
                completed_calls.append(call)
                total_seconds += call_duration

        # Convert seconds to minutes
        total_minutes = total_seconds / 60.0

        return {
            "personId": person_id,
            "locationId": location_id,
            "startTime": start_time_str,
            "endTime": end_time_str,
            "totalMinutes": round(total_minutes, 2),
            "totalSeconds": total_seconds,
            "totalCalls": len(completed_calls),
            "calls": completed_calls[:100]  # Return first 100 for details
        }

    async def get_call_statistics_by_state(
        self,
        state: str,
        start_time: str | None = None,
        end_time: str | None = None,
        direction: str | None = None,
    ) -> dict[str, Any]:
        """Get call statistics filtered by state based on area codes

        Args:
            state: State name (e.g., "North Carolina", "NC", "north carolina")
            start_time: Optional start time (ISO 8601 format). If not provided, defaults to 24 hours ago
            end_time: Optional end time (ISO 8601 format). If not provided, defaults to 1 hour ago
            direction: Optional filter - "to" (calls TO the state), "from" (calls FROM the state),
                      or None (both directions)

        Returns:
            Dictionary with call statistics including:
            - totalCalls: Total number of calls
            - totalMinutes: Total call duration in minutes
            - totalSeconds: Total call duration in seconds
            - callsToState: Number of calls TO the state
            - callsFromState: Number of calls FROM the state
            - state: The normalized state name
            - areaCodes: List of area codes for the state
        """

        from .area_codes import (
            extract_area_code,
            get_area_codes_for_state,
            normalize_state_name,
        )

        # Normalize state name
        normalized_state = normalize_state_name(state)
        if not normalized_state:
            raise ValueError(f"Invalid state name: {state}. Please provide a valid US state name.")

        # Get area codes for the state
        area_codes = get_area_codes_for_state(normalized_state)
        if not area_codes:
            raise ValueError(f"No area codes found for state: {normalized_state}")

        # Calculate/clamp the time range to the CDR API's accepted window
        start_time_str, end_time_str = self._cdr_window(start_time, end_time)

        # Get all call detail records
        try:
            call_records = await self.get_call_detail_records(
                start_time=start_time_str,
                end_time=end_time_str,
                max_results=1000
            )
        except WebexApiError as e:
            if e.status_code == 429 or "429" in str(e):
                raise WebexApiError(
                    "Rate limit exceeded (429). Please wait a few minutes "
                    f"before retrying. Original error: {e}",
                    status_code=429,
                ) from e
            raise

        # Filter calls by state area codes
        calls_to_state = []
        calls_from_state = []
        matched_calls = []
        total_seconds = 0
        total_seconds_to = 0
        total_seconds_from = 0

        for call in call_records:
            # Get phone numbers from the call record
            # CDR records use "Called number" and "Calling number" in E.164 format (e.g., "+12039247239")
            calling_number = (
                call.get("Calling number") or
                call.get("calling_number") or
                call.get("Caller ID number") or
                call.get("caller_id_number") or
                call.get("Calling line ID") or
                call.get("calling_line_id") or
                call.get("From") or
                call.get("from") or
                ""
            )

            called_number = (
                call.get("Called number") or
                call.get("called_number") or
                call.get("User number") or
                call.get("user_number") or
                call.get("Called line ID") or
                call.get("called_line_id") or
                call.get("To") or
                call.get("to") or
                ""
            )

            # Extract area codes
            calling_area_code = extract_area_code(str(calling_number))
            called_area_code = extract_area_code(str(called_number))

            call_duration = self._cdr_duration(call)
            direction_norm = direction.lower() if direction else None

            is_to = (
                bool(called_area_code)
                and called_area_code in area_codes
                and direction_norm in (None, "to")
            )
            is_from = (
                bool(calling_area_code)
                and calling_area_code in area_codes
                and direction_norm in (None, "from")
            )

            if is_to:
                calls_to_state.append(call)
                if call_duration > 0:
                    total_seconds_to += call_duration
            if is_from:
                calls_from_state.append(call)
                if call_duration > 0:
                    total_seconds_from += call_duration
            # Count each record once in the combined totals even when it
            # matches both directions (an intrastate call).
            if is_to or is_from:
                matched_calls.append(call)
                if call_duration > 0:
                    total_seconds += call_duration

        # Calculate totals
        total_calls = len(matched_calls)
        total_minutes = total_seconds / 60.0

        return {
            "state": normalized_state,
            "areaCodes": area_codes,
            "startTime": start_time_str,
            "endTime": end_time_str,
            "totalCalls": total_calls,
            "totalMinutes": round(total_minutes, 2),
            "totalSeconds": total_seconds,
            "callsToState": len(calls_to_state),
            "callsFromState": len(calls_from_state),
            "minutesToState": round(total_seconds_to / 60.0, 2),
            "minutesFromState": round(total_seconds_from / 60.0, 2),
            "calls": matched_calls[:100]  # Return first 100 for details
        }

    async def get_call_statistics(
        self,
        start_time: str,
        end_time: str,
        location_id: str | None = None,
        group_by: str | None = None,
    ) -> dict[str, Any]:
        """Get detailed call statistics computed from call detail records.

        There is no ``/telephony/calls/statistics`` endpoint in the Webex API;
        statistics are aggregated locally from the cdr_feed. ``group_by`` may
        be ``"user"``, ``"location"`` or ``"direction"`` and groups on the
        corresponding CDR field.
        """
        call_records = await self.get_call_detail_records(
            start_time=start_time,
            end_time=end_time,
            location_id=location_id,
            max_results=1000
        )

        answered = sum(1 for call in call_records if self._cdr_answered(call))
        result: dict[str, Any] = {
            "startTime": start_time,
            "endTime": end_time,
            "totalCalls": len(call_records),
            "answeredCalls": answered,
            "unansweredCalls": len(call_records) - answered,
            "totalDurationSeconds": sum(self._cdr_duration(c) for c in call_records),
            "calls": call_records[:100],
        }

        if group_by:
            group_field = {
                "user": "User",
                "location": "Location",
                "direction": "Direction",
            }.get(group_by.lower())
            if group_field is None:
                raise ValueError(
                    f"Unsupported group_by value: {group_by!r}. "
                    "Use 'user', 'location' or 'direction'."
                )
            groups: dict[str, dict[str, Any]] = {}
            for call in call_records:
                key = str(call.get(group_field) or "unknown")
                bucket = groups.setdefault(
                    key, {"totalCalls": 0, "totalDurationSeconds": 0}
                )
                bucket["totalCalls"] += 1
                bucket["totalDurationSeconds"] += self._cdr_duration(call)
            result["groupedBy"] = group_by
            result["groups"] = groups

        return result

    async def get_user_call_statistics(
        self,
        person_id: str,
        start_time: str,
        end_time: str,
    ) -> dict[str, Any]:
        """Get call statistics for a specific user.

        Delegates to the CDR aggregation with the person filter applied, so
        the numbers really are scoped to the requested user.
        """
        return await self.get_call_statistics_from_cdr(
            person_id=person_id,
            start_time=start_time,
            end_time=end_time,
        )

    # ========== Webhook & Event Management ==========

    async def list_webhooks(
        self, max_results: int = 100
    ) -> list[dict[str, Any]]:
        """List all webhooks"""
        params = {"max": max_results}
        return await self._get_items("/webhooks", params, max_results=max_results)

    async def create_webhook(
        self,
        name: str,
        target_url: str,
        resource: str,
        event: str,
        secret: str | None = None,
    ) -> dict[str, Any]:
        """Create a webhook"""
        data = {
            "name": name,
            "targetUrl": target_url,
            "resource": resource,
            "event": event,
        }
        if secret:
            data["secret"] = secret

        return await self._request("POST", "/webhooks", json_data=data)

    async def get_webhook_details(self, webhook_id: str) -> dict[str, Any]:
        """Get webhook details"""
        return await self._request("GET", f"/webhooks/{webhook_id}")

    async def update_webhook(
        self,
        webhook_id: str,
        name: str | None = None,
        target_url: str | None = None,
        secret: str | None = None,
    ) -> dict[str, Any]:
        """Update a webhook"""
        current = await self.get_webhook_details(webhook_id)
        update_data = {**current}

        if name:
            update_data["name"] = name
        if target_url:
            update_data["targetUrl"] = target_url
        if secret:
            update_data["secret"] = secret

        return await self._request("PUT", f"/webhooks/{webhook_id}", json_data=update_data)

    async def delete_webhook(self, webhook_id: str) -> dict[str, Any]:
        """Delete a webhook"""
        return await self._request("DELETE", f"/webhooks/{webhook_id}")

    # ========== Advanced Features ==========

    async def get_call_forwarding_settings(self, person_id: str) -> dict[str, Any]:
        """Get call forwarding settings for a user.

        GET /people/{personId}/features/callForwarding — the person object
        itself carries no ``callForwarding`` key.
        """
        return await self._request(
            "GET", f"/people/{person_id}/features/callForwarding"
        )

    async def update_call_forwarding_settings(
        self,
        person_id: str,
        always: bool | None = None,
        busy: bool | None = None,
        no_answer: bool | None = None,
        destination: str | None = None,
    ) -> dict[str, Any]:
        """Update call forwarding settings.

        The real schema nests ``always``/``busy``/``noAnswer`` as objects with
        ``enabled`` + ``destination``; the boolean arguments toggle the
        corresponding rule and ``destination`` is applied to every rule being
        enabled.
        """
        current = await self.get_call_forwarding_settings(person_id)
        forwarding = current.get("callForwarding", {})

        def _apply(rule_name: str, enabled: bool | None) -> None:
            if enabled is None:
                return
            rule = forwarding.get(rule_name, {})
            rule["enabled"] = enabled
            if destination:
                rule["destination"] = destination
            forwarding[rule_name] = rule

        _apply("always", always)
        _apply("busy", busy)
        _apply("noAnswer", no_answer)
        current["callForwarding"] = forwarding

        return await self._request(
            "PUT",
            f"/people/{person_id}/features/callForwarding",
            json_data=current,
        )

    async def get_call_park_settings(self, person_id: str) -> dict[str, Any]:
        """Get the monitoring settings related to call park for a user.

        Webex Calling has no person-level call park settings resource; the
        closest real API is the monitoring feature, which includes monitored
        call park extensions.
        """
        return await self._request("GET", f"/people/{person_id}/features/monitoring")

    async def get_simultaneous_ring_settings(self, person_id: str) -> dict[str, Any]:
        """Get simultaneous ring settings for a user.

        GET /telephony/config/people/{personId}/simultaneousRing. Unlike the
        classic person settings, simultaneous ring is NOT under
        ``/people/{id}/features/`` — it is a newer telephony-config resource
        (verified against the Webex API reference via wxc_sdk's endpoint map).
        """
        return await self._request(
            "GET", f"/telephony/config/people/{person_id}/simultaneousRing"
        )

    async def update_simultaneous_ring_settings(
        self,
        person_id: str,
        enabled: bool | None = None,
        phone_numbers: list[str] | None = None,
    ) -> dict[str, Any]:
        """Update simultaneous ring settings.

        Merges into GET/PUT /telephony/config/people/{personId}/
        simultaneousRing. The read-only ``criteria`` list from the GET body is
        stripped before the PUT (the modify API accepts only ``enabled``,
        ``doNotRingIfOnCallEnabled``, ``criteriasEnabled`` and
        ``phoneNumbers``); numbers are written in the documented
        ``{"phoneNumber": ..., "answerConfirmationEnabled": ...}`` shape.
        """
        current = await self.get_simultaneous_ring_settings(person_id)
        payload = {
            key: value
            for key, value in current.items()
            if key not in _SIM_RING_READ_ONLY_FIELDS
        }

        if enabled is not None:
            payload["enabled"] = enabled
        if phone_numbers:
            # Replace the ring list. ``answerConfirmationEnabled`` (press-1 to
            # answer) stays off — the tool only takes bare numbers, and off is
            # both the API default and the least surprising behaviour.
            payload["phoneNumbers"] = [
                {"phoneNumber": number, "answerConfirmationEnabled": False}
                for number in phone_numbers
            ]

        return await self._request(
            "PUT",
            f"/telephony/config/people/{person_id}/simultaneousRing",
            json_data=payload,
        )

