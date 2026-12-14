"""An independent reader of Ogg Opus, for tests only. The tray's writer is checked against this reader, not against the tray's own `packets_of`. It follows the
Ogg page format (RFC 3533) and the packet table of RFC 6716 section 3.1, the same reading the server makes of an uploaded memo."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path


def opus_packet_samples(packet: bytes) -> int:
    """Duration of one Opus packet in 48 kHz samples (RFC 6716 section 3.1)."""
    if not packet:
        return 0
    toc = packet[0]
    config = toc >> 3
    if config < 12:  # SILK
        frame = (480, 960, 1920, 2880)[config % 4]
    elif config < 16:  # hybrid
        frame = (480, 960)[config % 2]
    else:  # CELT
        frame = (120, 240, 480, 960)[config % 4]
    code = toc & 0x3
    if code == 0:
        count = 1
    elif code in (1, 2):
        count = 2
    else:
        count = packet[1] & 0x3F if len(packet) > 1 else 0
    return frame * count


@dataclass
class OpusStream:
    head: bytes
    tags: bytes
    packets: list[bytes]

    @property
    def pre_skip(self) -> int:
        return struct.unpack_from("<H", self.head, 10)[0]

    @property
    def channels(self) -> int:
        return self.head[9]


def read_ogg_opus(path: str | Path) -> OpusStream:
    data = Path(path).read_bytes()
    packets: list[bytes] = []
    partial = b""
    pos = 0
    while pos < len(data):
        if data[pos : pos + 4] != b"OggS":
            raise ValueError(f"{path}: not an Ogg page at byte {pos}")
        nsegs = data[pos + 26]
        lacing = data[pos + 27 : pos + 27 + nsegs]
        body = pos + 27 + nsegs
        for lace in lacing:
            partial += data[body : body + lace]
            body += lace
            if lace < 255:
                packets.append(partial)
                partial = b""
        pos = body
    if partial:
        packets.append(partial)
    if len(packets) < 2 or not packets[0].startswith(b"OpusHead") or not packets[1].startswith(b"OpusTags"):
        raise ValueError(f"{path}: not an Ogg Opus stream")
    return OpusStream(head=packets[0], tags=packets[1], packets=packets[2:])
