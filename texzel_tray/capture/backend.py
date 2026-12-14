"""The seam between the capture logic and a sound system. The logic (recorder, inputs, hints) never talks to PipeWire or Windows directly: it asks a
`Backend`. Linux is `linux.PipewireBackend` (pactl and pw-record). Windows is `windows.WindowsBackend` (PyAudioWPatch, UNVERIFIED). Tests give it fakes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from .messages import CaptureInput

RATE = 16000  # every track is 16 kHz mono signed 16 bit little endian PCM, 20 ms = 320 samples = 640 bytes
FRAME_BYTES = 640


class CaptureUnavailable(Exception):
    """The sound system cannot give this input. The message is in plain words and goes to the owner."""


@dataclass(frozen=True)
class Resolved:
    """What one track will really record."""

    input_id: str  # the input that is used (the asked one, or the one it fell back to)
    target: str | None  # the node or device name to record; None means the system default
    sink: bool = False  # True: record what plays on `target` (system sound)
    fell_back_to: str = ""
    note: str = ""


@dataclass(frozen=True)
class MicStream:
    """An app that records from a real microphone now (one pactl `source-output`)."""

    index: int
    app: str
    pid: int | None = None
    role: str = ""
    capture_sink: bool = False
    corked: bool = False


class PcmStream(Protocol):
    pid: int | None

    async def read(self, n: int) -> bytes:
        """Up to `n` bytes of PCM. An empty answer means the stream ended."""

    async def close(self) -> None: ...


class Backend(Protocol):
    name: str
    unverified: bool

    async def inputs(self) -> list[CaptureInput]: ...

    async def defaults(self) -> tuple[str, str]:
        """(the default microphone, the output in use), as names. Empty text when there is none."""

    async def resolve(self, input_id: str, kind: str) -> Resolved: ...

    async def open(self, r: Resolved) -> PcmStream: ...

    def changes(self) -> AsyncIterator[str]:
        """What changed in the sound system: `source`, `sink`, `server` or `source-output`. It never ends."""

    async def mic_streams(self) -> list[MicStream]: ...
