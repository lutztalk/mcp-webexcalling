"""End-to-end tests for the MCP server over real stdio.

These tests spawn the actual server (``python -m mcp_webexcalling.server``)
as a subprocess and drive it with the installed ``mcp`` client SDK. All HTTP
traffic is directed at a local mock Webex API on 127.0.0.1 — nothing ever
touches webexapis.com. The token is the literal string ``test-token``.

One server subprocess + one MCP session are shared across the whole module
(session-scoped fixtures) to keep the suite fast.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jsonschema
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.exceptions import MCPError

import mcp_webexcalling.server as server_mod

PYTHON = sys.executable
CALL_TIMEOUT = 30.0

# ------------------------------------------------------------------ #
# Expected tool list, obtained in-process (list_tools is pure).
# ------------------------------------------------------------------ #
EXPECTED_TOOLS = asyncio.run(server_mod.list_tools())
EXPECTED_TOOL_NAMES = [t.name for t in EXPECTED_TOOLS]
TOOLS_BY_NAME = {t.name: t for t in EXPECTED_TOOLS}


# ------------------------------------------------------------------ #
# Mock Webex API
# ------------------------------------------------------------------ #
GENERIC_ITEM = {
    "id": "mock-id",
    "name": "Mock Item",
    "displayName": "Mock Item",
    "emails": ["mock.user@example.com"],
    "phoneNumber": "+12125550100",
    "extension": "1001",
    "status": "completed",
    "duration": 60,
    "state": "ACTIVE",
    "orgId": "mock-org-id",
    "locationId": "mock-location-id",
    "personId": "mock-person-id",
}


class MockWebexHandler(BaseHTTPRequestHandler):
    """Catch-all mock of the Webex REST API.

    GET returns a superset object that satisfies both "list" callers
    (``items`` key) and "details" callers (object fields). POST echoes the
    body back with an ``id``. PUT returns ``{}``, DELETE returns 204.
    Every request is recorded on ``server.requests`` for assertions.
    """

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:  # silence request logging
        pass

    def _record(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        self.server.requests.append((self.command, path))  # type: ignore[attr-defined]

    def _send_json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._record()
        path = urllib.parse.urlparse(self.path).path
        if path.endswith("/people/me"):
            self._send_json(
                {
                    "id": "mock-user-id",
                    "displayName": "Mock User",
                    "emails": ["mock.user@example.com"],
                    "orgId": "mock-org-id",
                    "type": "person",
                    "roles": ["mock-role-id"],
                }
            )
            return
        if path.endswith("/organizations"):
            self._send_json(
                {
                    "items": [
                        {
                            "id": "mock-org-id",
                            "displayName": "Mock Org",
                            "created": "2020-01-01T00:00:00.000Z",
                        }
                    ]
                }
            )
            return
        # Superset response: works for list endpoints (items) and detail
        # endpoints (plain object fields) alike.
        self._send_json({**GENERIC_ITEM, "items": [dict(GENERIC_ITEM)]})

    def _read_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            parsed = json.loads(raw) if raw else {}
        except ValueError:
            parsed = {}
        return parsed if isinstance(parsed, dict) else {}

    def do_POST(self) -> None:
        self._record()
        echo = self._read_body()
        self._send_json({"id": "mock-id", **echo})

    def do_PUT(self) -> None:
        self._record()
        self._read_body()
        self._send_json({})

    def do_PATCH(self) -> None:
        self._record()
        self._read_body()
        self._send_json({})

    def do_DELETE(self) -> None:
        self._record()
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.fixture(scope="session")
def mock_webex():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), MockWebexHandler)
    httpd.requests = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


# ------------------------------------------------------------------ #
# MCP client driver: one real server subprocess for the whole session
# ------------------------------------------------------------------ #
class McpDriver:
    """Runs stdio_client + ClientSession on a dedicated event-loop thread.

    The stdio/anyio context managers must be entered and exited in the same
    task, so a single long-lived task owns the session's lifetime while
    tests submit request coroutines via run_coroutine_threadsafe.
    """

    def __init__(self, port: int, config_dir: str):
        self._params = StdioServerParameters(
            command=PYTHON,
            args=["-m", "mcp_webexcalling.server"],
            env={
                "WEBEX_ACCESS_TOKEN": "test-token",
                # The subprocess gets a closed env, so it would otherwise
                # resolve the real user config directory on the test machine.
                "WEBEX_CONFIG_DIR": config_dir,
                "WEBEX_BASE_URL": f"http://127.0.0.1:{port}/v1",
                "WEBEX_ANALYTICS_BASE_URL": f"http://127.0.0.1:{port}/analytics/v1",
                # Keep retries snappy if anything does fail.
                "WEBEX_REQUEST_TIMEOUT": "10",
                "WEBEX_MAX_RETRIES": "1",
                "WEBEX_RETRY_BACKOFF": "0.05",
            },
        )
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._session: ClientSession | None = None
        self._shutdown: asyncio.Event | None = None
        self._lifetime_future = None
        self.init_result = None

    async def _lifetime(self, ready: threading.Event) -> None:
        self._shutdown = asyncio.Event()
        try:
            async with (
                stdio_client(self._params) as (read, write),
                ClientSession(read, write) as session,
            ):
                self._session = session
                self.init_result = await session.initialize()
                ready.set()
                await self._shutdown.wait()
        finally:
            ready.set()  # unblock start() even on failure

    def start(self) -> None:
        self._thread.start()
        ready = threading.Event()
        self._lifetime_future = asyncio.run_coroutine_threadsafe(
            self._lifetime(ready), self._loop
        )
        if not ready.wait(timeout=30):
            raise RuntimeError("MCP session failed to become ready within 30s")
        if self.init_result is None:
            # Lifetime task died during startup; surface its exception.
            raise self._lifetime_future.exception() or RuntimeError(
                "MCP session initialization failed"
            )

    def stop(self) -> None:
        if self._shutdown is not None:
            self._loop.call_soon_threadsafe(self._shutdown.set)
            # Teardown is best-effort: the interesting failures already
            # surfaced in the tests themselves.
            with contextlib.suppress(Exception):
                self._lifetime_future.result(timeout=15)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=10)

    def _run(self, coro, timeout: float = CALL_TIMEOUT):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def list_tools(self):
        return self._run(self._session.list_tools())

    def call_tool(self, name: str, arguments: dict[str, Any]):
        return self._run(self._session.call_tool(name, arguments))


@pytest.fixture(scope="session")
def mcp(mock_webex, tmp_path_factory):
    port = mock_webex.server_address[1]
    # Session-scoped, so it cannot use the function-scoped autouse fixture:
    # give the subprocess its own throwaway credential directory.
    config_dir = tmp_path_factory.mktemp("server-config")
    driver = McpDriver(port, str(config_dir))
    driver.start()
    try:
        yield driver
    finally:
        driver.stop()


# ------------------------------------------------------------------ #
# Argument synthesis from each tool's own inputSchema
# ------------------------------------------------------------------ #
def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def synthesize_value(field_name: str, schema: dict[str, Any]) -> Any:
    """Produce a plausible value for one schema property."""
    if schema.get("enum"):
        return schema["enum"][0]
    ftype = schema.get("type", "string")
    ln = field_name.lower()
    if ftype == "string":
        now = datetime.now(timezone.utc)
        if "email" in ln:
            return "mock.user@example.com"
        if "mac" in ln:
            return "AABBCCDDEEFF"
        if "zone" in ln:
            return "America/New_York"
        if "start" in ln and ("time" in ln or "date" in ln):
            # Inside the CDR API's required 5-minutes-to-48-hours-ago window.
            return _iso(now - timedelta(hours=3))
        if "end" in ln and ("time" in ln or "date" in ln):
            return _iso(now - timedelta(hours=1))
        if "time" in ln or "date" in ln:
            return _iso(now - timedelta(hours=2))
        if "area_code" in ln or "areacode" in ln:
            return "212"
        if ln == "state":
            return "California"  # get_call_statistics_by_state validates this
        if "extension" in ln:
            return "1001"
        if "phone" in ln or ln.endswith("number"):
            return "+12125550100"
        if "url" in ln:
            # Only ever echoed by the local mock — never fetched.
            return "https://example.invalid/webhook"
        if ln.endswith("_id") or ln == "id":
            return "mock-id"
        return "test"
    if ftype == "integer":
        return 1
    if ftype == "number":
        return 1
    if ftype == "boolean":
        return False
    if ftype == "array":
        item_schema = schema.get("items", {"type": "string"})
        return [synthesize_value(field_name, item_schema)]
    if ftype == "object":
        return {}
    return "test"


def synthesize_arguments(tool_name: str) -> dict[str, Any]:
    """Minimal valid arguments: required fields only."""
    schema = TOOLS_BY_NAME[tool_name].input_schema
    props = schema.get("properties", {})
    required = schema.get("required", [])
    return {field: synthesize_value(field, props.get(field, {})) for field in required}


def _result_text(result) -> str:
    return "\n".join(
        c.text for c in result.content if getattr(c, "text", None) is not None
    )


# ------------------------------------------------------------------ #
# Tests
# ------------------------------------------------------------------ #
def test_initialize_handshake(mcp):
    init = mcp.init_result
    assert init is not None
    assert init.server_info.name == "webex-calling"
    assert init.capabilities.tools is not None


def test_tools_list_complete_and_schemas_valid(mcp):
    listing = mcp.list_tools()
    listed_names = [t.name for t in listing.tools]
    assert sorted(listed_names) == sorted(EXPECTED_TOOL_NAMES)
    assert len(listed_names) == len(EXPECTED_TOOLS)
    for tool in listing.tools:
        schema = tool.input_schema
        # Valid JSON Schema (raises SchemaError if not).
        jsonschema.Draft202012Validator.check_schema(schema)
        assert schema.get("type") == "object"
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            assert req in props, (
                f"{tool.name}: required field {req!r} missing from properties"
            )
        assert tool.description, f"{tool.name} has no description"


@pytest.mark.parametrize("tool_name", EXPECTED_TOOL_NAMES)
def test_every_tool_callable_with_valid_args(mcp, tool_name):
    args = synthesize_arguments(tool_name)
    result = mcp.call_tool(tool_name, args)
    assert not result.is_error, (
        f"{tool_name} returned is_error with args {args}: {_result_text(result)}"
    )
    assert result.content, f"{tool_name} returned empty content"
    text = _result_text(result)
    assert text.strip(), f"{tool_name} returned blank text"
    # The dispatch's own failure path is not an MCP error, so also make
    # sure the handler did not just wrap an exception message.
    assert not text.startswith(f"Error calling {tool_name}:"), (
        f"{tool_name} surfaced a handler exception: {text[:500]}"
    )


@pytest.mark.parametrize(
    "tool_name",
    [
        "get_user_details",
        "get_location_details",
        "get_call_queue_details",
        "delete_webhook",
        "create_user",
    ],
)
def test_missing_required_args_is_clean_error(mcp, tool_name):
    """Calling with no arguments must yield a clean MCP-level error, not a
    dead server: either a protocol error or a result flagged is_error with an
    actionable message naming the missing argument(s)."""
    try:
        result = mcp.call_tool(tool_name, {})
    except MCPError:
        return  # protocol-level error is acceptable
    assert result.is_error, (
        f"{tool_name} with missing args should be an error, got: "
        f"{_result_text(result)[:300]}"
    )
    text = _result_text(result)
    assert text.strip()
    assert "missing required" in text.lower(), (
        f"{tool_name}: error message should say which arguments are missing, "
        f"got: {text[:300]}"
    )
    first_required = TOOLS_BY_NAME[tool_name].input_schema["required"][0]
    assert first_required in text, (
        f"{tool_name}: error message should name {first_required!r}, got: {text[:300]}"
    )


def test_string_integer_arguments_are_coerced(mcp):
    """LLM clients sometimes send numbers as strings; the dispatch must
    coerce them per the schema instead of failing with a TypeError."""
    result = mcp.call_tool("list_locations", {"max_results": "5"})
    assert not result.is_error, _result_text(result)[:300]


def test_json_text_array_argument_is_coerced(mcp):
    """A JSON-encoded array sent as a string must be accepted for an
    array-typed parameter."""
    result = mcp.call_tool(
        "update_simultaneous_ring_settings",
        {"person_id": "mock-id", "phone_numbers": '["+12125550100"]'},
    )
    assert not result.is_error, _result_text(result)[:300]


# ------------------------------------------------------------------ #
# Invalid-TYPE sweep: for every tool with a typed parameter, send a value
# of the wrong type and require a clean, actionable MCP error.
# ------------------------------------------------------------------ #
_WRONG_TYPED_VALUES = {
    # Chosen so none of them is coercible to the declared type.
    "string": ["not", "a", "string"],
    "integer": "not-a-number",
    "number": "not-a-number",
    "boolean": "maybe",
    "array": "not json",
    "object": "not json",
}


def _wrong_type_cases() -> list[tuple[str, str, str]]:
    """(tool, field, declared_type) — one typed field per tool."""
    cases = []
    for tool in EXPECTED_TOOLS:
        schema = tool.input_schema
        props = schema.get("properties", {})
        required = schema.get("required", [])
        ordered = [*required, *[p for p in props if p not in required]]
        for field in ordered:
            declared = props.get(field, {}).get("type")
            if isinstance(declared, str) and declared in _WRONG_TYPED_VALUES:
                cases.append((tool.name, field, declared))
                break
    return cases


_WRONG_TYPE_CASES = _wrong_type_cases()


@pytest.mark.parametrize(
    ("tool_name", "field", "declared"),
    _WRONG_TYPE_CASES,
    ids=[f"{name}--{field}" for name, field, _ in _WRONG_TYPE_CASES],
)
def test_wrong_typed_argument_is_clean_error(mcp, tool_name, field, declared):
    """A type-mismatched argument must produce is_error with a message that
    names the argument and its expected type — never a crash, never a
    cryptic TypeError from deep inside the client layer."""
    args = synthesize_arguments(tool_name)
    args[field] = _WRONG_TYPED_VALUES[declared]
    result = mcp.call_tool(tool_name, args)
    assert result.is_error, (
        f"{tool_name} accepted {field}={args[field]!r} (declared {declared})"
    )
    text = _result_text(result)
    assert field in text, f"{tool_name}: error should name {field!r}: {text[:300]}"
    assert f"expected {declared}" in text, (
        f"{tool_name}: error should state the expected type: {text[:300]}"
    )


def test_wrong_type_sweep_covers_most_tools():
    """The sweep above must not silently degenerate (e.g. after a schema
    refactor drops types). Almost every tool has at least one typed param."""
    assert len(_WRONG_TYPE_CASES) >= 80, len(_WRONG_TYPE_CASES)


def test_unknown_tool_is_clean_error(mcp):
    try:
        result = mcp.call_tool("no_such_tool", {})
    except MCPError:
        return
    assert result.is_error
    assert "Unknown tool" in _result_text(result)


def test_server_survives_the_sweep(mcp, mock_webex):
    """After every tool has been exercised the server must still respond."""
    listing = mcp.list_tools()
    assert len(listing.tools) == len(EXPECTED_TOOLS)
    result = mcp.call_tool("test_connection", {})
    assert not result.is_error
    payload = json.loads(_result_text(result))
    assert payload["ok"] is True
    assert payload["authenticatedAs"]["id"] == "mock-user-id"
    # The mock actually served traffic (no external hosts involved).
    assert any(path.endswith("/people/me") for _m, path in mock_webex.requests)


# ------------------------------------------------------------------ #
# Static parity: dispatch branches <-> registered tools
# ------------------------------------------------------------------ #
def test_dispatch_and_registration_parity():
    import inspect

    source = inspect.getsource(server_mod.call_tool)
    dispatched = set(re.findall(r'(?:el)?if name == "([^"]+)"', source))
    registered = set(EXPECTED_TOOL_NAMES)
    assert dispatched == registered, (
        f"registered-but-not-dispatched: {sorted(registered - dispatched)}; "
        f"dispatched-but-not-registered: {sorted(dispatched - registered)}"
    )


def test_tool_registry_unique_and_count_pinned():
    """Tool names must be unique — a duplicate registration would shadow one
    branch in dispatch and double-advertise in tools/list, yet pass both the
    set-based parity test above and the listing-vs-registry comparison (the
    dupe appears identically on both sides). The total is also pinned so an
    accidental add/drop forces a conscious update of the documented tool
    count (README and docs/TOOLS.md document exactly 90 tools, matching the
    registry)."""
    names = list(EXPECTED_TOOL_NAMES)
    dupes = sorted({n for n in names if names.count(n) > 1})
    assert not dupes, f"duplicate tool registrations: {dupes}"
    assert len(names) == 90, (
        f"registered tool count changed to {len(names)} — update this pin "
        "and the documented tool count together"
    )
