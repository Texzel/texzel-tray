"""The bleak radio layer against a fake client and a fake scanner: adverts become sightings, a connect reads the capability and the status through chunked
messages, commands are written in chunks, a stock recorder is a link with a battery. Nothing here has touched a radio (docs/bringup-tray.md)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from texzel_tray.ble import BleError
from texzel_tray.ble_bleak import BATTERY_LEVEL, BleakLayer
from texzel_tray.protocol import COMMAND, DATA, EVENT, SERVICE, STOCK_SERVICE, canonical, chunk_message
from tests.conftest import run

CAP = {"protocol": 1, "device_id": "dk2-1", "model": "Omi DK2"}
STATUS = {"protocol": 1, "device_id": "dk2-1", "adv_phase": "held", "battery_pct": 77}


def adv(address="AA:BB", rssi=-61, service=SERVICE, mfg=None, name="Omi"):
    device = SimpleNamespace(address=address, name=name)
    data = SimpleNamespace(service_uuids=[service] if service else [], manufacturer_data={0xFFFF: mfg} if mfg is not None else {}, rssi=rssi, local_name=name)
    return device, data


class FakeClient:
    instances: list = []

    def __init__(self, address, disconnected_callback=None):
        self.address, self.cb, self.mtu_size = address, disconnected_callback, 100
        self.writes: list[tuple[str, bytes]] = []
        self.notify: dict = {}
        self.reads = [chunk_message(canonical(CAP), 30), chunk_message(canonical(STATUS), 30)]
        self.pending: list[bytes] = []
        self.connected = False
        FakeClient.instances.append(self)

    async def connect(self):
        if self.address == "NOPE":
            raise OSError("no such device")
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def start_notify(self, uuid, cb):
        self.notify[uuid] = cb

    async def read_gatt_char(self, uuid):
        if uuid == BATTERY_LEVEL:
            return bytearray([55])
        if not self.pending:
            self.pending = list(self.reads.pop(0)) if self.reads else chunk_message(canonical(STATUS), 30)
        return bytearray(self.pending.pop(0))

    async def write_gatt_char(self, uuid, data, response=True):
        self.writes.append((uuid, bytes(data)))


def layer(sightings: list) -> BleakLayer:
    FakeClient.instances.clear()
    ly = BleakLayer(client_factory=FakeClient, scanner_factory=lambda detection_callback: SimpleNamespace(start=_noop, stop=_noop))
    ly.on_sighting(sightings.append)
    return ly


async def _noop():
    return None


def test_an_advertisement_of_a_paired_recorder_is_a_sighting_with_its_holder_and_rank():
    out = []
    ly = layer(out)
    ly.listen_for({"dk2-1": "AA:BB"})
    ly._on_advert(*adv(mfg=bytes([1, 2, 0])))
    ly._on_advert(*adv(address="CC:DD", mfg=bytes([1, 0xFF, 3])))
    ly._on_advert(*adv(address="EE:FF", service=None))  # not a recorder
    assert [(s.device_id, s.holder_rank, s.rank, s.stock, s.rssi) for s in out] == [("dk2-1", 2, 0, False, -61), ("CC:DD", None, 3, False, -61)]


def test_a_stock_recorder_has_no_texzel_service_and_is_marked_stock():
    out = []
    ly = layer(out)
    ly._on_advert(*adv(service=STOCK_SERVICE))
    assert out[0].stock and out[0].holder_rank is None and out[0].rank is None and out[0].need_rank == 0xFE


def test_three_adverts_under_400_ms_apart_are_the_fast_cadence_of_a_waiting_memo(monkeypatch):
    out = []
    ly = layer(out)
    t = [100.0]
    monkeypatch.setattr("texzel_tray.ble_bleak.time.monotonic", lambda: t[0])
    for _ in range(5):
        ly._on_advert(*adv())
        t[0] += 0.1
    assert [s.priority for s in out] == [False, False, False, True, True]


def test_connect_reads_the_capability_and_the_status_through_chunked_messages():
    async def go():
        ly = layer([])
        ly.listen_for({"dk2-1": "AA:BB"})
        link = await ly.connect("dk2-1")
        assert link.capability == CAP and link.status == STATUS and link.is_open
        client = FakeClient.instances[0]
        assert client.address == "AA:BB" and set(client.notify) == {EVENT, DATA}
        # a command is written in chunks of the MTU, each with its flag byte, to the command slot
        await link.write({"cmd": "set_time", "wall_ms": 1})
        assert client.writes[0][0] == COMMAND and client.writes[-1][1][0] == 1
        # a note notified in two chunks arrives whole; a data frame is passed on untouched
        got, frames = [], []
        link.on_event(got.append)
        link.on_frame(frames.append)
        for piece in chunk_message(canonical({"note": "ack", "cmd": "confirm", "segments": [{"recording_id": "r", "seqs": [1]}]}), 20):
            client.notify[EVENT](None, bytearray(piece))
        client.notify[DATA](None, bytearray(b"\x01frame"))
        assert got[0]["note"] == "ack" and frames == [b"\x01frame"]
        # the recorder going away ends the link
        client.cb(client)
        assert not link.is_open
        with pytest.raises(BleError):
            await link.write({"cmd": "release"})

    run(go())


def test_write_wire_sends_the_servers_text_byte_for_byte():
    """A signed command is checked over its exact bytes: the text goes on as the server wrote it, in chunks, and is not written again from a parsed copy."""

    async def go():
        ly = layer([])
        ly.listen_for({"dk2-1": "AA:BB"})
        link = await ly.connect("dk2-1")
        client = FakeClient.instances[0]
        wire = '{"cmd":"signed","ctr":3,"exp":9,"iat":1,"kid":"s","m":{"cmd":"update_mode",  "sha256":"ab"},"sig":"x"}'  # two spaces: a parsed copy would lose them
        await link.write_wire(wire)
        assert b"".join(w[1][1:] for w in client.writes if w[0] == COMMAND).decode() == wire and len(client.writes) > 1

    run(go())


def test_a_recorder_that_cannot_be_reached_is_a_ble_error():
    async def go():
        ly = layer([])
        with pytest.raises(BleError, match="connect failed"):
            await ly.connect("NOPE")

    run(go())


def test_a_stock_recorder_link_reads_the_battery_only():
    async def go():
        ly = layer([])
        link = await ly.connect("AA:BB", stock=True)
        assert link.status == {"battery_pct": 55} and ly.stock_connected("AA:BB")
        with pytest.raises(BleError):
            await link.write({"cmd": "offer"})
        await link.close()
        assert not ly.stock_connected("AA:BB")

    run(go())


def test_no_adapter_is_a_reason_the_owner_can_read():
    async def go():
        def boom(detection_callback):
            raise RuntimeError("No Bluetooth adapters found.")

        ly = BleakLayer(scanner_factory=boom)
        with pytest.raises(BleError, match="No Bluetooth adapters found"):
            await ly.start()

    run(go())


def test_the_messages_are_json():
    assert json.loads(canonical(CAP)) == CAP
