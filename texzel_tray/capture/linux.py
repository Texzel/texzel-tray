"""Linux capture: PipeWire through `pw-record` (one child process for each track) and `pactl` for the lists and the events.

* A microphone: `pw-record --target <source>`. The default microphone: no target, so PipeWire picks and follows the default.
* The computer sound: `pw-record -P stream.capture.sink=true --target <sink>`. This records what plays on the output device in use, whatever app plays it.
  The recorder starts it again on the new sink when the default output changes.
* The stream is raw PCM on stdout: 16 kHz, mono, signed 16 bit. PipeWire resamples and mixes down."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable

from .backend import RATE, CaptureUnavailable, MicStream, PcmStream, Resolved
from .inputs import DEFAULT_MIC, SYSTEM, is_monitor, parse_inputs
from .messages import CaptureInput
from .pactl import Pactl

log = logging.getLogger("texzel_tray")

FACILITIES = ("source", "sink", "server", "source-output")


def pw_argv(r: Resolved, binary: str = "pw-record") -> list[str]:
    argv = [binary, "--rate", str(RATE), "--channels", "1", "--format", "s16", "--raw"]
    if r.target:
        argv += ["--target", r.target]
    if r.sink:
        argv += ["-P", "stream.capture.sink=true"]
    return argv + ["-"]


class PwStream:
    """A running `pw-record`. `read` gives its stdout; `close` ends it."""

    def __init__(self, proc: asyncio.subprocess.Process):
        self.proc = proc
        self.pid: int | None = proc.pid

    async def read(self, n: int) -> bytes:
        assert self.proc.stdout is not None
        return await self.proc.stdout.read(n)

    async def close(self) -> None:
        if self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 3)
            except TimeoutError:
                self.proc.kill()
                await self.proc.wait()


async def spawn_pw(argv: list[str]) -> PcmStream:
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL)
    except FileNotFoundError:
        raise CaptureUnavailable("pw-record is not installed. Install the PipeWire tools to record meetings.") from None
    return PwStream(proc)


class PipewireBackend:
    name = "pipewire"
    unverified = False

    def __init__(self, pactl: Pactl | None = None, spawn: Callable = spawn_pw, binary: str = "pw-record"):
        self.pactl, self._spawn, self._binary = pactl or Pactl(), spawn, binary
        self._names: dict[str, str] = {}

    async def _lists(self) -> tuple[list[dict], dict]:
        sources, info = await asyncio.gather(self.pactl.json("list", "sources"), self.pactl.json("info"))
        return (sources if isinstance(sources, list) else []), (info if isinstance(info, dict) else {})

    async def inputs(self) -> list[CaptureInput]:
        sources, info = await self._lists()
        inputs, self._names = parse_inputs(sources, info)
        return inputs

    async def defaults(self) -> tuple[str, str]:
        info = await self.pactl.json("info")
        info = info if isinstance(info, dict) else {}
        return str(info.get("default_source_name", "")), str(info.get("default_sink_name", ""))

    async def resolve(self, input_id: str, kind: str) -> Resolved:
        inputs = {i.id: i for i in await self.inputs()}
        if kind == "system":
            _, sink = await self.defaults()
            if not sink:
                raise CaptureUnavailable("No sound output was found, so there is no computer sound to record.")
            return Resolved(SYSTEM, sink, sink=True)
        if kind != "mic":
            raise CaptureUnavailable("The tray cannot record a browser tab. Use the browser for that input.")
        if input_id == DEFAULT_MIC:
            if not inputs[DEFAULT_MIC].present:
                raise CaptureUnavailable("No microphone was found.")
            return Resolved(DEFAULT_MIC, None)
        if input_id in self._names:
            return Resolved(input_id, self._names[input_id])
        if inputs[DEFAULT_MIC].present:  # an explicit choice stays pinned until it is unplugged, then the default takes over and the server is told
            return Resolved(DEFAULT_MIC, None, fell_back_to=DEFAULT_MIC, note="This microphone is not plugged in. Using the default microphone.")
        raise CaptureUnavailable("This microphone is not plugged in and no other microphone was found.")

    async def open(self, r: Resolved) -> PcmStream:
        return await self._spawn(pw_argv(r, self._binary))

    async def changes(self) -> AsyncIterator[str]:
        async for ev in self.pactl.events():
            if ev.facility in FACILITIES:
                yield ev.facility

    async def mic_streams(self) -> list[MicStream]:
        outs, sources = await asyncio.gather(self.pactl.json("list", "source-outputs"), self.pactl.json("list", "sources"))
        monitors = {s.get("index") for s in sources if isinstance(s, dict) and is_monitor(s)} if isinstance(sources, list) else set()
        found = []
        for o in outs if isinstance(outs, list) else []:
            if not isinstance(o, dict) or o.get("source") in monitors:
                continue  # an app that records the sound of a sink is not a meeting app opening a microphone
            p = o.get("properties") or {}
            pid = p.get("application.process.id")
            found.append(MicStream(int(o.get("index", -1)), str(p.get("application.process.binary") or p.get("application.name") or ""),
                                   int(pid) if str(pid).isdigit() else None, str(p.get("media.role", "")),
                                   str(p.get("stream.capture.sink", "")).lower() == "true", bool(o.get("corked"))))
        return found
