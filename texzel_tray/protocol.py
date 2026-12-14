"""The relay protocol, version 1, as the tray speaks it (<https://github.com/Texzel/texzel-proto>).

One protocol for every wearable and every relay. The server's pydantic models are the source of truth and its fixtures are what the tests here run
against; this module keeps messages as plain JSON dicts with small typed readers: integers and strings only, canonical text (keys sorted, no spaces).
"""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from dataclasses import dataclass, field

VERSION = 1


def canonical(value) -> str:
    """The one text form of a message: keys sorted, no spaces, non ASCII escaped, absent fields not written. The device writes the same bytes."""

    def clean(v):
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if x is not None}
        if isinstance(v, (list, tuple)):
            return [clean(x) for x in v]
        return v

    return json.dumps(clean(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


# ---------------------------------------------------------------- GATT identifiers (protocol/gatt.py)

_TAIL = "6d72-4969-9c3e-5b2d8f4a1c07"


def gatt_uuid(slot: int) -> str:
    return f"{0x7A1F0000 | slot:08x}-{_TAIL}"


SERVICE = gatt_uuid(0x0001)
COMMAND = gatt_uuid(0x0002)
EVENT = gatt_uuid(0x0003)
DATA = gatt_uuid(0x0004)
SMP_SERVICE = "8d53dc1d-1db7-4cd3-868b-8a527460aa84"
STOCK_SERVICE = "19b10000-e8f2-537e-4f6c-d104768a1214"  # the stock Omi firmware's service (UNVERIFIED until a stock device is in hand)

# ---------------------------------------------------------------- chunked messages on the command and event characteristics


def chunk_message(message: str, payload_bytes: int) -> list[bytes]:
    """One flag byte (0 more follows, 1 last) and the payload, so a message longer than one write or notification is carried in pieces."""
    assert payload_bytes > 0
    data = message.encode()
    out, at = [], 0
    while True:
        end = min(at + payload_bytes, len(data))
        out.append(bytes([1 if end >= len(data) else 0]) + data[at:end])
        at = end
        if at >= len(data):
            return out


class Reassembler:
    def __init__(self) -> None:
        self._buf = bytearray()

    def add(self, piece: bytes) -> str | None:
        """The text when the last piece arrived."""
        if not piece:
            return None
        self._buf += piece[1:]
        if piece[0] != 1:
            return None
        text, self._buf = bytes(self._buf).decode(), bytearray()
        return text


# ---------------------------------------------------------------- the advertisement's manufacturer data (protocol/advert.py)

ADVERT_LAYOUT = 1
ADVERT_NONE = 0xFF
COMPANY_ID = 0xFFFF
RANK_MEMO, RANK_CONTEXT, RANK_PRESSURE, RANK_BACKLOG = 0, 1, 2, 3


def parse_advert(data: bytes | None) -> tuple[int | None, int] | None:
    """(holder, rank) from the three payload bytes after the company id, or None when it is not this layout."""
    if data is None or len(data) < 3 or data[0] != ADVERT_LAYOUT:
        return None
    return (None if data[1] == ADVERT_NONE else data[1], data[2])


@dataclass
class Sighting:
    """One advertisement of a recorder the owner paired."""

    device_id: str
    rssi: int
    name: str = ""
    holder_rank: int | None = None  # the rank, in the recorder's own order, of the relay that holds it; None when nothing does
    priority: bool = False  # the fast cadence of a waiting memo
    stock: bool = False  # the stock Omi firmware: no Texzel protocol
    rank: int | None = None  # the rank byte: what the recorder has waiting

    @property
    def need_rank(self) -> int:
        return self.rank if self.rank is not None else (0 if self.priority else 0xFE)

    @property
    def urgent(self) -> bool:
        return self.priority or (self.rank is not None and self.rank <= 1)


# ---------------------------------------------------------------- stamps, segment records, status


@dataclass(frozen=True)
class Stamp:
    clock_ms: int
    mono_ms: int

    @staticmethod
    def of(v) -> Stamp | None:
        return Stamp(v["clock_ms"], v["mono_ms"]) if isinstance(v, dict) else None

    def to_json(self) -> dict:
        return {"clock_ms": self.clock_ms, "mono_ms": self.mono_ms}


@dataclass
class SegmentRecord:
    json: dict

    @property
    def device_id(self) -> str:
        return self.json["device_id"]

    @property
    def recording_id(self) -> str:
        return self.json["recording_id"]

    @property
    def seq(self) -> int:
        return self.json["seq"]

    @property
    def key(self) -> str:
        return f"{self.recording_id}/{self.seq}"

    @property
    def state(self) -> str:
        return self.json["state"]

    @property
    def klass(self) -> str:
        return self.json["class"]

    @property
    def is_memo(self) -> bool:
        return self.klass == "instruction"

    @property
    def sha256(self) -> str:
        return self.json["sha256"]

    @property
    def packets(self) -> int:
        return self.json["packets"]

    @property
    def length_ms(self) -> int:
        return self.json["length_ms"]

    @property
    def start(self) -> Stamp:
        return Stamp.of(self.json["start"])

    @property
    def wall_start_ms(self) -> int | None:
        return self.json.get("wall_start_ms")

    @property
    def context_for(self) -> str | None:
        return self.json.get("context_for")

    @property
    def pressed_at(self) -> Stamp | None:
        return Stamp.of(self.json.get("ptt_pressed_at"))

    @property
    def released_at(self) -> Stamp | None:
        return Stamp.of(self.json.get("ptt_released_at"))


@dataclass
class Pending:
    instruction: int = 0
    context: int = 0
    oldest_instruction_at: dict | None = None

    @property
    def any(self) -> bool:
        return self.instruction > 0 or self.context > 0

    def to_json(self) -> dict:
        return {"instruction": self.instruction, "context": self.context, "oldest_instruction_at": self.oldest_instruction_at}


class DeviceStatus:
    def __init__(self, json_: dict):
        self.json = json_

    @property
    def pending(self) -> Pending:
        p = self.json.get("pending") or {}
        return Pending(p.get("instruction", 0), p.get("context", 0), p.get("oldest_instruction_at"))

    @property
    def battery_pct(self) -> int:
        return self.json.get("battery_pct", 0)

    @property
    def charging(self) -> bool:
        return bool(self.json.get("charging"))

    @property
    def at(self) -> Stamp:
        return Stamp.of(self.json["at"])

    @property
    def unconfirmed(self) -> int:
        return (self.json.get("storage") or {}).get("unconfirmed", 0)

    @property
    def used_bytes(self) -> int:
        return (self.json.get("storage") or {}).get("used_bytes", 0)


# ---------------------------------------------------------------- commands (relay to device)


def ref(recording_id: str, seqs: list[int]) -> dict:
    return {"recording_id": recording_id, "seqs": sorted(seqs)}


class Commands:
    @staticmethod
    def set_time(wall_ms: int) -> dict:
        return {"cmd": "set_time", "wall_ms": wall_ms}

    @staticmethod
    def set_order(relays: list[str], version: int) -> dict:
        return {"cmd": "set_order", "relays": list(relays)[:4], "version": version}

    @staticmethod
    def mark_sent(segments: list[dict]) -> dict:
        return {"cmd": "mark_sent", "segments": segments}

    @staticmethod
    def confirm(segments: list[dict]) -> dict:
        return {"cmd": "confirm", "segments": segments}

    @staticmethod
    def ack_priority(recording_ids: list[str]) -> dict:
        return {"cmd": "ack_priority", "recording_ids": list(recording_ids)}

    @staticmethod
    def read_segment(recording_id: str, seq: int, offset: int, length: int, chunk: int, tag: int) -> dict:
        return {"cmd": "read_segment", "recording_id": recording_id, "seq": seq, "offset": offset, "length": length, "chunk": chunk, "tag": tag}

    @staticmethod
    def offer(reason: str, start: int, tag: int) -> dict:
        return {"cmd": "offer", "reason": reason, "start": start, "tag": tag}


# ---------------------------------------------------------------- segment byte transfer (protocol/transfer.py)

_FRAME_HEAD = struct.Struct("<BBHIH")
FRAME_OVERHEAD = _FRAME_HEAD.size + 4
F_SEG_END = 0x02


class FrameError(ValueError):
    pass


@dataclass(frozen=True)
class Frame:
    flags: int
    tag: int
    offset: int
    payload: bytes

    @property
    def segment_end(self) -> bool:
        return bool(self.flags & F_SEG_END)


def decode_frame(buf: bytes) -> Frame:
    if len(buf) < FRAME_OVERHEAD or buf[0] != 1:
        raise FrameError("short or unknown frame")
    _, flags, tag, offset, length = _FRAME_HEAD.unpack_from(buf)
    if len(buf) != FRAME_OVERHEAD + length:
        raise FrameError("the length field lies")
    (crc,) = struct.unpack_from("<I", buf, _FRAME_HEAD.size + length)
    if crc != zlib.crc32(buf[: _FRAME_HEAD.size + length]):
        raise FrameError("crc")
    return Frame(flags, tag, offset, bytes(buf[_FRAME_HEAD.size : _FRAME_HEAD.size + length]))


@dataclass
class SegmentReader:
    """Keeps the verified prefix of one segment, says where to ask next, and checks the whole against the index entry's hash."""

    sha256: str
    tag: int = 0
    data: bytearray = field(default_factory=bytearray)
    size: int | None = None
    dropped: int = 0
    done: bool = False

    @property
    def next_offset(self) -> int:
        return len(self.data)

    def begin(self, tag: int, size: int) -> None:
        self.tag, self.size = tag, size

    def accept(self, raw: bytes) -> bool:
        try:
            f = decode_frame(raw)
        except FrameError:
            self.dropped += 1
            return False
        if f.tag != self.tag or f.offset != len(self.data):
            self.dropped += 1
            return False
        self.data += f.payload
        if f.segment_end:
            self.done = True
        return True

    def verified(self) -> bool:
        return self.done and (self.size is None or len(self.data) == self.size) and hashlib.sha256(self.data).hexdigest() == self.sha256


def segment_packets(stored: bytes) -> list[bytes]:
    """The Opus packets of a stored segment: u16 length, u16 counter, then the packet."""
    out, at = [], 0
    while at + 4 <= len(stored):
        (n,) = struct.unpack_from("<H", stored, at)
        if at + 4 + n > len(stored):
            break
        out.append(stored[at + 4 : at + 4 + n])
        at += 4 + n
    return out
