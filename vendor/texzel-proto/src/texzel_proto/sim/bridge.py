"""The simulated wearable as a radio for a relay that is not Python: JSON lines over the relay's standard input and output (WP-29, WP-P7).

The relay process (the phone's Dart relay logic, run without Flutter) asks and the radio answers, and the radio pushes what a real one would notify. One
object, [Radio], holds a [SimDevice] and a `send` function that writes one line to the relay.

Requests, from the relay, each with an `id` that the answer repeats as `re`:

    {"id": 1, "op": "connect", "relay": "phone-1"}          capability and status (the device now counts its relay as holding it)
    {"id": 2, "op": "status"}                                the status record again
    {"id": 3, "op": "offered", "reason": "connect"}          the segment records the device notifies after a connect (the fallback for firmware with no `offer` command)
    {"id": 4, "op": "write", "cmd": {...}}                   a protocol command; notes and frames come back as events
    {"id": 5, "op": "close"}                                 the relay lets go

Events, to the relay, pushed as they happen:

    {"ev": "sight", "id": "dk2-1", "rssi": -60, "rank": null, "priority": false, "mfg": "01ffff"}     an advertisement (mfg: protocol/advert.py)
    {"ev": "note", "msg": {...}}                                                       a notification on the event characteristic
    {"ev": "frame", "hex": "..."}                                                      a notification on the data characteristic
    {"ev": "drop"}                                                                     the link ended (a handover, a release, out of range)

Segment bytes are made up on demand: the Opus packets are valid 20 ms packets (a TOC byte of 0xF8 and filler), so the server's piece checks pass, and
the segment's hash is the hash of those bytes."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable

from pydantic import TypeAdapter

from texzel_proto import canonical
from texzel_proto.models import Command, CmdHandover, CmdOffer, CmdRelease

from .device import SimDevice

_COMMAND = TypeAdapter(Command)


def opus_segment(packets: int, seed: int = 0, source: list[bytes] | None = None) -> bytes:
    """A stored segment: for each packet, a u16 length, a u16 counter, then the packet (TOC 0xF8, 39 filler bytes)."""
    out = bytearray()
    for i in range(packets):
        packet = source[(seed * packets + i) % len(source)] if source else bytes([0xF8]) + bytes((seed + i + j) & 0xFF for j in range(39))
        out += len(packet).to_bytes(2, "little") + (i & 0xFFFF).to_bytes(2, "little") + packet
    return bytes(out)


def _j(model) -> dict:
    return json.loads(canonical(model))


class Radio:
    def __init__(self, dev: SimDevice, send: Callable[[dict], None], source: list[bytes] | None = None):
        self.dev = dev
        self.send = send
        self.relay: str | None = None
        self.lock = threading.RLock()  # the relay asks from its own thread while a test drives the wearable from another
        self.source = source  # real 20 ms Opus packets to cut the segments from; None makes filler

    def fill(self) -> None:
        """Real bytes for every segment that has none yet, so `read_segment` has something to read."""
        for s in self.dev.segments:
            if s.data is None and s.audio_held:
                self.dev.attach_bytes(s.rec.recording_id, s.rec.seq, opus_segment(s.rec.packets, seed=s.rec.seq, source=self.source))

    def sight(self, rssi: int = -60, priority: bool | None = None) -> None:
        """One advertisement. `priority` is whether the device is on its fast cadence for a waiting memo (the adv phase says so)."""
        p = self.dev.adv().phase == "priority" if priority is None else priority
        rank = None if self.relay is None or self.relay not in self.dev.relays else self.dev.relays.index(self.relay)
        # `mfg` is the manufacturer data of the advertisement as the phone's scan result gives it (the bytes after the company id, hex);
        # `rank` and `priority` are the older fields: the holder rank as the relay sees it and the fast cadence cue.
        self.send({"ev": "sight", "id": self.dev.cap.device_id, "rssi": rssi, "rank": rank if self.dev.held_by else None, "priority": p, "mfg": self.dev.adv_payload().hex()})

    def flush(self) -> None:
        """Push the notifications the device has queued for its holder."""
        if not self.dev.held_by:
            return
        for n in self.dev.take_notes():
            self.send({"ev": "note", "msg": _j(n)})

    def handle(self, req: dict) -> dict:
        op = req["op"]
        if op == "connect":
            self.relay = req["relay"]
            cap, status = self.dev.connect(self.relay)
            self.fill()
            return {"capability": _j(cap), "status": _j(status)}
        if op == "status":
            return _j(self.dev.status())
        if op == "offered":
            self.fill()
            return {"segments": [_j(r) for r in self.dev.pull(req.get("reason", "connect"))]}
        if op == "close":
            self.dev.disconnect()
            return {"ok": True}
        if op == "write":
            cmd = _COMMAND.validate_json(json.dumps(req["cmd"]))
            if isinstance(cmd, CmdOffer):
                self.fill()  # the sizes of an offer are the sizes `read_segment` will deliver
            out = self.dev.apply(cmd)
            if "ack" in out:
                self.send({"ev": "note", "msg": _j(out["ack"])})
            if "offer" in out:
                self.send({"ev": "note", "msg": _j(out["offer"])})
            if "read" in out:
                self.send({"ev": "note", "msg": _j(out["read"])})
                for frame in out["frames"]:
                    self.send({"ev": "frame", "hex": frame.hex()})
            if isinstance(cmd, (CmdHandover, CmdRelease)) or out.get("powered_off"):  # a power off drops the link after its acknowledgement went out
                self.send({"ev": "drop"})
            self.flush()
            return {"ok": True}
        raise ValueError(f"unknown op {op!r}")

    def serve_line(self, line: str) -> None:
        req = json.loads(line)
        with self.lock:
            self._serve(req)

    def _serve(self, req: dict) -> None:
        try:
            reply = self.handle(req)
        except Exception as e:  # a bad request is the relay's bug; say so instead of hanging it
            reply = {"error": f"{type(e).__name__}: {e}"}
        self.send({"re": req["id"], **reply})


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
