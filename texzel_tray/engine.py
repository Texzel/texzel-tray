"""The relay logic of the tray: which recorder to connect, when to take one over from a lower
ranked relay, what to pull from it and send to the server, and what to tell the server about all of it. A port of the phone's `relay_engine.dart`, so
the two relays follow one set of rules.

It has no timers of its own. The service calls `tick` about once a second and `wake` when something needs doing at once; a test calls `tick` with a
clock it moves itself. Everything it does to a recorder goes through `BleLayer` (a simulated wearable in tests), and everything it says to the server
through `ServerApi`."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from . import brand, machine
from . import firmware_gate as gate
from . import firmware_target
from .api import PIN_CHANGED, NetworkFailure, ServerApi
from .ble import BleError, BleLayer, BleLink, Inbox
from .firmware import FirmwareInstaller, SmpInstaller, fetch_release_keys
from .protocol import Commands, DeviceStatus, Pending, SegmentReader, SegmentRecord, Sighting, canonical, ref
from .store import Store
from .uploader import Delivered, RelayUploader, Stopped, UploadPlan

log = logging.getLogger(__name__)


@dataclass
class RelayRules:
    """The relay numbers, each one a setting. Seconds."""

    handover_rssi: int = -75  # a better ranked relay takes a recorder over at this signal or stronger ...
    handover_steady: float = 10.0  # ... for this long without a break
    reclaim_wait: float = 30.0  # a relay that just lost a recorder waits this long before it reclaims one that is free
    report_holding: float = 60.0  # reports every 60 s while it holds a recorder and every 5 minutes otherwise
    report_idle: float = 300.0
    report_spacing: float = 5.0  # a report is also sent when something the page shows changed, never closer than this
    sighting_fresh: float = 30.0  # an advertisement older than this says nothing about whether a recorder is in range
    steady_gap: float = 5.0  # a signal reading older than this breaks the steady count
    status_every: float = 20.0  # how often a held recorder's status is read again
    burst_length: float = 120.0  # a burst (Save battery) holds the link at most this long
    connect_retry: float = 5.0
    ack_repeat: float = 5.0
    read_range: int = 16384
    read_chunk: int = 240
    link_timeout: float = 10.0  # the longest the relay waits for an answer or a frame before it gives the read up for this pass
    stock_check: float = 10.0  # while holding a stock recorder: how often to ask the server who else holds it (it lets go within 30 s)


class _Dev:
    def __init__(self, device_id: str):
        self.id = device_id
        self.last: Sighting | None = None
        self.last_at: float | None = None
        self.steady_since: float | None = None
        self.link: BleLink | None = None
        self.unsub: list[Callable[[], None]] = []
        self.lost_at: float | None = None
        self.reclaim_until: float | None = None
        self.failed_at: float | None = None
        self.capability: dict | None = None
        self.status: dict | None = None
        self.status_at: float | None = None
        self.offset_ms = 0
        self.cap_sent = False
        self.urgent = False
        self.first_pull = True
        self.manual = False
        self.burst_until: float | None = None
        self.last_burst: float | None = None
        self.connected_at: float | None = None
        self.deferred: dict | None = None
        self.rssi: int | None = None
        self.notes: list[dict] = []
        self.awaiting: dict[str, float] = {}
        self.delivered: set[str] = set()
        self.firmware_refused: set[int] = set()  # the images this tray stopped (refused by the gate or failed): never tried again
        self.updating = False  # a firmware update runs on this recorder: nothing else is done to it until it ends
        self.fw: dict | None = None  # what the window shows: {version, state, pct, error}
        self.plans: dict[str, UploadPlan] = {}  # in memory, with the bytes already read, by server recording id
        self.stopped: set[str] = set()  # the ones the server refused for good
        self.stock_checked: float | None = None
        self.handovers: list[float] = []


@dataclass
class RecorderView:
    id: str
    name: str
    model: str
    state: str  # held, in_range, held_elsewhere, away or stock
    rssi: int | None
    battery_pct: int | None
    charging: bool
    firmware: str
    unconfirmed: int
    memo_waiting: bool
    order: list[str] = field(default_factory=list)
    my_rank: int | None = None
    holder_rank: int | None = None
    seen_at: float | None = None  # when its last advertisement was heard
    firmware_state: str = ""  # fetching, installing, rebooting, done or failed; empty when no update was started since this tray started
    firmware_version: str = ""
    firmware_pct: int | None = None
    firmware_error: str = ""

    def firmware_words(self) -> str:
        """The line of the Recorders window about a firmware update (empty when none was started since the tray started)."""
        v = self.firmware_version
        return {
            "fetching": f"Updating to {v}: getting the image",
            "installing": f"Updating to {v}: sending the image{f', {self.firmware_pct}%' if self.firmware_pct is not None else ''}. Keep the recorder close",
            "rebooting": f"Updating to {v}: the recorder restarts",
            "done": f"Updated to {v}",
            "failed": f"Update to {v} failed: {self.firmware_error}",
        }.get(self.firmware_state, "")


class RelayEngine:
    def __init__(self, ble: BleLayer, api_factory: Callable[[], ServerApi], store: Store, clock: Callable[[], float] = time.time, rules: RelayRules | None = None,
                 kind: str = "tray", platform: str | None = None, app: str | None = None, form: str | None = None, installer: FirmwareInstaller | None = None,
                 firmware_targets: Callable[[], dict | None] | None = None):
        self.ble, self.api_factory, self.store, self._clock = ble, api_factory, store, clock
        self.installer: FirmwareInstaller = installer or SmpInstaller()
        # the targets of the signed Texzel release list (firmware_target.listed_targets), or None when none can be read now. Blocking: it runs in a thread, once for each install,
        # before the owner manifest is checked. Without it the list is not consulted.
        self.firmware_targets = firmware_targets
        self._fw_tasks: dict[str, asyncio.Task] = {}  # recorder id -> the update that runs on it
        self.rules = rules or RelayRules()
        self.kind = kind
        self.platform = machine.system_name() if platform is None else platform
        self.app = f"{brand.get().tray_name} {machine.APP_VERSION}" if app is None else app
        self.form = machine.form() if form is None else form
        self.uploader = RelayUploader(api_factory, store)
        self._devs: dict[str, _Dev] = {}
        self.nearby: dict[str, Sighting] = {}  # recorders in range that are not paired (by address), for the Pair a recorder list
        self.wake_event = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.changes: list[Callable[[], None]] = []
        self._last_report: float | None = None
        self._dirty = True
        self._report_failing = False
        self.revoked = ""
        self.certificate_changed = False  # the last report met a server whose key matches no pin (pins.py)
        self.last_report_at: float | None = None
        self.relay_names: dict[str, str] = {}
        self.stopped_uploads: dict[str, str] = {}  # plan id -> why the server will not take it (shown, the audio stays on the recorder)
        ble.on_sighting(self._on_sighting)
        self._listen()

    # ---------------------------------------------------------------- what the owner paired

    @property
    def relay_id(self) -> str:
        return self.store.relay_id

    @property
    def server_reachable(self) -> bool:
        return not self._report_failing

    def _listen(self) -> None:
        self.ble.listen_for({i: self.store.addresses.get(i, i) for i in self.store.paired})

    def pair_recorder(self, device_id: str, name: str, address: str | None = None) -> None:
        self.store.paired[device_id] = name
        self.store.addresses[device_id] = address or device_id
        self.store.save()
        self.nearby.pop(address or device_id, None)
        self._listen()
        self._dirty = True
        self._changed()

    async def pair_nearby(self, address: str, name: str = "") -> str:
        """Pair a recorder from the Pair a recorder list: connect once, read its own id and model, keep them. Raises BleError when it cannot be reached."""
        near = self.nearby.get(address)
        link = await self.ble.connect(address, stock=bool(near and near.stock))
        try:
            did = link.capability.get("device_id") or (f"stock-{address}" if near and near.stock else address)
            label = name or (near.name if near and near.name else "") or link.capability.get("model", "") or "Recorder"
        finally:
            await self._close_quietly(link)
        self.pair_recorder(did, label, address)
        return did

    async def unpair_recorder(self, device_id: str) -> None:
        self.store.paired.pop(device_id, None)
        self.store.addresses.pop(device_id, None)
        self.store.orders.pop(device_id, None)
        d = self._devs.pop(device_id, None)
        if d and d.link:
            await self._close_quietly(d.link)
        self.store.save()
        self._listen()
        self._changed()

    def order_of(self, device_id: str) -> list[str]:
        return self.store.order_of(device_id)

    def _rank_of(self, device_id: str) -> int:
        order = self.order_of(device_id)
        return order.index(self.relay_id) if self.relay_id in order else 99  # a relay nobody listed ranks below every other

    @property
    def _upload_mode(self) -> str:
        return ((self.store.policy or {}).get("upload") or {}).get("mode", "bursts")

    def _mode_of(self, device_id: str) -> str:
        """How this recorder syncs: in bursts when the owner set it to Save battery, else by the server's upload mode (live unless the server says otherwise)."""
        return "bursts" if device_id in self.store.save_battery else self._upload_mode

    @property
    def _burst_every(self) -> float:
        return float(((self.store.policy or {}).get("upload") or {}).get("burst_minutes", 30)) * 60

    # ---------------------------------------------------------------- advertisements

    def _on_sighting(self, s: Sighting) -> None:
        if s.device_id not in self.store.paired:
            self.nearby[s.device_id] = s  # not paired: offered by address
            return
        d = self._devs.setdefault(s.device_id, _Dev(s.device_id))
        t = self._clock()
        was_urgent = d.last.urgent if d.last else False
        d.last, d.last_at, d.rssi = s, t, s.rssi
        if s.rssi >= self.rules.handover_rssi:
            if d.steady_since is None:
                d.steady_since = t
        else:
            d.steady_since = None
        if s.urgent and not was_urgent:
            self.wake()

    def wake(self) -> None:
        """Safe from any thread (the window's)."""
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self.wake_event.set)
        else:
            self.wake_event.set()

    def _changed(self) -> None:
        for cb in list(self.changes):
            cb()

    def _steady(self, d: _Dev, t: float) -> bool:
        if d.last_at is None or t - d.last_at > self.rules.steady_gap:
            return False  # the readings stopped: not steady
        return d.steady_since is not None and t - d.steady_since >= self.rules.handover_steady

    def _fresh(self, d: _Dev, t: float) -> bool:
        return d.last_at is not None and t - d.last_at <= self.rules.sighting_fresh

    # ---------------------------------------------------------------- one pass

    async def tick(self) -> None:
        self._loop = asyncio.get_running_loop()
        t = self._clock()
        # Recorders are served in the order of what they have waiting (the rank byte: a memo, then context, then a backlog under storage pressure,
        # then the rest), the stronger signal first among equals, so a memo is connected before an idle recorder.
        for d in sorted(self._devs.values(), key=lambda d: ((d.last.need_rank if d.last else 0xFF), -(d.last.rssi if d.last else -127))):
            if d.id not in self.store.paired:
                continue
            try:
                await self._step(d, t)
            except BleError:
                await self._lose(d, t)
        await self._maybe_report(t)

    async def _step(self, d: _Dev, t: float) -> None:
        if d.updating:
            return  # an update runs on it (`_install`): the recorder is left alone until it ends
        if d.link is not None and not d.link.is_open:
            await self._lose(d, t)
        if self.revoked:
            return
        s = d.last
        if s is None:
            return
        if s.stock:
            await self._step_stock(d, t)
            return
        if d.link is None and self._should_connect(d, t):
            await self._connect(d, t)
        if d.link is not None:
            await self._service(d, t)

    def _should_connect(self, d: _Dev, t: float) -> bool:
        if self.revoked or not self.store.is_paired or not self._fresh(d, t):
            return False
        if d.failed_at is not None and t - d.failed_at < self.rules.connect_retry:
            return False
        s = d.last
        if s.urgent and s.holder_rank is None:
            return True  # a memo or its context waits for a relay: no waiting, whatever the schedule
        if s.holder_rank is not None:
            return self._rank_of(d.id) < s.holder_rank and self._steady(d, t)  # held by another relay: take it over only when this one ranks higher and is steady
        if d.reclaim_until is not None and t < d.reclaim_until:
            return False
        if self._mode_of(d.id) == "bursts" and not d.manual:
            return d.last_burst is None or t - d.last_burst >= self._burst_every
        return True

    async def _connect(self, d: _Dev, t: float) -> None:
        try:
            link = await self.ble.connect(d.id)
        except BleError:
            d.failed_at = t
            return
        d.link, d.capability, d.status, d.status_at = link, link.capability, link.status, t
        d.cap_sent, d.first_pull, d.connected_at, d.last_burst, d.failed_at = False, True, t, t, None
        d.burst_until = t + self.rules.burst_length
        self._fw_settle(d)
        d.unsub = [link.on_event(lambda m, d=d: self._on_event(d, m))]
        await link.write(Commands.set_time(int(t * 1000)))  # the wearable's clock is corrected on every connect (the segment anchors need wall clock time)
        known = self.store.orders.get(d.id)
        if isinstance(known, dict):
            await link.write(Commands.set_order(known["relays"], known["version"]))
        d.status = await link.read_status()
        at = DeviceStatus(d.status).at
        d.offset_ms = at.clock_ms - at.mono_ms
        if DeviceStatus(d.status).pending.instruction > 0:
            d.urgent = True
        self._dirty = True
        self._changed()

    async def _lose(self, d: _Dev, t: float) -> None:
        link, d.link = d.link, None
        for u in d.unsub:
            u()
        d.unsub = []
        d.lost_at, d.reclaim_until, d.steady_since, d.deferred = t, t + self.rules.reclaim_wait, None, None
        d.awaiting.clear()
        d.manual = False
        if link is not None:
            await self._close_quietly(link)
        self._dirty = True
        self._changed()

    @staticmethod
    async def _close_quietly(link: BleLink) -> None:
        try:
            await link.close()
        except Exception:
            pass

    def _on_event(self, d: _Dev, m: dict) -> None:
        if "note" not in m:
            return
        d.notes.append(m)
        if m["note"] == "priority_ready":
            d.urgent = True
            self.wake()

    # ---------------------------------------------------------------- a held recorder

    async def _service(self, d: _Dev, t: float) -> None:
        link = d.link
        if d.status_at is None or t - d.status_at >= self.rules.status_every or d.urgent:
            d.status, d.status_at = await link.read_status(), t
        st = DeviceStatus(d.status)
        before = d.urgent
        if st.pending.instruction > 0:
            d.urgent = True
        if not before and d.urgent:
            self._dirty = True  # the page says "Memo waiting on ..." from the next report
        if d.deferred is not None and not st.pending.any and not d.urgent:  # a command the server sent that waited for the pending memo to be on its way
            cmd, d.deferred = d.deferred, None
            await self._run(d, cmd, t)
            if d.link is None:
                return
        mode = self._mode_of(d.id)
        in_burst = d.burst_until is not None and t < d.burst_until
        may_pull = (d.urgent or st.pending.any or mode == "immediate" or (mode == "bursts" and (in_burst or d.manual))
                    or (mode == "charging" and st.charging) or d.manual)
        if may_pull:
            reason = "connect" if d.first_pull else ("burst" if mode == "bursts" and not d.urgent else "live")
            d.first_pull = False
            offered = [SegmentRecord(r) for r in await link.offered(reason)]
            await self._pull_and_send(d, link, offered, t)
            d.manual = False
            d.status, d.status_at = await link.read_status(), t
            st = DeviceStatus(d.status)
            if not st.pending.any and not self._priority_open(d):  # a memo or its context that this relay holds but the server does not yet is still pending
                d.urgent = False
            if offered:
                self._dirty = True
                self._changed()
        await self._confirms(d, link, t)
        # a burst ends when its time is up and nothing waits: the recorder goes back to slow advertising
        if (mode == "bursts" and not d.urgent and not st.pending.any and d.deferred is None and not (d.burst_until and d.burst_until > t)
                and not d.awaiting and not self.store.to_confirm.get(d.id)):
            await self._lose(d, t)
            d.reclaim_until = None  # this was a choice, not a loss

    def _priority_open(self, d: _Dev) -> bool:
        return any((p.is_memo or p.klass == "context") and p.id not in d.stopped for p in d.plans.values())

    def _wall_of(self, d: _Dev, s: SegmentRecord) -> int:
        return s.wall_start_ms if s.wall_start_ms is not None else s.start.mono_ms + d.offset_ms

    @staticmethod
    def _class_rank(k: str) -> int:
        return 0 if k == "instruction" else (1 if k == "context" else 2)

    async def _pull_and_send(self, d: _Dev, link: BleLink, offered: list[SegmentRecord], t: float) -> None:
        """Read what is offered (and what an earlier run left unfinished), send it, and remember to confirm it."""
        for p in self.uploader.plan(offered, lambda s: self._wall_of(d, s), d.delivered):
            d.plans.setdefault(p.id, p)
        for p in self.uploader.unfinished():
            if p.device_id == d.id:
                d.plans.setdefault(p.id, p)  # what a restart left: its audio is read from the recorder again
        plans = [p for p in d.plans.values() if p.id not in d.stopped]
        plans.sort(key=lambda p: self._class_rank(p.klass))  # memos first, then their context (newest first as offered), then the backlog; a stable sort
        memos: list[str] = []
        for p in plans:
            if not await self._read(d, link, p):
                continue
            if p.is_memo:
                memos.append(p.segments[0].recording_id)
                await link.write(Commands.ack_priority(memos))  # this relay holds the memo now: the priority advertising schedule can end
            self.uploader.remember(p)
            self.store.save()
            outcome = await self.uploader.send(p)
            if isinstance(outcome, Delivered):
                for s in p.segments:
                    d.delivered.add(f"{d.id}/{s.recording_id}/{s.seq}")
                    self.store.to_confirm.setdefault(d.id, {})[f"{s.recording_id}/{s.seq}"] = {"rec": s.recording_id, "seq": s.seq}
                d.plans.pop(p.id, None)
                self.store.save()
                self._dirty = True
            elif isinstance(outcome, Stopped):
                d.stopped.add(p.id)  # the server will not take it (closed, trashed, refused): the owner is told, the audio stays on the recorder
                self.stopped_uploads[p.id] = outcome.message
                self._dirty = True

    async def _read(self, d: _Dev, link: BleLink, p: UploadPlan) -> bool:
        """Read every segment of a plan that has no bytes yet, a range at a time; the whole must hash to the index entry's sha256. Then `mark_sent`."""
        tag = 0
        fresh: list[dict] = []
        for s in p.send_order:
            if s.data is not None:
                continue
            reader = SegmentReader(s.sha256)
            frames, answers = Inbox(), Inbox()
            un_frame = link.on_frame(frames.add)
            un_note = link.on_event(lambda m, a=answers: a.add(m) if m.get("note") == "segment_read" else None)
            try:
                gave_up = False
                while not reader.done and not gave_up:
                    tag = (tag + 1) & 0xFFFF
                    answers.clear()
                    await link.write(Commands.read_segment(s.recording_id, s.seq, reader.next_offset, self.rules.read_range, self.rules.read_chunk, tag))
                    answer = await answers.next(self.rules.link_timeout)
                    if answer is None or answer["status"] != "ok":
                        gave_up = True  # gone, not closed, or no answer: the recorder keeps it and offers it again
                        break
                    reader.begin(tag, answer["size"])
                    got = 0
                    while got < answer["length"] and not reader.done:
                        f = await frames.next(self.rules.link_timeout)
                        if f is None:
                            gave_up = True  # a lost frame: ask again from the first byte not held, on the next pass
                            break
                        before = reader.next_offset
                        reader.accept(f)
                        got += reader.next_offset - before
                if gave_up or not reader.verified():
                    return False
                s.data = bytes(reader.data)
                fresh.append(s.ref)
            finally:
                un_note()
                un_frame()
        if fresh:
            await link.write(Commands.mark_sent(fresh))
            d.awaiting["mark_sent"] = self._clock()
        return True

    async def _confirms(self, d: _Dev, link: BleLink, t: float) -> None:
        """Tell the recorder which segments the server holds, so it may free the audio; repeat until it says `ack`."""
        for n in list(d.notes):
            d.notes.remove(n)  # a priority_ready has set `urgent`; storage, lost and gap the recorder repeats in its status
            if n.get("note") != "ack":
                continue
            d.awaiting.pop(n["cmd"], None)
            if n["cmd"] == "confirm":
                mine = self.store.to_confirm.get(d.id)
                for r in n["segments"]:
                    for seq in r["seqs"]:
                        if mine is not None:
                            mine.pop(f"{r['recording_id']}/{seq}", None)
                        d.delivered.discard(f"{d.id}/{r['recording_id']}/{seq}")
                if mine is not None and not mine:
                    self.store.to_confirm.pop(d.id, None)
                self.store.save()
        mine = self.store.to_confirm.get(d.id)
        if not mine:
            return
        sent = d.awaiting.get("confirm")
        if sent is not None and t - sent < self.rules.ack_repeat:
            return
        by_rec: dict[str, list[int]] = {}
        for e in mine.values():
            by_rec.setdefault(e["rec"], []).append(e["seq"])
        await link.write(Commands.confirm([ref(r, seqs) for r, seqs in by_rec.items()]))
        d.awaiting["confirm"] = t

    # ---------------------------------------------------------------- a recorder on stock firmware

    async def _step_stock(self, d: _Dev, t: float) -> None:
        """Stock firmware speaks no Texzel protocol. The first relay to connect holds it; this tray lets go within `stock_check` seconds of the
        server showing another relay as its holder."""
        if d.link is not None and not d.link.is_open:
            await self._lose(d, t)
        if d.link is None:
            if not self.store.hold_stock or not self.store.is_paired or self.revoked or not self._fresh(d, t):
                return
            if d.reclaim_until is not None and t < d.reclaim_until:
                return
            if d.failed_at is not None and t - d.failed_at < self.rules.connect_retry:
                return
            try:
                link = await self.ble.connect(d.id, stock=True)
            except BleError:
                d.failed_at = t
                return
            d.link, d.capability, d.status, d.status_at, d.stock_checked = link, link.capability, link.status, t, t
            self._dirty = True
            self._changed()
            return
        if d.stock_checked is not None and t - d.stock_checked < self.rules.stock_check:
            return
        d.stock_checked = t
        d.status = await d.link.read_status()
        api = self.api_factory()
        try:
            res = await api.get_json("/api/v1/devices")
        except NetworkFailure:
            return
        finally:
            await api.aclose()
        if not res.ok:
            return
        for row in res.json.get("devices", []):
            holder = (row.get("held_by") or {}).get("id")
            if row.get("id") == d.id and holder and holder != self.relay_id:
                await self._lose(d, t)  # another relay holds it: let go (the reclaim wait keeps this tray from taking it straight back)
                return

    # ---------------------------------------------------------------- the owner's actions

    async def connect_here(self, device_id: str) -> None:
        """Connect to this recorder now, whatever its relay order says, and make this computer its best ranked relay."""
        order = [self.relay_id] + [r for r in self.order_of(device_id) if r != self.relay_id]
        await self.set_order(device_id, order[:4])
        d = self._devs.get(device_id)
        if d is None or d.link is not None:
            return
        t = self._clock()
        try:
            await self._connect(d, t)
        except BleError:
            d.failed_at = t

    async def set_order(self, device_id: str, relays: list[str]) -> None:
        """The order is written to the server (source app) and to the recorder when this computer holds it."""
        api = self.api_factory()
        version = (self.store.orders.get(device_id) or {}).get("version", 0)
        try:
            res = await api.put_json(f"/api/v1/devices/{device_id}/order", {"relays": relays, "source": "app"})
            if res.ok:
                order = res.json.get("order")
                version = order.get("version", version) if isinstance(order, dict) else version
            else:
                return
        except NetworkFailure:
            version += 1  # with the server away the order is still written to the recorder, which decides who holds it
        finally:
            await api.aclose()
        self.store.orders[device_id] = {"version": version, "relays": relays}
        self.store.save()
        d = self._devs.get(device_id)
        if d and d.link is not None and d.link.is_open:
            await d.link.write(Commands.set_order(relays, version))
        self._dirty = True
        self._changed()

    def sync_now(self, device_id: str) -> None:
        """Sync now (a recorder set to manual, or the owner pressing Sync): pull everything it holds on the next tick."""
        d = self._devs.get(device_id)
        if d is None:
            return
        d.manual, d.last_burst = True, None
        self.wake()

    # ---------------------------------------------------------------- reports

    def _holding(self) -> bool:
        return any(d.link is not None for d in self._devs.values())

    async def _maybe_report(self, t: float) -> None:
        if self.revoked or not self.store.is_paired:
            return
        every = self.rules.report_holding if self._holding() else self.rules.report_idle
        last = self._last_report
        due = last is None or t - last >= every
        spaced = last is None or t - last >= self.rules.report_spacing
        if due or (self._dirty and spaced):
            await self.report(t)

    def build_report(self, t: float) -> dict:
        """The report of what this relay sees and holds. Exactly what goes to the server."""
        devices = []
        for d in self._devs.values():
            if d.id not in self.store.paired or d.last is None:
                continue
            s = d.last
            link = d.link
            if s.stock:
                held = link is not None and link.is_open
                if not held and not self._fresh(d, t):
                    continue
                e = {"device_id": d.id, "held": held, "capability": stock_capability(d.id), "pending_priority": Pending().to_json()}
                if d.rssi is not None:
                    e["rssi"] = max(-127, min(0, d.rssi))
                devices.append(e)
            elif link is not None and link.is_open and d.status is not None:
                rssi = link.rssi if link.rssi is not None else d.rssi
                e = {"device_id": d.id, "held": True, "status": d.status, "pending_priority": DeviceStatus(d.status).pending.to_json()}
                if rssi is not None:
                    e["rssi"] = max(-127, min(0, rssi))
                if not d.cap_sent and d.capability:
                    e["capability"] = d.capability
                devices.append(e)
            elif self._fresh(d, t):
                devices.append({"device_id": d.id, "held": False, "rssi": max(-127, min(0, s.rssi)), "pending_priority": Pending().to_json()})
        return {"protocol": 1, "relay_id": self.relay_id, "kind": self.kind, "sent_at_ms": int(t * 1000), "policy_version": self.store.policy_version, "devices": devices}

    async def report(self, at: float | None = None) -> None:
        t = self._clock() if at is None else at
        self._last_report, self._dirty = t, False
        body = canonical(self.build_report(t))
        api = self.api_factory()
        try:
            res = await api.relay_report(self.relay_id, body, platform=self.platform, app=self.app, form=self.form)
            if res.status == 403:
                self.revoked = "This computer was removed from the server. Pair it again."
                for d in self._devs.values():
                    if d.link is not None:
                        await self._lose(d, t)  # nothing is sent after this, and a recorder held for nobody is let go
                self._changed()
                return
            if not res.ok:
                self._report_failing = True
                self._changed()
                return
            self._report_failing = False
            self.certificate_changed = False
            self.last_report_at = t
            if getattr(api, "rotated", False):
                await self._follow_rotation(api)
            for d in self._devs.values():
                if d.link is not None:
                    d.cap_sent = True
            await self._apply(res.json, t)
            await self._firmware(api)
            await self._names(api)
        except NetworkFailure as e:
            self._report_failing = True  # handovers and recording go on by the same rules; the next report carries on
            self.certificate_changed = e.reason == PIN_CHANGED
            self._changed()
        finally:
            await api.aclose()
        self._changed()

    async def _follow_rotation(self, api: ServerApi) -> None:
        """The server uses its next key (`k2`). Ask it for the new pair of pins and keep them. Only the owner's token can read them: a relay token gets
        nothing, and then the tray keeps the pins it has."""
        try:
            fresh = await api.current_pins()
        except NetworkFailure:
            return
        if fresh and fresh != self.store.pins:
            self.store.pins = fresh
            self.store.save()

    async def _apply(self, reply: dict, t: float) -> None:
        pol = reply.get("policy")
        if isinstance(pol, dict):
            self.store.policy, self.store.policy_version = pol, pol["version"]
        rules = reply.get("rules")
        if isinstance(rules, dict):
            self.store.rules = rules  # cached: the next recording is captured with it, and so is every one while the server is away
        saving = reply.get("save_battery")
        if isinstance(saving, list):
            self.store.save_battery = [str(x) for x in saving]
        for o in reply.get("order") or []:
            self.store.orders[o["device_id"]] = {"version": o["version"], "relays": list(o["relays"])}
            d = self._devs.get(o["device_id"])
            if d and d.link is not None and d.link.is_open:
                await d.link.write(Commands.set_order(o["relays"], o["version"]))
        self.store.save()
        for c in reply.get("commands") or []:
            d = self._devs.get(c["device_id"])
            if d is None or d.link is None or not d.link.is_open:
                continue  # the recorder is gone: the command is dropped, not queued
            cmd = c["command"]
            waiting = DeviceStatus(d.status or d.link.status).pending.any or d.urgent
            if cmd["cmd"] == "handover" and waiting:
                d.deferred = cmd  # hold the connection while a memo or its context is pending (it and its context finish first)
                continue
            await self._run(d, cmd, t)

    async def _run(self, d: _Dev, cmd: dict, t: float) -> None:
        if d.link is None:
            return
        await d.link.write(cmd)
        if cmd["cmd"] in ("handover", "release"):
            d.handovers.append(t)
            await self._lose(d, t)

    async def _names(self, api: ServerApi) -> None:
        """The names of the relays, so the Recorders window can say "Order: Laptop tray, Pixel 8" instead of ids. Not needed for any rule."""
        res = await api.get_json("/api/v1/devices")
        if res.ok:
            self.relay_names = {r["id"]: r["name"] for r in res.json.get("relays", []) if "id" in r and "name" in r}

    # ---------------------------------------------------------------- firmware: the tray is a relay for updates too
    #
    # The same steps as the phone's `relay_engine.dart`: ask the server what is assigned, fetch the image, run the gate (firmware_gate.py) before one byte goes to the
    # recorder, send the signed `update_mode` and wait for `ack`, then upload with mcumgr (firmware.py), and say each step to the server. The recorder confirms the new image
    # itself; the server learns from the capability record it sends when it connects again. An update takes minutes, so it runs as its own task and the relay goes on.

    async def _firmware(self, api: ServerApi) -> None:
        if not any(d.link is not None for d in self._devs.values()):
            return
        res = await api.get_json(f"/api/v1/relays/{self.relay_id}/firmware")
        if not res.ok:
            return
        for a in res.json.get("updates") or []:
            d = self._devs.get(a.get("device_id"))
            if d is None or d.link is None or not d.link.is_open or a.get("state") != "assigned" or a.get("image_id") in d.firmware_refused or d.updating:
                continue
            d.updating = True
            d.firmware_refused.add(a["image_id"])  # one try for each image: a refusal or a failure is final, the owner starts it again from the server
            self._fw_tasks[d.id] = asyncio.create_task(self._install(d, a))

    async def wait_firmware(self) -> None:
        """Wait for the updates that run now (tests, and a clean stop)."""
        tasks = [t for t in self._fw_tasks.values() if not t.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _show_fw(self, d: _Dev, state: str, version: str, pct: int | None = None, error: str = "") -> None:
        d.fw = {"version": version, "state": state, "pct": pct, "error": error}
        self._changed()

    def firmware_status(self) -> dict[str, dict]:
        return {i: dict(d.fw) for i, d in self._devs.items() if d.fw}

    def _fw_settle(self, d: _Dev) -> None:
        """The recorder is back after an update: what it runs now says whether it took (the server decides the same from the capability record)."""
        if d.fw is None or d.fw["state"] != "rebooting":
            return
        running = (d.capability or {}).get("fw_version", "")
        if gate.same_version(running, d.fw["version"]):
            self._show_fw(d, "done", d.fw["version"])
        else:
            self._show_fw(d, "failed", d.fw["version"], error=f"The recorder came back on {running}, so the update did not take")

    async def _pinned_release_keys(self, api: ServerApi) -> dict[str, str]:
        """The release keys this tray trusts. The first time, the server's active key is pinned (trust on first use, said in the log). From then on the server is not asked: a
        key it makes later is not trusted until the owner runs `texzel-tray firmware trust`."""
        if self.store.release_pins:
            return dict(self.store.release_pins)
        pins = await fetch_release_keys(api)
        if pins:
            self.store.release_pins = pins
            self.store.save()
            log.info("firmware: pinned the server's release key %s", ", ".join(gate.fingerprint(p) for p in pins.values()))
        return pins

    async def _listed(self) -> dict | None:
        """What the signed release list says now, or None when it can not be read (the owner manifest is then the only publisher check)."""
        if self.firmware_targets is None:
            return None
        try:
            return await asyncio.to_thread(self.firmware_targets)
        except Exception:  # noqa: BLE001  a fault in reading the list is the same as a list that can not be read
            log.info("firmware: the signed release list could not be read", exc_info=True)
            return None

    async def _open_door(self, link: BleLink, wire: str) -> None:
        """Send the signed `update_mode` (the server's text, byte for byte) and wait for the recorder to say it opened the door. Nothing is uploaded before this is `ack`."""
        answer: asyncio.Future = asyncio.get_running_loop().create_future()

        def on_event(m: dict) -> None:
            if m.get("cmd") == "update_mode" and "note" in m and not answer.done():
                answer.set_result(m)

        stop = link.on_event(on_event)
        try:
            await link.write_wire(wire)
            try:
                m = await asyncio.wait_for(answer, self.rules.link_timeout)
            except TimeoutError:
                raise gate.FirmwareFailure("The recorder did not answer the update command") from None
            if m.get("note") != "ack":
                raise gate.FirmwareFailure(gate.door_refusal(m.get("reason")))
        except BleError:
            raise gate.FirmwareFailure("The recorder did not take the update command") from None
        finally:
            stop()

    async def _install(self, d: _Dev, a: dict) -> None:
        api = self.api_factory()
        version = str(a.get("version") or "")
        path = f"/api/v1/devices/{d.id}/firmware"

        async def say(state: str, error: str = "") -> None:
            try:
                await api.post_json(path, {"relay": self.relay_id, "state": state, **({"error": error[:200]} if error else {})})
            except NetworkFailure:
                pass  # the server learns the end from the capability record the recorder sends

        try:
            self._show_fw(d, "fetching", version)
            await say("fetching")
            image = await api.get_bytes(a["url"])
            if image is None:
                raise gate.FirmwareFailure("The server did not send the image")
            if len(image) != a.get("size") or hashlib.sha256(image).hexdigest() != a.get("sha256"):
                raise gate.FirmwareFailure("The image does not match its checksum")
            link = d.link
            if link is None or not link.is_open:
                raise gate.FirmwareFailure("The recorder is out of range")
            # every check runs before the first byte goes to the recorder, and a refusal ends the update
            status = DeviceStatus(await link.read_status())
            cap = link.capability or d.capability or {}
            # the signed Texzel release list comes first: an image it names for another board, or a different file under a released version, is refused. An image it does not
            # name (an owner upload), or a list that can not be read, goes on to the owner manifest.
            listed = await self._listed()
            if listed is not None:
                firmware_target.check(listed, image, cap.get("board", ""), a.get("version"))
            approved = gate.check(
                image=image, assignment=a, pinned=await self._pinned_release_keys(api), board=cap.get("board", ""), running_version=cap.get("fw_version", ""),
                floor=cap.get("fw_floor"), battery_pct=status.battery_pct, charging=status.charging)
            await self._open_door(link, gate.update_wire(a.get("update_mode")))
            self._show_fw(d, "installing", approved.version, 0)
            await say("installing")
            # the recorder advertises for the SMP service again once this connection is closed (a second connection from this computer would not find it)
            await self._lose(d, self._clock())
            await self.installer.install(self.store.addresses.get(d.id, d.id), image, approved.version,
                                         lambda off, n: self._show_fw(d, "installing", approved.version, min(100, off * 100 // max(n, 1))))
            self._show_fw(d, "rebooting", approved.version)
            await say("rebooting")
            d.cap_sent = False  # its capability record, sent when it connects again, is the server's confirmation (or the rollback)
            d.reclaim_until = None
        except gate.FirmwareFailure as e:
            self._show_fw(d, "failed", version, error=e.message)
            await say("failed", e.message)
        except (BleError, NetworkFailure) as e:
            msg = "The recorder was lost during the update" if isinstance(e, BleError) else "The server did not answer during the update"
            self._show_fw(d, "failed", version, error=msg)
            await say("failed", msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a fault of ours must not leave the recorder shown as updating for ever
            log.exception("firmware: the update stopped")
            msg = f"The update stopped ({type(e).__name__})"
            self._show_fw(d, "failed", version, error=msg)
            await say("failed", msg)
        finally:
            d.updating = False
            await api.aclose()
            self._changed()

    # ---------------------------------------------------------------- what the Recorders window shows

    def recorders(self) -> list[RecorderView]:
        t = self._clock()
        out = []
        for rid, name in self.store.paired.items():
            d = self._devs.get(rid)
            cap = (d.capability if d else None) or {}
            st = DeviceStatus(d.status) if d and d.status else None
            link = d.link if d else None
            if d and d.last and d.last.stock:
                state = "held" if link is not None and link.is_open else "stock"
            elif link is not None and link.is_open:
                state = "held"
            elif d and self._fresh(d, t):
                state = "held_elsewhere" if d.last.holder_rank is not None else "in_range"
            else:
                state = "away"
            order = self.order_of(rid)
            out.append(RecorderView(
                rid, name, cap.get("model", ""), state, d.rssi if d else None, st.battery_pct if st else None, st.charging if st else False, cap.get("fw_version", ""),
                st.unconfirmed if st else 0, bool(st and st.pending.instruction > 0), order, order.index(self.relay_id) if self.relay_id in order else None,
                d.last.holder_rank if d and d.last else None, d.last_at if d else None,
                *((d.fw["state"], d.fw["version"], d.fw["pct"], d.fw["error"]) if d and d.fw else ())))
        return out

    async def dispose(self) -> None:
        for task in self._fw_tasks.values():
            task.cancel()
        await asyncio.gather(*self._fw_tasks.values(), return_exceptions=True)
        for d in self._devs.values():
            for u in d.unsub:
                u()
            if d.link is not None:
                await self._close_quietly(d.link)


def stock_capability(device_id: str) -> dict:
    """What a recorder on the stock Omi firmware can say about itself: nothing but that it exists ("Stock firmware: basic switching only")."""
    return {
        "protocol": 1, "device_id": device_id, "model": "Omi", "board": "stock", "fw_version": "stock", "wifi": False, "motion": False, "ram_tier": "small",
        "battery_sensing": True, "buttons": 1, "priority_classes": 3,
        "storage": {"kind": "flash", "bytes": 1, "removable": False, "card_detect": False, "hours": 0},
        "mic": {"kind": "pdm", "hw_wake": False}, "ptt": {"gestures": ["tap_tap"], "max_s": 10, "haptic": False},
    }
