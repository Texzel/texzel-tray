"""Segment byte transfer (WP-34c): how a relay reads the audio of a closed segment off a wearable, over the `read_segment` command, its
`segment_read` answer and the chunk frames on the data characteristic. The firmware's twin is `core/mf_xfer.c` in texzel-fw; the
fixture `fixtures/transfer_default.tsv` holds frames both sides must produce byte for byte.

    frame, little endian
      0  u8   type      1 = chunk
      1  u8   flags     bit 0: last frame of the requested range, bit 1: the range ends at the end of the segment
      2  u16  tag       the relay's tag from the command; frames of another tag are stale and dropped
      4  u32  offset    of the first payload byte inside the segment
      8  u16  length    payload bytes
      10      payload
      10+len  u32 crc   CRC 32 IEEE (zlib.crc32) over everything before it

The bytes are the stored bytes of the segment, packet headers included (u16 length, u16 counter, then the Opus packet): the segment's
`sha256` is the hash of exactly these.

Resume. The device keeps nothing between transfers. A relay that lost the link, a chunk or a CRC asks again with `offset` at the first
byte it does not hold, and keeps what it already verified (`SegmentReader`).

Confirm then delete. Reading deletes nothing. The relay verifies the sha256 of the whole segment, sends `mark_sent`, hands the audio to the
server, and only the server's confirmation (`confirm`) lets the device free the audio. Both commands are answered with an `ack` note, so a
lost write is seen and repeated; a repeat does no harm."""

from __future__ import annotations

import hashlib
import struct
import zlib
from dataclasses import dataclass, field

TYPE_CHUNK = 1
HEADER = 10
TRAILER = 4
OVERHEAD = HEADER + TRAILER
CHUNK_MIN = 16
CHUNK_MAX = 512
RANGE_MAX = 4_194_304
F_RANGE_END = 0x01
F_SEG_END = 0x02


class FrameError(ValueError):
    """A frame that is short, of an unknown type, whose length field lies, or whose CRC does not match."""


@dataclass(frozen=True)
class Frame:
    flags: int
    tag: int
    offset: int
    payload: bytes

    @property
    def range_end(self) -> bool:
        return bool(self.flags & F_RANGE_END)

    @property
    def segment_end(self) -> bool:
        return bool(self.flags & F_SEG_END)


def encode_frame(tag: int, offset: int, payload: bytes, flags: int) -> bytes:
    body = struct.pack("<BBHIH", TYPE_CHUNK, flags, tag, offset, len(payload)) + payload
    return body + struct.pack("<I", zlib.crc32(body))


def decode_frame(buf: bytes) -> Frame:
    if len(buf) < OVERHEAD or buf[0] != TYPE_CHUNK:
        raise FrameError("short or unknown frame")
    _, flags, tag, offset, length = struct.unpack_from("<BBHIH", buf)
    if len(buf) != OVERHEAD + length:
        raise FrameError("the length field lies")
    (crc,) = struct.unpack_from("<I", buf, HEADER + length)
    if crc != zlib.crc32(buf[: HEADER + length]):
        raise FrameError("crc")
    return Frame(flags=flags, tag=tag, offset=offset, payload=bytes(buf[HEADER : HEADER + length]))


def read_range(data: bytes | None, offset: int, length: int, chunk: int, tag: int) -> tuple[str, int, int, list[bytes]]:
    """What a device answers a `read_segment` with, given the segment's stored bytes (None when it is gone): the status, the size of the
    segment, the bytes that follow and the frames. The same rules as the firmware: the chunk is held between 16 and 512, the length is
    clamped to the end of the segment, an offset past the end is `bad_range` (an offset at the end is an empty range and one empty frame)."""
    if data is None:
        return "gone", 0, 0, []
    size = len(data)
    chunk = min(max(chunk, CHUNK_MIN), CHUNK_MAX)
    if offset > size or length < 1 or length > RANGE_MAX:
        return "bad_range", size, 0, []
    length = min(length, size - offset)
    end = offset + length
    frames: list[bytes] = []
    pos = offset
    while True:
        n = min(chunk, end - pos)
        flags = (F_RANGE_END if pos + n >= end else 0) | (F_SEG_END if pos + n >= size else 0)
        frames.append(encode_frame(tag, pos, data[pos : pos + n], flags))
        pos += n
        if flags & F_RANGE_END:
            break
    return "ok", size, length, frames


def deterministic_segment(packets: int) -> bytes:
    """The segment of the shared fixture: packet i has 40 + i % 17 payload bytes, byte j is (i * 31 + j) & 255, stored as u16 length,
    u16 counter, payload. The firmware's host test builds the same bytes through its storage core."""
    out = bytearray()
    for i in range(packets):
        payload = bytes((i * 31 + j) & 0xFF for j in range(40 + i % 17))
        out += struct.pack("<HH", len(payload), i & 0xFFFF) + payload
    return bytes(out)


@dataclass
class SegmentReader:
    """The relay's side: keeps the verified prefix of one segment, says where to ask next, and checks the whole against the index entry's
    hash. Frames of another tag, with a bad CRC, or that leave a hole are dropped (a hole is asked about again)."""

    sha256: str
    tag: int = 0
    data: bytearray = field(default_factory=bytearray)
    size: int | None = None
    dropped: int = 0
    done: bool = False

    @property
    def next_offset(self) -> int:
        """The first byte not held: where a request, after a lost link, starts again."""
        return len(self.data)

    def begin(self, tag: int, size: int) -> None:
        """A `segment_read` answer with status ok arrived: frames of this tag are the ones to take."""
        self.tag = tag
        self.size = size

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
        """The whole segment is held and its sha256 is the index entry's: only now may the relay send `mark_sent`."""
        return self.done and (self.size is None or len(self.data) == self.size) and hashlib.sha256(self.data).hexdigest() == self.sha256
