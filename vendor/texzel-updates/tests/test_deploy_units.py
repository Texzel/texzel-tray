"""The systemd files in deploy/ say what the README says: a daily refresh, the passphrase as a credential."""

import configparser
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def read(name: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read(DEPLOY / name, encoding="utf-8")
    return parser


def test_the_timer_runs_daily_and_catches_up():
    timer = read("texzel-updates-refresh.timer")
    assert timer["Timer"]["OnCalendar"] == "daily"
    assert timer["Timer"]["Persistent"] == "true"
    assert timer["Install"]["WantedBy"] == "timers.target"


def test_the_service_refreshes_with_a_credential_not_an_environment_passphrase():
    text = (DEPLOY / "texzel-updates-refresh.service").read_text()
    service = read("texzel-updates-refresh.service")["Service"]
    assert service["Type"] == "oneshot"
    assert " refresh --key " in service["ExecStart"] and service["ExecStart"].endswith("online.key.age")
    assert service["LoadCredential"].startswith("online-passphrase:")
    assert "TEXZEL_UPDATES_PASSPHRASE_FILE=%d/online-passphrase" in text
    assert "TEXZEL_UPDATES_PASSPHRASE=" not in text  # the passphrase itself is never in the unit


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="systemd-analyze is not installed")
def test_systemd_accepts_the_files(tmp_path):
    for name in ("texzel-updates-refresh.service", "texzel-updates-refresh.timer"):
        shutil.copy(DEPLOY / name, tmp_path / name)
    out = subprocess.run(["systemd-analyze", "--user", "verify", str(tmp_path / "texzel-updates-refresh.timer")], capture_output=True, text=True)
    # The service names a binary that is not installed here. Any other complaint is a real fault.
    problems = [line for line in out.stderr.splitlines() if line.strip() and "texzel-release" not in line and "Executable" not in line]
    assert not problems, "\n".join(problems)
