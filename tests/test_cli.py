"""Command-line surface of the console script.

The critical invariant: no arguments means "run the MCP server", because
that is how every MCP client launches it. Everything else is for humans.
"""

import pytest

from mcp_webexcalling import __version__
from mcp_webexcalling.server import cli


def test_version_flag_prints_the_package_version(capsys):
    assert cli(["--version"]) == 0
    assert __version__ in capsys.readouterr().out


def test_help_lists_every_command(capsys):
    assert cli(["--help"]) == 0
    out = capsys.readouterr().out
    for command in ("setup", "doctor", "logout", "print-config"):
        assert command in out


def test_unknown_argument_exits_two_with_guidance(capsys):
    """A stale client config or an old blog post must not hang the server."""
    assert cli(["bogus-command"]) == 2
    err = capsys.readouterr().err
    assert "unknown argument" in err
    assert "bogus-command" in err
    assert "Usage:" in err


def test_wizard_errors_are_reported_without_a_traceback(capsys, monkeypatch):
    from mcp_webexcalling import wizard

    def boom(**kwargs):
        raise wizard.WizardError("something needs your attention")

    monkeypatch.setattr(wizard, "cmd_doctor", boom)
    assert cli(["doctor"]) == 1
    assert "something needs your attention" in capsys.readouterr().err


def test_interrupting_setup_reports_that_nothing_was_saved(capsys, monkeypatch):
    from mcp_webexcalling import wizard

    def interrupt(**kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(wizard, "cmd_setup", interrupt)
    assert cli(["setup"]) == 130
    assert "Nothing was saved" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv,expected",
    [
        (["setup", "--trial"], {"mode": "trial", "no_browser": False}),
        (["setup", "--oauth"], {"mode": "oauth", "no_browser": False}),
        (["setup", "--no-browser"], {"mode": None, "no_browser": True}),
    ],
)
def test_setup_flags_are_passed_through(monkeypatch, argv, expected):
    from mcp_webexcalling import wizard

    seen = {}

    def capture(*, no_browser=False, mode=None):
        seen.update({"no_browser": no_browser, "mode": mode})
        return 0

    monkeypatch.setattr(wizard, "cmd_setup", capture)
    assert cli(argv) == 0
    assert seen == expected
