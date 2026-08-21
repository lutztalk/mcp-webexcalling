#!/usr/bin/env python3
"""Build the Claude Desktop bundle (.mcpb) for this server.

A bundle is a zip of the server plus a manifest that Claude Desktop reads to
render an install dialog — so a non-developer installs by double-clicking
rather than editing JSON by hand.

Dependencies are vendored into ``server/lib`` with pip. Every runtime
dependency of this project is pure Python, so one build works on every
platform; if that ever stops being true, this script will need per-platform
builds and the release workflow will need a matrix.

Usage: python scripts/build_bundle.py [--output dist/mcp-webexcalling.mcpb]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MANIFEST = REPO / "bundle" / "manifest.json"
PACKAGE = REPO / "mcp_webexcalling"

# Claude Desktop launches the entry point as a file, so the bundle carries a
# tiny launcher rather than relying on `python -m`.
LAUNCHER = '''"""Bundle entry point: run the MCP server over stdio."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp_webexcalling.server import cli  # noqa: E402

if __name__ == "__main__":
    sys.exit(cli([]))
'''


def build(output: Path) -> Path:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    version = _package_version()
    if manifest["version"] != version:
        raise SystemExit(
            f"bundle/manifest.json says {manifest['version']} but the package "
            f"is {version}. Update the manifest so the two cannot drift."
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp) / "bundle"
        server_dir = staging / "server"
        server_dir.mkdir(parents=True)

        shutil.copytree(
            PACKAGE, server_dir / "mcp_webexcalling",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        (server_dir / "-m-entry.py").write_text(LAUNCHER, encoding="utf-8")
        shutil.copy2(MANIFEST, staging / "manifest.json")
        for extra in ("README.md", "LICENSE"):
            source = REPO / extra
            if source.exists():
                shutil.copy2(source, staging / extra)

        _vendor_dependencies(server_dir / "lib")

        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(staging.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(staging))

    return output


def _vendor_dependencies(target: Path) -> None:
    """Install runtime dependencies into the bundle."""
    target.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            sys.executable, "-m", "pip", "install",
            "--target", str(target),
            "--no-compile", "--quiet",
            "--disable-pip-version-check",
            *_runtime_requirements(),
        ],
        check=True,
    )
    # Keep *.dist-info: several dependencies read their own version through
    # importlib.metadata at import time and fail outright without it. Only
    # console scripts are safe to drop.
    shutil.rmtree(target / "bin", ignore_errors=True)


def _runtime_requirements() -> list[str]:
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover - Python 3.10
        import tomli as tomllib  # type: ignore[no-redef]

    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    return list(data["project"]["dependencies"])


def _package_version() -> str:
    text = (PACKAGE / "__init__.py").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("could not read __version__")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path,
        default=REPO / "dist" / "mcp-webexcalling.mcpb",
    )
    args = parser.parse_args()
    path = build(args.output)
    size_mb = path.stat().st_size / (1024 * 1024)
    print(f"wrote {path} ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
