"""A fake Bluetooth layer over the simulated wearable (`texzel_proto.sim`, the `sim` extra of texzel-proto). The relay logic runs against it exactly as it
runs against the radio: sightings in, a link out, commands written, notes and frames pushed back. The simulator and the protocol come from the installed
texzel-proto package (a vendored copy of its tag, `vendor/texzel-proto`), never from a server checkout."""

from __future__ import annotations

from texzel_proto.sim.bridge import Radio
from texzel_proto.sim.device import Clock, SimDevice, capability

from .. import brand
from ..ble import BleError, BleLayer, BleLink
from ..protocol import Sighting, parse_advert

__all__ = ["Clock", "SimBleLayer", "SimDevice", "capability"]


class SimLink(BleLink):
    def __init__(self, layer: SimBleLayer, device_id: str, radio: Radio, relay: str, legacy: bool):
        super().__init__(device_id)
        self.layer, self.radio, self.relay, self.legacy = layer, radio, relay, legacy
        self.rssi = layer.rssi.get(device_id, -60)

    async def write(self, command: dict) -> None:
        if not self.is_open:
            raise BleError("the link is closed")
        if self.legacy and command.get("cmd") == "offer":
            return  # firmware that does not know the command never answers
        with self.radio.lock:
            self.radio.handle({"id": 0, "op": "write", "cmd": command})

    async def read_status(self) -> dict:
        if not self.is_open:
            raise BleError("the link is closed")
        with self.radio.lock:
            self.status = self.radio.handle({"id": 0, "op": "status"})
        return self.status

    async def offered(self, reason: str) -> list[dict]:
        if self.legacy:
            with self.radio.lock:
                return self.radio.handle({"id": 0, "op": "offered", "reason": reason})["segments"]
        return await super().offered(reason)

    async def close(self) -> None:
        if self.is_open:
            self.is_open = False
            with self.radio.lock:
                if self.radio.dev.held_by == self.relay:
                    self.radio.handle({"id": 0, "op": "close"})
            self.layer.links.pop(self.device_id, None)

    def drop(self) -> None:
        super().drop()
        self.layer.links.pop(self.device_id, None)


class SimBleLayer(BleLayer):
    """Holds simulated wearables. A test moves the world: `sight` is an advertisement heard, `dev.advance` moves the wearable's clock."""

    def __init__(self, relay_id: str = "tr-test"):
        super().__init__()
        self.relay_id = relay_id
        self.devices: dict[str, tuple[SimDevice, Radio]] = {}
        self.rssi: dict[str, int] = {}
        self.links: dict[str, SimLink] = {}
        self.listening: dict[str, str] = {}
        self.legacy: set[str] = set()
        self.unreachable: set[str] = set()
        self.stock_ids: set[str] = set()
        self.stock_open: set[str] = set()

    def add(self, dev: SimDevice, legacy: bool = False) -> SimDevice:
        did = dev.cap.device_id
        self.devices[did] = (dev, Radio(dev, lambda msg, did=did: self._push(did, msg), source=None))
        if legacy:
            self.legacy.add(did)
        return dev

    def add_stock(self, device_id: str) -> None:
        self.stock_ids.add(device_id)

    def _push(self, device_id: str, msg: dict) -> None:
        link = self.links.get(device_id)
        if link is None:
            return
        if msg.get("ev") == "note":
            link.push_event(msg["msg"])
        elif msg.get("ev") == "frame":
            link.push_frame(bytes.fromhex(msg["hex"]))
        elif msg.get("ev") == "drop":
            link.drop()

    def listen_for(self, devices: dict[str, str]) -> None:
        self.listening = dict(devices)

    def sight(self, device_id: str, rssi: int = -60) -> None:
        """One advertisement heard (a held recorder advertises too, slowly, with its holder's rank, so a better ranked relay can see it)."""
        self.rssi[device_id] = rssi
        if device_id in self.stock_ids:
            if device_id not in self.stock_open:
                self.emit(Sighting(device_id, rssi, stock=True))
            return
        dev, _ = self.devices[device_id]
        holder, rank = parse_advert(dev.adv_payload()) or (None, 0xFF)
        if holder is not None and dev.held_by == self.relay_id:
            return  # this relay holds it
        self.emit(Sighting(device_id, rssi, holder_rank=holder, priority=dev.adv().phase == "priority", rank=rank))

    async def connect(self, device_id: str, stock: bool = False) -> BleLink:
        if device_id in self.unreachable:
            raise BleError("connect timed out")
        if stock:
            link = _StockLink(device_id)
            self.stock_open.add(device_id)
            link.closed_cb = lambda: self.stock_open.discard(device_id)
            return link
        dev, radio = self.devices[device_id]
        link = SimLink(self, device_id, radio, self.relay_id, device_id in self.legacy)
        other = self.links.pop(device_id, None)
        if other is not None:
            other.drop()  # the recorder keeps one relay connection: the old one ends (a handover connects the new relay first)
        self.links[device_id] = link
        with radio.lock:
            reply = radio.handle({"id": 0, "op": "connect", "relay": self.relay_id})
        link.capability, link.status = reply["capability"], reply["status"]
        return link

    def stock_connected(self, device_id: str) -> bool:
        return device_id in self.stock_open


class _StockLink(BleLink):
    closed_cb = None

    def __init__(self, device_id: str):
        super().__init__(device_id)
        self.status = {"battery_pct": 80}

    async def write(self, command: dict) -> None:
        raise BleError(f"a stock recorder speaks no {brand.get().name} protocol")

    async def read_status(self) -> dict:
        return self.status

    async def close(self) -> None:
        self.is_open = False
        if self.closed_cb:
            self.closed_cb()
