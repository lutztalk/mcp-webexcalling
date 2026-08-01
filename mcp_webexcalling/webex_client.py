"""Webex API Client for interacting with Webex Calling APIs"""

import asyncio
import logging
import random
import urllib.parse
from typing import Any

import httpx

from .config import get_settings

logger = logging.getLogger("mcp_webexcalling")


# HTTP status codes that are worth retrying (transient server / throttling).
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Page size cap enforced by the Webex APIs. Requests for more than this are
# satisfied by following pagination ``Link`` headers.
_WEBEX_PAGE_LIMIT = 100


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
        need_token = access_token is None
        settings = get_settings(require_token=need_token)

        self.access_token = access_token or settings.webex_access_token
        if not self.access_token:
            raise ValueError(
                "A Webex access token is required. Pass access_token=... or set "
                "WEBEX_ACCESS_TOKEN in the environment or a .env file."
            )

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

        self.headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }

        self._client: httpx.AsyncClient | None = None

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
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                limits=limits,
                headers=self.headers,
            )
        return self._client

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

        attempt = 0
        last_exc: Exception | None = None

        while attempt <= self.max_retries:
            try:
                response = await client.request(
                    method=method,
                    url=url,
                    params=params,
                    json=json_data,
                )
                response.raise_for_status()
                return response

            except httpx.HTTPStatusError as e:
                status = e.response.status_code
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
        params = dict(params or {})
        unlimited = max_results in (0, None)
        page_size = _WEBEX_PAGE_LIMIT if unlimited else min(max_results, _WEBEX_PAGE_LIMIT)
        params["max"] = page_size

        collected: list[dict[str, Any]] = []
        # First hop is host-relative; subsequent hops use the absolute Link
        # URL, which already encodes its params. Every hop goes through
        # _request_raw so the retry/backoff machinery applies to all pages.
        next_url: str | None = endpoint
        next_params: dict[str, Any] | None = params

        while next_url:
            response = await self._request_raw(
                "GET", next_url, params=next_params, base_url=base_url
            )

            body = response.json() if response.content else {}
            page_items = body.get(items_key, []) if isinstance(body, dict) else []
            collected.extend(page_items)

            if not unlimited and len(collected) >= max_results:
                return collected[:max_results]

            next_link = response.links.get("next")
            next_url = next_link.get("url") if next_link else None
            next_params = None  # absolute Link URLs carry their own query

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
                    "after 12 hours; generate a new one or use a bot token."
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
        params = {"displayName": query, "max": max_results}
        if org_id:
            params["orgId"] = org_id

        response = await self._request("GET", "/people", params=params)
        # Also try searching by email
        email_response = await self._request("GET", "/people", params={"email": query, "max": max_results})

        # Combine and deduplicate results
        results = {}
        for item in response.get("items", []):
            results[item.get("id")] = item
        for item in email_response.get("items", []):
            results[item.get("id")] = item

        return list(results.values())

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

    async def update_user_extension(
        self,
        person_id: str,
        extension: str | None = None,
        extension_dial: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        phone_number: str | None = None,
        mobile_number: str | None = None,
        location_id: str | None = None,
    ) -> dict[str, Any]:
        """Update user calling extension and settings

        Uses PUT /people/{personId} endpoint as per:
        https://developer.webex.com/calling/docs/api/v1/people/update-a-person

        Note: Only personId is required. We send only the fields being updated.

        Important: Use the 'extension' field directly (not phoneNumbers work_extension).
        The extension value should not include the location routing prefix.
        """
        # Get user details first to extract displayName (required by API)
        # Use get_user_by_email since we know it returns displayName correctly
        user_details = None
        try:
            # First get basic user details to find email
            temp_user = await self.get_user_details(person_id)
            if temp_user and temp_user.get("emails") and len(temp_user["emails"]) > 0:
                # Use get_user_by_email to get complete user data including displayName
                user_details = await self.get_user_by_email(temp_user["emails"][0])
            else:
                # Fallback to temp_user if no email available
                user_details = temp_user
        except Exception as e:
            raise Exception(f"Unable to retrieve user details: {e!s}. Cannot update extension.")

        if not user_details:
            raise Exception("Unable to retrieve user details. Cannot update extension.")

        # Extract displayName from user details (required by API)
        # Always construct from firstName + lastName to ensure we have a valid value
        display_name = user_details.get("displayName")

        # If displayName is missing or None, construct from firstName + lastName
        if not display_name or display_name is None or display_name == "":
            name_parts = []
            if user_details.get("firstName"):
                name_parts.append(str(user_details["firstName"]))
            if user_details.get("lastName"):
                name_parts.append(str(user_details["lastName"]))
            if name_parts:
                display_name = " ".join(name_parts).strip()

        # Final fallback to email if still no displayName
        if not display_name or display_name is None or display_name == "":
            if user_details.get("emails") and len(user_details["emails"]) > 0:
                display_name = str(user_details["emails"][0])

        # Final verification - this should never happen but ensures we catch it
        if not display_name or display_name is None or display_name == "":
            raise Exception(f"Cannot determine displayName for user. User data: firstName={user_details.get('firstName')}, lastName={user_details.get('lastName')}, emails={user_details.get('emails')}")

        # Build update payload with displayName (required) and extension field
        # Send minimal payload: just displayName and extension
        # The API docs say only personId is required, but displayName is also required in practice
        update_data = {
            "displayName": str(display_name).strip()
        }

        # Double-check displayName is not empty after strip
        if not update_data["displayName"]:
            raise Exception("displayName is empty after processing. Cannot update extension.")

        # Update extension field directly (not phoneNumbers work_extension)
        if extension is not None:
            update_data["extension"] = extension

        if extension_dial is not None:
            update_data["extensionDial"] = extension_dial

        # Update name fields if provided
        if first_name is not None:
            update_data["firstName"] = first_name

        if last_name is not None:
            update_data["lastName"] = last_name

        # Update phoneNumbers array for work/mobile numbers (but NOT extension)
        # The extension is handled separately via the 'extension' field
        if phone_number is not None or mobile_number is not None:
            # Get current phoneNumbers to preserve existing ones
            try:
                current_user = await self.get_user_calling_settings(person_id)
                phone_numbers = current_user.get("phoneNumbers", []).copy()
            except Exception:
                phone_numbers = []

            if phone_number is not None:
                phone_found = False
                for i, phone in enumerate(phone_numbers):
                    if phone.get("type") == "work":
                        phone_numbers[i]["value"] = phone_number
                        phone_found = True
                        break

                if not phone_found:
                    phone_numbers.append({
                        "type": "work",
                        "value": phone_number,
                        "primary": True
                    })

            if mobile_number is not None:
                mobile_found = False
                for i, phone in enumerate(phone_numbers):
                    if phone.get("type") == "mobile":
                        phone_numbers[i]["value"] = mobile_number
                        mobile_found = True
                        break

                if not mobile_found:
                    phone_numbers.append({
                        "type": "mobile",
                        "value": mobile_number,
                        "primary": False
                    })

            update_data["phoneNumbers"] = phone_numbers

        if location_id is not None:
            update_data["locationId"] = location_id

        # Try updating via telephony config endpoint first (for extension updates)
        # If that fails, fall back to /people endpoint
        try:
            # Try telephony config endpoint for extension updates
            return await self._request(
                "PUT",
                f"/telephony/config/people/{person_id}",
                json_data=update_data
            )
        except Exception as e:
            # Fall back to /people endpoint if telephony config doesn't work
            error_msg = str(e)
            if "404" in error_msg or "Not Found" in error_msg:
                # Try the /people endpoint instead
                return await self._request(
                    "PUT",
                    f"/people/{person_id}",
                    json_data=update_data
                )
            else:
                # Re-raise other errors
                raise

    async def assign_phone_number_to_user(
        self, person_id: str, phone_number_id: str
    ) -> dict[str, Any]:
        """Assign a phone number to a user"""
        # Get current settings
        current_settings = await self.get_user_calling_settings(person_id)

        # Get phone number details
        number_details = await self.get_phone_number_details(phone_number_id)

        # Update with new phone number
        update_data = {**current_settings}
        update_data["phoneNumber"] = number_details.get("number")

        return await self._request(
            "PUT",
            f"/telephony/config/people/{person_id}",
            json_data=update_data
        )

    async def update_user_calling_features(
        self,
        person_id: str,
        call_park_enabled: bool | None = None,
        call_forwarding_enabled: bool | None = None,
        voicemail_enabled: bool | None = None,
        call_recording_enabled: bool | None = None,
        call_waiting_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Update user calling features"""
        current_settings = await self.get_user_calling_settings(person_id)

        update_data = {**current_settings}

        # Update features if provided
        if "features" not in update_data:
            update_data["features"] = {}

        if call_park_enabled is not None:
            update_data["features"]["callPark"] = {"enabled": call_park_enabled}
        if call_forwarding_enabled is not None:
            update_data["features"]["callForwarding"] = {"enabled": call_forwarding_enabled}
        if voicemail_enabled is not None:
            update_data["features"]["voicemail"] = {"enabled": voicemail_enabled}
        if call_recording_enabled is not None:
            update_data["features"]["callRecording"] = {"enabled": call_recording_enabled}
        if call_waiting_enabled is not None:
            update_data["features"]["callWaiting"] = {"enabled": call_waiting_enabled}

        return await self._request(
            "PUT",
            f"/telephony/config/people/{person_id}",
            json_data=update_data
        )

    # ========== Reporting and Analytics ==========

    async def get_call_detail_records(
        self,
        start_time: str | None = None,
        end_time: str | None = None,
        person_id: str | None = None,
        location_id: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """Get call detail records (CDRs) for reporting

        Uses the Webex Calling API detailed call history endpoint:
        https://developer.webex.com/calling/docs/api/v1/reports-detailed-call-history/get-detailed-call-history

        Endpoint: /cdr_feed
        Base URL: https://analytics.webexapis.com/v1

        Requires: "Webex Calling Detailed Call History API access" role assigned by an administrator.
        """
        # Required parameters
        if not start_time:
            raise ValueError("start_time is required for call detail records")
        if not end_time:
            raise ValueError("end_time is required for call detail records")

        # Build query parameters according to API documentation
        # The API expects ISO 8601 format dates in UTC
        # Format dates properly - ensure they're strings in correct format

        def format_date_for_api(date_val, format_type='iso_ms'):
            """Format date for API - handles both string and datetime objects

            format_type options:
            - 'iso_ms': ISO 8601 with actual milliseconds (YYYY-MM-DDTHH:MM:SS.mmmZ) - PREFERRED
            - 'iso': ISO 8601 without milliseconds (YYYY-MM-DDTHH:MM:SSZ)
            - 'epoch': Unix epoch timestamp in milliseconds
            """
            from datetime import datetime, timezone

            if isinstance(date_val, str):
                # If it's already a string, validate and clean it
                cleaned = date_val.strip()

                # Convert to datetime first for consistent handling
                try:
                    # Try parsing as ISO 8601
                    if 'T' in cleaned:
                        # Parse ISO format with or without milliseconds
                        if '.' in cleaned and 'Z' in cleaned:
                            # Has milliseconds: 2022-06-09T23:27:18.604Z or 2022-06-09T23:27:18.000Z
                            dt_str = cleaned.replace('Z', '+00:00')
                            dt = datetime.fromisoformat(dt_str)
                        elif 'Z' in cleaned:
                            # No milliseconds: 2022-06-09T23:27:18Z
                            dt_str = cleaned.replace('Z', '+00:00')
                            dt = datetime.fromisoformat(dt_str)
                        elif '+' in cleaned or '-' in cleaned[-6:]:
                            dt = datetime.fromisoformat(cleaned)
                        else:
                            dt = datetime.fromisoformat(cleaned)
                            dt = dt.replace(tzinfo=timezone.utc)
                    else:
                        # Try other formats
                        dt = datetime.fromisoformat(cleaned)
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                except Exception:
                    # If parsing fails and format_type is 'iso_ms', we MUST add milliseconds
                    # Don't return a string without milliseconds - API requires them
                    if format_type == 'iso_ms':
                        # Try to extract date parts and add milliseconds
                        # If it has .000Z, keep it but we'll replace with actual milliseconds
                        if cleaned.endswith((".000Z", "Z")):
                            # Try to parse without the Z and add milliseconds
                            try:
                                clean_no_z = cleaned.replace('Z', '').replace('.000', '')
                                if 'T' in clean_no_z:
                                    dt_temp = datetime.fromisoformat(clean_no_z)
                                    dt_temp = dt_temp.replace(tzinfo=timezone.utc)
                                    milliseconds = dt_temp.microsecond // 1000
                                    if milliseconds == 0:
                                        milliseconds = 1
                                    return dt_temp.strftime(f"%Y-%m-%dT%H:%M:%S.{milliseconds:03d}Z")
                            except:
                                pass
                    # If we can't parse, return as-is (but this should rarely happen)
                    return cleaned
            else:
                # Already a datetime object
                dt = date_val
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)

            # Format based on requested type
            if format_type == 'iso_ms':
                # Include actual milliseconds (3 digits) - API REQUIRES this format
                # Format: YYYY-MM-DDTHH:MM:SS.mmmZ (e.g., 2022-06-08T21:27:00.604Z)
                # Convert microseconds to milliseconds (0-999)
                milliseconds = dt.microsecond // 1000
                # Use .000Z format (test script shows this works)
                # The API accepts .000Z format based on the test script
                return dt.strftime(f"%Y-%m-%dT%H:%M:%S.{milliseconds:03d}Z")
            elif format_type == 'iso':
                return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            elif format_type == 'epoch':
                # Return epoch timestamp in milliseconds
                return str(int(dt.timestamp() * 1000))
            else:
                return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        # API REQUIRES ISO 8601 format with milliseconds: YYYY-MM-DDTHH:MM:SS.mmmZ
        # According to API docs: "Must be formatted as YYYY-MM-DDTHH:MM:SS.mmmZ"
        # Example: "2022-06-08T21:27:00.604Z"
        # DO NOT use formats without milliseconds - API will reject them

        # Format with actual milliseconds (REQUIRED by API - no exceptions)
        start_time_iso_ms = format_date_for_api(start_time, format_type='iso_ms')
        end_time_iso_ms = format_date_for_api(end_time, format_type='iso_ms')

        # Build base parameters (using ISO format WITH milliseconds - API REQUIRES this)
        base_params = {
            "startTime": start_time_iso_ms,
            "endTime": end_time_iso_ms,
        }

        # Optional filters
        if location_id:
            # API uses "locations" parameter (may accept comma-separated list)
            base_params["locations"] = location_id

        if max_results:
            base_params["max"] = max_results

        # Try different parameter variations
        # API REQUIRES: YYYY-MM-DDTHH:MM:SS.mmmZ format (ISO 8601 with milliseconds)
        # DO NOT try formats without milliseconds - API will reject with "Invalid input string"
        param_variations = [
            # 1. Minimal parameters with ISO format WITH milliseconds (REQUIRED by API) - try this first
            {
                "startTime": start_time_iso_ms,
                "endTime": end_time_iso_ms,
            },
            # 2. Standard format with all parameters (ISO with ms)
            base_params.copy(),
            # 3. Without max parameter
            {k: v for k, v in base_params.items() if k != "max"},
            # 4. Without location parameter
            {k: v for k, v in base_params.items() if k != "locations"},
            # Note: We do NOT try without milliseconds - API explicitly requires .mmm format
        ]

        # Note: person_id is not directly supported by /cdr_feed endpoint
        # We'll filter by person_id after retrieving records if needed

        # Use the correct endpoint and base URL
        # Base URL: https://analytics.webexapis.com/v1
        # Endpoint: /cdr_feed
        endpoint = "/cdr_feed"
        # The CDR feed lives on a different host. We pass it per-request rather
        # than mutating self.base_url so concurrent calls stay isolated.
        analytics_base_url = self.analytics_base_url
        last_error = None

        try:
            # Try different parameter variations
            response = None
            attempt_count = 0
            for param_set in param_variations:
                attempt_count += 1
                try:
                    response = await self._request(
                        "GET", endpoint, params=param_set, base_url=analytics_base_url
                    )
                    # If successful, break out of loop
                    break
                except Exception as e:
                    last_error = e
                    error_str = str(e)
                    # If it's a 400 error about invalid input/string, try next parameter variation
                    # (but all variations use milliseconds format as required by API)
                    if "400" in error_str and ("invalid" in error_str.lower() or "input" in error_str.lower() or "string" in error_str.lower()):
                        # Try next variation (different parameter combinations, but all with milliseconds)
                        if attempt_count < len(param_variations):
                            continue
                    # For other errors (401, 403, etc.), raise immediately
                    raise

            if response is None and last_error:
                # All parameter variations failed
                # Provide helpful error message with what we tried
                error_msg = str(last_error)

                # Check if dates are in valid range (API requires 5 minutes to 48 hours ago)
                from datetime import datetime, timedelta, timezone
                now = datetime.now(timezone.utc)
                min_time = now - timedelta(hours=48)
                max_time = now - timedelta(minutes=5)

                try:
                    start_dt = datetime.fromisoformat(start_time_iso_ms.replace('Z', '+00:00'))
                    end_dt = datetime.fromisoformat(end_time_iso_ms.replace('Z', '+00:00'))

                    date_range_issues = []
                    if start_dt < min_time:
                        date_range_issues.append(f"startTime ({start_time_iso_ms}) is more than 48 hours ago")
                    if start_dt > max_time:
                        date_range_issues.append(f"startTime ({start_time_iso_ms}) is less than 5 minutes ago")
                    if end_dt < min_time:
                        date_range_issues.append(f"endTime ({end_time_iso_ms}) is more than 48 hours ago")
                    if end_dt > max_time:
                        date_range_issues.append(f"endTime ({end_time_iso_ms}) is less than 5 minutes ago")
                    if start_dt > end_dt:
                        date_range_issues.append("startTime must be before endTime")

                    if date_range_issues:
                        range_msg = "\n".join([f"  - {issue}" for issue in date_range_issues])
                        raise Exception(
                            f"Failed to retrieve call detail records. "
                            f"Date range validation failed:\n{range_msg}\n\n"
                            f"API requires: startTime and endTime must be between 5 minutes ago and 48 hours ago. "
                            f"Last API error: {error_msg}"
                        )
                except:
                    pass  # If we can't parse dates, just show the original error

                raise Exception(
                    f"Failed to retrieve call detail records after trying {len(param_variations)} different parameter combinations. "
                    f"Last error: {error_msg}. "
                    f"\n\nDate format used: {start_time_iso_ms} to {end_time_iso_ms} "
                    f"(ISO 8601 with milliseconds as required by API). "
                    f"\n\nNote: API requires dates to be between 5 minutes ago and 48 hours ago. "
                    f"If dates are in range, the format may still be incorrect. "
                    f"Please check the API documentation for the exact expected format."
                )

            # The API returns a list of call records directly
            records = []
            if isinstance(response, list):
                records = response
            elif isinstance(response, dict):
                # Try common response structures
                if "items" in response:
                    records = response.get("items", [])
                elif "data" in response:
                    records = response.get("data", [])
                elif "calls" in response:
                    records = response.get("calls", [])
                elif "cdr" in response:
                    records = response.get("cdr", [])
                else:
                    # Return the response as a single-item list if unexpected structure
                    records = [response] if response else []

            # Filter by person_id if provided (since API doesn't support it directly)
            if person_id and records:
                # Filter records where the person matches
                filtered_records = []
                for record in records:
                    # Check various fields where person_id might appear
                    from_person = record.get("from", {}).get("personId") if isinstance(record.get("from"), dict) else None
                    to_person = record.get("to", {}).get("personId") if isinstance(record.get("to"), dict) else None
                    record_person_id = record.get("personId") or record.get("person_id")

                    if person_id in [from_person, to_person, record_person_id]:
                        filtered_records.append(record)
                records = filtered_records

            return records

        except Exception as e:
            error_msg = str(e)
            # Provide helpful error message based on common issues
            if "403" in error_msg or "Forbidden" in error_msg:
                raise Exception(
                    f"Access denied (403 Forbidden). "
                    f"You need the 'Webex Calling Detailed Call History API access' role. "
                    f"This role must be assigned by another administrator - you cannot assign it to yourself. "
                    f"Contact your Webex administrator to assign this role to your account. "
                    f"Original error: {error_msg}"
                )
            elif "401" in error_msg or "Unauthorized" in error_msg:
                raise Exception(
                    f"Authentication failed. Check your access token and ensure it has the required scopes. "
                    f"Original error: {error_msg}"
                )
            elif "404" in error_msg:
                raise Exception(
                    f"Endpoint not found (404). "
                    f"Using endpoint: {analytics_base_url}{endpoint}. "
                    f"Verify your organization has Webex Calling enabled and the endpoint is available. "
                    f"Original error: {error_msg}"
                )
            else:
                raise Exception(
                    f"Failed to retrieve call detail records from {analytics_base_url}{endpoint}. "
                    f"Error: {error_msg}. "
                    f"Ensure you have the 'Webex Calling Detailed Call History API access' role assigned."
                )

    async def get_call_analytics(
        self,
        start_time: str,
        end_time: str,
        location_id: str | None = None,
        org_id: str | None = None,
    ) -> dict[str, Any]:
        """Get call analytics and statistics"""
        params = {
            "startTime": start_time,
            "endTime": end_time,
        }
        if location_id:
            params["locationId"] = location_id
        if org_id:
            params["orgId"] = org_id

        # Aggregate call history data for analytics
        call_history = await self.get_call_detail_records(
            start_time=start_time,
            end_time=end_time,
            location_id=location_id,
            max_results=1000
        )

        # Calculate basic analytics
        total_calls = len(call_history)
        completed_calls = sum(1 for call in call_history if call.get("status") == "completed")
        missed_calls = sum(1 for call in call_history if call.get("status") == "missed")
        total_duration = sum(
            call.get("duration", 0) for call in call_history
            if call.get("duration")
        )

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
        queue_id: str,
        start_time: str,
        end_time: str,
    ) -> dict[str, Any]:
        """Get analytics for a specific call queue"""

        # Get queue details
        queue_details = await self.get_call_queue_details(queue_id)

        # Get call history filtered by queue
        # Note: This may require additional API endpoints depending on Webex API
        call_history = await self.get_call_detail_records(
            start_time=start_time,
            end_time=end_time,
            max_results=1000
        )

        # Filter calls related to this queue (if queue information is in call history)
        queue_calls = [
            call for call in call_history
            if queue_id in str(call.get("queueId", ""))
        ]

        return {
            "queueId": queue_id,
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
        """Associate a device to a user"""
        return await self._request(
            "PUT",
            f"/devices/{device_id}",
            json_data={"personId": person_id}
        )

    async def unassociate_device(self, device_id: str) -> dict[str, Any]:
        """Unassociate a device from a user"""
        return await self._request(
            "PUT",
            f"/devices/{device_id}",
            json_data={"personId": None}
        )

    async def provision_device(
        self, device_id: str, person_id: str, location_id: str
    ) -> dict[str, Any]:
        """Provision a device for a user"""
        return await self._request(
            "PUT",
            f"/devices/{device_id}",
            json_data={
                "personId": person_id,
                "locationId": location_id,
                "provisioning": {"method": "automatic"}
            }
        )

    async def activate_device(self, device_id: str) -> dict[str, Any]:
        """Activate a device"""
        return await self._request(
            "POST",
            f"/devices/{device_id}/activate"
        )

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
        self, mac_address: str, model: str
    ) -> dict[str, Any]:
        """Create/provision a device by MAC address

        Creates a device entry using the MAC address and model.
        The MAC address should be a 12-digit hexadecimal string (e.g., "AABBCCDDEEFF").

        See: https://developer.webex.com/calling/docs/api/v1/devices/create-a-device-activation-code

        Args:
            mac_address: 12-digit MAC address (e.g., "AABBCCDDEEFF")
            model: Device model (e.g., "Cisco 9871")
        """
        # Validate MAC address format (12 hex digits)
        mac_clean = mac_address.replace(":", "").replace("-", "").upper()
        if len(mac_clean) != 12 or not all(c in "0123456789ABCDEF" for c in mac_clean):
            raise ValueError("MAC address must be 12 hexadecimal digits (e.g., 'AABBCCDDEEFF')")

        # Use the official endpoint: POST /devices
        # Requires mac (12-digit) and model
        device_data = {
            "mac": mac_clean,
            "model": model
        }

        return await self._request(
            "POST",
            "/devices",
            json_data=device_data
        )

    async def deactivate_device(self, device_id: str) -> dict[str, Any]:
        """Deactivate a device"""
        return await self._request(
            "POST",
            f"/devices/{device_id}/deactivate"
        )

    async def get_device_associations(self, device_id: str) -> dict[str, Any]:
        """Get device associations and status"""
        device = await self.get_device_details(device_id)
        return {
            "deviceId": device_id,
            "personId": device.get("personId"),
            "locationId": device.get("locationId"),
            "status": device.get("status"),
            "provisioning": device.get("provisioning"),
            "features": device.get("features", {}),
        }

    async def list_user_devices(self, person_id: str) -> list[dict[str, Any]]:
        """List all devices associated with a user"""
        return await self.list_devices(person_id=person_id)

    # ========== Location CRUD Operations ==========

    async def create_location(
        self,
        name: str,
        address: dict[str, Any],
        org_id: str | None = None,
        emergency_location: bool | None = None,
    ) -> dict[str, Any]:
        """Create a new location"""
        data = {
            "name": name,
            "address": address,
        }
        if org_id:
            data["orgId"] = org_id
        if emergency_location is not None:
            data["emergencyLocation"] = emergency_location

        return await self._request("POST", "/locations", json_data=data)

    async def update_location(
        self,
        location_id: str,
        name: str | None = None,
        address: dict[str, Any] | None = None,
        emergency_location: bool | None = None,
    ) -> dict[str, Any]:
        """Update a location"""
        current = await self.get_location_details(location_id)
        update_data = {**current}

        if name:
            update_data["name"] = name
        if address:
            update_data["address"] = address
        if emergency_location is not None:
            update_data["emergencyLocation"] = emergency_location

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

        return await self._request("POST", "/people", json_data=data)

    async def update_user(
        self,
        person_id: str,
        display_name: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        emails: list[str] | None = None,
        location_id: str | None = None,
    ) -> dict[str, Any]:
        """Update a user"""
        current = await self.get_user_details(person_id)
        update_data = {**current}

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

        return await self._request("PUT", f"/people/{person_id}", json_data=update_data)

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

    async def unassign_phone_number(self, number_id: str) -> dict[str, Any]:
        """Unassign a phone number from a user"""
        number = await self.get_phone_number_details(number_id)
        update_data = {**number}
        update_data["owner"] = None

        return await self._request(
            "PUT", f"/telephony/config/numbers/{number_id}", json_data=update_data
        )

    async def assign_phone_number_to_location(
        self, number_id: str, location_id: str
    ) -> dict[str, Any]:
        """Assign a phone number to a location"""
        number = await self.get_phone_number_details(number_id)
        update_data = {**number}
        update_data["locationId"] = location_id

        return await self._request(
            "PUT", f"/telephony/config/numbers/{number_id}", json_data=update_data
        )

    async def search_available_phone_numbers(
        self,
        location_id: str,
        area_code: str | None = None,
        state: str | None = None,
        country: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search for available phone numbers"""
        params = {"locationId": location_id}
        if area_code:
            params["areaCode"] = area_code
        if state:
            params["state"] = state
        if country:
            params["country"] = country

        response = await self._request("GET", "/telephony/config/availableNumbers", params=params)
        return response.get("items", [])

    # ========== Voicemail Management ==========

    async def get_user_voicemail_settings(self, person_id: str) -> dict[str, Any]:
        """Get voicemail settings for a user"""
        settings = await self.get_user_calling_settings(person_id)
        return settings.get("voicemail", {})

    async def update_user_voicemail_settings(
        self,
        person_id: str,
        enabled: bool | None = None,
        greeting: dict[str, Any] | None = None,
        pin: str | None = None,
    ) -> dict[str, Any]:
        """Update voicemail settings for a user"""
        current = await self.get_user_calling_settings(person_id)
        update_data = {**current}

        if "voicemail" not in update_data:
            update_data["voicemail"] = {}

        if enabled is not None:
            update_data["voicemail"]["enabled"] = enabled
        if greeting:
            update_data["voicemail"]["greeting"] = greeting
        if pin:
            update_data["voicemail"]["pin"] = pin

        return await self._request(
            "PUT", f"/telephony/config/people/{person_id}", json_data=update_data
        )

    async def list_voicemail_messages(
        self,
        person_id: str,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """List voicemail messages for a user"""
        params = {"max": max_results}
        response = await self._request(
            "GET", "/telephony/voicemail/messages", params=params
        )
        return response.get("items", [])

    async def get_voicemail_message(self, message_id: str) -> dict[str, Any]:
        """Get a specific voicemail message"""
        return await self._request("GET", f"/telephony/voicemail/messages/{message_id}")

    async def delete_voicemail_message(self, message_id: str) -> dict[str, Any]:
        """Delete a voicemail message"""
        return await self._request("DELETE", f"/telephony/voicemail/messages/{message_id}")

    # ========== Call Recording Management ==========

    async def list_call_recordings(
        self,
        start_time: str | None = None,
        end_time: str | None = None,
        person_id: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        """List call recordings"""
        params = {"max": max_results}
        if start_time:
            params["startTime"] = start_time
        if end_time:
            params["endTime"] = end_time
        if person_id:
            params["personId"] = person_id

        return await self._get_items("/telephony/calls/recordings", params, max_results=max_results)

    async def get_call_recording(self, recording_id: str) -> dict[str, Any]:
        """Get details about a call recording"""
        return await self._request("GET", f"/telephony/calls/recordings/{recording_id}")

    async def download_call_recording(self, recording_id: str) -> bytes:
        """Download a call recording (returns raw bytes)."""
        endpoint = f"/telephony/calls/recordings/{recording_id}/download"
        url = f"{self.base_url}{endpoint}"
        client = self._get_http_client()
        try:
            response = await client.get(url, headers=self.headers)
            response.raise_for_status()
            return response.content
        except httpx.HTTPStatusError as e:
            raise self._build_status_error(e, "GET", endpoint, url, None)
        except httpx.RequestError as e:
            raise WebexApiError(f"Failed to download recording {recording_id}: {e}") from e

    # ========== Enhanced Reporting & Analytics ==========

    async def export_call_records(
        self,
        start_time: str,
        end_time: str,
        format: str = "csv",
        location_id: str | None = None,
    ) -> dict[str, Any]:
        """Export call records in various formats"""
        data = {
            "startTime": start_time,
            "endTime": end_time,
            "format": format,
        }
        if location_id:
            data["locationId"] = location_id

        return await self._request("POST", "/telephony/calls/export", json_data=data)

    async def get_real_time_call_metrics(
        self, location_id: str | None = None
    ) -> dict[str, Any]:
        """Get real-time call metrics"""
        params = {}
        if location_id:
            params["locationId"] = location_id

        response = await self._request("GET", "/telephony/calls/metrics", params=params)
        return response.get("metrics", {})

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
        from datetime import datetime, timedelta, timezone

        # If times not provided, calculate a default range
        # API requires: end time must be at least 5 minutes ago, and start time must be within 48 hours
        now = datetime.now(timezone.utc)

        # Handle end_time (treat empty string as None)
        if not end_time or (isinstance(end_time, str) and end_time.strip() == ""):
            # Default: 1 hour ago (well within the 5 minutes requirement)
            end_time_dt = now - timedelta(hours=1)
        else:
            # Parse the provided end_time
            if isinstance(end_time, str):
                try:
                    end_time_dt = datetime.fromisoformat(end_time.replace('Z', '+00:00'))
                except:
                    end_time_dt = now - timedelta(hours=1)
            else:
                end_time_dt = end_time

        # Handle start_time (treat empty string as None)
        if not start_time or (isinstance(start_time, str) and start_time.strip() == ""):
            # Default: 24 hours before end_time (within 48 hour limit)
            start_time_dt = end_time_dt - timedelta(hours=24)
        else:
            # Parse the provided start_time
            if isinstance(start_time, str):
                try:
                    start_time_dt = datetime.fromisoformat(start_time.replace('Z', '+00:00'))
                except:
                    start_time_dt = end_time_dt - timedelta(hours=24)
            else:
                start_time_dt = start_time

        # Ensure times meet API requirements:
        # - End time must be at least 5 minutes ago
        # - Start time must be within 48 hours of now
        min_end_time = now - timedelta(minutes=5)
        max_start_time = now - timedelta(hours=48)

        # Adjust end_time if it's too recent
        end_time_dt = min(end_time_dt, min_end_time)

        # Adjust start_time if it's too old
        start_time_dt = max(start_time_dt, max_start_time)

        # Ensure start_time is before end_time
        if start_time_dt >= end_time_dt:
            start_time_dt = end_time_dt - timedelta(hours=24)

        # Format dates using the simpler format from test script: YYYY-MM-DDTHH:MM:SS.000Z
        start_time_str = start_time_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        end_time_str = end_time_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")

        # Get call detail records
        try:
            call_records = await self.get_call_detail_records(
                person_id=person_id,
                location_id=location_id,
                start_time=start_time_str,
                end_time=end_time_str,
                max_results=1000
            )
        except Exception as e:
            error_msg = str(e)
            # Handle rate limiting
            if "429" in error_msg or "Too Many Requests" in error_msg:
                raise Exception(
                    f"Rate limit exceeded (429). Please wait a few minutes before retrying. "
                    f"Original error: {error_msg}"
                )
            raise

        # Calculate statistics for all calls
        total_minutes = 0
        total_seconds = 0
        completed_calls = []

        for call in call_records:
            # Use actual field names from API response
            call_duration = call.get("Duration", 0) or call.get("duration", 0)  # in seconds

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
        from datetime import datetime, timedelta, timezone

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

        # Calculate time range if not provided
        now = datetime.now(timezone.utc)

        if not end_time:
            end_time_dt = now - timedelta(hours=1)
        else:
            if isinstance(end_time, str):
                try:
                    end_time_dt = datetime.fromisoformat(end_time.replace('Z', '+00:00'))
                except:
                    end_time_dt = now - timedelta(hours=1)
            else:
                end_time_dt = end_time

        if not start_time:
            start_time_dt = end_time_dt - timedelta(hours=24)
        else:
            if isinstance(start_time, str):
                try:
                    start_time_dt = datetime.fromisoformat(start_time.replace('Z', '+00:00'))
                except:
                    start_time_dt = end_time_dt - timedelta(hours=24)
            else:
                start_time_dt = start_time

        # Ensure times meet API requirements
        min_end_time = now - timedelta(minutes=5)
        max_start_time = now - timedelta(hours=48)

        end_time_dt = min(end_time_dt, min_end_time)
        start_time_dt = max(start_time_dt, max_start_time)
        if start_time_dt >= end_time_dt:
            start_time_dt = end_time_dt - timedelta(hours=24)

        start_time_str = start_time_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        end_time_str = end_time_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")

        # Get all call detail records
        try:
            call_records = await self.get_call_detail_records(
                start_time=start_time_str,
                end_time=end_time_str,
                max_results=1000
            )
        except Exception as e:
            error_msg = str(e)
            if "429" in error_msg or "Too Many Requests" in error_msg:
                raise Exception(
                    f"Rate limit exceeded (429). Please wait a few minutes before retrying. "
                    f"Original error: {error_msg}"
                )
            raise

        # Filter calls by state area codes
        calls_to_state = []
        calls_from_state = []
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

            call_duration = call.get("Duration", 0) or call.get("duration", 0)

            # Check if call is TO the state (called number matches)
            if called_area_code and called_area_code in area_codes:
                if direction is None or direction.lower() == "to":
                    calls_to_state.append(call)
                    if call_duration > 0:
                        total_seconds_to += call_duration

            # Check if call is FROM the state (calling number matches)
            if calling_area_code and calling_area_code in area_codes:
                if direction is None or direction.lower() == "from":
                    calls_from_state.append(call)
                    if call_duration > 0:
                        total_seconds_from += call_duration

        # Calculate totals
        total_calls = len(calls_to_state) + len(calls_from_state)
        total_seconds = total_seconds_to + total_seconds_from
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
            "calls": (calls_to_state + calls_from_state)[:100]  # Return first 100 for details
        }

    async def get_call_statistics(
        self,
        start_time: str,
        end_time: str,
        location_id: str | None = None,
        group_by: str | None = None,
    ) -> dict[str, Any]:
        """Get detailed call statistics with grouping"""
        params = {
            "startTime": start_time,
            "endTime": end_time,
        }
        if location_id:
            params["locationId"] = location_id
        if group_by:
            params["groupBy"] = group_by

        try:
            response = await self._request("GET", "/telephony/calls/statistics", params=params)
            return response.get("statistics", {})
        except Exception:
            # Fallback: calculate from call detail records
            call_records = await self.get_call_detail_records(
                start_time=start_time,
                end_time=end_time,
                location_id=location_id,
                max_results=1000
            )
            return {
                "totalCalls": len(call_records),
                "calls": call_records[:100]
            }

    async def get_user_call_statistics(
        self,
        person_id: str,
        start_time: str,
        end_time: str,
    ) -> dict[str, Any]:
        """Get call statistics for a specific user"""
        return await self.get_call_statistics(
            start_time=start_time,
            end_time=end_time,
            group_by="user",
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
        """Get call forwarding settings for a user"""
        settings = await self.get_user_calling_settings(person_id)
        return settings.get("callForwarding", {})

    async def update_call_forwarding_settings(
        self,
        person_id: str,
        always: bool | None = None,
        busy: bool | None = None,
        no_answer: bool | None = None,
        destination: str | None = None,
    ) -> dict[str, Any]:
        """Update call forwarding settings"""
        current = await self.get_user_calling_settings(person_id)
        update_data = {**current}

        if "callForwarding" not in update_data:
            update_data["callForwarding"] = {}

        if always is not None:
            update_data["callForwarding"]["always"] = always
        if busy is not None:
            update_data["callForwarding"]["busy"] = busy
        if no_answer is not None:
            update_data["callForwarding"]["noAnswer"] = no_answer
        if destination:
            update_data["callForwarding"]["destination"] = destination

        return await self._request(
            "PUT", f"/telephony/config/people/{person_id}", json_data=update_data
        )

    async def get_call_park_settings(self, person_id: str) -> dict[str, Any]:
        """Get call park settings for a user"""
        settings = await self.get_user_calling_settings(person_id)
        return settings.get("callPark", {})

    async def get_simultaneous_ring_settings(self, person_id: str) -> dict[str, Any]:
        """Get simultaneous ring settings for a user"""
        settings = await self.get_user_calling_settings(person_id)
        return settings.get("simultaneousRing", {})

    async def update_simultaneous_ring_settings(
        self,
        person_id: str,
        enabled: bool | None = None,
        phone_numbers: list[str] | None = None,
    ) -> dict[str, Any]:
        """Update simultaneous ring settings"""
        current = await self.get_user_calling_settings(person_id)
        update_data = {**current}

        if "simultaneousRing" not in update_data:
            update_data["simultaneousRing"] = {}

        if enabled is not None:
            update_data["simultaneousRing"]["enabled"] = enabled
        if phone_numbers:
            update_data["simultaneousRing"]["phoneNumbers"] = phone_numbers

        return await self._request(
            "PUT", f"/telephony/config/people/{person_id}", json_data=update_data
        )

