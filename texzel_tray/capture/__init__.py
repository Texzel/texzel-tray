"""The tray as a capture source (docs/capture-tray.md and the server's docs/capture.md).

The server owns every meeting. The tray records only when the command stream tells it to: it lists its inputs (each microphone and the computer sound), keeps the
command stream open, records each asked input as one mono track, sends the pieces through the sealed queue and the resumable upload, tells the server how it is
doing, and says when another app opens a microphone. Nothing here runs unless the owner turned capture on (`texzel-tray capture on`, or `run --capture`).

`CaptureSource` joins the parts. The parts are separate and each one has its own tests: `inputs`, `stream`, `recorder`, `queue`, `state`, `hint`, and the two
backends `linux` (PipeWire) and `windows` (WASAPI, UNVERIFIED)."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections import deque
from collections.abc import Callable

from .backend import Backend, CaptureUnavailable
from .hint import HintWatcher
from .inputs import InputsReporter
from .messages import CaptureCommand
from .queue import CaptureQueue
from .recorder import Recorder
from .state import REPORT_EVERY, StateReporter
from .stream import CommandStream, is_stale_start

log = logging.getLogger("texzel_tray")

DEBOUNCE_S = 0.2
INPUTS_EVERY_S = 60.0


def select_backend(platform: str | None = None, **kw) -> Backend:
    """The sound system of this computer. Windows code is imported only on Windows (or when a test asks for it by name)."""
    platform = platform or sys.platform
    if platform.startswith("linux"):
        from .linux import PipewireBackend

        return PipewireBackend(**kw)
    if platform == "win32":
        from .windows import WindowsBackend

        return WindowsBackend(**kw)
    raise CaptureUnavailable("Recording meetings is not supported on this system yet. The tray records on Linux. Windows is built and not yet tested.")


class CaptureSource:
    def __init__(self, store, api_factory: Callable, backend: Backend | None = None, clock: Callable[[], float] = time.time, sleep=asyncio.sleep,
                 encode: Callable[[bytes], list[bytes]] | None = None):
        self.store, self.api_factory, self._backend, self._clock, self._sleep, self._encode = store, api_factory, backend, clock, sleep, encode
        self.backend: Backend | None = None
        self.notices: deque[tuple[str, str]] = deque(maxlen=20)  # shown by the window when there is one; always in the log
        self.error = ""
        self.queue = CaptureQueue(store, api_factory, clock)
        self.reporter = StateReporter(api_factory, self._rid)
        self.recorder: Recorder | None = None
        self.inputs: InputsReporter | None = None
        self.hints: HintWatcher | None = None
        self.stream = CommandStream(api_factory, self._rid, self.on_command, self._connected, sleep)
        self._seen_starts: deque[str] = deque(maxlen=64)
        self._defaults: tuple[str, str] | None = None
        self._tasks: list[asyncio.Task] = []
        self._wake = asyncio.Event()

    def _rid(self) -> str:
        return self.store.relay_id

    # ---------------------------------------------------------------- set up

    def attach(self, backend: Backend) -> None:
        """Join the parts to a backend (`run` does it; a test does it with a fake one)."""
        self.backend = backend
        self.recorder = Recorder(backend, self.queue, self._clock, self._sleep, self._encode, on_change=self._wake.set)
        self.inputs = InputsReporter(backend, self.api_factory, self._rid)
        self.hints = HintWatcher(backend, self.api_factory, self._rid, self.recorder.pids, self._clock)

    def notify(self, title: str, text: str) -> None:
        log.info("%s: %s", title, text)
        self.notices.append((title, text))

    # ---------------------------------------------------------------- the commands

    async def _connected(self) -> None:
        """The stream is open: tell the server what this computer can record (it may have started again since the last time)."""
        assert self.inputs is not None
        await self.inputs.sync(force=True)

    async def on_command(self, cmd: CaptureCommand) -> None:
        assert self.recorder is not None
        if cmd.action == "start":
            await self._start(cmd)
        elif cmd.action == "stop":
            state = await self.recorder.stop(cmd.source_id)
            if state is None:
                await self.reporter.send(self.recorder.stopped_state(cmd))
            await self.flush_states()
        else:  # status
            s = self.recorder.sessions.get(cmd.source_id)
            if s is None:
                await self.reporter.send(self.recorder.stopped_state(cmd))
            else:
                s.dirty = True
                await self.flush_states()

    async def _start(self, cmd: CaptureCommand) -> None:
        assert self.recorder is not None
        if is_stale_start(cmd, int(self._clock() * 1000)):
            log.info("Capture: dropped a start that is older than 60 seconds (%s)", cmd.command_id)
            return
        if cmd.command_id in self._seen_starts:
            return  # the server says it again on every connection; one start is one start
        self._seen_starts.append(cmd.command_id)
        old = self.recorder.sessions.get(cmd.source_id)
        if old is not None and not old.closed:
            return
        self.notify("This meeting is recorded", cmd.consent_text or "Tell the people in the meeting that it is recorded.")
        await self.recorder.start(cmd)
        await self.flush_states()

    async def flush_states(self) -> None:
        """Tell the server about every session that changed, or has not been heard about for 5 seconds."""
        assert self.recorder is not None
        for s in self.recorder.due(REPORT_EVERY):
            res = await self.reporter.send(self.recorder.take(s))
            self.recorder.sent(s, res is not None and (res.ok or res.status in (403, 404)))  # a refusal that will not change is not tried again

    # ---------------------------------------------------------------- the loops

    async def run(self) -> None:
        if self.backend is None:
            try:
                self.attach(self._backend or select_backend())
            except CaptureUnavailable as e:
                self.error = str(e)
                log.warning("Capture is off: %s", e)
                return
        assert self.backend is not None and self.recorder is not None
        if self.backend.unverified:
            log.warning("Capture: this sound system (%s) is UNVERIFIED. It has not been tried on a real computer.", self.backend.name)
        self.queue.recover(set())
        try:
            self._defaults = await self.backend.defaults()
        except Exception as e:
            self.error = str(e)
            log.warning("Capture: the sound system did not answer: %s", e)
        await self.hints.scan()  # what was open before the tray started is not a new app
        self._tasks = [asyncio.create_task(self._guard(f)) for f in (self.stream.run, self._changes_loop, self._tick_loop)]
        try:
            await asyncio.gather(*self._tasks)
        except asyncio.CancelledError:
            for t in self._tasks:
                t.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            raise
        finally:
            await self.recorder.stop_all()  # the tray ends: what is recorded is kept and sent when it runs again

    async def _guard(self, fn) -> None:
        while True:
            try:
                await fn()
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:  # one bad pass must not end the capture
                log.warning("Capture: %s failed: %s: %s", getattr(fn, "__qualname__", "a loop"), type(e).__name__, e)
                await asyncio.sleep(5)

    async def _tick_loop(self) -> None:
        assert self.recorder is not None and self.inputs is not None
        last_inputs = last_defaults = self._clock()
        while True:
            await self.recorder.tick()
            if self.recorder.recording() and self._clock() - last_defaults >= 2.0:  # the events are the fast way; this finds a change that no event told us of
                last_defaults = self._clock()
                try:
                    await self.check_defaults()
                except CaptureUnavailable as e:
                    log.debug("Capture: the output could not be read: %s", e)
            await self.flush_states()
            for rec_id in await self.queue.send_pending():
                log.info("Capture: the recording %s reached the server", rec_id)
            if self._clock() - last_inputs >= INPUTS_EVERY_S:  # a safety net: a failed send, or an event that was missed
                last_inputs = self._clock()
                await self.inputs.sync()
            try:
                await asyncio.wait_for(self._wake.wait(), 1.0)
            except TimeoutError:
                pass
            self._wake.clear()

    async def _changes_loop(self) -> None:
        assert self.backend is not None
        events: asyncio.Queue[str] = asyncio.Queue()

        async def listen() -> None:
            async for facility in self.backend.changes():
                events.put_nowait(facility)

        listener = asyncio.create_task(listen())
        try:
            while True:
                seen = {await events.get()}
                await self._sleep(DEBOUNCE_S)  # a plugged in device makes several events
                while not events.empty():
                    seen.add(events.get_nowait())
                await self.handle_changes(seen)
                if listener.done():
                    listener.result()  # the backend ended or failed: the guard starts this loop again
        finally:
            listener.cancel()

    async def check_defaults(self) -> None:
        """Is the output in use (or the default microphone) another one than before? The computer sound is recorded from the new output at once."""
        assert self.backend is not None and self.recorder is not None
        now = await self.backend.defaults()
        before, self._defaults = self._defaults, now
        if before is not None and now[1] != before[1]:
            log.info("Capture: the output device in use changed. The computer sound follows it.")
            await self.recorder.output_changed()
        if before is not None and now[0] != before[0]:
            await self.recorder.default_mic_changed()

    async def handle_changes(self, seen: set[str]) -> None:
        """What the sound system said changed: hot plug, a new default output or microphone, an app that opened a microphone."""
        assert self.backend is not None and self.recorder is not None and self.inputs is not None and self.hints is not None
        if seen & {"source", "sink", "server"}:
            await self.check_defaults()
            await self.inputs.sync()
            await self.recorder.inputs_changed({i.id for i in self.inputs.last if i.present})
        if "source-output" in seen:
            await self.hints.scan()

    # ---------------------------------------------------------------- what the windows show

    def status(self) -> dict:
        r = self.recorder
        return {"on": True, "backend": self.backend.name if self.backend else "", "unverified": bool(self.backend and self.backend.unverified),
                "connected": self.stream.connected, "recording": bool(r and r.recording()), "error": self.error or self.stream.error or self.queue.last_error,
                "waiting": len(self.queue.pending())}
