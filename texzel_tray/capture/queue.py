"""The pieces of a meeting track on their way to the server. Each piece is sealed on disk (the key of the keyring, as for memos) the moment it is made, so a lost
connection or a restart loses nothing, and it is sent through the same resumable upload as every other recording (`uploader.Transfer`). A recording is closed at
the stop of the meeting, or after a restart for a recording the tray was making when it ended."""

from __future__ import annotations

import json
import logging
import shutil
import time
from collections.abc import Callable
from pathlib import Path

from .. import oggopus
from ..api import NetworkFailure, ServerApi
from ..store import Store, write_atomic
from ..uploader import Delivered, RetryLater, RetrySchedule, Stopped, Transfer, iso_with_offset
from ..vault import SealError

log = logging.getLogger("texzel_tray")


class CaptureQueue:
    def __init__(self, store: Store, api_factory: Callable[[], ServerApi], clock: Callable[[], float] = time.time):
        self.store, self.api_factory, self._clock = store, api_factory, clock
        self._sent: dict[str, set[int]] = {}
        self._attempts: dict[str, int] = {}
        self._next: dict[str, float] = {}
        self.last_error = ""

    @property
    def folder(self) -> Path:
        return self.store.home / "capture"

    @staticmethod
    def _context(rec_id: str, n: int) -> bytes:
        return f"capture:{rec_id}:{n}".encode()

    def _meta(self, rec_id: str) -> dict | None:
        try:
            return json.loads((self.folder / rec_id / "meta.json").read_text())
        except (OSError, ValueError):
            return None

    def _write_meta(self, meta: dict) -> None:
        write_atomic(self.folder / meta["id"] / "meta.json", json.dumps(meta, sort_keys=True).encode())

    def add_piece(self, rec_id: str, piece: oggopus.OpusPiece, started_ms: int) -> None:
        meta = self._meta(rec_id) or {"id": rec_id, "started": started_ms, "pieces": [], "closed": False}
        write_atomic(self.folder / rec_id / f"{piece.n}.ogg", self.store.vault.seal(piece.data, self._context(rec_id, piece.n)))
        if all(p[0] != piece.n for p in meta["pieces"]):
            meta["pieces"].append([piece.n, piece.sha256, piece.packets])
        self._write_meta(meta)

    def finish(self, rec_id: str) -> None:
        """No more pieces: the next send closes the recording."""
        meta = self._meta(rec_id)
        if meta is not None and not meta["closed"]:
            meta["closed"] = True
            self._write_meta(meta)

    def pending(self) -> list[str]:
        return sorted(p.parent.name for p in self.folder.glob("*/meta.json")) if self.folder.is_dir() else []

    def recover(self, active: set[str]) -> list[str]:
        """After a restart: a recording that was not closed and is not being made now is finished with the pieces it has."""
        done = []
        for rec_id in self.pending():
            meta = self._meta(rec_id)
            if meta is not None and not meta["closed"] and rec_id not in active:
                self.finish(rec_id)
                done.append(rec_id)
        return done

    def _discard(self, rec_id: str) -> None:
        shutil.rmtree(self.folder / rec_id, ignore_errors=True)
        for d in (self._sent, self._attempts, self._next):
            d.pop(rec_id, None)

    async def send_pending(self) -> list[str]:
        """Send what waits. Returns the ids of the recordings that the server holds complete now."""
        arrived = []
        t = self._clock()
        rules = (self.store.rules or {}).get("version")
        for rec_id in self.pending():
            if t < self._next.get(rec_id, 0):
                continue
            meta = self._meta(rec_id)
            if meta is None:
                continue
            sent = self._sent.setdefault(rec_id, set())
            if not meta["closed"] and all(p[0] in sent for p in meta["pieces"]):
                continue
            try:
                pieces = [oggopus.OpusPiece(n, self.store.vault.unseal((self.folder / rec_id / f"{n}.ogg").read_bytes(), self._context(rec_id, n)), sha, packets)
                          for n, sha, packets in meta["pieces"]]
            except (SealError, OSError):
                self.last_error = "A meeting piece on this computer did not open. Its key may have changed."
                self._next[rec_id] = t + 3600
                continue
            api = self.api_factory()
            try:
                transfer = Transfer(api)
                if meta["closed"]:
                    def body(count: int, meta=meta) -> dict:
                        return {"chunk_count": count, "started_at": iso_with_offset(meta["started"]), "capture_mode": "meeting", "relay": self.store.relay_id}

                    outcome = await transfer.run(rec_id, pieces, body, relay=self.store.relay_id, rules_version=rules)
                else:
                    outcome = None
                    for p in pieces:
                        if p.n in sent:
                            continue
                        try:
                            outcome = await transfer.send_piece(rec_id, p, "", self.store.relay_id, None, rules)
                        except NetworkFailure as e:
                            outcome = RetryLater(e.reason)
                        if outcome is not None:
                            break
                        sent.add(p.n)
            finally:
                await api.aclose()
            if outcome is None or isinstance(outcome, Delivered):
                self._attempts.pop(rec_id, None)
                if meta["closed"]:
                    self._discard(rec_id)
                    arrived.append(rec_id)
            elif isinstance(outcome, Stopped):
                self.last_error = outcome.message  # the pieces stay on this computer and the owner is told
                self._next[rec_id] = t + 3600
            else:
                n = self._attempts[rec_id] = self._attempts.get(rec_id, 0) + 1
                self._next[rec_id] = t + RetrySchedule.after(n)
        return arrived
