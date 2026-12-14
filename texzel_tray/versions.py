"""Version numbers: the order of two versions, the channel a version belongs to, and the tests of a `requires` field.

A version is `X.Y.Z`, or `X.Y.Z-beta.N` or `X.Y.Z-dev.N` (docs/update-tray.md). The same version as Python writes it (`X.Y.Zb1`, `X.Y.Z.dev1`) counts as the
same version. A beta comes before its release and a dev build before its beta."""

from __future__ import annotations

import operator
import re

_STAGES = {"dev": 0, "beta": 1}
_STRICT = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-(beta|dev)\.(\d+))?$")
_LOOSE = re.compile(r"^(\d+(?:\.\d+)*?)(?:[-.]?(beta|b|dev|rc|a)\.?(\d+))?$", re.I)


def parse_version(text: str) -> list[int]:
    """`v0.2.10` becomes [0, 2, 10]. A part with no leading digits ends the list."""
    out: list[int] = []
    for part in text.strip().lstrip("vV").split("."):
        m = re.match(r"\d+", part)
        if not m:
            break
        out.append(int(m.group()))
        if m.end() != len(part):
            break
    return out


def _trim(v: list[int]) -> list[int]:
    v = list(v)
    while v and v[-1] == 0:
        v.pop()
    return v


def order(text: str) -> tuple[list[int], int, int]:
    """A key that sorts versions: the numbers, then the stage (dev 0, beta 1, release 2), then the stage number."""
    clean = text.strip().lstrip("vV")
    m = _LOOSE.match(clean)
    if m:
        nums, stage, n = [int(x) for x in m.group(1).split(".")], (m.group(2) or "").lower(), int(m.group(3) or 0)
        rank = 2 if not stage else (0 if stage == "dev" else 1)
        return _trim(nums), rank, n
    return _trim(parse_version(clean)), 2, 0


def is_newer(candidate: str, installed: str) -> bool:
    return order(candidate) > order(installed)


def same_version(a: str, b: str) -> bool:
    return bool(parse_version(a)) and order(a) == order(b)


def channel_of(version: str) -> str | None:
    """`stable` for X.Y.Z, `beta` or `dev` for the suffixed forms, None when the text is not a Texzel version."""
    m = _STRICT.match(version)
    return None if not m else (m.group(4) or "stable")


def pep440(version: str) -> str:
    """The version as a wheel file name writes it: 0.3.0-beta.1 becomes 0.3.0b1."""
    m = _STRICT.match(version)
    if not m or not m.group(4):
        return version
    return f"{m.group(1)}.{m.group(2)}.{m.group(3)}" + ("b" if m.group(4) == "beta" else ".dev") + m.group(5)


_OPS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, ">": operator.gt, "<": operator.lt}


def satisfies(version: str, spec: str) -> bool:
    """`satisfies("1.3", ">=1.2")`. A spec with no operator means equal. An unreadable spec is not satisfied."""
    m = re.fullmatch(r"\s*(>=|<=|==|>|<)?\s*(\d+(?:\.\d+)*)\s*", spec)
    if not m or not parse_version(version):
        return False
    return _OPS[m.group(1) or "=="](_trim(parse_version(version)), _trim([int(x) for x in m.group(2).split(".")]))
