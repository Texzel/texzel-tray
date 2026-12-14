"""Writes Opus packets into an Ogg Opus file without touching them (RFC 7845). The twin of the phone's `ogg_opus.dart` and of the writer in
texzel-server's `oggopus.py`: the server cuts pieces on packet boundaries and never re-encodes, so a packet leaves the computer exactly as the
recorder made it. 16 kHz mono, 20 ms frames (960 samples of the fixed 48 kHz granule clock)."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

FRAME_SAMPLES = 960
PRE_SKIP = 312
_SERIAL = 0x6D656D72  # "memr"
_MAX_LACING = 255
_FRAMES_PER_PAGE = 50


def _table() -> list[int]:
    out = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ 0x04C11DB7) if r & 0x80000000 else (r << 1)
        out.append(r & 0xFFFFFFFF)
    return out


_CRC = _table()


def _crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC[((crc >> 24) & 0xFF) ^ b]
    return crc


def head(channels: int = 1, input_rate: int = 16000) -> bytes:
    return b"OpusHead" + bytes([1, channels]) + struct.pack("<HIH", PRE_SKIP, input_rate, 0) + bytes([0])


def tags() -> bytes:
    vendor = b"texzel"  # the phone, the firmware and the tray write the same bytes
    return b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0)


def _page(seq: int, granule: int, flags: int, packets: list[bytes]) -> bytes:
    lacing, body = [], bytearray()
    for p in packets:
        n = len(p)
        while n >= _MAX_LACING:
            lacing.append(_MAX_LACING)
            n -= _MAX_LACING
        lacing.append(n)
        body += p
    header = b"OggS" + bytes([0, flags]) + struct.pack("<qIII", granule, _SERIAL, seq, 0) + bytes([len(lacing)]) + bytes(lacing)
    page = bytearray(header + bytes(body))
    struct.pack_into("<I", page, 22, _crc(bytes(page)))
    return bytes(page)


def encode(packets: list[bytes], channels: int = 1, input_rate: int = 16000) -> bytes:
    """A whole Ogg Opus file holding `packets` (20 ms each, in order)."""
    out = bytearray(_page(0, 0, 0x02, [head(channels, input_rate)]))
    out += _page(1, 0, 0x00, [tags()])
    seq, granule, page, lacing = 2, 0, [], 0
    for i, pkt in enumerate(packets):
        need = len(pkt) // _MAX_LACING + 1
        if page and lacing + need > _MAX_LACING:
            out += _page(seq, PRE_SKIP + granule, 0x00, page)
            seq, page, lacing = seq + 1, [], 0
        page.append(pkt)
        lacing += need
        granule += FRAME_SAMPLES
        if len(page) >= _FRAMES_PER_PAGE:
            out += _page(seq, PRE_SKIP + granule, 0x04 if i == len(packets) - 1 else 0x00, page)
            seq, page, lacing = seq + 1, [], 0
    if page or not packets:
        out += _page(seq, PRE_SKIP + granule, 0x04, page)
    return bytes(out)


_FRAME_20_MS = {1, 5, 9, 13, 15, 19, 23, 27, 31}  # the Opus TOC configurations that carry 20 ms


def is_20ms(packet: bytes) -> bool:
    """True for a packet of one 20 ms frame (RFC 6716 section 3.1)."""
    return bool(packet) and (packet[0] >> 3) in _FRAME_20_MS and (packet[0] & 3) == 0


def packets_of(ogg: bytes) -> list[bytes]:
    """The Opus audio packets of an Ogg Opus file (the two header packets are left out)."""
    packets, partial, pos = [], b"", 0
    while pos + 27 <= len(ogg) and ogg[pos : pos + 4] == b"OggS":
        nsegs = ogg[pos + 26]
        body = pos + 27 + nsegs
        for lace in ogg[pos + 27 : body]:
            partial += ogg[body : body + lace]
            body += lace
            if lace < _MAX_LACING:
                packets.append(partial)
                partial = b""
        pos = body
    return packets[2:]


@dataclass(frozen=True)
class OpusPiece:
    """One numbered piece of a recording: an Ogg Opus file the server stores as it is."""

    n: int
    data: bytes
    sha256: str
    packets: int


def piece(n: int, packets: list[bytes]) -> OpusPiece:
    data = encode(packets)
    return OpusPiece(n, data, hashlib.sha256(data).hexdigest(), len(packets))
