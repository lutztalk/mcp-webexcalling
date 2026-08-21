"""Shared test fixtures.

The most important thing here is isolation: nothing in the suite may read or
write a real user's credential store. Every test runs with
``WEBEX_CONFIG_DIR`` pointed at a temporary directory, and
``test_credential_store_is_isolated`` asserts that the real one is never
resolved.
"""

import pytest

from mcp_webexcalling import config, credentials


@pytest.fixture(autouse=True)
def isolated_config_dir(tmp_path, monkeypatch):
    """Point the credential store at a per-test temporary directory."""
    store_dir = tmp_path / "config"
    store_dir.mkdir()
    monkeypatch.setenv("WEBEX_CONFIG_DIR", str(store_dir))
    # A stray token in the developer's own environment would otherwise
    # override the store and change what these tests exercise.
    monkeypatch.delenv("WEBEX_ACCESS_TOKEN", raising=False)
    config.reset_settings_cache()
    yield store_dir
    config.reset_settings_cache()


@pytest.fixture
def stored_credentials(isolated_config_dir):
    """Write a refreshable credential set and return it."""

    def _store(**overrides):
        creds = credentials.Credentials(
            mode=credentials.MODE_OAUTH,
            access_token=overrides.pop("access_token", "stored-access"),
            refresh_token=overrides.pop("refresh_token", "stored-refresh"),
            client_id=overrides.pop("client_id", "client-id"),
            client_secret=overrides.pop("client_secret", "client-secret"),
            **overrides,
        )
        credentials.save(creds)
        return creds

    return _store
