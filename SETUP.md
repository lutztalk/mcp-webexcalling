# Setup Guide

A detailed install and configuration walkthrough. If you just want the short
version, the [README quickstart](README.md#quickstart) covers the happy path;
this document adds the full configuration reference and troubleshooting.

- Signing in, scopes, and revocation: [README — Authentication & tokens](README.md#authentication--tokens)
- Example conversations: [USAGE.md](USAGE.md)
- Complete tool reference: [docs/TOOLS.md](docs/TOOLS.md)

## 1. Install

Requires **Python 3.10 or newer**.

Once published on PyPI, the shortest route needs nothing but
[uv](https://docs.astral.sh/uv/) — it fetches its own Python if you have
none:

```bash
uvx mcp-webexcalling setup      # sign in
uvx mcp-webexcalling doctor     # check everything
```

On a locked-down machine where you cannot install `uv`, a normal
`pip install mcp-webexcalling` into a virtual environment works too.

To install from a clone (what works today):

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

## 2. Sign in

```bash
mcp-webexcalling setup
```

The wizard offers two routes. **Signing in properly** walks you through
creating your own Webex app — it prints the exact redirect address to paste
and the exact permissions to tick, opens the browser for you to approve it,
and stores the result. You do this once; the server renews itself afterwards.
**A quick trial** just takes a pasted personal access token, which stops
working after about twelve hours.

If the machine has no browser, or a proxy or remote desktop prevents the
browser from reaching this machine:

```bash
mcp-webexcalling setup --no-browser
```

That prints the sign-in address to open anywhere, and asks you to paste back
the address you land on.

Two things that stop the sign-in, both of which the wizard explains when they
happen:

- **Your organization blocks new apps.** A full administrator can allow it in
  Control Hub under **Management → Apps**.
- **You are not an administrator.** Admin scopes only work when a full or
  read-only administrator approves. Send them the sign-in address the wizard
  prints, or have them run setup.

### Where credentials are stored

In your own configuration directory — `~/.config/mcp-webexcalling/` on Linux
and macOS, `%APPDATA%\mcp-webexcalling\` on Windows — overridable with
`WEBEX_CONFIG_DIR`. Nothing goes into your MCP client's configuration file.

To sign out and revoke, see
[README — Where credentials live](README.md#where-credentials-live-and-how-to-revoke-them).

### Configuring by hand instead

If you would rather manage the token yourself, set `WEBEX_ACCESS_TOKEN` as an
environment variable — in the `env` block of `claude_desktop_config.json`, or
in your shell. That always takes precedence over the stored sign-in.

A `.env` file also works: one in the directory you launch from, or one beside
the installed package (which is the repository root for an editable clone
install). Copy `.env.example` to `.env` and fill it in. Note that a token set
this way cannot renew itself, and that both `.env` and
`claude_desktop_config.json` hold it in **plain text** — treat them like
password files.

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

Rather than writing this by hand, run:

```bash
mcp-webexcalling print-config
```

It prints the block below with the correct absolute path already filled in.

```json
{
  "mcpServers": {
    "webex-calling": {
      "command": "/absolute/path/to/venv/bin/mcp-webexcalling"
    }
  }
}
```

Important:

- **`command` must be an absolute path.** Claude Desktop is launched by the
  window manager and does not inherit your shell's `PATH`, so a bare
  `"command": "mcp-webexcalling"` (or `"uvx"`) usually fails with a spawn
  error or "server disconnected". This is the single most common setup
  problem.
- **No `env` block is needed** when you signed in with `setup` — credentials
  come from the credential store. Only add `WEBEX_ACCESS_TOKEN` if you are
  managing the token by hand, and remember it overrides the stored sign-in.
- You may see a `"cwd"` key in older examples; it is unnecessary and not part
  of Claude Desktop's documented config surface.
- The equivalent for a clone install without the console script is
  `"command": "/absolute/path/to/venv/bin/python"` with
  `"args": ["-m", "mcp_webexcalling.server"]`.

Restart Claude Desktop after editing the file, confirm "webex-calling"
appears in the MCP servers list, then ask it to run **`test_connection`**.

### Claude Code

```bash
claude mcp add webex-calling -- /absolute/path/to/venv/bin/mcp-webexcalling
```

`mcp-webexcalling print-config` prints this line with the real path.

### Other MCP clients

Any client that can spawn a stdio MCP server works the same way: point it at
the `mcp-webexcalling` script (or the venv Python with
`-m mcp_webexcalling.server`) using an absolute path.

## 5. Verify

```bash
mcp-webexcalling doctor
```

One line per check, each failure with its fix: the running version, where
credentials came from, when they expire, whether renewal is working, whether
you have admin rights, and which permissions are missing.

From your MCP client, the equivalent first move is the **`test_connection`**
tool: it verifies the token, reports who it authenticates as, and whether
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

1. Run `mcp-webexcalling doctor` first — it names the cause directly.
2. Pasted personal access tokens expire after **12 hours**. Run
   `mcp-webexcalling setup` and choose the sign-in that renews itself so this
   stops happening.
3. If a sign-in that used to work has stopped, its renewal may have lapsed:
   90 days unused, the app revoked by an administrator, or the authorizing
   account changed. `doctor` reports the last renewal failure; `setup` fixes
   it.
4. If `doctor` warns that an environment token is shadowing your stored
   sign-in, remove `WEBEX_ACCESS_TOKEN` from your MCP client's `env` block
   and restart the client.

### Permission errors (403)

1. Most tools need a token from an **org administrator**; verify your account
   has admin access.
2. Your app must include the right scopes. `doctor` probes each family and
   names the missing ones; re-run `setup` to grant them. The canonical list
   is in [the scope table](README.md#permissions-scopes).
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
