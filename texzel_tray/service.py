"""Runs the tray: the relay, the watch folders, the memo recorder and a small control port (so `texzel-tray memo` can reach the running tray). It is the
whole tray with no window, which is what a computer with no screen and the end to end test use (`texzel-tray run --headless`); the windows are a layer
over the same object (gui/)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine

from . import brand, firmware_target, machine, pairing, update
from .api import ServerApi
from .ble import BleError, BleLayer
from .engine import RelayEngine, RelayRules
from .memo import MemoRecorder, MicSource
from .capture import CaptureSource
from .store import Store, write_atomic
from .watch import Watcher

log = logging.getLogger("texzel_tray")


class LogRing(logging.Handler):
    """The recent lines the Status window shows."""

    def __init__(self, size: int = 200):
        super().__init__()
        self.lines: deque[str] = deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


class Service:
    def __init__(self, store: Store, ble: BleLayer, clock: Callable[[], float] = time.time, rules: RelayRules | None = None, source_factory=MicSource,
                 stable_s: float | None = None, rescan_s: float | None = None, api_factory: Callable[[], ServerApi] | None = None,
                 auto_check_updates: bool = False, updater_factory: Callable[[], update.Updater] | None = None, capture: bool | None = None, capture_backend=None,
                 capture_encode=None):
        self.store, self.ble, self._clock, self._api_factory = store, ble, clock, api_factory
        self.auto_check_updates = auto_check_updates  # the daily look at the release feed (the command line turns it on; tests leave it off)
        self._updater_factory = updater_factory
        self.update_busy = False
        self.update_progress = ""
        self.started_at = clock()
        self.ring = LogRing()
        log.addHandler(self.ring)
        log.setLevel(logging.INFO)
        self.engine = RelayEngine(ble, self.api_factory, store, clock, rules, firmware_targets=self._firmware_targets)
        kw = {k: v for k, v in (("stable_s", stable_s), ("rescan_s", rescan_s)) if v is not None}
        self.watcher = Watcher(store, self.api_factory, clock, **kw)
        self.memo = MemoRecorder(store, self.api_factory, clock, source_factory)
        # the tray as a capture source for meetings: only when the owner turned it on (`texzel-tray capture on`) or started the tray with `run --capture`
        self.capture = CaptureSource(store, self.api_factory, capture_backend, clock, encode=capture_encode) if (store.capture if capture is None else capture) else None
        self.bluetooth_error = ""
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._control = None
        self.loop: asyncio.AbstractEventLoop | None = None

    def api_factory(self) -> ServerApi:
        return self._api_factory() if self._api_factory else ServerApi(self.store.server, self.store.token, pins=self.store.pins)

    pair_api = None  # tests: a function from the server address to the api that redeems the code

    async def pair(self, offer: pairing.PairingOffer, name: str = "") -> pairing.PairingResult:
        """The Pairing window's Pair: redeem the code, keep the result, and let the relay report at once."""
        result = await pairing.pair(self.store, offer, name, api=self.pair_api(offer.server) if self.pair_api else None)
        if result.ok:
            self.engine._dirty = True
            self.engine.revoked = ""
            self.engine.wake()
        return result

    def unpair(self) -> None:
        self.store.unpair()
        self.engine.revoked = ""

    # ---------------------------------------------------------------- the loops

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        try:
            await self.ble.start()
        except BleError as e:
            self.bluetooth_error = str(e)
            log.warning("Bluetooth is not available: %s", e)
        self._tasks = [asyncio.create_task(self._relay_loop()), asyncio.create_task(self.watcher.run()), asyncio.create_task(self._memo_loop())]
        if self.auto_check_updates:
            self._tasks.append(asyncio.create_task(self._update_loop()))
        if self.capture is not None:
            self._tasks.append(asyncio.create_task(self.capture.run()))
        await self._start_control()
        log.info("The tray is running%s", "" if self.store.is_paired else " (not paired yet)")
        await self._stop.wait()
        for t in self._tasks:
            t.cancel()
        self.watcher.stop()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._control is not None:
            self._control.close()
        await self.engine.dispose()
        await self.ble.stop()
        self._remove_control_file()

    def stop(self) -> None:
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._stop.set)

    async def _relay_loop(self) -> None:
        while True:
            try:
                await self.engine.tick()
            except Exception as e:  # a bad pass must not end the relay
                log.warning("Relay pass failed: %s: %s", type(e).__name__, e)
            try:
                await asyncio.wait_for(self.engine.wake_event.wait(), 1.0)
            except TimeoutError:
                pass
            self.engine.wake_event.clear()

    async def _memo_loop(self) -> None:
        while True:
            try:
                self.memo.check_cap()
                for memo_id in await self.memo.send_pending():
                    log.info("Memo %s reached the server", memo_id)
            except Exception as e:
                log.warning("Memo pass failed: %s: %s", type(e).__name__, e)
            await asyncio.sleep(1.0)

    # ---------------------------------------------------------------- updates (never installed unless the owner asks)

    def updater(self) -> update.Updater:
        if self._updater_factory:
            return self._updater_factory()
        return update.Updater(self.store.home, self.store.update_mirror_order(), channel=self.store.update_channel, say=self._say_update)

    def _firmware_targets(self) -> dict | None:
        """The signed release list for the firmware gate: the owner's server first, then the settings (the same order as the tray's own update check), checked against the root
        that ships in the package. None when there is no mirror or no list can be trusted (blocking; the engine runs it in a thread)."""
        mirrors = self.store.update_mirror_order()
        if not mirrors:
            return None
        return firmware_target.listed_targets(mirrors, update.load_trusted_root(), self.store.home / "cache" / "tuf-fw")

    def _say_update(self, msg: str) -> None:
        self.update_progress = msg
        log.info("%s", msg)

    async def _update_loop(self) -> None:
        await asyncio.sleep(20)
        while True:
            try:
                if not self.update_busy:
                    await asyncio.to_thread(self.updater().check, False)  # a day passes between two real network calls
            except Exception as e:
                log.warning("Update check failed: %s: %s", type(e).__name__, e)
            await asyncio.sleep(3600)

    async def check_update(self) -> update.CheckResult:
        """The Check now button: always asks the feed. It never raises."""
        return await asyncio.to_thread(self.updater().check, True)

    async def run_update(self) -> update.UpdateResult:
        """The Update button."""
        return await self._update_job(lambda u: u.apply())

    async def rollback_update(self) -> update.UpdateResult:
        return await self._update_job(lambda u: u.rollback())

    async def _update_job(self, job: Callable[[update.Updater], update.UpdateResult]) -> update.UpdateResult:
        if self.update_busy:
            return update.UpdateResult("refused", "An update is running. Wait for it to end.")
        self.update_busy, self.update_progress = True, ""
        try:
            return await asyncio.to_thread(lambda: job(self.updater()))
        finally:
            self.update_busy = False

    # ---------------------------------------------------------------- the control port

    async def _start_control(self) -> None:
        token = secrets.token_hex(16)
        self._control = await asyncio.start_server(lambda r, w: self._serve(r, w, token), "127.0.0.1", 0)
        port = self._control.sockets[0].getsockname()[1]
        write_atomic(self.store.home / "control.json", json.dumps({"port": port, "token": token, "pid": os.getpid()}).encode())

    def _remove_control_file(self) -> None:
        try:
            (self.store.home / "control.json").unlink()
        except OSError:
            pass

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, token: str) -> None:
        try:
            line = (await asyncio.wait_for(reader.readline(), 5)).decode().strip()
            given, _, command = line.partition(" ")
            if not secrets.compare_digest(given, token):
                reply = {"error": "refused"}
            elif command == "memo":
                reply = {"recording": self.memo.toggle()}
            elif command == "scan":
                await self.watcher.scan()
                reply = {"ok": True}
            elif command == "status":
                reply = self.status()
            elif command == "quit":
                self._stop.set()
                reply = {"ok": True}
            else:
                reply = {"error": "unknown command"}
            writer.write((json.dumps(reply) + "\n").encode())
            await writer.drain()
        except (TimeoutError, ConnectionError, ValueError):
            pass
        finally:
            writer.close()

    # ---------------------------------------------------------------- what the Status window shows

    @property
    def certificate_changed(self) -> bool:
        return self.engine.certificate_changed

    def storage_warning(self) -> str:
        """Words for the owner when a secret is not in the keyring, or the sealed queue did not open. Empty when all is well."""
        if self.store.queue_error:
            return self.store.queue_error
        if self.store.token_storage == "file":
            return "This computer has no keyring, so the sign in is kept in a file that only you can read. Start a keyring (for example GNOME Keyring or KWallet) and the tray moves it there."
        return ""

    def status(self) -> dict:
        e = self.engine
        return {
            "paired": self.store.is_paired, "server": self.store.server, "name": self.store.name, "relay_id": self.store.relay_id,
            "server_reachable": e.server_reachable, "last_report_at": e.last_report_at, "revoked": e.revoked, "rules_version": self.store.policy_version,
            "uptime_s": int(self._clock() - self.started_at), "bluetooth_error": self.bluetooth_error, "form": machine.form(), "system": machine.system_name(),
            "capture": self.capture.status() if self.capture is not None else {"on": False},
            "memo_recording": self.memo.recording, "memo_waiting": len(self.memo.pending()), "memo_error": self.memo.last_error,
            "firmware": e.firmware_status(), "recorders": len(self.store.paired), "folders": len(self.store.folders), "log": list(self.ring.lines)[-12:],
            "token_storage": self.store.token_storage, "storage_warning": self.storage_warning(), "certificate_changed": self.certificate_changed,
            **update.summary(self.store.home, machine.APP_VERSION), "update_busy": self.update_busy, "update_progress": self.update_progress,
        }


def run_in_thread(service: Service) -> threading.Thread:
    """Run the service's event loop in a thread (the windows own the main thread)."""
    t = threading.Thread(target=lambda: asyncio.run(service.run()), name=f"{brand.get().command}-service", daemon=True)
    t.start()
    return t


def call(service: Service, coro: Coroutine, timeout: float | None = 60):
    """Run a coroutine on the service's loop from another thread and wait for its result."""
    return asyncio.run_coroutine_threadsafe(coro, service.loop).result(timeout)


def send_control(home, command: str) -> dict:
    """What `texzel-tray memo` does: find the running tray's control port and give it a command."""
    import socket

    info = json.loads((home / "control.json").read_text())
    with socket.create_connection(("127.0.0.1", info["port"]), timeout=5) as s:
        s.sendall(f"{info['token']} {command}\n".encode())
        return json.loads(s.makefile().readline())
