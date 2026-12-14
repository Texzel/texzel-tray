"""What the signed Texzel release list says about a firmware image ("Verify on the relay: new first, the TUF target"). A port of
the phone's `firmware_target.dart`. It runs before the owner manifest check of `firmware_gate.py`.

The list is the one the tray already checks for its own updates (`tufclient.py`): the signatures, thresholds, expiry and hashes are python-tuf's. This module reads the
verified entries only. A firmware target is `fw/<board>/<channel>/texzel-fw-<version>.bin`, and `custom.texzel` says the same board, channel and version, as the release tool
writes it (`texzel_updates/custom.py`)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

from tuf.api.metadata import Metadata, TargetFile

from .firmware_gate import FirmwareFailure
from .tufclient import FeedError, over_mirrors, tuf_client
from .versions import channel_of, same_version

RELEASE = "release"  # the signed list names this image, for this board
UNLISTED = "unlisted"  # the list does not name it (the owner uploaded it, or no list could be read): the owner manifest is then the only publisher check


def _read(path: str, info: TargetFile) -> tuple[str, str, str] | None:
    """`(board, version, channel)` of a firmware target whose path, name and custom fields are in order, else None: it is not a release."""
    parts = path.split("/")
    body = (info.custom or {}).get("texzel")
    if len(parts) != 4 or parts[0] != "fw" or not isinstance(body, dict) or body.get("part") != "fw":
        return None
    board, channel, version = parts[1], parts[2], body.get("version")
    if not isinstance(version, str) or body.get("board") != board or body.get("channel") != channel or channel_of(version) != channel:
        return None
    if parts[3] != f"texzel-fw-{version}.bin":
        return None
    return board, version, channel


def releases(targets: dict[str, TargetFile]) -> dict[str, tuple[str, str, str]]:
    """The firmware targets, by path, that pass the rules on path, name and custom fields."""
    out = {}
    for path, info in targets.items():
        r = _read(path, info)
        if r is not None:
            out[path] = r
    return out


def check(targets: dict[str, TargetFile], image: bytes, board: str, version: str | None = None) -> str:
    """Raises FirmwareFailure when the signed list contradicts this image. Returns RELEASE when the list names the image for `board`, and UNLISTED when it does not name it.

    The list is asked about the bytes in hand. The image is refused when
    * the list names these bytes, and not for the recorder's `board` (or the entry is not in order, or its version is not `version`); or
    * the list has a release of this board and `version` whose hash is not these bytes (a different file under a released version number).

    `version` is the version the server lists for the assignment, or None."""
    digest = hashlib.sha256(image).hexdigest()
    named = [(p, t) for p, t in targets.items() if t.hashes.get("sha256") == digest and t.length == len(image) and ((t.custom or {}).get("texzel") or {}).get("part") == "fw"]
    if named:
        first: str | None = None
        for path, info in named:
            r = _read(path, info)
            if r is None:
                problem = "The signed release list has an entry for this image that is not in order"
            elif r[0] != board:
                problem = f"The signed release list says this image is for the board {r[0]}, and this recorder is the board {board}"
            elif version is not None and r[1] != version:
                problem = "The version of the server is not the version in the signed release list"
            else:
                return RELEASE
            first = first or problem
        raise FirmwareFailure(first or "")
    if version is not None and any(b == board and same_version(v, version) for b, v, _c in releases(targets).values()):
        raise FirmwareFailure("The image is not the one in the signed release list for this version")
    return UNLISTED


def listed_targets(mirrors: list[str], root: bytes, cache: Path, timeout: float = 15.0) -> dict[str, TargetFile] | None:
    """The targets of the signed release list from the first mirror that answers, after python-tuf's checks. None when no mirror gives a list that can be trusted (down, expired,
    rolled back, not signed by the shipped root): the owner manifest then decides alone, as it does for an image the list does not name. Blocking: run it in a thread."""

    def attempt(mirror: str) -> dict[str, TargetFile]:
        client = tuf_client(mirror, root, cache, timeout)
        client.refresh()
        return Metadata.from_file(str(cache / "metadata" / "targets.json")).signed.targets

    try:
        return over_mirrors(mirrors, attempt)
    except FeedError:
        return None


FirmwareTargets = Callable[[], dict[str, TargetFile] | None]
