# CLAUDE.md

MCP server (Python, stdio) exposing exactly 90 Webex Calling admin tools.
Layout: `mcp_webexcalling/server.py` (tool schemas + dispatch),
`webex_client.py` (httpx client, one method per Webex endpoint),
`config.py` (pydantic-settings; env vars win over `.env`), `area_codes.py`.

## Gate (run before claiming anything works)

```bash
.venv/bin/python -m pytest -q     # includes the MCP e2e suite (~9s total)
.venv/bin/ruff check .            # must be 0; config in pyproject [tool.ruff]
```

`tests/test_mcp_e2e.py` spawns the real server subprocess over stdio and
calls every registered tool against a localhost mock Webex API. It
synthesizes arguments from each tool's own inputSchema, so schema changes
are exercised automatically. Never weaken it with skips/xfails; the tool
count is pinned on purpose — changing the registry means consciously
updating the pin, README, and regenerating docs.

## Hard rules

- Tests must NEVER reach webexapis.com or any external host. Mocks only
  (localhost HTTP server or httpx.MockTransport); token is `test-token`.
- stdout is the MCP protocol channel — logging goes to stderr only.
- `docs/TOOLS.md` is generated: edit tool schemas in `server.py`, then run
  `python scripts/generate_tool_docs.py`. Never hand-edit it.
- `scripts/check_call_history.py` hits the real API with a real token —
  keep it out of pytest collection (testpaths is `tests/` only).
- Keep code compatible with `requires-python` in pyproject; deps are
  declared in pyproject (requirements.txt mirrors it, pyproject is truth).

## Gotchas that already bit us

- mcp SDK 2.x: handlers register via
  `server.add_request_handler("tools/list"|"tools/call", ParamsType, fn)`;
  handlers take `(ctx, params)`. There are no `@server.list_tools()`
  decorators (that was 1.x — a floating `mcp>=1` pin is how the server
  shipped broken once).
- The CDR/analytics endpoints live on the analytics host and only retain
  ~48h of history (newest ~5min excluded); tool descriptions must not show
  month-long example windows.
- Bot tokens cannot use Webex Calling admin APIs (no spark-admin scopes) —
  don't "recommend a bot token" anywhere in code hints or docs.
- Person-level simultaneousRing is `/telephony/config/people/{id}/
  simultaneousRing`, not `/people/{id}/features/...` like the other person
  features. Verify uncertain endpoint shapes against the wxc_sdk repo
  (mirrors the official API spec) rather than guessing.
