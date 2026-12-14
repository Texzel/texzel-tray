"""`pactl`, the command line of PulseAudio and of PipeWire's Pulse layer. A tool we run, never code we link. `json` reads a list, `events` follows
the event stream of `pactl` (hot plug, the default output changing, an app opening a mic)."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass

from .backend import CaptureUnavailable

_EVENT = re.compile(r"Event '(\w+)' on ([\w-]+)(?: #(\d+))?")


@dataclass(frozen=True)
class PactlEvent:
    kind: str  # new, change or remove
    facility: str  # sink, source, source-output, server ...
    index: int | None = None


def parse_event(line: str) -> PactlEvent | None:
    m = _EVENT.search(line)
    return PactlEvent(m.group(1), m.group(2), int(m.group(3)) if m.group(3) else None) if m else None


def _env() -> dict:
    return {**os.environ, "LC_ALL": "C"}  # the event text is parsed, so it must not be translated


class Pactl:
    def __init__(self, binary: str = "pactl", timeout: float = 5.0):
        self.binary, self.timeout = binary, timeout

    async def json(self, *args: str):
        try:
            proc = await asyncio.create_subprocess_exec(self.binary, "-f", "json", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=_env())
        except FileNotFoundError:
            raise CaptureUnavailable("pactl is not installed. Install the PipeWire or PulseAudio tools to record meetings.") from None
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), self.timeout)
        except TimeoutError:
            proc.kill()
            raise CaptureUnavailable("The sound system did not answer.") from None
        if proc.returncode != 0:
            raise CaptureUnavailable("The sound system refused the question.")
        try:
            return json.loads(out)
        except ValueError:
            raise CaptureUnavailable("The sound system gave an answer that cannot be read.") from None

    async def events(self) -> AsyncIterator[PactlEvent]:
        """The event stream of `pactl`. When the process ends it is started again after 2 seconds, so a restarted sound server does not end the tray's view."""
        while True:
            try:
                proc = await asyncio.create_subprocess_exec(self.binary, "subscribe", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=_env())
            except FileNotFoundError:
                raise CaptureUnavailable("pactl is not installed.") from None
            try:
                assert proc.stdout is not None
                async for raw in proc.stdout:
                    if (ev := parse_event(raw.decode(errors="replace"))) is not None:
                        yield ev
            finally:
                if proc.returncode is None:
                    proc.terminate()
                    await proc.wait()
            await asyncio.sleep(2)
