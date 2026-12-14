"""Sends audio to the server as pieces: asks what the server holds, sends the pieces it lacks, closes, and checks that the server says
`complete`. It never trusts its own memory of what it sent. The plan of a recording is written down before anything is sent, so its id and its
pieces are the same after a restart or a retry, which is what lets the server tell "piece 0 again" from "piece 0 with other content"."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field

from . import oggopus
from .api import ApiResponse, NetworkFailure, ServerApi
from .protocol import SegmentRecord, Stamp, segment_packets
from .store import Store


def iso_with_offset(ms: int) -> str:
    """`2026-11-25T14:02:03+05:30`, the form the server asks for."""
    return dt.datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")


class RetrySchedule:
    """How long to wait before the next try, in order: 2, 5, 10 and 30 seconds, then every 60 seconds without end."""

    STEPS = (2.0, 5.0, 10.0, 30.0)
    FOREVER = 60.0

    @classmethod
    def after(cls, attempt: int) -> float:
        return 0.0 if attempt < 1 else (cls.STEPS[attempt - 1] if attempt <= len(cls.STEPS) else cls.FOREVER)

    @classmethod
    def memo_after(cls, attempt: int) -> float:
        """The memo lane tries at once first: 0, 2, 5, 10 and 30 seconds, then every 60."""
        return cls.after(attempt)


@dataclass
class Delivered:
    """The server holds every piece, the close was answered 200 and the resume answer says `complete`. Only now may the relay confirm."""


@dataclass
class RetryLater:
    reason: str
    conflict: bool = False


@dataclass
class Stopped:
    """Do not retry; tell the owner. The audio stays on the recorder. `kind` is token, conflict or rejected."""

    kind: str
    message: str


Outcome = Delivered | RetryLater | Stopped


class Transfer:
    CLOSE_ROUNDS = 3  # a server that keeps losing pieces ends in RetryLater instead of a loop

    def __init__(self, api: ServerApi):
        self.api = api

    async def run(self, recording_id: str, pieces: list[oggopus.OpusPiece], close_body, device: str = "", relay: str = "tray", segment_headers: dict[int, str] | None = None,
                  rules_version: int | None = None) -> Outcome:
        headers = segment_headers or {}
        try:
            first = await self.api.chunks(recording_id)
            if first.status == 401:
                return self._token()
            if first.status == 409:
                return Stopped("conflict", self._conflict(first))
            if first.is_server_failure:
                return RetryLater(f"server error {first.status}")
            if first.status != 404 and not first.ok:
                return Stopped("rejected", f"The server refused the request ({first.status}).")
            held = set(first.json.get("received", [])) if first.ok else set()
            if first.ok and first.json.get("complete") is True and all(p.n in held for p in pieces):
                return Delivered()  # finished before the tray was stopped: nothing to send
            for _ in range(self.CLOSE_ROUNDS):
                for p in pieces:
                    if p.n in held:
                        continue
                    failed = await self.send_piece(recording_id, p, device, relay, headers.get(p.n), rules_version)
                    if failed is not None:
                        return failed
                    held.add(p.n)
                closed = await self.api.close_recording(recording_id, close_body(len(pieces)))
                if closed.status == 401:
                    return self._token()
                if closed.is_server_failure:
                    return RetryLater(f"server error {closed.status}")
                if closed.status == 409 and closed.error == "chunks missing":
                    held -= set(closed.json.get("missing", []))  # the server lacks pieces it should have: send them again and close again
                    continue
                if closed.status == 409:
                    return Stopped("conflict", self._conflict(closed))
                if not closed.ok:
                    return Stopped("rejected", f"The server refused the close ({closed.status}).")
                check = await self.api.chunks(recording_id)
                if check.is_server_failure:
                    return RetryLater(f"server error {check.status}")
                if check.ok and check.json.get("complete") is True:
                    return Delivered()
                if check.status == 401:
                    return self._token()
                held = set(check.json.get("received", [])) if check.ok else set()
            return RetryLater("the server does not hold every piece yet", conflict=True)
        except NetworkFailure as e:
            return RetryLater(e.reason)

    async def send_piece(self, recording_id: str, p: oggopus.OpusPiece, device: str, relay: str, segments: str | None = None, rules_version: int | None = None) -> Outcome | None:
        """Sends one piece. None means the server has it; anything else ends the run."""
        for attempt in range(2):
            res = await self.api.put_piece(recording_id, p.n, p.data, p.sha256, device=device, relay=relay, segments=segments, rules_version=rules_version)
            if res.status in (200, 201):
                return None
            if res.status == 401:
                return self._token()
            if res.status == 409 and res.error == "recording is already closed":
                check = await self.api.chunks(recording_id)  # a close that got through before the answer was heard: fine when the server holds this piece
                if check.ok and p.n in check.json.get("received", []):
                    return None
            if res.status == 409:
                return Stopped("conflict", self._conflict(res))
            if res.is_server_failure:
                return RetryLater(f"server error {res.status}")
            if res.status == 422 and attempt == 0:
                continue  # a bad checksum may be a damaged read: send again once
            return Stopped("rejected", f"The server refused a piece ({res.status}). {res.error}".strip())
        return Stopped("rejected", "The server refused a piece twice.")

    @staticmethod
    def _token() -> Stopped:
        return Stopped("token", "The server did not accept the sign in of this computer. Pair this computer again.")

    @staticmethod
    def _conflict(res: ApiResponse) -> str:
        return ("The server will not take this recording again (it is closed, in Trash or deleted there)." if not res.error
                else f"The server will not take this recording: {res.error}.")


# ---------------------------------------------------------------- plans: what goes to the server as one recording


@dataclass
class PlanSegment:
    recording_id: str
    seq: int
    sha256: str
    packets: int
    wall_start_ms: int
    length_ms: int
    data: bytes | None = None  # the stored bytes once read and checked; not kept across a restart

    @property
    def ref(self) -> dict:
        return {"recording_id": self.recording_id, "seqs": [self.seq]}

    def to_json(self) -> dict:
        return {"rec": self.recording_id, "seq": self.seq, "sha": self.sha256, "packets": self.packets, "wall": self.wall_start_ms, "len": self.length_ms}

    @staticmethod
    def of(m: dict) -> PlanSegment:
        return PlanSegment(m["rec"], m["seq"], m["sha"], m["packets"], m["wall"], m["len"])


@dataclass
class UploadPlan:
    """The segments of one wearable recording that were pulled together, or one memo. Pieces are numbered in segment order, one segment to a piece."""

    id: str  # `<device>-<recording>` for a memo, `<device>-<recording>-<first segment>` for the rest
    device_id: str
    klass: str  # instruction, context or normal
    segments: list[PlanSegment]
    context_for: str | None = None
    pressed_ms: int | None = None
    released_ms: int | None = None
    rules_version: int | None = None  # the recording rules version this computer held when the plan was made: what the recording is captured with
    extra: dict = field(default_factory=dict)

    @property
    def is_memo(self) -> bool:
        return self.klass == "instruction"

    @property
    def newest_first(self) -> bool:
        """The conversation before a memo is read from the recorder and sent newest piece first (priority plan 2.2)."""
        return self.klass == "context"

    @property
    def send_order(self) -> list[PlanSegment]:
        return list(reversed(self.segments)) if self.newest_first else list(self.segments)

    @property
    def started_ms(self) -> int:
        return self.segments[0].wall_start_ms

    def to_json(self) -> dict:
        d = {"device": self.device_id, "class": self.klass, "segs": [s.to_json() for s in self.segments]}
        for key, val in (("context_for", self.context_for), ("pressed", self.pressed_ms), ("released", self.released_ms), ("rules", self.rules_version)):
            if val is not None:
                d[key] = val
        return d

    @staticmethod
    def of(plan_id: str, m: dict) -> UploadPlan:
        return UploadPlan(plan_id, m["device"], m["class"], [PlanSegment.of(s) for s in m["segs"]], m.get("context_for"), m.get("pressed"), m.get("released"), m.get("rules"))

    @staticmethod
    def server_id(device_id: str, recording_id: str) -> str:
        return f"{device_id}-{recording_id}"


class RelayUploader:
    def __init__(self, api_factory, store: Store):
        self.api_factory = api_factory
        self.store = store

    @property
    def relay_id(self) -> str:
        return self.store.relay_id

    def plan(self, offered: list[SegmentRecord], wall_ms, skip: set[str]) -> list[UploadPlan]:
        """Turns the segments one wearable offered into plans. A memo is a plan each; the rest are grouped by wearable recording and class, in the
        order offered. A segment already in a plan, or delivered and waiting only for its confirmation, is left out."""
        in_plans = {f"{p['device']}/{s['rec']}/{s['seq']}" for p in self.store.plans.values() for s in p["segs"]}
        groups: dict[str, list[SegmentRecord]] = {}
        for s in offered:
            k = f"{s.device_id}/{s.key}"
            if s.state != "new" or k in skip or k in in_plans:
                continue
            g = f"m/{s.recording_id}" if s.is_memo else f"{s.klass}/{s.recording_id}/{s.context_for or ''}"
            groups.setdefault(g, []).append(s)
        plans = []
        for segs in groups.values():
            segs.sort(key=lambda s: s.seq)
            first = segs[0]
            pid = UploadPlan.server_id(first.device_id, first.recording_id) + ("" if first.is_memo else f"-{first.seq}")
            plans.append(UploadPlan(
                pid, first.device_id, first.klass,
                [PlanSegment(s.recording_id, s.seq, s.sha256, s.packets, wall_ms(s), s.length_ms) for s in segs],
                UploadPlan.server_id(first.device_id, first.context_for) if first.context_for else None,
                self._wall(first.pressed_at, wall_ms(first), first), self._wall(first.released_at, wall_ms(first), first), (self.store.rules or {}).get("version")))
        return plans

    @staticmethod
    def _wall(at: Stamp | None, segment_wall_ms: int, seg: SegmentRecord) -> int | None:
        return None if at is None else segment_wall_ms + (at.mono_ms - seg.start.mono_ms)

    def remember(self, p: UploadPlan) -> None:
        self.store.plans[p.id] = p.to_json()

    def forget(self, p: UploadPlan) -> None:
        self.store.plans.pop(p.id, None)

    def unfinished(self) -> list[UploadPlan]:
        return [UploadPlan.of(k, v) for k, v in self.store.plans.items()]

    async def send(self, p: UploadPlan) -> Outcome:
        """Send one plan whose segments all have their bytes. On Delivered the plan is forgotten."""
        pieces, headers = [], {}
        for i, s in enumerate(p.segments):
            frames = segment_packets(s.data or b"")
            pieces.append(oggopus.piece(i, frames))
            headers[i] = json.dumps([{"index": s.seq, "start": iso_with_offset(s.wall_start_ms), "packets": len(frames)}])
        api = self.api_factory()
        try:
            def body(count: int) -> dict:
                b = {"chunk_count": count, "started_at": iso_with_offset(p.started_ms), "capture_mode": "manual" if p.is_memo else "continuous", "device": p.device_id, "relay": self.relay_id}
                if p.klass != "normal":
                    b["class"] = p.klass
                if p.context_for:
                    b["context_for"] = p.context_for
                if p.pressed_ms is not None:
                    b["ptt_pressed_at"] = iso_with_offset(p.pressed_ms)
                if p.released_ms is not None:
                    b["ptt_released_at"] = iso_with_offset(p.released_ms)
                return b

            outcome = await Transfer(api).run(p.id, list(reversed(pieces)) if p.newest_first else pieces, body, p.device_id, self.relay_id, headers, p.rules_version)
            if isinstance(outcome, Delivered):
                self.forget(p)
            return outcome
        finally:
            await api.aclose()
