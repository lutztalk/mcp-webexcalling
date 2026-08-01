# MCP Webex Calling Server

[![CI](https://github.com/lutztalk/mcp-webexcalling/actions/workflows/ci.yml/badge.svg)](https://github.com/lutztalk/mcp-webexcalling/actions/workflows/ci.yml)

An MCP (Model Context Protocol) server for administering **Webex Calling**. It
exposes **90 tools** over MCP stdio, so an AI assistant such as Claude Desktop
can query and manage your Webex Calling organization in natural language:

- *"What call queues do we have configured?"*
- *"Generate an activation code for user john@example.com"*
- *"Get call statistics for the last 24 hours"*

The server talks to the official Webex REST APIs with your access token. It is
a thin, honest layer over those APIs: every tool maps to documented Webex
endpoints, and where the public API has limits (see
[API limitations](#webex-api-limitations-worth-knowing)), the docs and the tool
descriptions say so instead of pretending otherwise.

## Quickstart

Requirements: **Python 3.10+** and a Webex access token.

**1. Install**

The package is not published on PyPI (`pip install mcp-webexcalling` finds
nothing) — install from a clone:

```bash
git clone https://github.com/lutztalk/mcp-webexcalling.git
cd mcp-webexcalling
python3 -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
python -m pip install -U pip   # editable installs need a reasonably new pip
pip install -e .
```

**2. Get a token** (for a quick trial)

1. Go to [developer.webex.com](https://developer.webex.com) and sign in.
2. Click your profile avatar (top right) → **Personal Access Tokens**.
3. Copy the token.

Personal access tokens carry your own permissions (you need Webex admin rights
for most tools) and **expire after 12 hours** — fine for trying things out; see
[Authentication](#authentication--tokens) for production options.

**3. Connect Claude Desktop**

Edit your Claude Desktop config file:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Linux: `~/.config/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "webex-calling": {
      "command": "/absolute/path/to/mcp-webexcalling/venv/bin/python",
      "args": ["-m", "mcp_webexcalling.server"],
      "env": {
        "WEBEX_ACCESS_TOKEN": "your_token_here"
      }
    }
  }
}
```

Use the **venv's** Python (on Windows: `venv\Scripts\python.exe`) — a bare
`"command": "python"` launches the system interpreter, which cannot import the
package you just installed into the venv. Installing also creates a
`mcp-webexcalling` console script inside the venv; pointing `command` at
`/absolute/path/to/mcp-webexcalling/venv/bin/mcp-webexcalling` (no `args`)
works too.

**4. Restart Claude Desktop** and ask it to run the **`test_connection`**
tool. It validates the token, reports who it authenticates as, and tells you
whether admin/organization access is available — turning cryptic 401/403
errors into a clear diagnosis.

For a step-by-step walkthrough (env vars, `.env` file, optional settings,
troubleshooting), see [SETUP.md](SETUP.md). For example conversations, see
[USAGE.md](USAGE.md).

## What can it do?

The server registers exactly **90 tools**. The complete reference — every tool
with its arguments and description, generated directly from the code so it
cannot drift — is in **[docs/TOOLS.md](docs/TOOLS.md)**. By category:

| Category | Tools | Highlights |
| --- | --- | --- |
| Diagnostics | 1 | `test_connection` health/permission check |
| Organizations & Locations | 7 | list/create/update/delete locations, per-location feature summary |
| Users | 9 | CRUD, search by display name or email, extensions, calling settings |
| Licenses | 5 | list licenses, assign/remove per user |
| Phone Numbers | 6 | list/lookup, assign to users or locations, find unassigned numbers |
| Devices | 11 | list/details, activation codes, create by MAC, re-home, remove |
| Call Queues | 8 | CRUD plus agent management (location-scoped) |
| Auto Attendants | 5 | CRUD (location-scoped) |
| Hunt Groups | 7 | CRUD plus member management (location-scoped) |
| Trunks & Call Park | 4 | trunk groups, call park extensions, per-user park monitoring |
| User Calling Features | 5 | call forwarding, simultaneous ring, feature bundle updates |
| Voicemail | 5 | per-user settings; the authenticated user's messages |
| Call Recordings | 2 | list and fetch recording metadata (Converged Recordings API) |
| Call History, CDRs & Analytics | 10 | detailed call records, statistics, per-user/queue/state breakdowns, CSV/JSON export |
| Webhooks | 5 | CRUD for webhook registrations |

## Webex API limitations worth knowing

These are constraints of the public Webex APIs, not bugs in this server. The
tools work within them and say so in their output:

- **Call history / analytics windows are short.** Every CDR-based tool
  (`get_call_history`, `get_call_detail_records`, all `*_statistics_*` and
  analytics tools) uses the [Detailed Call History
  feed](https://developer.webex.com/calling/docs/api/v1/reports-detailed-call-history/get-detailed-call-history),
  which only accepts time ranges **between 48 hours and 5 minutes ago** — you
  cannot pull last month's calls. Tools whose times are optional default
  omitted bounds into that window. An explicitly supplied out-of-window range
  (e.g. "last month") is **rejected** by most tools: the API's 400 comes back
  annotated with exactly which bound is out of range. The exceptions are the
  statistics tools `get_call_statistics_from_cdr`, `get_user_call_statistics`,
  and `get_call_statistics_by_state`, which **clamp** a supplied range into
  the window instead. The feed also requires the **"Webex Calling Detailed
  Call History API access"** role on the token's (admin) user, granted in
  Control Hub.
- **No real-time metrics or server-side export.** `get_real_time_call_metrics`
  and `export_call_records` aggregate the same CDR feed locally (the feed lags
  real time by at least 5 minutes); Webex has no public real-time metrics or
  export endpoint.
- **Devices cannot be reassigned in place.** The Devices API has no "move to
  another user" operation. `associate_device_to_user` performs the documented
  flow instead: delete the device, then generate an activation code for the
  new owner. Activation codes are short-lived (days, not months) — the
  response's `expiryTime` is authoritative.
- **Voicemail messages are me-scoped.** `list_voicemail_messages`,
  `get_voicemail_message`, and `delete_voicemail_message` operate on the
  **authenticated user's** mailbox only; the Webex `voiceMessages` API cannot
  target another user's messages. (Per-user voicemail *settings* are
  admin-manageable.)
- **Number search is inventory, not shopping.**
  `search_available_phone_numbers` lists unassigned numbers your organization
  **already owns** at a location; the public API cannot purchase new numbers.
- **Webhook tools manage registrations only.** They create/update/delete
  webhook subscriptions pointing at *your* HTTPS receiver. A stdio MCP server
  has no HTTP listener and does not itself receive events.

## Authentication & tokens

The server consumes a ready-made token from `WEBEX_ACCESS_TOKEN` — it has no
built-in OAuth flow. Whatever path you choose must end with a valid access
token in that variable.

### Quick trial: personal access token

12-hour token (lifetime per Webex's [getting-started
guide](https://developer.webex.com/docs/getting-started)) from
[developer.webex.com](https://developer.webex.com) (profile avatar →
**Personal Access Tokens**). It carries your own permissions, so admin tools
work if you are an org admin. Simplest way to evaluate the server.

### Production

- **OAuth Integration (recommended).** Create an integration at
  [developer.webex.com/my-apps](https://developer.webex.com/my-apps), select
  the admin scopes below, and have a **full or read-only administrator**
  authorize it. The OAuth authorization/refresh flow runs **outside this
  server** — you need a small external process (or manual step) that redeems
  the refresh token (as of this writing, access tokens last ~14 days and
  refresh tokens ~90 days — see [Webex's integrations
  guide](https://developer.webex.com/docs/integrations)) and writes the
  current access token into the server's environment.
- **Service App.** A Webex Service App (admin-authorized, org-scoped, no user
  context) also yields refreshable admin tokens and suits unattended use; the
  same external-refresh caveat applies.

**Scopes** (select what the tools you use need; this is the canonical list for
this project):

| Scope | Needed for |
| --- | --- |
| `spark-admin:organizations_read` | organization info, `test_connection` admin probe |
| `spark-admin:locations_read` / `spark-admin:locations_write` | location tools |
| `spark-admin:people_read` / `spark-admin:people_write` | user tools, number assignment, license assignment |
| `spark-admin:telephony_config_read` / `spark-admin:telephony_config_write` | queues, auto attendants, hunt groups, numbers, per-user calling features |
| `spark-admin:devices_read` / `spark-admin:devices_write` | device tools |
| `spark-admin:licenses_read` | license listing |
| `spark:webhooks_read` / `spark:webhooks_write` | webhook tools |

CDR/analytics tools additionally need the **"Webex Calling Detailed Call
History API access"** role assigned to the authorizing admin in Control Hub —
a role, not a scope.

### A warning about bot tokens

**Webex bot tokens do not work for Webex Calling administration.** Bots cannot
be granted `spark-admin:*` scopes or admin roles, so `/telephony/config/*`,
org-wide `/people`, `/licenses`, and the CDR feed all return **403** with a
bot token. A bot is only useful here for the unrelated
[push-notification workflow](#github-actions-webex-push-notifications). Don't
put a bot token in `WEBEX_ACCESS_TOKEN` expecting the telephony tools to work.

### Token hygiene

`WEBEX_ACCESS_TOKEN` is a bearer token, usually with org-admin power — treat
it like an admin password. Both `claude_desktop_config.json` and `.env` store
it in **plain text**: keep those files' permissions tight, never commit or
share them (`.env` is gitignored here), and revoke/rotate the token if it
leaks. Anyone holding the token can do everything these 90 tools can do.

## Reliability & robustness

Each of these is implemented in `mcp_webexcalling/webex_client.py` /
`config.py` and covered by tests:

- **Flexible configuration** — settings come from environment variables *or* a
  `.env` file at the project root, with environment variables taking
  precedence. The `env` block in `claude_desktop_config.json` works exactly
  as documented.
- **Automatic retries** — transient failures (HTTP 429, 5xx, network/timeout
  errors) are retried with exponential backoff and jitter, honoring the
  `Retry-After` header. Configurable via `WEBEX_MAX_RETRIES` /
  `WEBEX_RETRY_BACKOFF`.
- **Connection pooling** — one HTTP client is reused across all requests.
- **Automatic pagination** — list operations follow Webex `Link` headers, so
  `max_results` above the API's per-page cap returns the full set
  (`max_results=0` fetches everything available).
- **Concurrency-safe** — per-request base URLs (used for the analytics/CDR
  host) never mutate shared client state, so parallel tool calls don't
  interfere.
- **Actionable errors** — API errors carry their HTTP status and explanation;
  missing or wrongly-typed tool arguments are rejected with a clear message
  before any API call; `test_connection` diagnoses auth/permission problems.
- **Structured logging** — diagnostics go to stderr (configurable with
  `WEBEX_LOG_LEVEL`) and never corrupt the MCP stdio protocol on stdout.

## Using the client library directly

The underlying async client is usable on its own. This snippet is runnable as
written (see [examples/basic_usage.py](examples/basic_usage.py) for a fuller,
guarded version — it calls the real Webex API, so it needs a real token):

```python
import asyncio

from mcp_webexcalling.webex_client import WebexClient


async def main() -> None:
    async with WebexClient(access_token="your_token") as client:
        # Who am I / does the token work?
        status = await client.test_connection()
        print(status)

        # List call queues
        queues = await client.list_call_queues()
        print(f"{len(queues)} call queues")

        # Call statistics — the CDR feed only accepts windows between
        # 48 hours and 5 minutes ago; omitted bounds default into that window.
        stats = await client.get_call_statistics_from_cdr()
        print(stats)

        # Generate a device activation code for a user
        code = await client.generate_activation_code(person_id="person_id_here")
        print(code["code"], "expires", code["expiryTime"])


asyncio.run(main())
```

`WebexClient` is an async context manager; if you don't use `async with`, call
`await client.aclose()` when done.

## Development

```bash
pip install -e ".[dev]"
pytest        # full test suite
ruff check .  # lint (config in pyproject.toml)
```

The test suite needs **no credentials and never touches the network**: unit
tests use `httpx.MockTransport`, and the end-to-end suite
(`tests/test_mcp_e2e.py`) spawns the real server as a subprocess over stdio,
pointed at a local mock Webex API, completes the MCP handshake, and invokes
**every one of the 90 tools** — with valid, missing, and wrongly-typed
arguments. CI (`.github/workflows/ci.yml`) runs the same lint + tests on
Python 3.10–3.14 for every pull request and for pushes to `main`/`master`
(pushes to other branches don't trigger it).

After adding or changing a tool, regenerate the tool reference:

```bash
python scripts/generate_tool_docs.py
```

Contributions are welcome — open a pull request. Please keep `pytest` and
`ruff check .` green, and remember that stdout is the MCP protocol channel:
any diagnostics must go to stderr.

## GitHub Actions: Webex push notifications

Separately from the MCP server, `.github/workflows/webex-notifications.yml`
posts a message to a Webex space when commits land on `main`. This is the one
place a **bot token** is the right tool. Setup: create a bot at
[developer.webex.com](https://developer.webex.com) (**My Apps** → **Bots**),
add the bot to the target space, then add repository secrets
`WEBEX_BOT_TOKEN` and `WEBEX_ROOM_ID`.

## License

MIT — see [LICENSE](LICENSE).
