"""The real update path, headless: version A is installed with `uv` into a temp install root and updates itself from a local stub update server (a real signed
TUF repository) to version B (a real wheel of this tree, built here). The tests read the active version afterwards, and prove the rollback when B does not start.
They need `uv` and its cache (the dependencies install from the cache, no network)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from texzel_tray import update
from texzel_tray.update import Updater, venv_python
from tests.support.tufsite import TufSite

pytestmark = pytest.mark.skipif(not __import__("shutil").which("uv"), reason="uv is not installed")

CRASH = {"cli.py": ("from . import brand, pairing\n", 'from . import brand, pairing\nraise RuntimeError("boom at start")\n')}
EXIT_ONE = {"healthcheck.py": ("found: list[str] = []", 'found: list[str] = ["this build refuses to start"]')}
HANG = {"healthcheck.py": ("found: list[str] = []", "import time\n    time.sleep(120)\n    found: list[str] = []")}


@pytest.fixture
def site(tmp_path):
    s = TufSite(tmp_path / "site")
    yield s
    s.close()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("UV_OFFLINE", "1")


class Install:
    """Version A in a temp install root: `<root>/versions/0.1.0` and the pointer `<root>/current`."""

    def __init__(self, tmp_path, wheel_a, site):
        self.root, self.home, self.site = tmp_path / "root", tmp_path / "home", site
        self.dir = self.root / "versions" / "0.1.0"
        self.dir.parent.mkdir(parents=True)
        py = getattr(sys, "_base_executable", sys.executable)
        for cmd in (["uv", "venv", "--python", py, str(self.dir)], ["uv", "pip", "install", "--python", str(venv_python(self.dir)), str(wheel_a)]):
            p = subprocess.run(cmd, capture_output=True, text=True)
            assert p.returncode == 0, p.stderr
        os.symlink(self.dir, self.root / "current")

    def tray(self, *args: str, venv=None) -> subprocess.CompletedProcess:
        env = {**os.environ, update.KEY_ENV: str(self.site.root_file)}
        py = venv_python(venv or self.root / "current")
        return subprocess.run([str(py), "-m", "texzel_tray.cli", "--home", str(self.home), *args], capture_output=True, text=True, env=env, cwd=str(self.root), timeout=600)

    def active(self) -> str:
        out = self.tray("--version")
        assert out.returncode == 0, out.stderr
        return out.stdout.strip()

    def installed_versions(self) -> list[str]:
        return sorted(p.name.split("-")[0] for p in (self.root / "versions").iterdir())

    def update(self, *extra: str, mirror: str | None = None) -> tuple[int, dict]:
        out = self.tray("update", "--yes", "--json", "--mirror", mirror or self.site.url, *extra)
        return out.returncode, json.loads(out.stdout)

    def updater(self, **kw) -> Updater:
        return Updater(self.home, [self.site.url], root=self.root, installed="0.1.0", trusted_root=self.site.root_file, **kw)


@pytest.fixture
def a(tmp_path, wheel_for, site):
    return Install(tmp_path, wheel_for("0.1.0"), site)


def test_a_headless_upgrade_installs_b_next_to_a_and_keeps_a(a, site, wheel_for):
    assert a.active() == "texzel-tray 0.1.0"
    site.release(wheel_for("0.2.0"), "0.2.0")
    code, res = a.update()
    assert code == 0 and res["status"] == "updated" and res["version"] == "0.2.0" and res["previous"] == "0.1.0", res
    assert res["reason"] == "Version 0.2.0 is active. Restart the tray to use it."
    assert a.active() == "texzel-tray 0.2.0"  # the pointer runs B now
    assert os.path.realpath(a.root / "current") != str(a.dir)
    assert a.dir.is_dir() and a.tray("--version", venv=a.dir).stdout.strip() == "texzel-tray 0.1.0"  # A is kept
    state = update.load_state(a.home)
    assert state["previous"]["version"] == "0.1.0" and state["previous"]["path"] == str(a.dir) and state["current"]["version"] == "0.2.0" and state["last_result"]["status"] == "updated"
    assert a.installed_versions() == ["0.1.0", "0.2.0"]
    # the status of the new version says it is up to date
    code, res = a.update("--check")
    assert code == 0 and res["status"] == "current"


def test_the_upgrade_goes_on_when_the_first_mirror_is_down(a, site, wheel_for, tmp_path):
    dead = TufSite(tmp_path / "dead")
    dead.down = True
    try:
        site.release(wheel_for("0.2.0"), "0.2.0")
        out = a.tray("update", "--yes", "--json", "--mirror", dead.url, "--mirror", site.url)
        res = json.loads(out.stdout)
        assert out.returncode == 0 and res["status"] == "updated" and dead.hits, res
    finally:
        dead.close()


def test_the_manual_rollback_goes_back_to_a_and_forward_again(a, site, wheel_for):
    site.release(wheel_for("0.2.0"), "0.2.0")
    assert a.update()[0] == 0
    out = a.tray("update", "--rollback", "--json")
    res = json.loads(out.stdout)
    assert out.returncode == 0 and res["status"] == "restored" and res["version"] == "0.1.0", res
    assert a.active() == "texzel-tray 0.1.0" and update.load_state(a.home)["previous"]["version"] == "0.2.0"
    out = a.tray("update", "--rollback", "--json")  # and back again
    assert json.loads(out.stdout)["version"] == "0.2.0" and a.active() == "texzel-tray 0.2.0"


def test_a_new_version_that_crashes_is_rolled_back(a, site, wheel_for):
    site.release(wheel_for("0.2.0", "crash", CRASH), "0.2.0")
    code, res = a.update()
    assert code == update.EXIT_ROLLED_BACK and res["status"] == "rolled_back" and res["version"] == "0.1.0" and res["target"] == "0.2.0", res
    assert res["reason"].startswith("Version 0.2.0 did not start. It stopped with code 1.") and "boom at start" in res["reason"]
    assert res["reason"].endswith("Texzel tray went back to version 0.1.0.")
    assert a.active() == "texzel-tray 0.1.0" and os.path.realpath(a.root / "current") == str(a.dir)
    assert a.installed_versions() == ["0.1.0"]  # the new environment is gone
    state = update.load_state(a.home)
    assert state["last_result"]["status"] == "rolled_back" and "previous" not in state
    assert update.summary(a.home, "0.1.0")["update_last"]["reason"] == res["reason"]


def test_a_new_version_whose_health_check_fails_is_rolled_back(a, site, wheel_for):
    site.release(wheel_for("0.2.0", "exit1", EXIT_ONE), "0.2.0")
    code, res = a.update()
    assert code == update.EXIT_ROLLED_BACK and "this build refuses to start" in res["reason"], res
    assert a.active() == "texzel-tray 0.1.0" and a.installed_versions() == ["0.1.0"]


def test_a_new_version_that_hangs_is_rolled_back_after_the_timeout(a, site, wheel_for):
    site.release(wheel_for("0.2.0", "hang", HANG), "0.2.0")
    res = a.updater(health_timeout=4).apply()
    assert res.status == "rolled_back" and "did not answer in 4 seconds" in res.reason, res
    assert a.active() == "texzel-tray 0.1.0" and a.installed_versions() == ["0.1.0"]


def test_a_forged_file_and_a_list_of_other_keys_leave_a_untouched_through_the_command(a, site, wheel_for, tmp_path):
    wheel = wheel_for("0.2.0")
    path = site.release(wheel, "0.2.0")
    folder, _, name = path.rpartition("/")
    hashed = next((site.repo.targets_dir / folder).glob(f"*.{name}")).relative_to(site.repo.targets_dir).as_posix()
    site.replace["/targets/" + hashed] = wheel.read_bytes() + b"x"
    code, res = a.update()
    assert code == 1 and res["status"] == "refused" and "does not match the signed list" in res["reason"]
    other = TufSite(tmp_path / "other")  # a server that signs with keys this tray does not trust
    try:
        other.release(wheel, "0.2.0")
        code, res = a.update(mirror=other.url)
        assert code == update.EXIT_NO_CHECK and "not signed by the keys this tray trusts" in res["reason"]  # a list that cannot be trusted is no check at all
    finally:
        other.close()
    assert a.active() == "texzel-tray 0.1.0" and a.installed_versions() == ["0.1.0"] and os.path.realpath(a.root / "current") == str(a.dir)
    assert not (a.home / "update.lock").exists()


def test_a_dependency_without_a_hash_is_refused_and_leaves_nothing_behind(a, site, wheel_for):
    site.release(wheel_for("0.2.0", "unhashed", lock="httpx==0.28.1\n"), "0.2.0")  # the list names a package with no --hash
    res = a.updater().apply()
    assert res.status == "failed" and res.reason.startswith("The install did not work. uv said:") and res.reason.endswith("Your version 0.1.0 is as it was."), res
    assert a.active() == "texzel-tray 0.1.0" and a.installed_versions() == ["0.1.0"] and os.path.realpath(a.root / "current") == str(a.dir)


def test_an_install_that_fails_removes_its_environment(a, site, wheel_for, monkeypatch, tmp_path):
    site.release(wheel_for("0.2.0"), "0.2.0")
    real_uv = __import__("shutil").which("uv")
    fake = tmp_path / "fakebin" / "uv"
    fake.parent.mkdir()
    # uv works for `venv` and stops for `pip install`, as it does when a dependency cannot be fetched
    fake.write_text(f'#!/bin/sh\nif [ "$1" = "pip" ]; then echo "error: simulated failure to fetch a dependency" >&2; exit 1; fi\nexec {real_uv} "$@"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    res = a.updater().apply()
    assert res.status == "failed" and "simulated failure to fetch a dependency" in res.reason and res.reason.endswith("Your version 0.1.0 is as it was.")
    assert a.active() == "texzel-tray 0.1.0" and a.installed_versions() == ["0.1.0"] and os.path.realpath(a.root / "current") == str(a.dir)
