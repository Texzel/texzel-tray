"""The radio layer of the tray: `BleLayer` over bleak, which talks to BlueZ (Linux), WinRT (Windows) and CoreBluetooth (macOS).

Waits on hardware (docs/bringup-tray.md): written to the protocol and tested through a fake client (`tests/test_bleak_layer.py`), but not yet run against a
wearable. Nothing about the relay rules is here; `engine.py` does not import bleak."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable

from . import brand
from .ble import BleError, BleLayer, BleLink
from .protocol import COMMAND, COMPANY_ID, DATA, EVENT, SERVICE, STOCK_SERVICE, Reassembler, Sighting, canonical, chunk_message, parse_advert

BATTERY_LEVEL = "00002a19-0000-1000-8000-00805f9b34fb"


def _bleak():
    try:
        import bleak
    except Exception as e:  # pragma: no cover - the package is a dependency
        raise BleError(f"bleak is not installed: {e}") from e
    return bleak


class BleakLink(BleLink):
    def __init__(self, device_id: str, client, mtu: int, stock: bool = False):
        super().__init__(device_id)
        self.client = client
        self.chunk = max(19, min(509, mtu - 3 - 1))
        self.stock = stock
        self._join = Reassembler()

    async def open(self) -> None:
        if self.stock:
            self.capability = {}
            self.status = {"battery_pct": await self._battery()}
            return
        await self.client.start_notify(EVENT, self._on_event_value)
        await self.client.start_notify(DATA, lambda _c, data: self.push_frame(bytes(data)))
        # a message longer than one notification is chunked; the first read of a slot is its whole current message through the same flag byte format
        self.capability = await self._read_message()
        self.status = await self._read_message()

    async def _battery(self) -> int:
        try:
            return int((await self.client.read_gatt_char(BATTERY_LEVEL))[0])
        except Exception:
            return 0

    async def _read_message(self) -> dict:
        join = Reassembler()
        for _ in range(64):
            text = join.add(bytes(await self.client.read_gatt_char(EVENT)))
            if text is not None:
                return json.loads(text)
        raise BleError("the recorder sent no complete message")

    def _on_event_value(self, _char, data) -> None:
        text = self._join.add(bytes(data))
        if text is not None:
            self.push_event(json.loads(text))

    async def write(self, command: dict) -> None:
        await self.write_wire(canonical(command))

    async def write_wire(self, wire: str) -> None:
        if not self.is_open:
            raise BleError("the link is closed")
        if self.stock:
            raise BleError(f"a stock recorder speaks no {brand.get().name} protocol")
        try:
            for piece in chunk_message(wire, self.chunk):
                await self.client.write_gatt_char(COMMAND, piece, response=True)
        except Exception as e:
            raise BleError(f"write failed: {e}") from e

    async def read_status(self) -> dict:
        if not self.is_open:
            raise BleError("the link is closed")
        if self.stock:
            self.status = {"battery_pct": await self._battery()}
            return self.status
        try:
            self.status = await self._read_message()
        except BleError:
            raise
        except Exception as e:
            raise BleError(f"read failed: {e}") from e
        return self.status

    async def close(self) -> None:
        was = self.is_open
        self.is_open = False
        if was:
            try:
                await self.client.disconnect()
            except Exception:
                pass


class BleakLayer(BleLayer):
    def __init__(self, connect_timeout: float = 15.0, client_factory: Callable | None = None, scanner_factory: Callable | None = None):
        super().__init__()
        self.connect_timeout = connect_timeout
        self._client_factory = client_factory
        self._scanner_factory = scanner_factory
        self._scanner = None
        self._ids: dict[str, str] = {}  # address (upper case) -> recorder id
        self._addresses: dict[str, str] = {}  # recorder id -> address
        self._last: dict[str, float] = {}
        self._gaps: dict[str, list[float]] = {}
        self._links: dict[str, BleakLink] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    def listen_for(self, devices: dict[str, str]) -> None:
        self._addresses = dict(devices)
        self._ids = {addr.upper(): did for did, addr in devices.items()}

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        try:
            make = self._scanner_factory or _bleak().BleakScanner
            self._scanner = make(detection_callback=self._on_advert)
            await self._scanner.start()
        except BleError:
            raise
        except Exception as e:
            self._scanner = None
            raise BleError(str(e) or type(e).__name__) from e

    async def stop(self) -> None:
        if self._scanner is not None:
            try:
                await self._scanner.stop()
            except Exception:
                pass
            self._scanner = None

    def _on_advert(self, device, adv) -> None:
        services = [s.lower() for s in (adv.service_uuids or [])]
        raw = (adv.manufacturer_data or {}).get(COMPANY_ID)
        layout = parse_advert(bytes(raw) if raw is not None else None)
        stock = STOCK_SERVICE in services
        if SERVICE not in services and layout is None and not stock:
            return  # not a recorder
        key = device.address.upper()
        # three adverts less than 400 ms apart are the fast cadence of a waiting memo
        now = time.monotonic()
        gaps = self._gaps.setdefault(key, [])
        if key in self._last:
            gaps.append(now - self._last[key])
        self._last[key] = now
        del gaps[:-3]
        priority = len(gaps) >= 3 and all(g < 0.4 for g in gaps)
        did = self._ids.get(key, device.address)
        self.emit(Sighting(did, int(adv.rssi if adv.rssi is not None else -127), name=adv.local_name or device.name or "",
                           holder_rank=layout[0] if layout else None, priority=priority, stock=stock and layout is None, rank=layout[1] if layout else None))

    async def connect(self, device_id: str, stock: bool = False) -> BleLink:
        address = self._addresses.get(device_id, device_id)
        make = self._client_factory or _bleak().BleakClient
        client = make(address, disconnected_callback=lambda _c, did=device_id: self._gone(did))
        try:
            await asyncio.wait_for(client.connect(), self.connect_timeout)
        except Exception as e:
            raise BleError(f"connect failed: {str(e) or type(e).__name__}") from e
        link = BleakLink(device_id, client, int(getattr(client, "mtu_size", 23) or 23), stock)
        self._links[device_id] = link
        try:
            await link.open()
        except Exception as e:
            self._links.pop(device_id, None)
            try:
                await client.disconnect()
            except Exception:
                pass
            raise BleError(f"the recorder did not answer: {e}") from e
        return link

    def _gone(self, device_id: str) -> None:
        link = self._links.pop(device_id, None)
        if link is not None:
            link.drop()

    def stock_connected(self, device_id: str) -> bool:
        link = self._links.get(device_id)
        return bool(link and link.stock and link.is_open)
