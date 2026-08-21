# CLAUDE.md

MCP server (Python, stdio) exposing exactly 90 Webex Calling admin tools.
Layout: `mcp_webexcalling/server.py` (tool schemas + dispatch + the `cli()`
argument surface), `webex_client.py` (httpx client, one method per Webex
endpoint, plus token refresh), `config.py` (pydantic-settings and the
credential precedence chain), `credentials.py` (on-disk store + locking),
`oauth.py` (authorization-code flow), `wizard.py` (setup/doctor/logout),
`scopes.py` (canonical scope map), `area_codes.py`.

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
- `scopes.py` is the single source of truth for scope requirements — the
  README table, the wizard checklist, and doctor all read it. Never hand-edit
  the scope list in a doc.
- Credential precedence is env > credential store > `.env`. Tests must never
  touch a real store: `tests/conftest.py` points `WEBEX_CONFIG_DIR` at a temp
  dir for every test, and the e2e subprocess env sets it too.
- `setup`/`doctor` are terminal-only (they refuse to run without a TTY)
  because stdout is the MCP channel. `cli()` with no args must always just
  run the server — that is how every client launches it.
- Bump `__version__`, pyproject `version`, and `bundle/manifest.json`
  together; a test and the release workflow both fail on drift.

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
- Webex has no secret-free public OAuth client: PKCE and device grant both
  still require the client secret, so each user creates their own
  integration. Don't design around a shared app.
- Webex rotates the refresh token when it is redeemed. Concurrent refreshes
  therefore strand credentials — refresh is guarded by an asyncio.Lock plus a
  lockfile, and re-reads the store inside the lock. There are tests for both;
  don't remove them.
- Vendoring deps into the bundle must keep `*.dist-info`: some packages read
  their own version via importlib.metadata at import and crash without it.
