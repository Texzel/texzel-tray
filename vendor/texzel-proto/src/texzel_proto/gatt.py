"""The Bluetooth identifiers of the relay service, final (WP-34c). The firmware's twin is `core/mf_gatt.h` in texzel-fw; both are
checked against the fixture `fixtures/gatt_uuids.tsv`, which `make_fixtures` writes from this file.

One 128 bit base. Every Texzel service and characteristic is the base with a 16 bit slot written into the second half of the first group:

    7a1f SSSS - 6d72 - 4969 - 9c3e - 5b2d8f4a1c07        SSSS is the slot

The base is random (a version 4 UUID with the slot field zeroed) and belongs to Texzel. It is not the Omi storage service of the stock
firmware (30295780-...): an old app that finds those UUIDs writes binary commands, and this firmware speaks JSON. Slots 0001 to 00ff are
for the relay service on a wearable; 0100 to 01ff are kept for a second service (the tray's, should it ever advertise one).

The firmware update service is not ours. mcumgr's SMP service (8d53dc1d-1db7-4cd3-868b-8a527460aa84, characteristic
da2e7828-fbce-4e01-ae9e-261174997c48) is the standard one the update tools look for, so it keeps its own UUIDs."""

from __future__ import annotations

from dataclasses import dataclass

BASE_PREFIX = 0x7A1F0000  # the first group, with the slot in its low 16 bits
BASE_TAIL = "6d72-4969-9c3e-5b2d8f4a1c07"

SMP_SERVICE = "8d53dc1d-1db7-4cd3-868b-8a527460aa84"
SMP_CHARACTERISTIC = "da2e7828-fbce-4e01-ae9e-261174997c48"


def uuid(slot: int) -> str:
    """The UUID of a slot, lower case with dashes."""
    if not 0 < slot < 0x10000:
        raise ValueError(f"slot {slot:#x} is not a 16 bit number above 0")
    return f"{BASE_PREFIX | slot:08x}-{BASE_TAIL}"


@dataclass(frozen=True)
class Attribute:
    name: str
    slot: int
    properties: tuple[str, ...]
    carries: str

    @property
    def uuid(self) -> str:
        return uuid(self.slot)


SERVICE = Attribute("service", 0x0001, ("primary",), "the relay service, in the advertising data; the name of the wearable is in the scan response")
COMMAND = Attribute("command", 0x0002, ("write", "write_no_response"), "the relay's commands, JSON (models.Command), in chunks of one flag byte (0 more, 1 last) and payload")
EVENT = Attribute("event", 0x0003, ("notify",), "capability, status, segment records, notes and replies, JSON, chunked the same way")
DATA = Attribute("data", 0x0004, ("notify",), "the chunk frames of a segment read (transfer.py), one frame per notification, never split")

ALL = (SERVICE, COMMAND, EVENT, DATA)


def table() -> str:
    """The text of fixtures/gatt_uuids.tsv: name, slot, uuid and properties, one attribute a line."""
    head = ["# name slot uuid properties   (base 7a1fSSSS-6d72-4969-9c3e-5b2d8f4a1c07, SSSS is the slot; see texzel_server/protocol/gatt.py)"]
    rows = [f"{a.name} {a.slot:04x} {a.uuid} {','.join(a.properties)}" for a in ALL]
    return "\n".join([*head, *rows]) + "\n"
