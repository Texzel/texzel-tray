"""How the tray tells the server what it does (`POST /api/v1/capture/state`): when something changes, and every 5 seconds while it records, with the level of
each track. `LevelMeter` makes the level (and finds a capture that stays silent) from the PCM that the recorder reads."""

from __future__ import annotations

import logging
import math
import sys
from array import array
from collections.abc import Callable

from ..api import ApiResponse, NetworkFailure
from .backend import RATE
from .messages import CaptureState

log = logging.getLogger("texzel_tray")

REPORT_EVERY = 5.0


class LevelMeter:
    """The level of the PCM since the last `take`, in dB under full scale (a whole number from -120 to 0), and how long it has been all zeros."""

    def __init__(self) -> None:
        self._sq = 0
        self._n = 0
        self.silent_samples = 0  # a run of exact zeros: a real microphone has some noise, so this means the stream gives nothing
        self.last: int | None = None

    def feed(self, pcm: bytes) -> None:
        a = array("h")
        a.frombytes(pcm[: len(pcm) // 2 * 2])
        if sys.byteorder == "big":
            a.byteswap()
        if not a:
            return
        if any(a):
            self._sq += sum(x * x for x in a)
            self.silent_samples = 0
        else:
            self.silent_samples += len(a)
        self._n += len(a)

    @property
    def silent_s(self) -> float:
        return self.silent_samples / RATE

    def take(self) -> int | None:
        """The level of what came in since the last call; the earlier level again when nothing came in."""
        if self._n:
            rms = math.sqrt(self._sq / self._n)
            self.last = -120 if rms < 1 else max(-120, min(0, round(20 * math.log10(rms / 32768))))
            self._sq = self._n = 0
        return self.last


class StateReporter:
    def __init__(self, api_factory: Callable, relay_id: Callable[[], str]):
        self.api_factory, self.relay_id = api_factory, relay_id
        self.error = ""

    async def send(self, state: CaptureState) -> ApiResponse | None:
        api = self.api_factory()
        try:
            res = await api.message("POST", "/api/v1/capture/state", state.text(), relay=self.relay_id())
        except NetworkFailure as e:
            self.error = e.reason
            return None  # the next report is due soon; the recording goes on
        finally:
            await api.aclose()
        self.error = "" if res.ok else (res.error or f"the server answered {res.status}")
        if not res.ok:
            log.info("Capture: the server did not take the state (%s)", self.error)
        return res
