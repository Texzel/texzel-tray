"""Windows capture: WASAPI through PyAudioWPatch (loopback for the computer sound, the normal capture of each microphone).

UNVERIFIED. This code is built and tested against a fake `pyaudiowpatch` only. It has never run on a real Windows computer, because none is available to
the project. Treat every behaviour here as a plan until someone runs it on Windows: the loopback of the default output, the follow of an output that changes
(WASAPI loopback stays on the endpoint it opened, so this module looks at the default output every 2 seconds and opens the loopback again), the downmix and the
resample to 16 kHz mono. There is no meeting app hint on Windows yet.

Nothing here is imported on Linux or macOS: `capture.select_backend` imports this module only when the computer runs Windows."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable

from .backend import RATE, CaptureUnavailable, MicStream, PcmStream, Resolved
from .inputs import DEFAULT_MIC, SYSTEM, mic_id
from .messages import CaptureInput

log = logging.getLogger("texzel_tray")

UNVERIFIED_NOTE = "Recording on Windows is built but not tested on a real Windows computer yet."
POLL_S = 2.0


def load_pyaudiowpatch():
    try:
        import pyaudiowpatch  # type: ignore[import-not-found]
    except ImportError:
        raise CaptureUnavailable("Recording on Windows needs PyAudioWPatch. Install it with: pip install PyAudioWPatch") from None
    return pyaudiowpatch


def to_mono_16k(data: bytes, channels: int, rate: int) -> bytes:
    """Signed 16 bit PCM of any channel count and rate to 16 kHz mono. Linear interpolation of each chunk: enough for speech."""
    import numpy as np

    x = np.frombuffer(data[: len(data) // (2 * channels) * 2 * channels], dtype="<i2").astype(np.float32)
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    if rate != RATE and len(x):
        n = max(1, round(len(x) * RATE / rate))
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
    return np.clip(x, -32768, 32767).astype("<i2").tobytes()


class WasapiStream:
    """A PyAudio stream in callback mode. The callback runs in PortAudio's thread and hands the audio to the event loop."""

    def __init__(self, pa, stream, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue, channels: int, rate: int):
        self._pa, self._stream, self._loop, self._queue = pa, stream, loop, queue
        self.pid: int | None = None
        self._buf = b""
        self._closed = False
        self.channels, self.rate = channels, rate

    async def read(self, n: int) -> bytes:
        while len(self._buf) < n and not self._closed:
            chunk = await self._queue.get()
            if chunk is None:
                break
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._stream.stop_stream()
            self._stream.close()
            self._pa.terminate()
        except Exception as e:  # the device may be gone already
            log.debug("Capture: closing the Windows stream: %s", e)
        self._queue.put_nowait(None)


class WindowsBackend:
    name = "wasapi"
    unverified = True

    def __init__(self, module=None, sleep: Callable = asyncio.sleep, poll_s: float = POLL_S):
        self._m = module or load_pyaudiowpatch()
        self._sleep, self._poll = sleep, poll_s
        log.warning("Capture: %s", UNVERIFIED_NOTE)

    # ---- the devices (a new PyAudio each time: PortAudio keeps the list it saw at start)

    def _list(self) -> tuple[list[dict], dict | None, dict | None]:
        """(microphones, the default microphone, the loopback of the output in use)."""
        pa = self._m.PyAudio()
        try:
            wasapi = pa.get_host_api_info_by_type(self._m.paWASAPI)
            mics = [d for d in pa.get_device_info_generator_by_host_api(host_api_index=wasapi["index"]) if d.get("maxInputChannels", 0) > 0 and not d.get("isLoopbackDevice")]
            default_in = pa.get_device_info_by_index(wasapi["defaultInputDevice"]) if wasapi.get("defaultInputDevice", -1) >= 0 else None
            try:
                loop = pa.get_default_wasapi_loopback()
            except Exception:
                loop = None
            return mics, default_in, loop
        finally:
            pa.terminate()

    async def inputs(self) -> list[CaptureInput]:
        mics, default_in, loop = await asyncio.to_thread(self._list)
        out = [CaptureInput(DEFAULT_MIC, "mic", "Default microphone", 1, default_in is not None, "" if default_in else "No microphone was found.")]
        for d in sorted(mics, key=lambda d: d["name"]):
            out.append(CaptureInput(mic_id(d["name"]), "mic", d["name"][:80], 1, True))
        out.append(CaptureInput(SYSTEM, "system", "Computer sound", 2, loop is not None, "" if loop else "No sound output was found."))
        return out

    async def defaults(self) -> tuple[str, str]:
        _, default_in, loop = await asyncio.to_thread(self._list)
        return (default_in["name"] if default_in else ""), (loop["name"] if loop else "")

    async def resolve(self, input_id: str, kind: str) -> Resolved:
        mics, default_in, loop = await asyncio.to_thread(self._list)
        if kind == "system":
            if loop is None:
                raise CaptureUnavailable("No sound output was found, so there is no computer sound to record.")
            return Resolved(SYSTEM, str(loop["index"]), sink=True)
        if kind != "mic":
            raise CaptureUnavailable("The tray cannot record a browser tab. Use the browser for that input.")
        if input_id != DEFAULT_MIC:
            for d in mics:
                if mic_id(d["name"]) == input_id:
                    return Resolved(input_id, str(d["index"]))
        if default_in is None:
            raise CaptureUnavailable("No microphone was found.")
        if input_id == DEFAULT_MIC:
            return Resolved(DEFAULT_MIC, str(default_in["index"]))
        return Resolved(DEFAULT_MIC, str(default_in["index"]), fell_back_to=DEFAULT_MIC, note="This microphone is not plugged in. Using the default microphone.")

    async def open(self, r: Resolved) -> PcmStream:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        pa = self._m.PyAudio()
        try:
            info = pa.get_device_info_by_index(int(r.target))
            channels, rate = max(1, int(info["maxInputChannels"])), int(info["defaultSampleRate"])

            def callback(in_data, frame_count, time_info, status):  # noqa: ARG001 - PortAudio's thread
                loop.call_soon_threadsafe(queue.put_nowait, to_mono_16k(in_data, channels, rate))
                return (None, self._m.paContinue)

            stream = pa.open(format=self._m.paInt16, channels=channels, rate=rate, input=True, input_device_index=int(r.target), frames_per_buffer=rate // 10,
                             stream_callback=callback)
        except Exception as e:
            pa.terminate()
            raise CaptureUnavailable("Windows did not open this input.") from e
        return WasapiStream(pa, stream, loop, queue, channels, rate)

    async def changes(self) -> AsyncIterator[str]:
        """Polls every 2 seconds: the output in use, the default microphone and the list of microphones."""
        last: tuple | None = None
        while True:
            mics, default_in, loop = await asyncio.to_thread(self._list)
            now = (default_in["name"] if default_in else "", loop["name"] if loop else "", tuple(sorted(d["name"] for d in mics)))
            if last is not None:
                if now[1] != last[1] or now[0] != last[0]:
                    yield "server"
                if now[2] != last[2]:
                    yield "source"
            last = now
            await self._sleep(self._poll)

    async def mic_streams(self) -> list[MicStream]:
        return []  # no hint on Windows yet
