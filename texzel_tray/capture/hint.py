"""The meeting app hint (`POST /api/v1/capture/hint`): another app opened a microphone. The server decides what to do (the rule Auto start is off unless the
owner turns it on). The tray only says what it saw, within a moment of the event stream of `pactl`.

Not a hint: our own streams (the `pw-record` processes of a meeting), a stream with `media.role=production`, a stream with `stream.capture.sink`, a stream that is
paused, and an app that records the sound of a sink (that is not a microphone; the backend leaves those out)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from .. import brand
from ..api import NetworkFailure
from .backend import MicStream
from .messages import CaptureHint

log = logging.getLogger("texzel_tray")

COOLDOWN_S = 5.0  # one hint for each app in this time


def is_foreign_mic(s: MicStream, own_pids: set[int]) -> bool:
    return not s.corked and s.role != "production" and not s.capture_sink and (s.pid is None or s.pid not in own_pids) and s.app != brand.get().command


class HintWatcher:
    def __init__(self, backend, api_factory: Callable, relay_id: Callable[[], str], own_pids: Callable[[], set[int]], clock: Callable[[], float] = time.time):
        self.backend, self.api_factory, self.relay_id, self._own, self._clock = backend, api_factory, relay_id, own_pids, clock
        self._active: set[int] | None = None  # None until the first look: what was open before the tray started is not a new app
        self._last: dict[str, float] = {}
        self.sent: list[CaptureHint] = []
        self.last_answer: dict = {}

    async def scan(self) -> list[CaptureHint]:
        """Look at the streams that record a microphone and say so for each one that is new. Returns the hints that went out."""
        try:
            streams = await self.backend.mic_streams()
        except Exception as e:
            log.debug("Capture: the microphone streams could not be read: %s", e)
            return []
        own = self._own()
        active = {s.index for s in streams if is_foreign_mic(s, own)}
        new = [s for s in streams if s.index in active and (self._active is not None and s.index not in self._active)]
        self._active = active
        out = []
        for s in new:
            now = self._clock()
            if now - self._last.get(s.app, -COOLDOWN_S) < COOLDOWN_S:
                continue
            self._last[s.app] = now
            hint = CaptureHint(self.relay_id(), int(now * 1000), s.app[:80])
            api = self.api_factory()
            try:
                res = await api.message("POST", "/api/v1/capture/hint", hint.text(), relay=self.relay_id())
                self.last_answer = res.json if res.ok else {}
            except NetworkFailure:
                continue
            finally:
                await api.aclose()
            self.sent.append(hint)
            out.append(hint)
        return out
