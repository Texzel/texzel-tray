"""The Texzel custom fields of a target and the rules that go with them."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

PARTS = ("fw", "app", "tray", "server", "ms", "lib")
CHANNELS = ("stable", "beta", "dev")
BOARD_PARTS = ("fw",)
NAME_PARTS = ("lib",)

_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-(beta|dev)\.(\d+))?$")
_PLAIN = re.compile(r"^\d+\.\d+\.\d+$")
_COMMIT = re.compile(r"^[0-9a-f]{7,64}$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class InvalidTarget(ValueError):
    """A target's fields break a rule."""


@dataclass(frozen=True)
class TargetSpec:
    part: str
    version: str
    channel: str
    commit: str
    released: str = field(default_factory=lambda: date.today().isoformat())
    board: str | None = None
    name: str | None = None
    security: bool = False
    floor: str | None = None
    requires: dict[str, Any] = field(default_factory=dict)
    notes: str | None = None

    def validate(self) -> None:
        if self.part not in PARTS:
            raise InvalidTarget(f"part must be one of {', '.join(PARTS)}, not {self.part!r}")
        if self.channel not in CHANNELS:
            raise InvalidTarget(f"channel must be one of {', '.join(CHANNELS)}, not {self.channel!r}")
        match = _SEMVER.match(self.version)
        if not match:
            raise InvalidTarget(f"version {self.version!r} is not X.Y.Z, X.Y.Z-beta.N or X.Y.Z-dev.N")
        suffix = match.group(4) or "stable"
        if suffix != self.channel:
            raise InvalidTarget(f"version {self.version} does not fit channel {self.channel}: stable has no suffix, beta needs -beta.N, dev needs -dev.N")
        if self.part in BOARD_PARTS and not (self.board and _SLUG.match(self.board)):
            raise InvalidTarget("a fw target needs a board, for example cv1")
        if self.part not in BOARD_PARTS and self.board:
            raise InvalidTarget("only a fw target has a board")
        if self.part in NAME_PARTS and not (self.name and _SLUG.match(self.name)):
            raise InvalidTarget("a lib target needs a name, for example proto")
        if self.part not in NAME_PARTS and self.name:
            raise InvalidTarget("only a lib target has a name")
        if not _COMMIT.match(self.commit):
            raise InvalidTarget("commit must be the git commit of the tag, in lower case hex")
        try:
            date.fromisoformat(self.released)
        except ValueError as exc:
            raise InvalidTarget(f"released must be a date like 2026-12-20: {exc}") from exc
        if self.security and not self.floor:
            raise InvalidTarget("a security release needs a floor, the lowest version a recorder may keep")
        if self.floor is not None and not _PLAIN.match(self.floor):
            raise InvalidTarget(f"floor {self.floor!r} must be X.Y.Z")
        if "proto" in self.requires and (type(self.requires["proto"]) is not int or self.requires["proto"] < 1):
            raise InvalidTarget("requires.proto must be a whole number from 1")
        for key in ("server_api", "relay_app"):
            if key in self.requires and not isinstance(self.requires[key], str):
                raise InvalidTarget(f"requires.{key} must be text such as '>=1.2'")

    @property
    def directory(self) -> str:
        if self.part == "fw":
            return f"fw/{self.board}/{self.channel}"
        if self.part == "lib":
            return f"lib/{self.name}"
        return f"{self.part}/{self.channel}"

    def check_path(self, path: str) -> None:
        """A target path must sit in the folder of its part and name its own version."""
        folder, _, filename = path.rpartition("/")
        if folder != self.directory:
            raise InvalidTarget(f"path {path!r} must be in {self.directory}/")
        if not filename or self.version not in filename:
            raise InvalidTarget(f"the file name {filename!r} must contain the version {self.version}")

    def to_custom(self) -> dict[str, Any]:
        self.validate()
        body: dict[str, Any] = {"part": self.part}
        if self.board:
            body["board"] = self.board
        if self.name:
            body["name"] = self.name
        body.update({"version": self.version, "channel": self.channel, "released": self.released, "security": self.security})
        if self.floor:
            body["floor"] = self.floor
        body["requires"] = dict(self.requires)
        body["commit"] = self.commit
        if self.notes:
            body["notes"] = self.notes
        return {"texzel": body}


def parse_requires(pairs: list[str]) -> dict[str, Any]:
    """Turn `proto=1` and `server_api=>=1.2` into a dict. `proto` is a number."""
    out: dict[str, Any] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key or not value:
            raise InvalidTarget(f"requires {pair!r} must look like key=value")
        out[key] = int(value) if key == "proto" and value.isdigit() else value
    return out
