"""The four capture messages, as the tray speaks them (the Texzel server's protocol).

The server's pydantic models are the source of truth and its fixtures (tests/fixtures/capture) are what the tests here run against. These small classes read
and write the same JSON: whole numbers and strings only, no unknown field, canonical text (keys sorted, no spaces), so a message goes out byte for byte as the
fixture holds it. `ValueError` says what is wrong in plain words."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from ..protocol import VERSION, canonical

INPUT_KINDS = ("mic", "system", "tab")
SOURCE_KINDS = ("tray", "phone", "browser")
ROLES = ("you", "others")
TRACK_STATES = ("capturing", "stopped", "refused", "failed", "unavailable")
SOURCE_STATES = ("capturing", "stopped", "refused", "failed")
ACTIONS = ("start", "stop", "status")
_RECORDING_ID = re.compile(r"^[A-Za-z0-9_.-]+$")


def _only(d: object, allowed: set[str], what: str) -> dict:
    if not isinstance(d, dict):
        raise ValueError(f"{what} must be an object")
    extra = set(d) - allowed - {"protocol"}
    if extra:
        raise ValueError(f"{what} has a field that is not known: {sorted(extra)[0]}")
    if d.get("protocol", VERSION) != VERSION:
        raise ValueError(f"{what} has a protocol version this tray does not speak")
    return d


_MISSING = object()


def _text(d: dict, name: str, *, default=_MISSING, min_len: int = 0, max_len: int = 10_000, pattern: re.Pattern | None = None, choices: tuple | None = None) -> str:
    v = d.get(name, default)
    if v is _MISSING:
        raise ValueError(f"{name} is missing")
    if not isinstance(v, str) or not min_len <= len(v) <= max_len:
        raise ValueError(f"{name} must be text of {min_len} to {max_len} characters")
    if pattern is not None and not pattern.match(v):
        raise ValueError(f"{name} has characters that are not allowed")
    if choices is not None and v not in choices:
        raise ValueError(f"{name} must be one of {', '.join(choices)}")
    return v


def _int(d: dict, name: str, *, default=_MISSING, lo: int = 0, hi: int | None = None, nullable: bool = False) -> int | None:
    v = d.get(name, default)
    if v is _MISSING:
        raise ValueError(f"{name} is missing")
    if v is None and nullable:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < lo or (hi is not None and v > hi):
        raise ValueError(f"{name} must be a whole number from {lo}{'' if hi is None else f' to {hi}'}")
    return v


def _bool(d: dict, name: str) -> bool:
    v = d.get(name, _MISSING)
    if not isinstance(v, bool):
        raise ValueError(f"{name} must be true or false")
    return v


def _list(d: dict, name: str, max_len: int, default=_MISSING) -> list:
    v = d.get(name, default)
    if v is _MISSING:
        raise ValueError(f"{name} is missing")
    if not isinstance(v, list) or len(v) > max_len:
        raise ValueError(f"{name} must be a list of at most {max_len}")
    return v


class _Message:
    def to_json(self) -> dict:  # pragma: no cover - set by each class
        raise NotImplementedError

    def text(self) -> str:
        """The canonical text: what goes on the wire and what the fixtures hold."""
        return canonical(self.to_json())


@dataclass(frozen=True)
class CaptureInput:
    id: str
    kind: str
    label: str
    channels: int
    present: bool
    note: str = ""

    @staticmethod
    def of(d: dict) -> CaptureInput:
        d = _only(d, {"id", "kind", "label", "channels", "present", "note"}, "an input")
        return CaptureInput(_text(d, "id", min_len=1, max_len=64), _text(d, "kind", choices=INPUT_KINDS), _text(d, "label", min_len=1, max_len=80),
                            _int(d, "channels", lo=1, hi=2), _bool(d, "present"), _text(d, "note", default="", max_len=200))

    def to_json(self) -> dict:
        return {"id": self.id, "kind": self.kind, "label": self.label, "channels": self.channels, "present": self.present, "note": self.note}


@dataclass(frozen=True)
class CaptureInputs(_Message):
    relay_id: str
    source: str
    inputs: tuple[CaptureInput, ...]

    @staticmethod
    def of(d: dict) -> CaptureInputs:
        d = _only(d, {"relay_id", "source", "inputs"}, "capture_inputs")
        return CaptureInputs(_text(d, "relay_id", min_len=1, max_len=32), _text(d, "source", choices=SOURCE_KINDS),
                             tuple(CaptureInput.of(i) for i in _list(d, "inputs", 32)))

    def to_json(self) -> dict:
        return {"protocol": VERSION, "relay_id": self.relay_id, "source": self.source, "inputs": [i.to_json() for i in self.inputs]}


@dataclass(frozen=True)
class CaptureTrackSpec:
    track_id: str
    recording_id: str
    input_id: str
    kind: str
    role: str
    label: str

    @staticmethod
    def of(d: dict) -> CaptureTrackSpec:
        d = _only(d, {"track_id", "recording_id", "input_id", "kind", "role", "label"}, "a track")
        return CaptureTrackSpec(_text(d, "track_id", min_len=1, max_len=48), _text(d, "recording_id", min_len=1, max_len=64, pattern=_RECORDING_ID),
                                _text(d, "input_id", min_len=1, max_len=64), _text(d, "kind", choices=INPUT_KINDS), _text(d, "role", choices=ROLES),
                                _text(d, "label", min_len=1, max_len=80))

    def to_json(self) -> dict:
        return {"track_id": self.track_id, "recording_id": self.recording_id, "input_id": self.input_id, "kind": self.kind, "role": self.role, "label": self.label}


@dataclass(frozen=True)
class CaptureCommand(_Message):
    command_id: str
    action: str
    meeting_id: str
    source_id: str
    issued_at_ms: int
    tracks: tuple[CaptureTrackSpec, ...] = ()
    consent_text: str = ""
    max_s: int = 0
    rules_version: int = 0

    @staticmethod
    def of(d: dict) -> CaptureCommand:
        d = _only(d, {"command_id", "action", "meeting_id", "source_id", "issued_at_ms", "tracks", "consent_text", "max_s", "rules_version"}, "a command")
        return CaptureCommand(_text(d, "command_id", min_len=1, max_len=40), _text(d, "action", choices=ACTIONS), _text(d, "meeting_id", min_len=1, max_len=32),
                              _text(d, "source_id", min_len=1, max_len=40), _int(d, "issued_at_ms"),
                              tuple(CaptureTrackSpec.of(t) for t in _list(d, "tracks", 16, default=[])), _text(d, "consent_text", default="", max_len=600),
                              _int(d, "max_s", default=0, hi=86400), _int(d, "rules_version", default=0))

    def to_json(self) -> dict:
        return {"protocol": VERSION, "command_id": self.command_id, "action": self.action, "meeting_id": self.meeting_id, "source_id": self.source_id,
                "issued_at_ms": self.issued_at_ms, "tracks": [t.to_json() for t in self.tracks], "consent_text": self.consent_text, "max_s": self.max_s,
                "rules_version": self.rules_version}


@dataclass(frozen=True)
class CaptureTrackState:
    track_id: str
    state: str
    level_db: int | None = None
    pieces: int = 0
    fell_back_to: str = ""
    note: str = ""

    @staticmethod
    def of(d: dict) -> CaptureTrackState:
        d = _only(d, {"track_id", "state", "level_db", "pieces", "fell_back_to", "note"}, "a track state")
        return CaptureTrackState(_text(d, "track_id", min_len=1, max_len=48), _text(d, "state", choices=TRACK_STATES),
                                 _int(d, "level_db", default=None, lo=-120, hi=0, nullable=True), _int(d, "pieces", default=0),
                                 _text(d, "fell_back_to", default="", max_len=64), _text(d, "note", default="", max_len=200))

    def to_json(self) -> dict:
        return {"track_id": self.track_id, "state": self.state, "level_db": self.level_db, "pieces": self.pieces, "fell_back_to": self.fell_back_to, "note": self.note}


@dataclass(frozen=True)
class CaptureState(_Message):
    meeting_id: str
    source_id: str
    state: str
    at_ms: int
    tracks: tuple[CaptureTrackState, ...] = field(default_factory=tuple)
    note: str = ""

    @staticmethod
    def of(d: dict) -> CaptureState:
        d = _only(d, {"meeting_id", "source_id", "state", "at_ms", "tracks", "note"}, "a state")
        return CaptureState(_text(d, "meeting_id", min_len=1, max_len=32), _text(d, "source_id", min_len=1, max_len=40), _text(d, "state", choices=SOURCE_STATES),
                            _int(d, "at_ms"), tuple(CaptureTrackState.of(t) for t in _list(d, "tracks", 16)), _text(d, "note", default="", max_len=300))

    def to_json(self) -> dict:
        return {"protocol": VERSION, "meeting_id": self.meeting_id, "source_id": self.source_id, "state": self.state, "at_ms": self.at_ms,
                "tracks": [t.to_json() for t in self.tracks], "note": self.note}


@dataclass(frozen=True)
class CaptureHint(_Message):
    relay_id: str
    since_ms: int
    app: str = ""

    @staticmethod
    def of(d: dict) -> CaptureHint:
        d = _only(d, {"relay_id", "app", "since_ms"}, "a hint")
        return CaptureHint(_text(d, "relay_id", min_len=1, max_len=32), _int(d, "since_ms"), _text(d, "app", default="", max_len=80))

    def to_json(self) -> dict:
        return {"protocol": VERSION, "relay_id": self.relay_id, "app": self.app, "since_ms": self.since_ms}


KINDS: dict[str, type] = {"capture_inputs": CaptureInputs, "capture_command": CaptureCommand, "capture_state": CaptureState, "capture_hint": CaptureHint}


def parse(kind: str, text: str | bytes) -> _Message:
    """Read one message of the kind. Raises ValueError when it must be refused (the text is not JSON, a field is wrong, or one is not known)."""
    try:
        data = json.loads(text)
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("the message is not JSON") from e
    return KINDS[kind].of(data)
