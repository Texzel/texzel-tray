"""The Bluetooth the relay logic stands on, and nothing else. The relay rules (which recorder to connect, when to take one over, what to pull and
send) are written against these classes, so they run on a simulated wearable in tests and on the radio through bleak (`ble_bleak.py`).

Nothing in `engine.py` touches a platform API. Messages between a link and the engine are plain dicts (protocol.py)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

from .protocol import Commands, Sighting


class BleError(Exception):
    """A recorder that cannot be reached, or a link that ended."""


class Inbox:
    """Things that arrive from a link, waited for with a bound: a lost notification ends the wait, it does not hang the relay."""

    def __init__(self) -> None:
        self._items: list = []
        self._event = asyncio.Event()

    def add(self, item) -> None:
        self._items.append(item)
        self._event.set()

    def clear(self) -> None:
        self._items.clear()
        self._event.clear()

    async def next(self, timeout: float):
        while not self._items:
            self._event.clear()
            try:
                await asyncio.wait_for(self._event.wait(), timeout)
            except TimeoutError:
                return None
        return self._items.pop(0)


class BleLink:
    """One open connection to a recorder that speaks the relay protocol (or, for a stock recorder, an open connection and a battery)."""

    OFFER_PAGE_TIMEOUT = 3.0

    def __init__(self, device_id: str):
        self.device_id = device_id
        self.is_open = True
        self.capability: dict = {}
        self.status: dict = {}
        self.rssi: int | None = None
        self._event_cbs: list[Callable[[dict], None]] = []
        self._frame_cbs: list[Callable[[bytes], None]] = []
        self._offer_supported = True
        self._offer_tag = 0
        self._offers: list[dict] = []  # segment records notified after the connect (the fallback for firmware with no `offer`)

    # ---- what a subclass provides
    async def write(self, command: dict) -> None:  # canonical JSON onto the command characteristic
        raise NotImplementedError

    async def write_wire(self, wire: str) -> None:
        """Write a text to the command characteristic exactly as it is. A signed command is checked over its exact bytes, so the server's text goes on as it came."""
        await self.write(json.loads(wire))

    async def read_status(self) -> dict:
        raise NotImplementedError

    async def close(self) -> None:
        self.is_open = False

    # ---- what the link gives the engine
    def on_event(self, cb: Callable[[dict], None]) -> Callable[[], None]:
        self._event_cbs.append(cb)
        return lambda: self._event_cbs.remove(cb) if cb in self._event_cbs else None

    def on_frame(self, cb: Callable[[bytes], None]) -> Callable[[], None]:
        self._frame_cbs.append(cb)
        return lambda: self._frame_cbs.remove(cb) if cb in self._frame_cbs else None

    def push_event(self, message: dict) -> None:
        """A decoded message of the event characteristic. A note goes to the listeners; a status replaces the last; a segment record is an offer."""
        if "note" in message:
            for cb in list(self._event_cbs):
                cb(message)
        elif "adv_phase" in message:
            self.status = message
        elif "recording_id" in message and "seq" in message and "state" in message:
            self._offers.append(message)
        else:
            for cb in list(self._event_cbs):
                cb(message)

    def push_frame(self, frame: bytes) -> None:
        for cb in list(self._frame_cbs):
            cb(frame)

    def drop(self) -> None:
        self.is_open = False

    # ---- the offer request: ask what the recorder would hand over now, a page at a time
    async def offered(self, reason: str) -> list[dict]:
        if not self.is_open:
            raise BleError("the link is closed")
        asked = await self._ask(reason)
        if asked is not None:
            self._offers.clear()  # the records notified after the connect are what this answer replaces
            return asked
        out, self._offers = list(self._offers), []  # firmware without `offer`: what it notified since the last call is what it offers
        return out

    async def _ask(self, reason: str) -> list[dict] | None:
        if not self._offer_supported:
            return None
        self._offer_tag = tag = (self._offer_tag + 1) & 0xFFFF
        pages = Inbox()
        device = self.capability.get("device_id") or self.device_id

        def listen(m: dict) -> None:
            if m.get("note") == "offer" and m.get("tag") == tag:
                pages.add(m)

        stop = self.on_event(listen)
        try:
            out: list[dict] = []
            start = 0
            while True:
                pages.clear()
                await self.write(Commands.offer(reason, start, tag))
                page = await pages.next(self.OFFER_PAGE_TIMEOUT)
                if page is None or page.get("start") != start:
                    if start == 0:
                        self._offer_supported = False
                        return None
                    return out
                for s in page["segments"]:
                    out.append({**s, "protocol": 1, "device_id": device})
                start += len(page["segments"])
                if not page["segments"] or start >= page["total"]:
                    return out
        finally:
            stop()


class BleLayer:
    """The radio: advertisements of the recorders being listened for, and connections to them."""

    def __init__(self) -> None:
        self._sighting_cb: Callable[[Sighting], None] | None = None

    def on_sighting(self, cb: Callable[[Sighting], None]) -> None:
        self._sighting_cb = cb

    def emit(self, s: Sighting) -> None:
        if self._sighting_cb:
            self._sighting_cb(s)

    def listen_for(self, devices: dict[str, str]) -> None:
        """Tell the radio which recorders the owner paired: recorder id to the platform's address for it. A sighting of one of them carries the
        recorder's id; a sighting of any other Texzel or stock recorder carries its address, which is how a recorder that is not paired yet is offered."""

    async def connect(self, device_id: str, stock: bool = False) -> BleLink:
        """Connect to a recorder (by its id, or by an address that is not paired yet) and read its capability and status. Raises BleError when it cannot be reached."""
        raise NotImplementedError

    def stock_connected(self, device_id: str) -> bool:
        return False

    async def start(self) -> None:
        """Begin scanning. Raises BleError with a reason the owner can read when there is no adapter."""

    async def stop(self) -> None:
        pass

