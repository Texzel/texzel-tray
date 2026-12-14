"""The memo from the computer (the Instruction hotkey): tap to start, speak, tap to stop. The audio is encoded as 16 kHz mono
Opus in 20 ms frames, written to disk first (so a restart or a lost connection loses nothing), and sent as class `instruction` through the same upload lane
as a wearable's memo: tried at once, then after 2, 5, 10 and 30 seconds, then every 60.

The hotkey itself is a command (`texzel-tray memo`) the owner binds in the desktop's own shortcut settings, because Wayland gives an app no global shortcut; the
tray menu has the same entry, and `pynput` can add a real hotkey on X11, Windows and macOS (service.py)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

from . import oggopus
from .api import ServerApi
from .store import Store, write_atomic
from .vault import SealError
from .uploader import Delivered, RetrySchedule, Stopped, Transfer, iso_with_offset

RATE = 16000
FRAME = 320  # 20 ms
PIECE_FRAMES = 1500  # 30 s a piece, as the phone cuts them


def encode_pcm(pcm: bytes) -> list[bytes]:
    """16 kHz mono signed 16 bit little endian PCM to Opus packets of 20 ms (needs `soundfile`, the `memo` extra: libsndfile, LGPL, writes the stream).

    One frame of silence goes after the speech so the encoder's last short packet (10 ms) holds only silence, and that packet is dropped."""
    import io

    import numpy as np
    import soundfile as sf

    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2")
    samples = samples[: len(samples) // FRAME * FRAME]
    if not len(samples):
        return []
    out = io.BytesIO()
    with sf.SoundFile(out, "w", samplerate=RATE, channels=1, format="OGG", subtype="OPUS") as f:
        f.write(np.concatenate([samples, np.zeros(FRAME, "<i2")]))
    return [p for p in oggopus.packets_of(out.getvalue()) if oggopus.is_20ms(p)]


class MicSource:
    """The microphone through PortAudio (`sounddevice`, the `memo` extra). `start`, then `stop` returns everything heard as PCM."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []
        self._stream = None

    def start(self) -> None:
        import sounddevice as sd

        def on_audio(indata, frames, time_info, status):  # noqa: ARG001
            self._chunks.append(bytes(indata))

        self._stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", callback=on_audio)
        self._stream.start()

    def stop(self) -> bytes:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
        out, self._chunks = b"".join(self._chunks), []
        return out


class MemoRecorder:
    def __init__(self, store: Store, api_factory: Callable[[], ServerApi], clock: Callable[[], float] = time.time, source_factory: Callable[[], object] = MicSource):
        self.store, self.api_factory, self._clock, self._source_factory = store, api_factory, clock, source_factory
        self._source = None
        self._started: float | None = None
        self.last_error = ""
        self._attempts: dict[str, int] = {}
        self._next: dict[str, float] = {}
        self.last_outcome = ""

    @property
    def folder(self) -> Path:
        return self.store.home / "memos"

    @staticmethod
    def _context(memo_id: str, n: int) -> bytes:
        return f"memo:{memo_id}:{n}".encode()

    @property
    def recording(self) -> bool:
        return self._started is not None

    @property
    def max_s(self) -> int:
        return int(((self.store.policy or {}).get("ptt") or {}).get("max_s", 60))

    def start(self) -> None:
        self._source = self._source_factory()
        self._source.start()
        self._started = self._clock()
        self.last_error = ""

    def stop(self) -> str | None:
        """Ends the capture and keeps it for sending. Returns the memo's id, or None when nothing was heard."""
        if self._started is None:
            return None
        pressed, released = self._started, self._clock()
        self._started = None
        pcm = self._source.stop()
        self._source = None
        packets = encode_pcm(pcm)
        if not packets:
            return None
        memo_id = f"{self.store.relay_id}-memo-{int(pressed * 1000)}"
        d = self.folder / memo_id
        pieces = [oggopus.piece(n, packets[i : i + PIECE_FRAMES]) for n, i in enumerate(range(0, len(packets), PIECE_FRAMES))]
        for p in pieces:
            write_atomic(d / f"{p.n}.ogg", self.store.vault.seal(p.data, self._context(memo_id, p.n)))  # sealed at rest
        write_atomic(d / "meta.json", json.dumps({"id": memo_id, "pressed": int(pressed * 1000), "released": int(released * 1000), "pieces": [[p.n, p.sha256, p.packets] for p in pieces]}).encode())
        return memo_id

    def toggle(self) -> bool:
        """The hotkey: start when idle, stop when recording. Returns whether a capture is running now."""
        if self.recording:
            self.stop()
            return False
        self.start()
        return True

    def check_cap(self) -> bool:
        """A capture that is never stopped ends at the length cap and is still sent. True when it ended now."""
        if self._started is not None and self._clock() - self._started >= self.max_s:
            self.stop()
            return True
        return False

    def pending(self) -> list[str]:
        return sorted(p.parent.name for p in self.folder.glob("*/meta.json")) if self.folder.is_dir() else []

    async def send_pending(self) -> list[str]:
        """Sends every memo that is waiting, each on its own retry schedule. Returns the ids that arrived."""
        arrived = []
        t = self._clock()
        for memo_id in self.pending():
            if t < self._next.get(memo_id, 0):
                continue
            meta = json.loads((self.folder / memo_id / "meta.json").read_text())
            try:
                pieces = [oggopus.OpusPiece(n, self.store.vault.unseal((self.folder / memo_id / f"{n}.ogg").read_bytes(), self._context(memo_id, n)), sha, packets)
                          for n, sha, packets in meta["pieces"]]
            except SealError:
                self.last_error = "A memo on this computer did not open. Its key may have changed."
                self._next[memo_id] = t + 3600
                continue
            api = self.api_factory()
            try:
                def body(count: int, meta=meta) -> dict:
                    return {"chunk_count": count, "started_at": iso_with_offset(meta["pressed"]), "capture_mode": "manual", "class": "instruction",
                            "ptt_pressed_at": iso_with_offset(meta["pressed"]), "ptt_released_at": iso_with_offset(meta["released"]), "relay": self.store.relay_id}

                outcome = await Transfer(api).run(memo_id, pieces, body, relay=self.store.relay_id, rules_version=(self.store.rules or {}).get("version"))
            finally:
                await api.aclose()
            if isinstance(outcome, Delivered):
                for f in (self.folder / memo_id).iterdir():
                    f.unlink()
                (self.folder / memo_id).rmdir()
                self._attempts.pop(memo_id, None)
                self.last_outcome = "The memo reached the server."
                arrived.append(memo_id)
            elif isinstance(outcome, Stopped):
                self.last_error = outcome.message  # the memo stays on this computer, in the memos folder, and the owner is told
                self._next[memo_id] = t + 3600
            else:
                n = self._attempts[memo_id] = self._attempts.get(memo_id, 0) + 1
                self._next[memo_id] = t + RetrySchedule.memo_after(n)
        return arrived
