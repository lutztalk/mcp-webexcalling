"""The Claude Desktop bundle manifest.

Building the bundle downloads dependencies, so these tests check the
manifest statically. The drift check is the important one: a version that
disagrees with the package ships an installer claiming to be something it
is not.
"""

import json
from pathlib import Path

import pytest

from mcp_webexcalling import __version__

REPO = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO / "bundle" / "manifest.json"


@pytest.fixture(scope="module")
def manifest():
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def test_manifest_version_matches_the_package(manifest):
    """Release-blocking: the bundle and the package must agree."""
    assert manifest["version"] == __version__, (
        "bundle/manifest.json is out of step with mcp_webexcalling.__version__ — "
        "bump both, or the release workflow will refuse to build"
    )


def test_manifest_declares_the_python_floor_we_actually_support(manifest):
    runtimes = manifest["compatibility"]["runtimes"]
    assert runtimes["python"].startswith(">=3.10")


def test_token_field_is_optional_so_it_cannot_shadow_a_stored_signin(manifest):
    """A required token field would inject an env var that always wins.

    Environment variables outrank the credential store by design, so a
    mandatory field here would let a stale 12-hour token permanently mask a
    working self-renewing sign-in — an authentication failure with no
    visible cause.
    """
    field = manifest["user_config"]["webex_access_token"]
    assert field["required"] is False
    assert field["sensitive"] is True
    assert "setup" in field["description"], (
        "the field must point users at the sign-in that renews itself"
    )


def test_manifest_has_the_metadata_the_install_dialog_shows(manifest):
    for key in ("name", "display_name", "description", "author", "license"):
        assert manifest.get(key), f"manifest is missing {key}"
    assert manifest["manifest_version"]


def test_build_script_exists_and_is_referenced_by_the_release_workflow():
    script = REPO / "scripts" / "build_bundle.py"
    assert script.exists()
    workflow = (REPO / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    assert "scripts/build_bundle.py" in workflow
