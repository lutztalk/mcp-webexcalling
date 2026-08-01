# Setup Guide

A detailed install and configuration walkthrough. If you just want the short
version, the [README quickstart](README.md#quickstart) covers the happy path;
this document adds the full configuration reference and troubleshooting.

- Tokens, scopes, and production auth: [README — Authentication & tokens](README.md#authentication--tokens)
- Example conversations: [USAGE.md](USAGE.md)
- Complete tool reference: [docs/TOOLS.md](docs/TOOLS.md)

## 1. Install

Requires **Python 3.10 or newer**.

The package is not published on PyPI; install from a clone:

```bash
git clone https://github.com/lutztalk/mcp-webexcalling.git
cd mcp-webexcalling
python3 -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
python -m pip install -U pip   # editable installs need a reasonably new pip
pip install -e .
```

(The `pip` upgrade matters on older distros: the pip bundled with some system
Pythons predates modern PEP 660 editable installs and fails on
`pip install -e .`.)

`pip install -e .` installs the package and all runtime dependencies, which
are declared in `pyproject.toml` — the single source of truth.
`requirements.txt` does not repeat that list; it is a one-line `-e .` pointer
kept so `pip install -r requirements.txt` has the same effect. For
development (tests, lint), install the dev extras instead:

```bash
pip install -e ".[dev]"
```

## 2. Configure

The server reads its settings from **environment variables** or a **`.env`
file at the project root** (the cloned `mcp-webexcalling/` directory).
Environment variables take precedence. When launched by Claude Desktop, the
`env` block of `claude_desktop_config.json` sets environment variables — that
is usually all you need, and no `.env` file is required.

To use a `.env` file instead (create it in the repository root):

```bash
cp .env.example .env
# then edit .env and set WEBEX_ACCESS_TOKEN
```

The `.env` path is resolved **relative to the installed package** — for the
editable install above, the repository root — *not* relative to the process
working directory. A `.env` in whatever directory the server happens to be
launched from is ignored; conversely, the repo-root `.env` is found no matter
where the server is started from. (With a non-editable install there is no
sensible `.env` location — use environment variables.)

Both `.env` and `claude_desktop_config.json` hold the token in **plain
text** — treat them like password files: tight permissions, never commit or
share them. `.env` is already in `.gitignore`.

### Configuration reference

Only `WEBEX_ACCESS_TOKEN` is required. Everything else has sensible defaults:

| Variable | Default | Purpose |
| --- | --- | --- |
| `WEBEX_ACCESS_TOKEN` | *(required)* | Webex access token. How to get one: [README — Authentication & tokens](README.md#authentication--tokens). |
| `WEBEX_BASE_URL` | `https://webexapis.com/v1` | Base URL for the standard Webex APIs. |
| `WEBEX_ANALYTICS_BASE_URL` | `https://analytics.webexapis.com/v1` | Host for the detailed call history (CDR) APIs. |
| `WEBEX_REQUEST_TIMEOUT` | `30` | Per-request timeout (seconds). |
| `WEBEX_MAX_RETRIES` | `3` | Automatic retries for transient errors (429/5xx/network). Honors `Retry-After`. |
| `WEBEX_RETRY_BACKOFF` | `0.5` | Base for exponential backoff (seconds). |
| `WEBEX_MAX_CONNECTIONS` | `20` | Pooled HTTP connections (a single client is reused across requests). |
| `WEBEX_LOG_LEVEL` | `INFO` | Log verbosity; logs are written to stderr. |

## 3. Run the server

```bash
python -m mcp_webexcalling.server
```

or, equivalently, the console script installed with the package:

```bash
mcp-webexcalling
```

The server speaks MCP over stdio: it reads requests on stdin and writes
responses on stdout (all logging goes to stderr). Started in a terminal it
will sit silently waiting for a client — that is normal. Normally your MCP
client launches it for you.

## 4. Connect an MCP client

### Claude Desktop

Config file location:

- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Linux:** `~/.config/Claude/claude_desktop_config.json`
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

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

Important:

- **`command` must point at the venv's Python** (Windows:
  `C:\path\to\mcp-webexcalling\venv\Scripts\python.exe`). A bare
  `"command": "python"` launches the system interpreter, which cannot import
  the package installed in the venv and dies with `ModuleNotFoundError`.
- You may see a `"cwd"` key in older examples; it is unnecessary. Nothing in
  this server depends on the working directory — the `.env` file is located
  via the project root of the install, not via `cwd` (see
  [Configure](#2-configure)) — and `cwd` is not part of Claude Desktop's
  documented `command`/`args`/`env` config surface, so some client versions
  ignore it.
- Alternatively set `command` to
  `/absolute/path/to/mcp-webexcalling/venv/bin/mcp-webexcalling` with no
  `args`.

Restart Claude Desktop after editing the file, confirm "webex-calling"
appears in the MCP servers list, then ask it to run **`test_connection`**.

### Other MCP clients

Any client that can spawn a stdio MCP server works the same way: run the venv
Python with `-m mcp_webexcalling.server` (or the `mcp-webexcalling` script)
and pass `WEBEX_ACCESS_TOKEN` in the environment.

## 5. Verify

The fastest check is the **`test_connection`** tool from your MCP client: it
verifies the token, reports who it authenticates as, and whether
admin/organization access is available.

From the shell you can verify the token independently:

```bash
curl -H "Authorization: Bearer YOUR_TOKEN" https://webexapis.com/v1/people/me
```

You can also run the example script (it calls the real Webex API and needs
`WEBEX_ACCESS_TOKEN` set):

```bash
python examples/basic_usage.py
```

## Troubleshooting

### Server disconnected / won't start

1. Verify `command` points at the **venv** Python (see above — this is the
   most common failure).
2. Test manually: `/path/to/venv/bin/python -m mcp_webexcalling.server`
   should start, log a startup line to stderr, and then wait silently for a
   client. (The server starts even without a token — a missing token is
   reported as an actionable error on the first tool call.)
3. Check the MCP client's logs for the server's stderr output.

### `ModuleNotFoundError` / import errors

```bash
source venv/bin/activate
pip install -e .
```

and make sure Claude Desktop uses that venv's Python.

### Authentication errors (401)

1. Personal access tokens expire after **12 hours** — generate a fresh one.
2. Run `test_connection` — it distinguishes an invalid token from missing
   permissions (see the 403 section below for the permission side).

### Permission errors (403)

1. Most tools need a token from an **org administrator**; verify your account
   has admin access.
2. OAuth integrations must include the right scopes — see the
   [scope table](README.md#authentication--tokens).
3. CDR/analytics tools additionally need the "Webex Calling Detailed Call
   History API access" role assigned in Control Hub.
4. **Bot tokens always get 403 on Calling admin APIs** — they cannot hold
   admin scopes. Use an admin-authorized integration or Service App instead.

### API errors (4xx/5xx from Webex)

Errors surface with their HTTP status and the API's explanation. Transient
failures (429/5xx/network) are retried automatically; persistent ones are
real answers from the API — check the message, and remember the
[Webex API limitations](README.md#webex-api-limitations-worth-knowing)
(e.g. the 48-hour CDR window).
