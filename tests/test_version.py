"""The tray version has one source: `version` in pyproject.toml. The command line, the pairing label and the health check all read it."""

from __future__ import annotations

import tomllib
from pathlib import Path

from texzel_tray import __version__, cli, machine

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def test_every_surface_reads_the_version_in_pyproject():
    declared = tomllib.loads(PYPROJECT.read_text())["project"]["version"]
    assert declared == "0.1.0"
    assert machine.APP_VERSION == declared
    assert __version__ == declared


def test_the_command_line_reports_the_version(capsys):
    try:
        cli.main(["--version"])
    except SystemExit as e:
        assert e.code == 0
    assert machine.APP_VERSION in capsys.readouterr().out
