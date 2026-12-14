"""The service with no window: the loops start and stop, the control port answers `texzel-tray memo`/`status`/`scan` and refuses a wrong token, and a missing
Bluetooth adapter leaves the watch folders running."""

from __future__ import annotations

import json
import time

import pytest

from texzel_tray.ble import BleError
from texzel_tray.service import Service, call, run_in_thread, send_control
from texzel_tray.store import Store
from texzel_tray.testing.simble import SimBleLayer
from tests.support.fakeserver import FakeServer


def wait_for(cond, seconds: float = 6.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class Tone:
    def start(self) -> None: ...

    def stop(self) -> bytes:
        return b"\x00\x01" * 16000


@pytest.fixture
def running(tmp_path):
    server = FakeServer()
    store = Store(tmp_path / "home")
    store.server, store.token, store.relay_id, store.name = "https://fake.test", "mt_test", "tr-0001", "Desk"
    store.save()
    service = Service(store, SimBleLayer("tr-0001"), api_factory=server.api, source_factory=Tone, stable_s=0.3, rescan_s=1.0)
    thread = run_in_thread(service)
    assert wait_for(lambda: service.loop is not None and (store.home / "control.json").exists())
    yield server, store, service
    service.stop()
    thread.join(5)


def test_the_control_file_is_private_and_a_wrong_token_is_refused(running):
    server, store, service = running
    info = json.loads((store.home / "control.json").read_text())
    assert set(info) == {"port", "token", "pid"} and (store.home / "control.json").stat().st_mode & 0o077 == 0
    import socket

    with socket.create_connection(("127.0.0.1", info["port"]), timeout=5) as s:
        s.sendall(b"wrong status\n")
        assert json.loads(s.makefile().readline()) == {"error": "refused"}


def test_status_memo_and_scan_go_through_the_port(running):
    server, store, service = running
    st = send_control(store.home, "status")
    assert st["paired"] and st["relay_id"] == "tr-0001" and st["form"] in ("laptop", "desktop") and st["memo_recording"] is False
    assert send_control(store.home, "memo") == {"recording": True}
    assert send_control(store.home, "memo") == {"recording": False}
    assert wait_for(lambda: any(r.close_body.get("class") == "instruction" for r in server.recordings.values()))
    assert send_control(store.home, "scan") == {"ok": True}
    assert send_control(store.home, "nonsense") == {"error": "unknown command"}


def test_quit_through_the_port_ends_the_loops_and_removes_the_control_file(running):
    server, store, service = running
    assert send_control(store.home, "quit") == {"ok": True}
    assert wait_for(lambda: not (store.home / "control.json").exists())


def test_the_relay_reports_while_the_service_runs(running):
    server, store, service = running
    assert wait_for(lambda: server.reports)
    assert service.status()["server_reachable"] is True


def test_no_bluetooth_leaves_the_folders_running(tmp_path):
    class NoAdapter(SimBleLayer):
        async def start(self) -> None:
            raise BleError("No Bluetooth adapters found.")

    server = FakeServer()
    store = Store(tmp_path / "home")
    store.server, store.token, store.relay_id, store.name = "https://fake.test", "mt_test", "tr-0001", "Desk"
    store.save()
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "Voice 20241125_143012.m4a").write_bytes(b"audio" * 20)
    service = Service(store, NoAdapter("tr-0001"), api_factory=server.api, stable_s=0.3, rescan_s=0.5)
    thread = run_in_thread(service)
    assert wait_for(lambda: service.loop is not None)
    service.watcher.add_folder(str(folder))
    assert wait_for(lambda: any(r.status == "imported" for r in service.watcher.records), 10)
    assert service.status()["bluetooth_error"] == "No Bluetooth adapters found."
    service.stop()
    thread.join(5)


def test_call_runs_a_coroutine_on_the_service_loop(running):
    server, store, service = running

    async def which():
        import asyncio

        return asyncio.get_running_loop() is service.loop

    assert call(service, which()) is True
