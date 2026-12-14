"""Fakes for the capture tests: a sound system (`pactl` answers and `pw-record` processes) that plays tones from memory, and a clock that the test moves. No test
that uses these touches a real microphone, speaker or sound server."""

from __future__ import annotations

import asyncio
import time

import numpy as np

from texzel_tray.capture import CaptureSource
from texzel_tray.capture.linux import PipewireBackend
from texzel_tray.capture.messages import CaptureCommand, CaptureTrackSpec

RATE = 16000
START_S = 1_790_000_000.0


def tone(seconds: float, freq: float, amp: int = 8000) -> bytes:
    """16 kHz mono signed 16 bit PCM of a sine wave."""
    t = np.arange(int(seconds * RATE)) / RATE
    return (amp * np.sin(2 * np.pi * freq * t)).astype("<i2").tobytes()


def dominant_hz(pcm: bytes) -> float:
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return float(np.argmax(spectrum) * RATE / len(x))


class FakeClock:
    def __init__(self, now: float = START_S):
        self.now = now

    def __call__(self) -> float:
        return self.now

    async def sleep(self, s: float) -> None:
        """The wait takes no real time on the fake clock; a small real pause lets the other tasks run (a loop that sleeps must not starve them)."""
        self.now += s
        await asyncio.sleep(0.002)


def source(name: str, description: str = "", index: int = 1, channels: int = 1) -> dict:
    return {"index": index, "name": name, "description": description or name, "driver": "PipeWire", "monitor_of_sink": None,
            "sample_specification": f"s16le {channels}ch 48000Hz", "channel_map": ["mono"] if channels == 1 else ["front-left", "front-right"],
            "properties": {"device.class": "sound"}}


def monitor_of(sink: str, index: int = 100) -> dict:
    return {"index": index, "name": f"{sink}.monitor", "description": f"Monitor of {sink}", "driver": "PipeWire", "monitor_of_sink": 7,
            "sample_specification": "s16le 2ch 48000Hz", "channel_map": ["front-left", "front-right"], "properties": {"device.class": "monitor"}}


def source_output(index: int, app: str = "zoom", pid: int = 4242, source_index: int = 1, **props) -> dict:
    return {"index": index, "source": source_index, "corked": False,
            "properties": {"application.name": app.title(), "application.process.binary": app, "application.process.id": str(pid), **props}}


class FakePactl:
    """The answers of `pactl -f json` and the events of `pactl subscribe`."""

    def __init__(self) -> None:
        self.sources = [source("mic-builtin", "Built-in microphone", 1)]
        self.sink = "sink-a"
        self.source_name = "mic-builtin"
        self.outputs: list[dict] = []
        self.queue: asyncio.Queue = asyncio.Queue()

    def info(self) -> dict:
        return {"default_sink_name": self.sink, "default_source_name": self.source_name}

    async def json(self, *args: str):
        if args == ("info",):
            return self.info()
        if args == ("list", "sources"):
            return [*self.sources, *( [monitor_of(self.sink)] if self.sink else [])]
        if args == ("list", "source-outputs"):
            return list(self.outputs)
        raise AssertionError(f"pactl {args} is not faked")

    async def events(self):
        from texzel_tray.capture.pactl import PactlEvent

        while True:
            kind, facility, index = await self.queue.get()
            yield PactlEvent(kind, facility, index)

    def emit(self, facility: str, kind: str = "change", index: int | None = None) -> None:
        self.queue.put_nowait((kind, facility, index))


class FakePcm:
    """A `pw-record` that plays audio held in memory, at once. It waits for more audio (`push`) or for `close`, as a live capture does."""

    def __init__(self, pcm: bytes, pid: int, argv: list[str]):
        self._data = bytearray(pcm)
        self.pid, self.argv, self.closed = pid, argv, False
        self._wake = asyncio.Event()

    def push(self, pcm: bytes) -> None:
        self._data += pcm
        self._wake.set()

    async def read(self, n: int) -> bytes:
        while True:
            if self._data:
                chunk, self._data = bytes(self._data[:n]), self._data[n:]
                await asyncio.sleep(0)
                return chunk
            if self.closed:
                return b""
            self._wake.clear()
            await self._wake.wait()

    async def close(self) -> None:
        self.closed = True
        self._wake.set()


class FakeSpawn:
    """Stands in for starting `pw-record`: remembers the command line and answers with the audio of the node that was asked for."""

    def __init__(self, pactl: FakePactl, clock: FakeClock):
        self.pactl, self.clock = pactl, clock
        self.audio: dict[str, bytes] = {}  # by the name of the microphone or of the sink
        self.calls: list[list[str]] = []
        self.streams: list[FakePcm] = []
        self.latency = 0.0  # seconds that pass on the fake clock while the process starts
        self._pid = 5000

    async def __call__(self, argv: list[str]) -> FakePcm:
        self.calls.append(argv)
        target = argv[argv.index("--target") + 1] if "--target" in argv else self.pactl.source_name
        self.clock.now += self.latency
        self._pid += 1
        s = FakePcm(self.audio.get(target, b""), self._pid, argv)
        self.streams.append(s)
        return s


def spec(n: int, input_id: str, kind: str, role: str, rec: str | None = None) -> CaptureTrackSpec:
    return CaptureTrackSpec(f"t{n}", rec or f"mtg1-t{n}", input_id, kind, role, "Built-in microphone" if kind == "mic" else "Computer sound")


def start_cmd(clock: float, tracks=None, source_id: str = "mtg1-s1", command_id: str = "mtg1-s1:start", max_s: int = 0, issued_at_ms: int | None = None) -> CaptureCommand:
    tracks = tracks if tracks is not None else (spec(1, "mic:default", "mic", "you"), spec(2, "system", "system", "others"))
    return CaptureCommand(command_id, "start", "mtg1", source_id, int(clock * 1000) if issued_at_ms is None else issued_at_ms, tuple(tracks),
                          "Tell everyone that this meeting is recorded.", max_s, 1)


def other_cmd(action: str, clock: float, source_id: str = "mtg1-s1") -> CaptureCommand:
    return CaptureCommand(f"{source_id}:{action}", action, "mtg1", source_id, int(clock * 1000))


async def until(cond, seconds: float = 10.0, step: float = 0.01):
    end = time.time() + seconds
    while time.time() < end:
        got = cond()
        if got:
            return got
        await asyncio.sleep(step)
    return None


class CaptureRig:
    """A capture source on the real Linux backend, with a fake `pactl`, fake `pw-record` processes, a fake server and a fake clock."""

    def __init__(self, store, server):
        self.store, self.server = store, server
        self.clock = FakeClock()
        self.pactl = FakePactl()
        self.spawn = FakeSpawn(self.pactl, self.clock)
        self.backend = PipewireBackend(self.pactl, self.spawn)
        self.src = CaptureSource(store, server.api, None, self.clock, self.clock.sleep)
        self.src.attach(self.backend)

    @property
    def recorder(self):
        return self.src.recorder

    async def deliver(self, rounds: int = 6) -> list[str]:
        """Send what waits to the fake server until nothing more arrives."""
        arrived: list[str] = []
        for _ in range(rounds):
            arrived += await self.src.queue.send_pending()
            self.clock.now += 70  # past any wait of the retry schedule
        return arrived
