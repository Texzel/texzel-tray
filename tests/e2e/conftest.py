"""The end to end fixtures: a throwaway texzel-server in its own process (the server's Python, a folder under the test's base temp), and the owner's token.

The Texzel server is not public yet. These tests are skipped when no checkout of it is found (`TEXZEL_SERVER_DIR`, or a folder `texzel` next to this repository)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).parent


def server_dir() -> Path:
    """The checkout of the server that the end to end tests run as a throwaway process. Only `pytest -m e2e` reads it; the unit tests never do."""
    return Path(os.environ.get("TEXZEL_SERVER_DIR", str(HERE.parents[2] / "texzel")))


CAPTURE_SERVER = server_dir()
CAPTURE_PYTHON = Path(os.environ.get("TEXZEL_CAPTURE_SERVER_PYTHON", str(server_dir() / ".venv" / "bin" / "python")))


@pytest.fixture
def live_capture(tmp_path, monkeypatch):
    """A throwaway server that has the capture routes: a checkout with `texzel_server/routes_capture.py` (`TEXZEL_CAPTURE_SERVER_DIR`) run with a Python that
    has the server's packages (`TEXZEL_CAPTURE_SERVER_PYTHON`). The test skips when either is missing."""
    if not (CAPTURE_SERVER / "texzel_server" / "routes_capture.py").exists() or not CAPTURE_PYTHON.exists():
        pytest.skip("no server checkout with the capture routes (set TEXZEL_CAPTURE_SERVER_DIR and TEXZEL_CAPTURE_SERVER_PYTHON)")
    monkeypatch.setenv("TEXZEL_ALLOW_LOOPBACK_HTTP", "1")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(CAPTURE_SERVER), str(CAPTURE_SERVER / "tests")])}  # the server's tests/ holds its helpers (make_cfg, netguard)
    env.pop("TEXZEL_CONFIG", None)
    proc = subprocess.Popen([str(CAPTURE_PYTHON), str(HERE / "server_main.py"), str(tmp_path / "server")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=str(CAPTURE_SERVER))
    line = proc.stdout.readline()
    if not line:
        proc.kill()
        pytest.fail("the throwaway server did not start: " + proc.stderr.read()[-2000:])
    info = json.loads(line)
    yield info["url"], info["token"]
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("TEXZEL_ALLOW_LOOPBACK_HTTP", "1")  # the throwaway server speaks plain http on 127.0.0.1
    server = server_dir()
    if not server.exists():
        pytest.skip("the Texzel server is not public yet: no checkout found (set TEXZEL_SERVER_DIR)")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(server), str(server / "tests")])}  # the server's tests/ holds its helpers (make_cfg, netguard)
    env.pop("TEXZEL_CONFIG", None)
    proc = subprocess.Popen(
        ["uv", "run", "--directory", str(server), "python", str(HERE / "server_main.py"), str(tmp_path / "server")],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=str(server),
    )
    line = proc.stdout.readline()
    if not line:
        proc.kill()
        pytest.fail("the throwaway server did not start: " + proc.stderr.read()[-2000:])
    info = json.loads(line)
    yield info["url"], info["token"]
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
