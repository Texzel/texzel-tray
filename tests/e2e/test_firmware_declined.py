"""The tray relay engine against a real (throwaway) texzel-server when the owner asks for a firmware update on a recorder the tray holds
(`pytest -m e2e`). The tray takes firmware updates now and applies the gate of the phone first. This server has no release key, so the update has no signed manifest: the tray
refuses it in words, sends no byte to the recorder, and the server's record says the update failed and the recorder is still on its old version.
A good update through the tray is tests/test_firmware_relay.py (simulated recorder, fake server). The update through the phone is the server's tests/test_fw_update_flow.py."""

from __future__ import annotations

import asyncio
import struct
import time

import httpx
import pytest

from texzel_tray.engine import RelayRules
from texzel_tray.pairing import PairingOffer, pair
from texzel_tray.service import Service
from texzel_tray.store import Store
from texzel_tray.testing.simble import Clock, SimBleLayer, SimDevice, capability

pytestmark = pytest.mark.e2e


def mcuboot(version=(0, 2, 0), size=4096) -> bytes:
    return struct.pack("<IIHHIIBBHI", 0x96F3B83D, 0, 32, 0, size, 0, *version, 0) + bytes(4) + bytes(size)


def test_a_firmware_update_for_a_recorder_the_tray_holds_is_declined_and_the_server_records_it(live, tmp_path):
    url, owner = live
    ow = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {owner}"}, timeout=30)
    link = ow.post("/api/v1/relays/pair-code", params={"kind": "tray"}).json()["link"]
    store = Store(tmp_path / "tray-home")
    offer = PairingOffer.parse(link)
    assert offer is not None
    assert asyncio.run(pair(store, offer, "Firmware laptop")).ok

    clock = Clock(start_ms=int(time.time() * 1000))
    layer = SimBleLayer(store.relay_id)
    dev = layer.add(SimDevice(capability(device_id="dk2-fw"), clock, segment_s=60))
    store.paired["dk2-fw"] = "DK2 fw"
    store.addresses["dk2-fw"] = "dk2-fw"
    store.save()

    async def scenario():
        service = Service(store, layer, rules=RelayRules(report_holding=3.0, report_spacing=1.0), stable_s=0.5, rescan_s=1.0)
        runner = asyncio.create_task(service.run())
        get = lambda path: asyncio.to_thread(lambda: ow.get(path).json())  # noqa: E731
        try:
            for _ in range(60):
                dev.advance(1)
                layer.sight("dk2-fw", -60)
                row = next((d for d in (await get("/api/v1/devices")).get("devices", []) if d["id"] == "dk2-fw"), None)
                if row and (row.get("held_by") or {}).get("id") == store.relay_id:
                    break
                await asyncio.sleep(0.5)
            else:
                pytest.fail("the server never saw the recorder held by this tray")
            up = await asyncio.to_thread(lambda: ow.put("/api/v1/firmware?board=xiao_sense&filename=app.bin", content=mcuboot()))
            assert up.status_code == 200, up.text
            asked = await asyncio.to_thread(lambda: ow.post("/api/v1/devices/dk2-fw/install", json={}))
            assert asked.status_code == 200 and asked.json()["state"]["relay"] == store.relay_id, asked.text
            for _ in range(60):
                dev.advance(1)
                layer.sight("dk2-fw", -60)
                state = next(d for d in (await get("/api/v1/devices"))["devices"] if d["id"] == "dk2-fw")["firmware_state"]
                if state.get("state") == "failed":
                    return state
                await asyncio.sleep(0.5)
            return state
        finally:
            service.stop()
            await asyncio.wait_for(runner, 10)

    state = asyncio.run(scenario())
    assert state["state"] == "failed", state
    assert state["error"] == "The server sent no signed release manifest"
    assert state["failed"] == "Update to 0.2.0 failed, back on 0.1.0"
    row = next(d for d in ow.get("/api/v1/devices").json()["devices"] if d["id"] == "dk2-fw")
    assert row["firmware"] == "0.1.0"
