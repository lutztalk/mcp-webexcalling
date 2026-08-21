"""On-disk credential store for the Webex Calling MCP server.

Holds whatever the setup wizard obtained: either a hand-pasted token
("trial" mode) or an OAuth token pair plus the integration's own client
credentials ("oauth" mode), which is what makes unattended refresh possible.

Location, highest priority first:

1. ``WEBEX_CONFIG_DIR`` — an explicit override. The test suite sets this so
   the suite can never read or write a real user's credentials.
2. ``XDG_CONFIG_HOME/mcp-webexcalling`` where set.
3. The per-OS default: ``%APPDATA%\\mcp-webexcalling`` on Windows,
   ``~/.config/mcp-webexcalling`` elsewhere.

Protection differs by platform and the docs say so honestly: on POSIX the
file is created with mode 0600 and never exists world-readable even
transiently; on Windows ``chmod`` cannot express that, and the file relies on
the same per-user profile ACLs that protect the rest of ``%APPDATA%``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

APP_DIR_NAME = "mcp-webexcalling"
CREDENTIALS_FILENAME = "credentials.json"
LOCK_FILENAME = "credentials.lock"

#: Refresh once the access token has less than this long to live.
REFRESH_MARGIN_SECONDS = 600.0

#: How long to wait for another process to finish refreshing before giving up.
LOCK_TIMEOUT_SECONDS = 30.0

#: A lock older than this is assumed to belong to a process that died.
LOCK_STALE_SECONDS = 120.0

MODE_TRIAL = "trial"
MODE_OAUTH = "oauth"


class CredentialError(RuntimeError):
    """Raised when stored credentials cannot be read or written."""


@dataclass
class Credentials:
    """A stored credential set.

    ``expires_at`` and ``refresh_token_expires_at`` are epoch seconds.
    ``auth_error`` records a refresh failure so later calls can fail fast
    with an actionable message instead of hammering the token endpoint.
    """

    mode: str
    access_token: str
    obtained_at: float = field(default_factory=time.time)
    expires_at: float | None = None
    refresh_token: str | None = None
    refresh_token_expires_at: float | None = None
    client_id: str | None = None
    client_secret: str | None = None
    scopes: str | None = None
    org_id: str | None = None
    auth_error: str | None = None
    auth_error_at: float | None = None

    # -- lifetime helpers ------------------------------------------------- #
    @property
    def expires_in(self) -> float | None:
        """Seconds until the access token expires, or None if unknown."""
        if self.expires_at is None:
            return None
        return self.expires_at - time.time()

    @property
    def refresh_expires_in(self) -> float | None:
        """Seconds until the refresh token expires, or None if unknown."""
        if self.refresh_token_expires_at is None:
            return None
        return self.refresh_token_expires_at - time.time()

    @property
    def can_refresh(self) -> bool:
        """True when this credential set can renew itself unattended."""
        return bool(self.refresh_token and self.client_id and self.client_secret)

    def needs_refresh(self, margin: float = REFRESH_MARGIN_SECONDS) -> bool:
        """True when the access token is expired or close enough to it."""
        if not self.can_refresh:
            return False
        remaining = self.expires_in
        if remaining is None:
            return False
        return remaining <= margin

    def redacted(self) -> dict[str, Any]:
        """A dict safe to log or print — never contains secret material."""
        data = asdict(self)
        for secret in ("access_token", "refresh_token", "client_secret"):
            data[secret] = "<set>" if data.get(secret) else None
        return data


# ---------------------------------------------------------------------- #
# Locations
# ---------------------------------------------------------------------- #
def config_dir() -> Path:
    """Return the directory holding this server's stored configuration."""
    override = os.environ.get("WEBEX_CONFIG_DIR")
    if override:
        return Path(override).expanduser()

    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg).expanduser() / APP_DIR_NAME

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / APP_DIR_NAME
    return Path.home() / ".config" / APP_DIR_NAME


def credentials_path() -> Path:
    """Full path to the credentials file."""
    return config_dir() / CREDENTIALS_FILENAME


# ---------------------------------------------------------------------- #
# Read / write
# ---------------------------------------------------------------------- #
def load() -> Credentials | None:
    """Return stored credentials, or None when nothing is stored.

    A malformed file raises rather than being silently ignored, so a user
    with a corrupted store is told to re-run setup instead of seeing a
    confusing "no token configured" message.
    """
    path = credentials_path()
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise CredentialError(
            f"Stored credentials at {path} could not be read ({e}). "
            "Run 'mcp-webexcalling setup' to recreate them, or delete the file."
        ) from e

    known = {f for f in Credentials.__dataclass_fields__}
    unknown = set(raw) - known
    if unknown:
        # Forward compatibility: a newer version may have written extra keys.
        logger.debug("Ignoring unknown credential fields: %s", sorted(unknown))
    return Credentials(**{k: v for k, v in raw.items() if k in known})


def save(creds: Credentials) -> Path:
    """Write credentials atomically with the tightest permissions available."""
    path = credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:  # pragma: no cover - best effort on odd filesystems
            logger.debug("Could not tighten permissions on %s", path.parent)

    payload = json.dumps(asdict(creds), indent=2, sort_keys=True)

    # Write to a temp file in the same directory (so os.replace is atomic),
    # created 0600 from the outset rather than chmod'ed after the fact.
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".credentials-")
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp_name)
        raise
    return path


def delete() -> bool:
    """Remove stored credentials. Returns True if a file was removed."""
    path = credentials_path()
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------------- #
# Cross-process locking
# ---------------------------------------------------------------------- #
@contextmanager
def refresh_lock(timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[bool]:
    """Hold an inter-process lock while refreshing the token.

    Several MCP clients each spawn their own server process against one
    shared store. Without this, two processes can refresh concurrently and
    the loser persists a refresh token Webex has already rotated away,
    stranding every client. Yields True when the lock was acquired and False
    when the wait timed out (the caller should re-read the store — another
    process has almost certainly just refreshed).
    """
    lock_path = config_dir() / LOCK_FILENAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    fd = None

    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            break
        except FileExistsError:
            # Break a lock left behind by a process that died mid-refresh.
            try:
                age = time.time() - lock_path.stat().st_mtime
            except FileNotFoundError:
                continue
            if age > LOCK_STALE_SECONDS:
                logger.warning("Breaking stale credential lock (%.0fs old)", age)
                with suppress(OSError):
                    lock_path.unlink()
                continue
            if time.monotonic() >= deadline:
                yield False
                return
            time.sleep(0.1)

    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        fd = None
        yield True
    finally:
        if fd is not None:  # pragma: no cover - only on write failure
            os.close(fd)
        with suppress(OSError):
            lock_path.unlink()
