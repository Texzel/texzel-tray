"""The manufacturer data of a recorder's advertisement (WP-29b): who holds it and how much it wants a relay.

The advertisement already carries the relay service UUID and (in the scan response) the device name. It now also carries one manufacturer
specific AD structure of 7 bytes, so a relay that sees two recorders can connect to the one that needs it more, before any connection:

    offset  size  value
    0       1     0x06            AD length (type, company id, three payload bytes)
    1       1     0xFF            AD type: manufacturer specific data
    2       2     0xFFFF          company id, little endian (0xFFFF is the Bluetooth SIG's value for internal use and tests)
    4       1     0x01            layout version
    5       1     holder          index of the holding relay in the recorder's own relay order (0 is the best ranked), 0xFF when nothing holds it
    6       1     rank            what the recorder has waiting, see below; lower is more urgent, 0xFF when nothing waits

The rank byte, most urgent first:

    0   a memo waits (a segment of class instruction in state new)
    1   context waits (a segment of class context in state new), no memo
    2   storage pressure: normal backlog waits and the recorder is at or over its warn level (policy `storage.warn_pct`)
    3   normal backlog waits, storage below the warn level
    0xFF nothing waits

A relay picks the recorder with the lowest rank byte first (rank 0 and 1 also mean "connect now, whatever the upload policy"), then the
strongest signal. The byte is a level, never a count or a time, and carries no relay name or address (AC-5.16): it tells a scanner that
the recorder holds something, which its fast advertising after a memo (plan-priority-instructions 2.3) already did. Android's scan result gives
the bytes after the company id, so the app reads the three payload bytes.

`fixtures/advert_layout.tsv` holds the table the firmware (`mf_adv_mfg`), the simulator and the app test against."""

from __future__ import annotations

COMPANY_ID = 0xFFFF
LAYOUT_VERSION = 1
NONE = 0xFF
AD_TYPE = 0xFF

RANK_MEMO = 0
RANK_CONTEXT = 1
RANK_PRESSURE = 2
RANK_BACKLOG = 3
RANK_NOTHING = 0xFF

AD_LEN = 7  # the whole structure, length byte included


def rank(memos: int, context: int, backlog: int, pressure: bool) -> int:
    """The rank byte for what a recorder holds. `pressure` means storage is at or over the warn level."""
    if memos > 0:
        return RANK_MEMO
    if context > 0:
        return RANK_CONTEXT
    if backlog > 0:
        return RANK_PRESSURE if pressure else RANK_BACKLOG
    return RANK_NOTHING


def payload(holder: int | None, rank_byte: int) -> bytes:
    """The three bytes after the company id: version, holder, rank."""
    return bytes([LAYOUT_VERSION, NONE if holder is None else holder, rank_byte])


def structure(holder: int | None, rank_byte: int) -> bytes:
    """The whole AD structure as it sits in the advertising data."""
    return bytes([AD_LEN - 1, AD_TYPE, COMPANY_ID & 0xFF, COMPANY_ID >> 8]) + payload(holder, rank_byte)


def parse(data: bytes | None) -> tuple[int | None, int] | None:
    """(holder, rank) from the three payload bytes (what Android hands over for the company id), or None when it is not this layout."""
    if data is None or len(data) < 3 or data[0] != LAYOUT_VERSION:
        return None
    return (None if data[1] == NONE else data[1], data[2])


def prefer(a_rank: int, a_rssi: int, b_rank: int, b_rssi: int) -> bool:
    """True when a relay should serve recorder a before recorder b: the lower rank byte, then the stronger signal."""
    return (a_rank, -a_rssi) < (b_rank, -b_rssi)
