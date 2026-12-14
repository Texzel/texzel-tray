"""The capture protocol (WP-R1, docs/capture.md): how the server asks a capture source (the tray, the phone, the browser) to record a meeting.

The server owns the meeting. A source only records when a command tells it to. The messages follow the rules of `models.py`: whole numbers and strings only,
canonical JSON, and an unknown field is refused. They live apart from the wearable messages, so the firmware fixtures stay as they are.

* `capture_inputs`: what a source can record now. It is sent when the source connects and again when a device is plugged in or removed.
* `capture_command`: sent on the command stream (`GET /api/v1/capture/stream`). `start` names the tracks to record, `stop` ends them, `status` asks for a state.
* `capture_state`: what a source answers, and what it sends every few seconds while it records (with the level of each track).
* `capture_hint`: a source says an app other than Texzel opened a mic. The server decides what to do with it.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter

from .models import VERSION, Model

InputKind = Literal["mic", "system", "tab"]
SourceKind = Literal["tray", "phone", "browser"]
Role = Literal["you", "others"]
TrackState = Literal["capturing", "stopped", "refused", "failed", "unavailable"]
SourceState = Literal["capturing", "stopped", "refused", "failed"]
Action = Literal["start", "stop", "status"]


class CaptureInput(Model):
    id: str = Field(min_length=1, max_length=64, description="Stable on that source: 'mic:default', 'mic:usb-1', 'system', 'tab'")
    kind: InputKind = Field(title="Type")
    label: str = Field(min_length=1, max_length=80, description="What the owner reads in the picker: 'Built-in microphone', 'Computer sound'")
    channels: int = Field(ge=1, le=2, description="Channels the input has. A track is always one channel (the server mixes stereo down)")
    present: bool = Field(description="False for an input that was there and is gone (unplugged)")
    note: str = Field(default="", max_length=200, description="Plain words that the picker shows under the input, for example why it is off")


class CaptureInputs(Model):
    protocol: Literal[1] = VERSION
    relay_id: str = Field(min_length=1, max_length=32)
    source: SourceKind
    inputs: list[CaptureInput] = Field(max_length=32)


class CaptureTrackSpec(Model):
    track_id: str = Field(min_length=1, max_length=48)
    recording_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$", description="The source uploads this track as this recording, piece by piece")
    input_id: str = Field(min_length=1, max_length=64)
    kind: InputKind = Field(title="Type")
    role: Role = Field(description="you: the owner's own microphone. others: everything else")
    label: str = Field(min_length=1, max_length=80)


class CaptureCommand(Model):
    protocol: Literal[1] = VERSION
    command_id: str = Field(min_length=1, max_length=40)
    action: Action
    meeting_id: str = Field(min_length=1, max_length=32)
    source_id: str = Field(min_length=1, max_length=40)
    issued_at_ms: int = Field(ge=0, description="Epoch ms on the server. A source drops a start older than 60 s")
    tracks: list[CaptureTrackSpec] = Field(default=[], max_length=16, description="For start: the inputs to record. Empty for stop and status")
    consent_text: str = Field(default="", max_length=600, description="For start: the reminder the source shows to the person at the device")
    max_s: int = Field(default=0, ge=0, le=86400, description="For start: the source stops by itself after this long. 0 means the server stops it")
    rules_version: int = Field(default=0, ge=0, description="For start: the meeting rules the meeting was made with")


class CaptureTrackState(Model):
    track_id: str = Field(min_length=1, max_length=48)
    state: TrackState
    level_db: int | None = Field(default=None, ge=-120, le=0)
    pieces: int = Field(default=0, ge=0, description="Upload pieces sent so far")
    fell_back_to: str = Field(default="", max_length=64, description="The input id the source used instead, when it could not use the one asked for")
    note: str = Field(default="", max_length=200, description="Plain words for the owner: 'Android does not let apps record call audio. Using the microphone.'")


class CaptureState(Model):
    protocol: Literal[1] = VERSION
    meeting_id: str = Field(min_length=1, max_length=32)
    source_id: str = Field(min_length=1, max_length=40)
    state: SourceState
    at_ms: int = Field(ge=0)
    tracks: list[CaptureTrackState] = Field(max_length=16)
    note: str = Field(default="", max_length=300)


class CaptureHint(Model):
    protocol: Literal[1] = VERSION
    relay_id: str = Field(min_length=1, max_length=32)
    app: str = Field(default="", max_length=80, description="The name of the app that opened the mic. Only data: the server never needs a list of meeting apps")
    since_ms: int = Field(ge=0, description="Epoch ms on the source when the mic stream opened")


KINDS: dict[str, type[BaseModel] | TypeAdapter] = {
    "capture_inputs": CaptureInputs,
    "capture_command": CaptureCommand,
    "capture_state": CaptureState,
    "capture_hint": CaptureHint,
}


def validate(kind: str, data: dict | str | bytes):
    target = KINDS[kind]
    text = data if isinstance(data, (str, bytes)) else json.dumps(data)
    return target.model_validate_json(text)


def json_schema(kind: str) -> dict:
    schema = KINDS[kind].model_json_schema(by_alias=True)
    schema["$id"] = f"https://texzel.local/protocol/v{VERSION}/{kind}.json"
    return schema
