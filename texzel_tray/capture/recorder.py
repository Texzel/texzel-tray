"""Records the tracks of a meeting when the server says so.

One track is one input, one channel and one recording. Each track reads 16 kHz mono PCM from a `PcmStream` of the backend (a `pw-record` process on Linux),
cuts it into pieces of 30 seconds, encodes each piece as 20 ms Opus packets in an Ogg Opus file, and hands it to the sealed queue (`queue.py`), which sends
it to the server as the recording named in the command. At the stop the last piece is cut and each recording is closed.

The computer sound follows the output device in use: when the default output changes, the stream of that track is ended and opened again on the new output
within the same moment (the event stream of `pactl` calls `output_changed`), and the recording goes on with the gap filled with silence, so the track keeps
its place on the time line of the meeting. A microphone that the owner chose stays pinned until it is unplugged; then the default microphone takes over
and the server is told. A stream that ends by itself is opened again after a second."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .. import brand, memo, oggopus
from .backend import FRAME_BYTES, RATE, Backend, CaptureUnavailable, PcmStream, Resolved
from .messages import CaptureCommand, CaptureState, CaptureTrackSpec, CaptureTrackState
from .queue import CaptureQueue
from .state import LevelMeter

log = logging.getLogger("texzel_tray")

PIECE_BYTES = memo.PIECE_FRAMES * FRAME_BYTES  # 30 seconds
READ = 3200  # 100 ms
SILENT_FAIL_S = 10.0
RESTART_AFTER_S = 1.0
GIVE_UP_AFTER = 5  # quick deaths in a row


def default_encode(pcm: bytes) -> list[bytes]:
    return memo.encode_pcm(pcm)


def encoder_missing() -> str:
    """Plain words when the Opus encoder cannot be loaded, else empty."""
    try:
        import numpy  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError:
        return f"Recording needs the memo extra of the tray (soundfile and numpy). Install it with: pip install '{brand.get().command}[memo]'."
    return ""


@dataclass
class Track:
    spec: CaptureTrackSpec
    state: str = "capturing"
    note: str = ""
    fell_back_to: str = ""
    resolved: Resolved | None = None
    stream: PcmStream | None = None
    task: asyncio.Task | None = None
    meter: LevelMeter = field(default_factory=LevelMeter)
    buf: bytearray = field(default_factory=bytearray)
    n: int = 0  # the number of the next piece
    started_ms: int | None = None  # the wall clock of the first sample: the server lines the tracks up by it
    last_data_at: float | None = None
    stopping: bool = False
    switching: bool = False
    silent: bool = False


@dataclass
class Session:
    cmd: CaptureCommand
    started_at: float
    state: str = "capturing"
    note: str = ""
    tracks: list[Track] = field(default_factory=list)
    dirty: bool = True
    closed: bool = False  # stopped: the last pieces are cut and the recordings are finished
    last_report: float = 0.0
    deadline: float | None = None

    @property
    def source_id(self) -> str:
        return self.cmd.source_id


class Recorder:
    def __init__(self, backend: Backend, queue: CaptureQueue, clock: Callable[[], float] = time.time, sleep=asyncio.sleep, encode: Callable[[bytes], list[bytes]] | None = None,
                 on_change: Callable[[], None] = lambda: None):
        self.backend, self.queue, self._clock, self._sleep = backend, queue, clock, sleep
        self._encode = encode
        self.on_change = on_change
        self.sessions: dict[str, Session] = {}

    # ---------------------------------------------------------------- what is going on

    def _touch(self, s: Session) -> None:
        s.dirty = True
        self.on_change()

    def recording(self) -> bool:
        return any(s.state == "capturing" for s in self.sessions.values())

    def recording_ids(self) -> set[str]:
        return {t.spec.recording_id for s in self.sessions.values() if not s.closed for t in s.tracks}

    def pids(self) -> set[int]:
        """The processes of our own streams: the hint watcher must not take them for a meeting app."""
        return {t.stream.pid for s in self.sessions.values() for t in s.tracks if t.stream is not None and t.stream.pid}

    def snapshot(self, s: Session) -> CaptureState:
        tracks = tuple(CaptureTrackState(t.spec.track_id, t.state, t.meter.take() if t.state in ("capturing", "failed") else t.meter.last, t.n, t.fell_back_to, t.note[:200])
                       for t in s.tracks)
        return CaptureState(s.cmd.meeting_id, s.cmd.source_id, s.state, int(self._clock() * 1000), tracks, s.note[:300])

    def refused(self, cmd: CaptureCommand, note: str) -> CaptureState:
        """The answer when the person at the computer says no."""
        return CaptureState(cmd.meeting_id, cmd.source_id, "refused", int(self._clock() * 1000),
                            tuple(CaptureTrackState(t.track_id, "refused", note=note[:200]) for t in cmd.tracks), note[:300])

    def stopped_state(self, cmd: CaptureCommand) -> CaptureState:
        """The answer for a meeting this tray knows nothing about (for example after a restart): it records nothing."""
        return CaptureState(cmd.meeting_id, cmd.source_id, "stopped", int(self._clock() * 1000), (), "")

    def due(self, every: float) -> list[Session]:
        """The sessions to report now: something changed, or a capture has not been reported for `every` seconds."""
        t = self._clock()
        return [s for s in self.sessions.values() if s.dirty or (s.state == "capturing" and t - s.last_report >= every)]

    def take(self, s: Session) -> CaptureState:
        """The state to send now. The session counts as reported; `sent(s, False)` says the server did not get it."""
        s.dirty, s.last_report = False, self._clock()
        return self.snapshot(s)

    def sent(self, s: Session, ok: bool) -> None:
        if not ok:
            s.dirty = True
        elif s.closed and not s.dirty:
            self.sessions.pop(s.source_id, None)  # a session that ended has told the server

    # ---------------------------------------------------------------- start and stop

    async def start(self, cmd: CaptureCommand) -> CaptureState:
        old = self.sessions.get(cmd.source_id)
        if old is not None and not old.closed:
            return self.snapshot(old)  # a repeat of the start does no harm
        s = Session(cmd, self._clock())
        if cmd.max_s:
            s.deadline = s.started_at + cmd.max_s
        self.sessions[cmd.source_id] = s
        missing = "" if self._encode is not None else encoder_missing()
        if missing:
            s.state, s.note = "failed", missing
            s.tracks = [Track(t, "failed", note=missing) for t in cmd.tracks]
            self._touch(s)
            return self.snapshot(s)
        for spec in cmd.tracks:
            t = Track(spec)
            s.tracks.append(t)
            try:
                r = await self.backend.resolve(spec.input_id, spec.kind)
                stream = await self.backend.open(r)
            except CaptureUnavailable as e:
                t.state, t.note = "unavailable", str(e)
                continue
            except Exception as e:
                log.warning("Capture: the track %s did not start: %s: %s", spec.track_id, type(e).__name__, e)
                t.state, t.note = "failed", "The recording did not start."
                continue
            self._apply(t, r)
            t.stream = stream
            t.task = asyncio.create_task(self._pump(s, t, stream))
        if not any(t.task for t in s.tracks):
            s.state = "failed"
            s.note = next((t.note for t in s.tracks if t.note), "Nothing could be recorded.")
        self._touch(s)
        return self.snapshot(s)

    async def stop(self, source_id: str) -> CaptureState | None:
        s = self.sessions.get(source_id)
        if s is None:
            return None
        if s.closed:
            return self.snapshot(s)
        s.closed = True  # first: a second stop (or the length cap at the same moment) finds it done
        if s.state == "capturing":
            s.state = "stopped"
        for t in s.tracks:
            t.stopping = True
        for t in s.tracks:
            if t.stream is not None:
                await t.stream.close()
        tasks = [t.task for t in s.tracks if t.task]
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=5)
            for p in pending:
                p.cancel()
        for t in s.tracks:
            if t.task is not None:
                await self._cut(s, t, len(t.buf) // FRAME_BYTES * FRAME_BYTES)
                if t.state == "capturing":
                    t.state = "stopped"
                if t.n:
                    self.queue.finish(t.spec.recording_id)
            t.stream = None
        self._touch(s)
        return self.snapshot(s)

    async def stop_all(self) -> None:
        for sid in list(self.sessions):
            await self.stop(sid)

    # ---------------------------------------------------------------- the pump

    def _apply(self, t: Track, r: Resolved) -> None:
        t.resolved = r
        if r.fell_back_to and (r.fell_back_to != t.fell_back_to or r.note != t.note):
            t.fell_back_to, t.note = r.fell_back_to, r.note

    async def _pump(self, s: Session, t: Track, stream: PcmStream) -> None:
        quick = 0
        try:
            while True:
                opened_at, got = self._clock(), False
                while True:
                    data = await stream.read(READ)
                    if not data:
                        break
                    got = True
                    await self._feed(s, t, data)
                await stream.close()
                t.stream = None
                if t.stopping:
                    return
                if t.switching:
                    t.switching = False  # on purpose: open again at once, on what the sound system gives now
                else:
                    quick = quick + 1 if (not got and self._clock() - opened_at < 2) else 0
                    if quick >= GIVE_UP_AFTER:
                        self._fail(s, t, "The recording process keeps ending. Check that the sound system is running.")
                        return
                    await self._sleep(RESTART_AFTER_S)
                stream = await self._reopen(s, t)
                if stream is None:
                    return
                t.stream = stream
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("Capture: the track %s stopped: %s: %s", t.spec.track_id, type(e).__name__, e)
            self._fail(s, t, "The recording stopped because of an error.")

    async def _reopen(self, s: Session, t: Track) -> PcmStream | None:
        while not t.stopping:
            try:
                r = await self.backend.resolve(t.spec.input_id, t.spec.kind)
                stream = await self.backend.open(r)
            except CaptureUnavailable as e:
                if t.state != "failed" or t.note != str(e):
                    t.state, t.note = "failed", str(e)
                    self._touch(s)
                await self._sleep(2.0)
                continue
            self._apply(t, r)
            if t.state == "failed" and not t.silent:
                t.state, t.note = "capturing", t.note if t.fell_back_to else ""
            self._touch(s)
            return stream
        return None

    def _fail(self, s: Session, t: Track, note: str) -> None:
        t.state, t.note, t.stream = "failed", note, None
        if all(x.state in ("failed", "unavailable", "stopped", "refused") for x in s.tracks):
            s.state, s.note = "failed", note
        self._touch(s)

    async def _feed(self, s: Session, t: Track, data: bytes) -> None:
        now = self._clock()
        if t.started_ms is None:
            t.started_ms = int(now * 1000)
        elif t.last_data_at is not None and now - t.last_data_at > 0.25:
            t.buf += bytes(int((now - t.last_data_at) * RATE) * 2)  # a stream that was opened again: the gap is silence, so the track keeps its place in time
        t.last_data_at = now
        t.buf += data
        t.meter.feed(data)
        while len(t.buf) >= PIECE_BYTES:
            await self._cut(s, t, PIECE_BYTES)

    async def _cut(self, s: Session, t: Track, size: int) -> None:
        if size < FRAME_BYTES or t.started_ms is None:
            return
        pcm = bytes(t.buf[:size])
        del t.buf[:size]
        encode = self._encode or default_encode
        packets = await asyncio.to_thread(encode, pcm)
        if not packets:
            return
        self.queue.add_piece(t.spec.recording_id, oggopus.piece(t.n, packets), t.started_ms)
        t.n += 1
        self._touch(s)

    # ---------------------------------------------------------------- the clock and the sound system

    async def tick(self) -> None:
        """Once a second: the length cap and the silent capture check."""
        now = self._clock()
        for s in list(self.sessions.values()):
            if s.closed or s.state != "capturing":
                continue
            if s.deadline is not None and now >= s.deadline:
                log.info("Capture: the meeting reached its length cap (%s s) and the tray stops it", s.cmd.max_s)
                await self.stop(s.source_id)
                continue
            for t in s.tracks:
                if t.task is None or t.stream is None:
                    continue
                if t.meter.silent_s >= SILENT_FAIL_S and not t.silent:
                    t.silent, t.state = True, "failed"
                    t.note = "No sound came from this input for 10 seconds, but it is open. Check that it is not muted."
                    self._touch(s)
                elif t.silent and t.meter.silent_s < SILENT_FAIL_S:
                    t.silent, t.state, t.note = False, "capturing", t.note if t.fell_back_to else ""
                    self._touch(s)

    async def _switch(self, t: Track) -> None:
        t.switching = True
        if t.stream is not None:
            await t.stream.close()

    async def output_changed(self) -> None:
        """The output device in use is another one: the computer sound is recorded from it from now on."""
        for s in self.sessions.values():
            for t in s.tracks:
                if s.state == "capturing" and t.task and t.spec.kind == "system" and t.stream is not None:
                    await self._switch(t)

    async def default_mic_changed(self) -> None:
        for s in self.sessions.values():
            for t in s.tracks:
                if s.state == "capturing" and t.task and t.spec.input_id == "mic:default" and t.stream is not None:
                    await self._switch(t)

    async def inputs_changed(self, present: set[str]) -> None:
        """A microphone that the owner chose and that is not there now: the track moves to the default microphone (the new resolve says so)."""
        for s in self.sessions.values():
            for t in s.tracks:
                r = t.resolved
                if s.state == "capturing" and t.task and t.spec.kind == "mic" and r is not None and r.input_id != "mic:default" and r.input_id not in present and t.stream is not None:
                    await self._switch(t)
