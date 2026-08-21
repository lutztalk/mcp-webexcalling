"""Credential store: isolation, permissions, atomicity, locking."""

import json
import os
import time
from pathlib import Path

import pytest

from mcp_webexcalling import credentials as c


def test_config_dir_honours_explicit_override(isolated_config_dir):
    assert c.config_dir() == isolated_config_dir


def test_config_dir_falls_back_to_xdg(monkeypatch, tmp_path):
    monkeypatch.delenv("WEBEX_CONFIG_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert c.config_dir() == tmp_path / c.APP_DIR_NAME


def test_the_real_user_config_dir_is_never_used_in_tests():
    """Guard against a regression that would touch a developer's own store."""
    assert os.environ.get("WEBEX_CONFIG_DIR"), "conftest must isolate the store"
    assert str(Path.home() / ".config" / c.APP_DIR_NAME) not in str(c.config_dir())


def test_roundtrip_preserves_every_field():
    creds = c.Credentials(
        mode=c.MODE_OAUTH,
        access_token="access",
        refresh_token="refresh",
        client_id="cid",
        client_secret="secret",
        scopes="a b",
        org_id="org",
        expires_at=time.time() + 1000,
    )
    c.save(creds)
    loaded = c.load()
    assert loaded.access_token == "access"
    assert loaded.refresh_token == "refresh"
    assert loaded.client_secret == "secret"
    assert loaded.scopes == "a b"
    assert loaded.org_id == "org"


def test_load_returns_none_when_nothing_stored():
    assert c.load() is None


def test_corrupt_store_raises_actionable_error():
    path = c.credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(c.CredentialError) as exc:
        c.load()
    assert "setup" in str(exc.value)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_file_is_never_world_readable():
    c.save(c.Credentials(mode=c.MODE_TRIAL, access_token="tok"))
    mode = os.stat(c.credentials_path()).st_mode & 0o777
    assert mode == 0o600, f"expected 0600, got {oct(mode)}"


def test_unknown_fields_from_a_newer_version_are_ignored():
    path = c.credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"mode": "trial", "access_token": "t", "future_field": 1}),
        encoding="utf-8",
    )
    assert c.load().access_token == "t"


def test_delete_reports_whether_anything_was_removed():
    assert c.delete() is False
    c.save(c.Credentials(mode=c.MODE_TRIAL, access_token="tok"))
    assert c.delete() is True
    assert c.load() is None


def test_needs_refresh_only_when_refreshable_and_expiring():
    pasted = c.Credentials(mode=c.MODE_TRIAL, access_token="t", expires_at=time.time())
    assert pasted.can_refresh is False
    assert pasted.needs_refresh() is False

    fresh = c.Credentials(
        mode=c.MODE_OAUTH, access_token="t", refresh_token="r",
        client_id="i", client_secret="s", expires_at=time.time() + 86400,
    )
    assert fresh.can_refresh is True
    assert fresh.needs_refresh() is False

    stale = c.Credentials(
        mode=c.MODE_OAUTH, access_token="t", refresh_token="r",
        client_id="i", client_secret="s", expires_at=time.time() + 60,
    )
    assert stale.needs_refresh() is True


def test_redacted_never_exposes_secret_material():
    creds = c.Credentials(
        mode=c.MODE_OAUTH, access_token="super-secret", refresh_token="also-secret",
        client_id="cid", client_secret="shh",
    )
    blob = json.dumps(creds.redacted())
    assert "super-secret" not in blob
    assert "also-secret" not in blob
    assert "shh" not in blob
    assert "cid" in blob  # the client ID is not a secret and aids diagnosis


def test_refresh_lock_is_exclusive_then_released():
    with c.refresh_lock() as first:
        assert first is True
        with c.refresh_lock(timeout=0.2) as second:
            assert second is False, "a second holder must not get the lock"
    # Released afterwards.
    with c.refresh_lock(timeout=0.2) as third:
        assert third is True


def test_stale_lock_is_broken():
    lock = c.config_dir() / c.LOCK_FILENAME
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("999999", encoding="utf-8")
    old = time.time() - (c.LOCK_STALE_SECONDS + 60)
    os.utime(lock, (old, old))
    with c.refresh_lock(timeout=1.0) as acquired:
        assert acquired is True
