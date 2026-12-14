"""The tray's own update: a check against the signed release list, a verified install next to the running one, and a way back.

The rules, in short. The tray never installs by itself: this module runs an install only when the owner asks. The release list is a TUF repository
(tufclient.py): the tray checks it against the root that ships in the package, over the mirrors in order, for the channel the owner chose. A new version
goes into its own virtual environment under `<root>/versions/`. The running install is not touched until the new one has passed the checks (the signed
length and hash of the wheel, the wheel's own metadata, and a hash locked list of its dependencies). The pointer `<root>/current` then moves to the new
environment, and the new version has to start in a health check (`texzel-tray check`). If it does not, the pointer moves back and the new environment is
deleted. The old environment stays as the previous version, for `texzel-tray update --rollback`. The contract is in docs/update-tray.md."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from tuf.api.metadata import Metadata, Root

from . import brand, machine, tufclient
from .store import write_atomic
from .tufclient import Compat, FeedError, Release
from .versions import is_newer, parse_version, same_version  # noqa: F401  the version helpers live in versions.py; callers and tests still reach them here

ROOT_FILE = Path(__file__).with_name("update_root.json")  # the Texzel update root, version 1 (key ceremony 2026-12-11)
KEY_ENV = "TEXZEL_TRAY_UPDATE_KEY"  # a path to a root.json, or its text: for tests and for owners who run their own release repository
CHECK_TIMEOUT_S = 5.0
DOWNLOAD_TIMEOUT_S = 30.0
CHECK_EVERY_S = 24 * 3600
MAX_WHEEL_BYTES = tufclient.MAX_WHEEL_BYTES
WHEEL_RE = tufclient.WHEEL_RE
LOCK_NAME = "texzel_tray/requirements.lock"  # the hash locked dependency list, built into the wheel (RELEASING.md)

# Exit codes of `texzel-tray update`
EXIT_OK, EXIT_REFUSED, EXIT_NOT_CONFIRMED, EXIT_ROLLED_BACK, EXIT_NO_CHECK, EXIT_AVAILABLE = 0, 1, 2, 3, 4, 10


def installed_version() -> str:
    return machine._installed_version()


# ---------------------------------------------------------------- the check


class UpdateRefused(Exception):
    """A reason in plain words. The old install is as it was."""


@dataclass
class CheckResult:
    status: str  # available | current | error | off
    installed: str
    release: Release | None = None
    reason: str = ""

    def to_dict(self) -> dict:
        return {"status": self.status, "installed": self.installed, "release": asdict(self.release) if self.release else None, "reason": self.reason}


def load_trusted_root(source: str | bytes | Path | None = None) -> bytes:
    """The root.json that starts all trust: the file in the package, or `source` (a path, the text, or the bytes) from the environment or a test."""
    if source is None:
        source = os.environ.get(KEY_ENV) or ROOT_FILE
    try:
        if isinstance(source, Path) or (isinstance(source, str) and len(source) < 400 and Path(source).is_file()):
            data = Path(source).read_bytes()
        else:
            data = source if isinstance(source, bytes) else source.encode()
        if not isinstance(Metadata.from_bytes(data).signed, Root):
            raise ValueError("not a root")
        return data
    except Exception:  # noqa: BLE001  a missing file, bad text, or python-tuf's own error for a file that is not metadata: all the same answer
        raise UpdateRefused("This tray has no trusted root file, so it cannot check an update. The tray installed nothing.") from None


def fetch_check(mirrors: tuple[str, ...] | list[str] | str, installed: str, *, root: bytes, cache: Path, channel: str = "stable", compat: Compat | None = None,
                timeout: float = CHECK_TIMEOUT_S) -> CheckResult:
    """One look at the signed list. It never raises: any error is a result with a reason."""
    mirrors = [mirrors] if isinstance(mirrors, str) else [m for m in mirrors if m]
    if not mirrors:
        return CheckResult("off", installed, reason="Update checks are off. No update server is set.")
    try:
        release, held = tufclient.look(mirrors, root, cache, channel, compat or Compat(), timeout)
    except FeedError as e:
        return CheckResult("error", installed, reason=e.reason)
    if release is not None and is_newer(release.version, installed):
        return CheckResult("available", installed, release)
    return CheckResult("current", installed, reason=held)


# ---------------------------------------------------------------- the checks on a file


def wheel_metadata_version(path: Path) -> str:
    """The version the wheel says it holds, from its METADATA file."""
    try:
        with zipfile.ZipFile(path) as z:
            name = next(n for n in z.namelist() if re.fullmatch(r"[^/]+\.dist-info/METADATA", n))
            text = z.read(name).decode()
    except (OSError, zipfile.BadZipFile, StopIteration, UnicodeDecodeError):
        raise UpdateRefused("The file is not a valid wheel. The tray installed nothing.") from None
    fields = dict(re.findall(r"^(Name|Version): (.+)$", text, re.M))
    if fields.get("Name", "").lower().replace("-", "_") != "texzel_tray":
        raise UpdateRefused(f"The file is not a {brand.get().tray_name} wheel. The tray installed nothing.")
    return fields.get("Version", "")


def wheel_lock(path: Path) -> str:
    """The hash locked list of dependencies built into the wheel. The wheel is signed, so the list is too."""
    try:
        with zipfile.ZipFile(path) as z:
            return z.read(LOCK_NAME).decode()
    except (OSError, zipfile.BadZipFile, KeyError, UnicodeDecodeError):
        raise UpdateRefused("The release has no locked list of dependencies. The tray installed nothing.") from None


def lock_requirements(text: str) -> bool:
    """True when the list names at least one package. A list with only comments is a release with no dependencies."""
    return any(line.strip() and not line.lstrip().startswith("#") for line in text.splitlines())


def verify_wheel(release: Release, wheel: Path, installed: str) -> str:
    """The checks on a wheel that arrived (its length and hash are already checked against the signed list). Returns its lock text. Raises UpdateRefused."""
    if wheel.stat().st_size > MAX_WHEEL_BYTES:
        raise UpdateRefused("The file is too large. The tray installed nothing.")
    inside = wheel_metadata_version(wheel)
    if not same_version(inside, release.version):
        raise UpdateRefused(f"The file says it is version {inside or 'unknown'}, but the release says version {release.version}. The tray installed nothing.")
    lock = wheel_lock(wheel)
    if not is_newer(release.version, installed):
        raise UpdateRefused(f"Version {release.version} is not newer than the version you have ({installed}). The tray installed nothing.")
    return lock


# ---------------------------------------------------------------- state


STATE_FILE = "update.json"


def load_state(home: Path) -> dict:
    try:
        data = json.loads((home / STATE_FILE).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(home: Path, state: dict) -> None:
    write_atomic(home / STATE_FILE, json.dumps(state, sort_keys=True, indent=1).encode())


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def default_root(home: Path) -> Path:
    """The install root. An install that this module made lives in `<root>/versions/<name>`, so it finds its own root. Any other install uses `<home>/app`."""
    prefix = Path(sys.prefix).resolve()
    return prefix.parent.parent if prefix.parent.name == "versions" else Path(home) / "app"


@dataclass
class UpdateResult:
    status: str  # updated | refused | failed | rolled_back | current | restored
    reason: str = ""
    version: str = ""  # the version that is active now
    target: str = ""  # the version the owner asked for
    previous: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def exit_code(self) -> int:
        return {"updated": EXIT_OK, "current": EXIT_OK, "restored": EXIT_OK, "rolled_back": EXIT_ROLLED_BACK}.get(self.status, EXIT_REFUSED)


@dataclass
class Updater:
    home: Path
    mirrors: tuple[str, ...] | list[str] | str = ()  # the update servers, in the order to try them. Empty means no update check at all
    root: Path | None = None  # the install root: versions/ and the `current` pointer. Default: <home>/app
    installed: str = field(default_factory=installed_version)
    trusted_root: str | bytes | Path | None = None  # the root.json that starts trust. Default: the environment variable, else the file in the package
    channel: str = "stable"  # stable, or beta (which also takes stable)
    compat: Compat = field(default_factory=Compat)  # what this install knows of its server, for the `requires` of a release
    clock: Callable[[], float] = time.time
    check_timeout: float = CHECK_TIMEOUT_S
    download_timeout: float = DOWNLOAD_TIMEOUT_S
    health_timeout: float = 30.0
    say: Callable[[str], None] = lambda _msg: None

    def __post_init__(self) -> None:
        self.home = Path(self.home)
        self.root = Path(self.root) if self.root else default_root(self.home)
        self.mirrors = [self.mirrors] if isinstance(self.mirrors, str) else [m for m in self.mirrors if m]

    @property
    def tuf_cache(self) -> Path:
        """The signed metadata the last check kept. The next check refuses a list that is older than this one."""
        return self.home / "cache" / "tuf"

    # ---- the check
    def check(self, force: bool = False) -> CheckResult:
        """The cached answer when the last good check is under a day old and `force` is off. No network call then."""
        if not self.mirrors:
            return CheckResult("off", self.installed, reason="Update checks are off. No update server is set.")
        st = load_state(self.home)
        if not force and st.get("checked_at") and self.clock() - st["checked_at"] < CHECK_EVERY_S and "latest" in st:
            latest = st["latest"]
            if latest and is_newer(latest.get("version", ""), self.installed):
                return CheckResult("available", self.installed, Release.from_dict(latest))
            return CheckResult("current", self.installed)
        try:
            root = load_trusted_root(self.trusted_root)
        except UpdateRefused as e:
            return CheckResult("error", self.installed, reason=str(e).removesuffix(" The tray installed nothing."))
        res = fetch_check(self.mirrors, self.installed, root=root, cache=self.tuf_cache, channel=self.channel, compat=self.compat, timeout=self.check_timeout)
        st = load_state(self.home)
        if res.status == "error":
            st["error"] = res.reason
        else:
            st.update(checked_at=self.clock(), error="", latest=asdict(res.release) if res.release else None)
        save_state(self.home, st)
        return res

    # ---- the update
    def apply(self) -> UpdateResult:
        res = self.check(force=True)
        if res.status != "available" or res.release is None:
            return UpdateResult("current" if res.status == "current" else "failed", res.reason or "You have the newest version.", self.installed)
        lock = self.home / "update.lock"
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
        except FileExistsError:
            return UpdateResult("refused", "Another update is running. Wait for it to end.", self.installed, res.release.version)
        try:
            return self._apply(res.release)
        finally:
            lock.unlink(missing_ok=True)

    def _run(self, cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME")}
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env, cwd=str(self.root), check=False)

    def _current_path(self) -> Path:
        link = self.root / "current"
        return Path(os.path.realpath(link)) if link.is_symlink() else Path(sys.prefix)

    def _point(self, target: Path) -> None:
        tmp = self.root / ".current.new"
        tmp.unlink(missing_ok=True)
        os.symlink(target, tmp)
        os.replace(tmp, self.root / "current")

    def _health(self, venv: Path, version: str) -> str:
        """An empty string when the install starts, else the reason in plain words."""
        cmd = [str(venv_python(venv)), "-m", "texzel_tray.cli", "--home", str(self.home), "check", "--expect-version", version]
        try:
            p = self._run(cmd, self.health_timeout)
        except subprocess.TimeoutExpired:
            return f"It did not answer in {self.health_timeout:g} seconds."
        except OSError as e:
            return f"It could not be started ({e.strerror or e})."
        if p.returncode == 0:
            return ""
        lines = [x.strip() for x in (p.stderr or p.stdout).splitlines() if x.strip()]
        return f"It stopped with code {p.returncode}." + (f" It said: {lines[-1][:200]}" if lines else "")

    def _apply(self, rel: Release) -> UpdateResult:
        old = self.installed
        try:
            root = load_trusted_root(self.trusted_root)
            cache = self.home / "cache" / "update" / rel.version
            shutil.rmtree(cache, ignore_errors=True)
            self.say(f"Downloading version {rel.version}.")
            try:
                wheel = tufclient.download(self.mirrors, root, self.tuf_cache, rel, cache / rel.local_name, self.download_timeout)
            except FeedError as e:
                raise UpdateRefused(f"{e.reason} The tray installed nothing.") from None
            self.say("Checking the file against the signed list.")
            lock = verify_wheel(rel, wheel, old)
        except UpdateRefused as e:
            return UpdateResult("refused", str(e), old, rel.version)
        uv = shutil.which("uv")
        if not uv:
            return UpdateResult("failed", "The program uv was not found. Install uv, then try again. The tray installed nothing.", old, rel.version)
        versions = self.root / "versions"
        new = versions / f"{rel.version}-{int(self.clock())}"
        py = getattr(sys, "_base_executable", sys.executable)
        target = str(venv_python(new))
        steps = [[uv, "venv", "--python", py, str(new)]]
        if lock_requirements(lock):  # every dependency by hash: a swapped package on the index is refused. Then the signed wheel, with no dependency search of its own
            lock_file = wheel.with_name("requirements.lock")
            lock_file.write_text(lock)
            steps.append([uv, "pip", "install", "--python", target, "--require-hashes", "--no-deps", "-r", str(lock_file)])
        steps.append([uv, "pip", "install", "--python", target, "--no-deps", str(wheel)])
        self.say(f"Installing version {rel.version} next to version {old}.")
        try:
            versions.mkdir(parents=True, exist_ok=True)
            for cmd in steps:
                p = self._run(cmd, 900)
                if p.returncode != 0:
                    lines = [x.strip() for x in p.stderr.splitlines() if x.strip()]
                    said = next((x for x in lines if x.startswith("error")), lines[-1] if lines else "uv stopped")
                    raise UpdateRefused(f"The install did not work. uv said: {said[:200].rstrip('.')}. Your version {old} is as it was.")
        except (UpdateRefused, subprocess.TimeoutExpired, OSError) as e:
            shutil.rmtree(new, ignore_errors=True)
            return UpdateResult("failed", str(e) if isinstance(e, UpdateRefused) else f"The install did not finish. Your version {old} is as it was.", old, rel.version)
        before = self._current_path()
        self.say(f"Starting version {rel.version} to test it.")
        try:
            self._point(new)
        except OSError:
            shutil.rmtree(new, ignore_errors=True)
            return UpdateResult("failed", f"Could not switch to the new version. Your version {old} is as it was.", old, rel.version)
        why = self._health(self.root / "current", rel.version)
        if why:
            self._point(before)
            shutil.rmtree(new, ignore_errors=True)
            reason = f"Version {rel.version} did not start. {why} {brand.get().tray_name} went back to version {old}."
            st = load_state(self.home)
            st["last_result"] = {"status": "rolled_back", "reason": reason, "version": rel.version, "at": self.clock()}
            save_state(self.home, st)
            return UpdateResult("rolled_back", reason, old, rel.version, old)
        st = load_state(self.home)
        st["previous"] = {"version": old, "path": str(before), "at": self.clock()}
        st["current"] = {"version": rel.version, "path": str(new)}
        st["latest"] = None
        st["last_result"] = {"status": "updated", "reason": "", "version": rel.version, "at": self.clock()}
        save_state(self.home, st)
        for d in versions.iterdir():  # keep this one and the previous one, drop the rest
            if d != new and d.resolve() != before.resolve():
                shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(cache, ignore_errors=True)
        return UpdateResult("updated", f"Version {rel.version} is active. Restart the tray to use it.", rel.version, rel.version, old)

    # ---- the way back
    def rollback(self) -> UpdateResult:
        st = load_state(self.home)
        prev = st.get("previous") or {}
        path = Path(prev.get("path", ""))
        if not prev or not venv_python(path).exists():
            return UpdateResult("refused", "There is no earlier version to go back to.", self.installed)
        self.root.mkdir(parents=True, exist_ok=True)
        self.say(f"Starting version {prev['version']} to test it.")
        why = self._health(path, prev["version"])
        if why:
            return UpdateResult("refused", f"Version {prev['version']} did not start. {why} Nothing was changed.", self.installed, prev["version"])
        left = self._current_path()
        self._point(path)
        st["previous"] = {"version": self.installed, "path": str(left), "at": self.clock()}
        st["current"] = {"version": prev["version"], "path": str(path)}
        st["last_result"] = {"status": "restored", "reason": "", "version": prev["version"], "at": self.clock()}
        save_state(self.home, st)
        return UpdateResult("restored", f"Version {prev['version']} is active. Restart the tray to use it.", prev["version"], prev["version"], self.installed)


# ---------------------------------------------------------------- what the windows and the status show


def summary(home: Path, installed: str) -> dict:
    """The update fields of the status: read from the state file, no network."""
    st = load_state(home)
    latest = st.get("latest") or {}
    available = bool(latest) and is_newer(latest.get("version", ""), installed)
    last = st.get("last_result") or {}
    return {
        "update_available": available, "update_version": latest.get("version", "") if available else "", "update_url": latest.get("url", "") if available else "",
        "update_checked_at": st.get("checked_at"), "update_error": st.get("error", ""), "update_last": last, "update_previous": (st.get("previous") or {}).get("version", ""),
        "version": installed,
    }


# ---------------------------------------------------------------- the command


def cli_update(home: Path, mirrors: list[str] | tuple[str, ...] | str, check_only: bool, yes: bool, rollback: bool, as_json: bool, trusted_root=None, root: Path | None = None,
               installed: str | None = None, channel: str = "stable", compat: Compat | None = None) -> int:
    def say(msg: str) -> None:
        print(msg, file=sys.stderr if as_json else sys.stdout)

    def out(payload: dict, text: str, code: int) -> int:
        print(json.dumps({**payload, "exit_code": code}, indent=1) if as_json else text)
        return code

    kw = {"root": root} if root else {}
    if installed:
        kw["installed"] = installed
    u = Updater(home, mirrors, trusted_root=trusted_root, channel=channel, compat=compat or Compat(), say=say, **kw)
    if rollback:
        res = u.rollback()
        return out(res.to_dict(), res.reason, res.exit_code)
    res = u.check(force=True)
    if res.status in ("error", "off"):
        return out(res.to_dict(), res.reason, EXIT_NO_CHECK)
    if res.status == "current":
        return out(res.to_dict(), f"You have the newest version ({res.installed})." + (f" {res.reason}" if res.reason else ""), EXIT_OK)
    rel = res.release
    text = f"Version {rel.version} is ready. You have version {res.installed}."
    if check_only:
        return out(res.to_dict(), text + (f"\nRelease page: {rel.url}" if rel.url else ""), EXIT_AVAILABLE)
    if not yes:
        if as_json or not sys.stdin.isatty():
            return out({**res.to_dict(), "status": "not_confirmed"}, text + "\nAdd --yes to install it.", EXIT_NOT_CONFIRMED)
        if input(text + "\nInstall it now? Type y for yes: ").strip().lower() not in ("y", "yes"):
            return out({**res.to_dict(), "status": "not_confirmed"}, "The tray installed nothing.", EXIT_NOT_CONFIRMED)
    done = u.apply()
    return out(done.to_dict(), done.reason, done.exit_code)
