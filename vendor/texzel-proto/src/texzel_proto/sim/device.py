"""A simulated wearable (WP-26): pairs, records, holds segments, advertises by schedule and obeys the relay protocol.

It runs on a fake clock, so a test can live through two hours without waiting, and it speaks the messages of
`texzel_proto` (the same fixtures feed the firmware tests). It models what the firmware plan promises, not audio: a segment
carries a size and a short payload whose SHA-256 is the segment's hash.

What it covers: segment states (new, sent, confirmed) and the deletion chain, the advertising schedule with its reset events, the
upload policies and send order, the memo gesture (priority class, context marking, ptt span, guards), storage full handling and the
anchors a relay needs. Every on board check that needs a real radio, card or microphone stays waiting on hardware."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from texzel_proto import advert, schedule, transfer
from texzel_proto import models as m

TAP_WINDOW_MS = 400  # a second tap inside this is a double tap (Record Start), not the end of a memo
BYTES_PER_S = 4200  # Opus at 32 kbit/s plus 4 byte headers: about 15 MB an hour


class Clock:
    def __init__(self, start_ms: int = 0):
        self.ms = start_ms

    def advance(self, seconds: float) -> None:
        self.ms += int(seconds * 1000)


@dataclass
class Segment:
    rec: m.SegmentRecord
    size: int
    audio_held: bool = True  # False once the deletion chain freed it
    sent_ms: int | None = None
    data: bytes | None = None  # the stored bytes, when a test gave the segment real ones (SimDevice.attach_bytes)

    @property
    def key(self) -> tuple[str, int]:
        return (self.rec.recording_id, self.rec.seq)


@dataclass
class Capture:
    """A memo being captured: audio buffered from the first press edge."""

    pressed: m.Stamp
    rec_id: str
    speech_ms: int = 0
    length_ms: int = 0
    first_speech_ms: int | None = None
    ambient_from: int = 0  # the ambient segment's length at the press, for the ptt span


def capability(model: str = "Omi DK2", board: str = "xiao_sense", storage_gb: int = 32, device_id: str = "sim-1", storage_bytes: int | None = None, **over) -> m.CapabilityRecord:
    size = storage_bytes or storage_gb * 10**9
    data = dict(
        device_id=device_id, model=model, board=board, fw_version="0.1.0",
        storage=dict(kind="sd_card", bytes=size, removable=True, card_detect=False, hours=size // (15 * 10**6)),
        mic=dict(kind="pdm", hw_wake=False), wifi=False, motion=True, ram_tier="small", battery_sensing=True, buttons=1,
        ptt=dict(gestures=["tap_tap", "hold"], max_s=120, haptic=False),
    )
    data.update(over)
    return m.validate("capability", data)


class SimDevice:
    def __init__(self, cap: m.CapabilityRecord | None = None, clock: Clock | None = None, policy: m.Policy | None = None, segment_s: int = 600):
        self.cap = cap or capability()
        self.clock = clock or Clock()
        self.policy = policy or m.default_policy()
        self.segment_s = segment_s
        self.boot_ms = self.clock.ms
        self.offset_ms = 0  # wall clock minus monotonic, set by set_time
        self.corrected = False
        self.segments: list[Segment] = []
        self.held_by: str | None = None
        self.relays: list[str] = []
        self.order_version = 0
        self.last_relay_ms: int | None = None
        self.reset_ms: int | None = self.clock.ms  # power on counts as a reset event
        self.press_ms: int | None = None  # second press of the oldest unacknowledged memo
        self.charging = False
        self.battery_pct = 100
        self.storage_state: m.StorageState = "ok"
        self.lost = 0
        self.last_pull_ms: int | None = None
        self._offer_allowed: tuple[str | None, bool] = (None, False)
        self.notes: list[m.BaseModel] = []  # notifications waiting for the relay
        self.feedback: list[str] = []  # "pulse" at a start, "double" at a stop, "long" for a discarded capture
        self.capture: Capture | None = None
        self.ambient_ms = 0  # length of the open ambient segment
        self.ambient_seq = 0
        self.ambient_id = "r0"
        self._ambient_start: m.Stamp | None = None
        self._ambient_span: list[int] | None = None
        self._rec_n = 0
        self.warned = False
        self.recording = False
        self.powered = True
        self.trace: list[str] = []  # what left the recorder, in order: a power off writes "ack power_off" and then "power off"

    # ------------------------------------------------------------------ time

    @property
    def mono_ms(self) -> int:
        return self.clock.ms - self.boot_ms

    def stamp(self) -> m.Stamp:
        return m.Stamp(clock_ms=self.mono_ms + self.offset_ms, mono_ms=self.mono_ms)

    def advance(self, seconds: float) -> None:
        """Move the fake clock, ending a capture that ran past its cap and sealing ambient segments that fill."""
        end = self.clock.ms + int(seconds * 1000)
        while self.clock.ms < end:
            step = min(end - self.clock.ms, 1000)
            if self.capture:
                step = min(step, self.policy.ptt.max_s * 1000 - self.capture.length_ms)  # land exactly on the cap
            self.clock.ms += step
            if self.capture:
                self.capture.length_ms += step
                if self.capture.length_ms >= self.policy.ptt.max_s * 1000:
                    self._finish_capture()  # never stopped: ends at the cap and is still sent
                self._guard()

    def _guard(self) -> None:
        c = self.capture
        if c and c.first_speech_ms is None and c.length_ms >= self.policy.ptt.discard_without_speech_s * 1000:
            self.capture = None
            self.feedback.append("long")

    # ------------------------------------------------------------------ advertising

    def adv(self) -> schedule.Adv:
        now = self.clock.ms
        since_relay = (now - (self.last_relay_ms if self.last_relay_ms is not None else self.boot_ms)) // 1000
        since_reset = None if self.reset_ms is None else (now - self.reset_ms) // 1000
        since_press = None if self.press_ms is None else (now - self.press_ms) // 1000
        if self.held_by:
            return schedule.Adv("held", 0)
        return schedule.at(self.policy, since_relay, since_reset, since_press)

    def reset_event(self) -> None:
        """Speech, a button press, the charger, a full segment above 80% or motion: back to fast advertising."""
        self.reset_ms = self.clock.ms

    # ------------------------------------------------------------------ recording

    def _new_rec(self) -> str:
        self._rec_n += 1
        return f"r{self._rec_n}"

    def used_bytes(self) -> int:
        return sum(s.size for s in self.segments if s.audio_held)

    def used_pct(self) -> int:
        return self.used_bytes() * 100 // self.cap.storage.bytes

    def _add(self, rec_id: str, seq: int, start: m.Stamp, length_ms: int, tag: str, klass: m.Klass, **extra) -> Segment:
        payload = f"{self.cap.device_id}/{rec_id}/{seq}/{tag}".encode()
        wall = start.clock_ms if self.corrected else None
        rec = m.SegmentRecord(
            device_id=self.cap.device_id, recording_id=rec_id, seq=seq, start=start, length_ms=length_ms, packets=max(1, length_ms // 20),
            sha256=hashlib.sha256(payload).hexdigest(), state="new", klass=klass, wall_start_ms=wall, **extra,
        )
        seg = Segment(rec=rec, size=length_ms * BYTES_PER_S // 1000)
        self.segments.append(seg)
        return seg

    def speak(self, seconds: float) -> None:
        """Speech the detector would keep. It goes to the ambient recording (which never stops) and, during a memo capture, to the memo."""
        remaining = int(seconds * 1000)
        self.recording = True
        self.reset_event()
        if self.capture and self.capture.first_speech_ms is None:
            self.capture.first_speech_ms = self.capture.length_ms
        if self.capture:
            self.capture.speech_ms += remaining
        while remaining > 0:
            if self._ambient_start is None:
                self._ambient_start = self.stamp()
                self.ambient_ms = 0
                self.ambient_id = self.ambient_id if self.ambient_seq else self._new_rec()
            room = self.segment_s * 1000 - self.ambient_ms
            take = min(room, remaining)
            self.ambient_ms += take
            remaining -= take
            self.advance(take / 1000)
            if self.ambient_ms >= self.segment_s * 1000:
                self._seal_ambient()
        self._check_storage()

    def _seal_ambient(self) -> None:
        if self._ambient_start is None or self.ambient_ms <= 0:
            return
        span = None
        if self._ambient_span:
            lo, hi = self._ambient_span
            span = m.PttSpan(start_ms=min(lo, self.ambient_ms), end_ms=min(max(hi, lo + 1), self.ambient_ms))
        if self.storage_state in ("no_storage", "full"):
            lost = None  # nothing could be written; the audio is gone and the gap is logged
        else:
            lost = self._add(self.ambient_id, self.ambient_seq, self._ambient_start, self.ambient_ms, "ambient", "normal", ptt_span=span)
            self.ambient_seq += 1
        if lost is None:
            self.notes.append(m.NoteGap(start=self._ambient_start, end=self.stamp()))
        self._ambient_start = None
        self._ambient_span = None
        self.ambient_ms = 0
        self._make_room()

    def _check_storage(self) -> None:
        pct = self.used_pct()
        if pct >= self.policy.storage.warn_pct and not self.warned:
            self.warned = True
            self.notes.append(m.NoteStorage(level="warn", used_pct=pct))
            self.reset_event()
        if pct >= self.policy.storage.full_pct:
            self._make_room()

    def _make_room(self) -> None:
        """Storage at the full level: reclaim confirmed audio, then apply the owner's policy. Unconfirmed audio is never silently lost."""
        full = self.policy.storage.full_pct
        if self.used_pct() < full:
            if self.storage_state == "full":
                self.storage_state = "ok"
            return
        self.reclaim()
        if self.used_pct() < full:
            return
        if self.policy.storage.on_full == "stop":
            if self.storage_state != "full":
                self.storage_state = "full"
                self.notes.append(m.NoteStorage(level="full", used_pct=self.used_pct()))
            return
        # emergency relaxed order: a sent segment is on a relay, so it may go; oldest first
        for s in sorted((s for s in self.segments if s.audio_held and s.rec.state == "sent"), key=lambda s: s.rec.start.mono_ms):
            if self.used_pct() < full:
                return
            s.audio_held = False
        for s in sorted((s for s in self.segments if s.audio_held and s.rec.state == "new" and s.rec.klass == "normal"), key=lambda s: s.rec.start.mono_ms):
            if self.used_pct() < full:
                return
            s.audio_held = False
            self.lost += 1
            self.notes.append(m.NoteLost(recording_id=s.rec.recording_id, seqs=[s.rec.seq]))

    def reclaim(self) -> int:
        """Free the audio of confirmed segments. Done in a batch, while charging when possible, to spare flash wear."""
        freed = 0
        for s in self.segments:
            if s.rec.state == "confirmed" and s.audio_held:
                s.audio_held = False
                freed += s.size
        return freed

    def set_charging(self, on: bool) -> None:
        if on and not self.charging:
            self.reset_event()
            self.reclaim()
        self.charging = on

    # ------------------------------------------------------------------ the memo gesture (priority plan 1.3 and 2.1)

    def press(self) -> None:
        """A button press. tap_tap: the first starts a capture, the second ends it (inside 400 ms it is a double tap and the capture is dropped)."""
        self.reset_event()
        if self.policy.ptt.gesture == "hold":
            self._start_capture()
            return
        c = self.capture
        if c is None:
            self._start_capture()
        elif c.length_ms < TAP_WINDOW_MS:
            self.capture = None  # a double tap is Record Start: no memo is left behind
        else:
            self._finish_capture()

    def release(self) -> None:
        if self.policy.ptt.gesture == "hold" and self.capture:
            self._finish_capture()

    def _start_capture(self) -> None:
        # seal the ambient segment so the last words before the press sit in a finished, hashable segment
        self._seal_ambient()
        self.capture = Capture(pressed=self.stamp(), rec_id=self._new_rec())
        self.feedback.append("pulse")

    def _finish_capture(self) -> None:
        c = self.capture
        if c is None:
            return
        self.capture = None
        if c.first_speech_ms is None:
            self.feedback.append("long")
            return
        released = self.stamp()
        length = max(c.length_ms, 20)
        # the context window: ambient segments still new or sent that end inside the window before the press
        window_ms = self.policy.ptt.context_window_s * 1000
        for s in self.segments:
            r = s.rec
            ends = r.start.mono_ms + r.length_ms
            if r.klass == "normal" and r.state in ("new", "sent") and ends >= c.pressed.mono_ms - window_ms and r.start.mono_ms < c.pressed.mono_ms:
                s.rec = r.model_copy(update={"klass": "context", "context_for": c.rec_id})
        self._add(c.rec_id, 0, c.pressed, length, "memo", "instruction", ptt_pressed_at=c.pressed, ptt_released_at=released)
        # the ambient recorder kept running underneath: the part written since the press is the ptt span the server cuts
        self._ambient_span = [0, self.ambient_ms] if self._ambient_start is not None and self.ambient_ms else None
        if self.press_ms is None:
            self.press_ms = self.clock.ms
        self.feedback.append("double")
        if self.held_by:
            self.notes.append(m.NotePriorityReady(recording_id=c.rec_id, segments=[0]))

    # ------------------------------------------------------------------ relay side

    def pending(self) -> m.Pending:
        memos = [s for s in self.segments if s.rec.klass == "instruction" and s.rec.state == "new"]
        ctx = [s for s in self.segments if s.rec.klass == "context" and s.rec.state == "new"]
        oldest = min((s.rec.ptt_released_at for s in memos), key=lambda t: t.mono_ms, default=None)
        return m.Pending(instruction=len(memos), context=len(ctx), oldest_instruction_at=oldest)

    def status(self) -> m.DeviceStatus:
        unconfirmed = sum(1 for s in self.segments if s.rec.state in ("new", "sent"))
        return m.DeviceStatus(
            device_id=self.cap.device_id, at=self.stamp(), battery_pct=self.battery_pct, charging=self.charging,
            storage=m.StorageStatus(state=self.storage_state, used_bytes=self.used_bytes(), total_bytes=self.cap.storage.bytes, worst_stall_ms=0, unconfirmed=unconfirmed, lost_unconfirmed=self.lost),
            pending=self.pending(), adv_phase=self.adv().phase,
            recording=self.recording, policy_version=self.policy.version,
        )

    def connect(self, relay_id: str) -> tuple[m.CapabilityRecord, m.DeviceStatus]:
        """A relay connects: the device reads out its capability record and status (which carries `pending`)."""
        self.held_by = relay_id
        self.last_relay_ms = self.clock.ms
        if relay_id not in self.relays:
            self.relays = (self.relays + [relay_id])[:4]
        return self.cap, self.status()

    def disconnect(self) -> None:
        self.held_by = None
        self.last_relay_ms = self.clock.ms

    def take_notes(self) -> list[m.BaseModel]:
        out, self.notes = self.notes, []
        return out

    def _backlog_allowed(self, reason: str) -> bool:
        mode = self.policy.upload.mode
        if reason == "manual":
            return True
        if mode == "immediate":
            return True
        if mode == "charging":
            return self.charging
        if mode == "bursts":
            due = self.last_pull_ms is None or self.clock.ms - self.last_pull_ms >= self.policy.upload.burst_minutes * 60000
            return reason == "burst" or (reason == "connect" and due)
        return False  # manual policy: only when the owner taps Sync

    def _ordered(self, reason: str, allowed: bool | None = None) -> tuple[list[Segment], bool]:
        """The segments offered now in send order, and whether the upload policy let the backlog through (`allowed` fixes that answer). Changes nothing."""
        new = [s for s in self.segments if s.rec.state == "new" and s.audio_held]
        memos = sorted((s for s in new if s.rec.klass == "instruction"), key=lambda s: s.rec.start.mono_ms)
        ctx = sorted((s for s in new if s.rec.klass == "context"), key=lambda s: -s.rec.start.mono_ms)
        out = memos + ctx
        if allowed is None:
            allowed = self._backlog_allowed(reason)
        if allowed:
            out += sorted((s for s in new if s.rec.klass == "normal"), key=lambda s: s.rec.start.mono_ms)
        return out, allowed

    def pull(self, reason: str = "connect") -> list[m.SegmentRecord]:
        """What the device offers the relay now, in send order: memos (oldest first), then their context (newest first), then the backlog
        by policy (oldest first). A memo and its context ignore the upload policy; a memo is never refused for space."""
        out, allowed = self._ordered(reason)
        if allowed:
            self.last_pull_ms = self.clock.ms
        for s in out:
            if s.sent_ms is None:
                s.sent_ms = self.clock.ms
        return [s.rec for s in out]

    def offer(self, cmd: m.CmdOffer) -> m.NoteOffer:
        """The answer to `offer` (WP-29b): one page of what `pull` would give, with each segment's size. Only the first page counts as a pull
        (it restarts the burst timer), so a relay that pages through a long list sees the same list on every page."""
        # later pages keep the decision of page 0 of the same ask: page 0 moved the burst timer, which must not change the list under the relay
        keep = self._offer_allowed[1] if cmd.start > 0 and self._offer_allowed[0] == cmd.tag else None
        out, allowed = self._ordered(cmd.reason, keep)
        if cmd.start == 0:
            self._offer_allowed = (cmd.tag, allowed)
        page = out[cmd.start : cmd.start + m.OFFER_PAGE]
        if cmd.start == 0:
            if allowed:
                self.last_pull_ms = self.clock.ms
            for s in out:
                if s.sent_ms is None:
                    s.sent_ms = self.clock.ms
        return m.NoteOffer(tag=cmd.tag, start=cmd.start, total=len(out), segments=[self._offered(s) for s in page])

    @staticmethod
    def _offered(s: Segment) -> m.OfferedSegment:
        data = s.rec.model_dump(by_alias=True, exclude={"protocol", "device_id"})
        return m.OfferedSegment.model_validate({**data, "size": s.size}, strict=False)

    # ------------------------------------------------------------------ the advertisement's manufacturer data (advert.py)

    def holder_index(self) -> int | None:
        """The holding relay's place in this recorder's own order; one past the list for a relay that is not in it; None when nothing holds it."""
        if not self.held_by:
            return None
        return self.relays.index(self.held_by) if self.held_by in self.relays else len(self.relays)

    def adv_rank(self) -> int:
        new = [s.rec for s in self.segments if s.rec.state == "new" and s.audio_held]
        return advert.rank(
            sum(r.klass == "instruction" for r in new), sum(r.klass == "context" for r in new), sum(r.klass == "normal" for r in new),
            self.used_pct() >= self.policy.storage.warn_pct,
        )

    def adv_payload(self) -> bytes:
        """The three bytes after the company id: layout version, holder, rank."""
        return advert.payload(self.holder_index(), self.adv_rank())

    def attach_bytes(self, recording_id: str, seq: int, data: bytes) -> None:
        """Give a segment real stored bytes (WP-34c): its size and sha256 become theirs, so a relay can read it with `read_segment`."""
        s = self.segment(recording_id, seq)
        if s is None:
            raise KeyError((recording_id, seq))
        s.data, s.size = data, len(data)
        s.rec = s.rec.model_copy(update={"sha256": hashlib.sha256(data).hexdigest()})

    def read(self, cmd: m.CmdReadSegment) -> tuple[m.NoteSegmentRead, list[bytes]]:
        """The answer to `read_segment`: the note, then the frames for the data characteristic (none unless status is ok). Reading changes
        nothing; a segment whose audio was freed, or that has no bytes attached, is `gone`."""
        s = self.segment(cmd.recording_id, cmd.seq)
        data = s.data if s is not None and s.audio_held else None
        status, size, n, frames = transfer.read_range(data, cmd.offset, cmd.length, cmd.chunk, cmd.tag)
        note = m.NoteSegmentRead(recording_id=cmd.recording_id, seq=cmd.seq, tag=cmd.tag, size=size, offset=cmd.offset if status == "ok" else 0, length=n, status=status)
        return note, frames

    def _find(self, ref: m.SegmentRef) -> list[Segment]:
        return [s for s in self.segments if s.rec.recording_id == ref.recording_id and s.rec.seq in ref.seqs]

    def apply(self, cmd: m.Command) -> dict:
        """Obey one command from the holding relay. Returns what changed, for the relay's log."""
        if not self.powered:
            raise RuntimeError("the recorder is powered off")
        if isinstance(cmd, m.CmdMarkSent):
            n = 0
            for ref in cmd.segments:
                for s in self._find(ref):
                    if s.rec.state == "new":
                        s.rec = s.rec.model_copy(update={"state": "sent"})
                        n += 1
            return {"sent": n, "ack": m.NoteAck(cmd="mark_sent", segments=cmd.segments)}
        if isinstance(cmd, m.CmdConfirm):
            n = 0
            for ref in cmd.segments:
                for s in self._find(ref):
                    if s.rec.state != "confirmed":
                        s.rec = s.rec.model_copy(update={"state": "confirmed"})
                        n += 1
            if self.charging:
                self.reclaim()
            return {"confirmed": n, "ack": m.NoteAck(cmd="confirm", segments=cmd.segments)}
        if isinstance(cmd, m.CmdReadSegment):
            note, frames = self.read(cmd)
            return {"read": note, "frames": frames}
        if isinstance(cmd, m.CmdOffer):
            return {"offer": self.offer(cmd)}
        if isinstance(cmd, m.CmdAckPriority):
            acked = set(cmd.recording_ids)
            waiting = [s for s in self.segments if s.rec.klass == "instruction" and s.rec.state == "new" and s.rec.recording_id not in acked]
            # the priority schedule ends when no memo waits; otherwise it restarts from the oldest memo still waiting
            self.press_ms = None if not waiting else self.boot_ms + min(s.rec.ptt_released_at.mono_ms for s in waiting)
            return {"priority": bool(waiting)}
        if isinstance(cmd, m.CmdSetPolicy):
            self.policy = cmd.policy  # applies to the next recording; one in progress keeps its rules
            return {"policy_version": self.policy.version}
        if isinstance(cmd, m.CmdSetOrder):
            self.relays, self.order_version = list(cmd.relays), cmd.version
            return {"order": self.relays}
        if isinstance(cmd, m.CmdHandover):
            self.held_by = cmd.relay_id
            return {"held_by": cmd.relay_id}
        if isinstance(cmd, m.CmdRelease):
            self.disconnect()
            return {"held_by": None}
        if isinstance(cmd, m.CmdSetTime):
            self.offset_ms = cmd.wall_ms - self.mono_ms
            self.corrected = True
            return {"clock_ms": self.stamp().clock_ms}
        if isinstance(cmd, m.CmdFormat):
            if self.storage_state in ("foreign_card", "blank_card"):
                self.storage_state = "ok"
            return {"storage": self.storage_state}
        if isinstance(cmd, m.CmdPowerOff):
            if not m.can_power_off(self.cap.board):
                return {"refused": "not_supported"}  # no acknowledgement: the relay sees none, and the recorder stays on
            ack = m.NoteAck(cmd="power_off")
            self.trace += ["ack power_off", "power off"]  # the acknowledgement is handed to the relay before the power goes, never after
            self.powered = False
            self.disconnect()
            return {"ack": ack, "powered_off": True}
        if isinstance(cmd, m.CmdSigned):  # WP-SEC10: the relay writes `wire` to an enrolled recorder as it is. This simulator has no keys, so it only notes it was handed one.
            self.trace.append(f"signed {cmd.name}")
            return {"signed": cmd.name}
        raise ValueError(f"unknown command {cmd!r}")

    def segment(self, recording_id: str, seq: int) -> Segment | None:
        return next((s for s in self.segments if s.rec.recording_id == recording_id and s.rec.seq == seq), None)
