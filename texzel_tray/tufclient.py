"""The tray's side of the signed release list (docs/update-tray.md).

The release list is a TUF repository: four signed roles, written by `texzel-release` (the texzel-updates tool). This module is its client. It uses
`tuf.ngclient`, the reference client of python-tuf, for every signature, version, expiry and hash check, and adds what the tray needs on top:

* the trusted root is a file that ships in the package (`update_root.json`), never something read from a mirror;
* the mirrors are tried in order, and the next one is tried when one is down, stale or wrong (every mirror is checked the same way, so order is only speed);
* one folder of metadata is kept between checks, so a list that goes back to an older version is refused;
* a target is a release of the tray only if its custom fields say so: part `tray`, a channel the owner chose, a version of that channel, and a `requires`
  that this install can meet.

Why python-tuf and not the helpers of texzel-updates: those helpers check a whole repository for the release tool (they download every target, take one
location, and know nothing of mirrors, channels or time limits). The tray needs the first half of that and none of the second. texzel-updates is in this
repository only as a vendored copy for the tests (vendor/texzel-updates/VENDOR.toml), which build real signed repositories with the real tool."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import httpx
from tuf.api.exceptions import (
    BadVersionNumberError,
    DownloadError,
    DownloadHTTPError,
    DownloadLengthMismatchError,
    ExpiredMetadataError,
    LengthOrHashMismatchError,
    RepositoryError,
    SlowRetrievalError,
    UnsignedMetadataError,
)
from tuf.api.metadata import Metadata, TargetFile
from tuf.ngclient import FetcherInterface
from tuf.ngclient import Updater as TufUpdater

from .versions import channel_of, order, pep440, same_version, satisfies

MAX_WHEEL_BYTES = 200 * 1024 * 1024
CHANNELS = ("stable", "beta")
WHEEL_NAME = "texzel_tray-{}-py3-none-any.whl"
WHEEL_RE = re.compile(r"^texzel_tray-(?P<version>.+)-py3-none-any\.whl$")  # the version may be written 0.3.0-beta.1 in a target and 0.3.0b1 in a wheel
T = TypeVar("T")


@dataclass
class Release:
    """One release of the tray in the signed list."""

    version: str
    url: str  # the release notes page (the target's `notes` field)
    wheel_name: str
    target_path: str  # `tray/<channel>/<file name>`
    channel: str = "stable"
    released: str = ""
    security: bool = False
    requires: dict[str, Any] = field(default_factory=dict)

    @property
    def local_name(self) -> str:
        """The file name for the download: a wheel name that pip and uv accept (0.3.0b1, not 0.3.0-beta.1)."""
        return WHEEL_NAME.format(pep440(self.version))

    @classmethod
    def from_dict(cls, data: dict) -> "Release":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass(frozen=True)
class Compat:
    """What this install knows of its server. `None` means not known, and then that part of `requires` is not tested."""

    server_api: str | None = None
    protos: tuple[int, ...] | None = None

    def problem(self, requires: dict[str, Any]) -> str:
        """An empty string when a release with these `requires` fits, else why it does not."""
        proto = requires.get("proto")
        if proto is not None and self.protos is not None and proto not in self.protos:
            return f"it speaks wire protocol {proto}, which your server does not"
        spec = requires.get("server_api")
        if spec is not None and self.server_api is not None and not satisfies(self.server_api, str(spec)):
            return f"it needs server API {spec}, and your server has {self.server_api}"
        return ""


class FeedError(Exception):
    """No mirror gave an answer that can be trusted. `reason` is plain words. `rank` is how serious: 0 unreachable, 1 unreadable, 2 a refusal of the signed list."""

    def __init__(self, reason: str, rank: int = 0):
        super().__init__(reason)
        self.reason, self.rank = reason, rank


# ---------------------------------------------------------------- fetching


class HttpFetcher(FetcherInterface):
    """The fetcher of the tray: httpx, a time limit on every request, and redirects."""

    def __init__(self, timeout: float):
        self.timeout = timeout

    def _fetch(self, url: str) -> Iterator[bytes]:
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=True) as c, c.stream("GET", url) as r:
                if r.status_code >= 400:
                    raise DownloadHTTPError(f"{url} answered {r.status_code}", r.status_code)
                yield from r.iter_bytes()
        except httpx.TimeoutException as exc:
            raise SlowRetrievalError(f"{url} did not answer in time") from exc
        except httpx.HTTPError as exc:
            raise DownloadError(f"{url}: {exc}") from exc


def _explain(exc: Exception) -> FeedError:
    if isinstance(exc, ExpiredMetadataError):
        return FeedError("The signed update list has run out of time, so it may be old. The tray offers nothing until a fresh list is published.", 2)
    if isinstance(exc, BadVersionNumberError):
        return FeedError("The signed update list went back to an older version. The tray offers nothing from it.", 2)
    if isinstance(exc, (LengthOrHashMismatchError, DownloadLengthMismatchError)):
        return FeedError("The file does not match the signed list. The file may be damaged or changed.", 2)
    if isinstance(exc, UnsignedMetadataError):
        return FeedError("The update list is not signed by the keys this tray trusts.", 2)
    if isinstance(exc, RepositoryError):
        return FeedError("The update list is not valid, so the tray does not use it.", 2)
    if isinstance(exc, SlowRetrievalError):
        return FeedError("The update server did not answer in time.", 0)
    if isinstance(exc, DownloadHTTPError):
        return FeedError("The update server does not have what the tray asked for." if exc.status_code == 404 else "The update server answered with an error.", 0)
    if isinstance(exc, DownloadError):
        return FeedError("Could not reach the update server.", 0)
    return FeedError("The update server sent an answer that this tray cannot read.", 1)


def over_mirrors(mirrors: tuple[str, ...] | list[str], attempt: Callable[[str], T]) -> T:
    """Run `attempt(mirror)` on each mirror in order. The first that works wins. When none does, the most serious reason is raised."""
    worst: FeedError | None = None
    for mirror in mirrors:
        try:
            return attempt(mirror.rstrip("/"))
        except FeedError as exc:
            err = exc
        except Exception as exc:  # noqa: BLE001  every fault of one mirror is that mirror's: the next one may be fine
            err = _explain(exc)
        if worst is None or err.rank > worst.rank:
            worst = err
    raise worst or FeedError("Update checks are off. No mirror is set.", 0)


def tuf_client(mirror: str, root: bytes, cache: Path, timeout: float) -> TufUpdater:
    """A client for one mirror. The shipped root is the start of trust every time. The metadata folder in `cache` is kept, for the rollback check."""
    metadata = cache / "metadata"
    metadata.mkdir(parents=True, exist_ok=True)
    return TufUpdater(
        metadata_dir=str(metadata), metadata_base_url=f"{mirror}/metadata/", target_dir=str(cache / "targets"), target_base_url=f"{mirror}/targets/",
        fetcher=HttpFetcher(timeout), bootstrap=root,
    )


# ---------------------------------------------------------------- reading the list


def releases_in(targets: dict[str, TargetFile], channel: str) -> list[Release]:
    """Every tray release of the allowed channels, whose custom fields are in order. A target that is not a tray wheel is passed over."""
    allowed = {"stable"} if channel != "beta" else {"stable", "beta"}
    found: list[Release] = []
    for path, info in targets.items():
        folder, _, name = path.rpartition("/")
        body, wheel = (info.custom or {}).get("texzel"), WHEEL_RE.match(name)
        if not isinstance(body, dict) or body.get("part") != "tray" or not wheel:
            continue
        version, folder_channel = str(body.get("version", "")), folder.removeprefix("tray/")
        if folder != f"tray/{folder_channel}" or folder_channel not in allowed or body.get("channel") != folder_channel or channel_of(version) != folder_channel:
            continue
        if not same_version(wheel.group("version"), version):
            continue
        requires = body.get("requires")
        found.append(Release(version, str(body.get("notes") or ""), name, path, folder_channel, str(body.get("released") or ""), body.get("security") is True,
                             requires if isinstance(requires, dict) else {}))
    return found


def best_release(targets: dict[str, TargetFile], channel: str, compat: Compat) -> tuple[Release | None, str]:
    """The newest release that fits this install, and (when a newer one was held back) the reason."""
    fits, held = [], ""
    for rel in sorted(releases_in(targets, channel), key=lambda r: order(r.version), reverse=True):
        why = compat.problem(rel.requires)
        if why:
            held = held or f"Version {rel.version} is not offered yet: {why}."
        else:
            fits.append(rel)
    return (fits[0] if fits else None), held


def look(mirrors: tuple[str, ...] | list[str], root: bytes, cache: Path, channel: str, compat: Compat, timeout: float) -> tuple[Release | None, str]:
    """Refresh the signed list from the first mirror that answers, and return the newest release that fits (the caller compares it with the install)."""

    def attempt(mirror: str) -> tuple[Release | None, str]:
        client = tuf_client(mirror, root, cache, timeout)
        client.refresh()
        listed = Metadata.from_file(str(cache / "metadata" / "targets.json")).signed.targets
        release, held = best_release(listed, channel, compat)
        if release is not None and client.get_targetinfo(release.target_path) is None:
            raise FeedError("The signed list is not consistent.", 2)
        return release, held

    return over_mirrors(mirrors, attempt)


def download(mirrors: tuple[str, ...] | list[str], root: bytes, cache: Path, release: Release, dest: Path, timeout: float) -> Path:
    """Download the wheel of `release` from the first mirror that has it. The signed length and hash are checked on the way."""

    def attempt(mirror: str) -> Path:
        client = tuf_client(mirror, root, cache, timeout)
        client.refresh()
        info = client.get_targetinfo(release.target_path)
        if info is None or ((info.custom or {}).get("texzel") or {}).get("version") != release.version:
            raise FeedError("The release is no longer in the signed list.", 2)
        if info.length > MAX_WHEEL_BYTES:
            raise FeedError("The file is too large.", 2)
        dest.parent.mkdir(parents=True, exist_ok=True)
        client.download_target(info, filepath=str(dest))
        return dest

    return over_mirrors(mirrors, attempt)


