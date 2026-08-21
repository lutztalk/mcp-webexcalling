"""Tests for configuration resolution (env vars + .env precedence)."""

import pytest

from mcp_webexcalling import config


@pytest.fixture(autouse=True)
def _clear_cache():
    config.reset_settings_cache()
    yield
    config.reset_settings_cache()


def test_token_from_environment(monkeypatch):
    monkeypatch.setenv("WEBEX_ACCESS_TOKEN", "env-token")
    settings = config.get_settings()
    assert settings.webex_access_token == "env-token"


def test_missing_token_raises_value_error(monkeypatch, tmp_path):
    monkeypatch.delenv("WEBEX_ACCESS_TOKEN", raising=False)
    # Point at an empty dir so no real .env is picked up.
    monkeypatch.setattr(config, "find_env_file", lambda: str(tmp_path / ".env"))
    config.Settings.model_config["env_file"] = str(tmp_path / ".env")
    with pytest.raises(ValueError):
        config.get_settings()


def test_require_token_false_does_not_raise(monkeypatch, tmp_path):
    monkeypatch.delenv("WEBEX_ACCESS_TOKEN", raising=False)
    config.Settings.model_config["env_file"] = str(tmp_path / ".env")
    settings = config.get_settings(require_token=False)
    assert settings.webex_access_token == ""


def test_http_setting_defaults(monkeypatch):
    monkeypatch.setenv("WEBEX_ACCESS_TOKEN", "env-token")
    settings = config.get_settings()
    assert settings.webex_request_timeout == 30.0
    assert settings.webex_max_retries == 3
    assert settings.webex_base_url.startswith("https://")


def test_http_settings_overridable(monkeypatch):
    monkeypatch.setenv("WEBEX_ACCESS_TOKEN", "env-token")
    monkeypatch.setenv("WEBEX_MAX_RETRIES", "7")
    monkeypatch.setenv("WEBEX_REQUEST_TIMEOUT", "12.5")
    settings = config.get_settings()
    assert settings.webex_max_retries == 7
    assert settings.webex_request_timeout == 12.5


def test_values_load_from_dotenv_file(monkeypatch, tmp_path):
    """A dotenv file supplies values when the env var is absent."""
    monkeypatch.delenv("WEBEX_ACCESS_TOKEN", raising=False)
    env_file = tmp_path / "dotenv-fixture.txt"  # dotenv format, fake values
    env_file.write_text(
        "WEBEX_ACCESS_TOKEN=file-token\nWEBEX_MAX_RETRIES=9\n"
    )
    settings = config.Settings(_env_file=str(env_file))
    assert settings.webex_access_token == "file-token"
    assert settings.webex_max_retries == 9


def test_environment_beats_dotenv_file(monkeypatch, tmp_path):
    """The documented precedence: process env vars beat the dotenv file."""
    env_file = tmp_path / "dotenv-fixture.txt"
    env_file.write_text("WEBEX_ACCESS_TOKEN=file-token\n")
    monkeypatch.setenv("WEBEX_ACCESS_TOKEN", "env-token")
    settings = config.Settings(_env_file=str(env_file))
    assert settings.webex_access_token == "env-token"


# ------------------------------------------------------------------ #
# Credential precedence: env > credential store > .env file
# ------------------------------------------------------------------ #
def test_environment_token_wins_over_the_credential_store(monkeypatch):
    from mcp_webexcalling import config, credentials

    credentials.save(
        credentials.Credentials(mode=credentials.MODE_TRIAL, access_token="stored")
    )
    monkeypatch.setenv("WEBEX_ACCESS_TOKEN", "from-env")
    config.reset_settings_cache()

    resolved = config.resolve_auth()
    assert resolved.source == "env"
    assert resolved.access_token == "from-env"


def test_credential_store_is_used_when_no_environment_token(monkeypatch):
    from mcp_webexcalling import config, credentials

    monkeypatch.delenv("WEBEX_ACCESS_TOKEN", raising=False)
    credentials.save(
        credentials.Credentials(
            mode=credentials.MODE_OAUTH, access_token="stored",
            refresh_token="r", client_id="i", client_secret="s",
        )
    )
    config.reset_settings_cache()

    resolved = config.resolve_auth()
    assert resolved.source == "store"
    assert resolved.access_token == "stored"
    assert resolved.can_refresh is True


def test_no_credentials_anywhere_reports_none(monkeypatch):
    from mcp_webexcalling import config

    monkeypatch.delenv("WEBEX_ACCESS_TOKEN", raising=False)
    config.reset_settings_cache()
    assert config.resolve_auth().source == "none"


def test_missing_token_message_points_at_setup_not_a_dotenv_path(monkeypatch):
    """A uvx user has no writable .env location; the old message misled them."""
    from mcp_webexcalling import config

    monkeypatch.delenv("WEBEX_ACCESS_TOKEN", raising=False)
    config.reset_settings_cache()
    with pytest.raises(ValueError) as exc:
        config.get_settings(require_token=True)
    message = str(exc.value)
    assert "mcp-webexcalling setup" in message
    assert "site-packages" not in message
