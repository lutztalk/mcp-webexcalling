"""Configuration management for MCP Webex Calling Server.

The access token is resolved with the following precedence (highest first):

1. Process environment variables (e.g. the ``env`` block in
   ``claude_desktop_config.json``, or ``export WEBEX_ACCESS_TOKEN=...``).
2. The credential store written by ``mcp-webexcalling setup`` — the only
   source that can refresh itself, so the server keeps working unattended.
3. A ``.env`` file: one in the current working directory, else one beside
   the package (which only exists for an editable clone install).

This mirrors the behaviour every other tool in the ecosystem expects and
matches what the README/SETUP docs describe. Environment variables win so
that secrets injected by a launcher (Claude Desktop, systemd, Docker, CI)
are always honoured.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def find_env_file() -> tuple[str, ...]:
    """Return candidate .env paths, lowest priority first.

    The package-relative path is the repo root for an editable clone install;
    for a wheel/uvx install it would point inside site-packages, which is why
    a ``.env`` in the current working directory is also honoured and takes
    priority. Neither is required — environment variables and the credential
    store are the supported routes for non-editable installs.
    """
    package_env = Path(__file__).resolve().parent.parent / ".env"
    cwd_env = Path.cwd() / ".env"
    return (str(package_env), str(cwd_env))


class Settings(BaseSettings):
    """Application settings loaded from environment variables and ``.env``.

    Field names map to upper-cased environment variables, e.g.
    ``webex_access_token`` -> ``WEBEX_ACCESS_TOKEN``.
    """

    # Authentication
    webex_access_token: str = Field(default="")
    webex_base_url: str = Field(default="https://webexapis.com/v1")

    # The analytics/reporting (CDR) APIs live on a different host.
    webex_analytics_base_url: str = Field(
        default="https://analytics.webexapis.com/v1"
    )

    # HTTP behaviour
    webex_request_timeout: float = Field(default=30.0)
    webex_max_retries: int = Field(default=3)
    webex_retry_backoff: float = Field(default=0.5)
    webex_max_connections: int = Field(default=20)

    # Logging: one of CRITICAL/ERROR/WARNING/INFO/DEBUG
    webex_log_level: str = Field(default="INFO")

    model_config = SettingsConfigDict(
        env_file=find_env_file(),  # later entries win
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


# Cache the resolved settings so we don't re-read the .env file repeatedly.
_cached_settings: Settings | None = None


def get_settings(require_token: bool = True) -> Settings:
    """Return application settings.

    Resolution order (handled natively by pydantic-settings):
        1. Environment variables
        2. ``.env`` file at the project root
        3. Field defaults

    Args:
        require_token: When True (the default) a clear ``ValueError`` is raised
            if no access token could be resolved. Set to False for callers that
            supply their own credentials and only want the other settings.

    Raises:
        ValueError: If ``require_token`` is True and no token is configured.
    """
    global _cached_settings  # noqa: PLW0603 — deliberate lazy singleton
    if _cached_settings is None:
        # Settings() never raises for a missing token now (the field has a
        # default of ""), so any error here is a genuine configuration problem.
        _cached_settings = Settings()

    settings = _cached_settings

    if require_token and not resolve_access_token(settings):
        raise ValueError(MISSING_TOKEN_MESSAGE)

    return settings


#: Shown whenever no credentials can be found. Points at the wizard rather
#: than at a .env path, which for a non-editable install would be a location
#: inside site-packages that the user should never write to.
MISSING_TOKEN_MESSAGE = (
    "No Webex credentials found. Run 'mcp-webexcalling setup' to sign in — it "
    "walks you through getting a token and stores it for you. Alternatively "
    "set WEBEX_ACCESS_TOKEN in your MCP client's env block (for Claude "
    "Desktop, the \"env\" section of claude_desktop_config.json)."
)


def resolve_access_token(settings: "Settings | None" = None) -> str:
    """Return the access token to use, following the documented precedence.

    Environment first (so a client's env block always wins and CI stays
    predictable), then the credential store, then a ``.env`` file.
    """
    return resolve_auth(settings).access_token


@dataclass
class ResolvedAuth:
    """Where the current credentials came from, and what they can do."""

    access_token: str
    source: str  # "env" | "store" | "dotenv" | "none"
    credentials: Any | None = None

    @property
    def can_refresh(self) -> bool:
        return bool(self.credentials is not None and self.credentials.can_refresh)


def resolve_auth(settings: "Settings | None" = None) -> ResolvedAuth:
    """Resolve credentials from env, then the credential store, then .env."""
    # Imported lazily: credentials.py must not import config at module scope.
    from mcp_webexcalling import credentials as cred_store

    env_token = os.environ.get("WEBEX_ACCESS_TOKEN", "").strip()
    if env_token:
        return ResolvedAuth(access_token=env_token, source="env")

    try:
        stored = cred_store.load()
    except cred_store.CredentialError:
        raise
    if stored is not None and stored.access_token:
        return ResolvedAuth(
            access_token=stored.access_token, source="store", credentials=stored
        )

    settings = settings or get_settings(require_token=False)
    if settings.webex_access_token:
        return ResolvedAuth(access_token=settings.webex_access_token, source="dotenv")

    return ResolvedAuth(access_token="", source="none")


def reset_settings_cache() -> None:
    """Clear the cached settings (useful for tests or config reloads)."""
    global _cached_settings  # noqa: PLW0603 — reset hook for tests
    _cached_settings = None
