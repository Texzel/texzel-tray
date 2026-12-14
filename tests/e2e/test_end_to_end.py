"""The tray headless against a real (throwaway) texzel-server over HTTP (`pytest -m e2e`): pairing with the code of Add a computer, a file dropped into a watched
folder arriving as a recording (and not twice), and a simulated wearable relayed through the tray. Only the radio is simulated."""

from __future__ import annotations

import asyncio
import math
import struct
import time

import httpx
import pytest

from texzel_tray import memo, oggopus
from texzel_tray.pairing import PairingOffer, pair
from texzel_tray.service import Service
from texzel_tray.store import Store
from texzel_tray.testing.simble import Clock, SimBleLayer, SimDevice, capability

pytestmark = pytest.mark.e2e


def tone_ogg(seconds: float = 1.0) -> bytes:
    """A real Ogg Opus file: a quiet 440 Hz tone, encoded with the tray's own memo encoder."""
    n = int(16000 * seconds)
    pcm = b"".join(struct.pack("<h", int(3000 * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(n))
    return oggopus.encode(memo.encode_pcm(pcm))


async def until(cond, seconds: float = 30.0, step: float = 0.2):
    end = time.time() + seconds
    while time.time() < end:
        got = cond()
        if got:
            return got
        await asyncio.sleep(step)
    return None


def test_pair_import_and_relay_through_a_real_server(live, tmp_path):
    url, owner = live
    ow = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {owner}"}, timeout=30)

    # 1. Add a computer: the server makes the code and the link, the tray pairs with the link
    made = ow.post("/api/v1/relays/pair-code", params={"kind": "tray"})
    assert made.status_code == 200, made.text
    link = made.json()["link"]
    store = Store(tmp_path / "tray-home")
    offer = PairingOffer.parse(link)
    assert offer is not None
    result = asyncio.run(pair(store, offer, "E2E laptop"))
    assert result.ok, result.error
    assert store.is_paired and store.relay_id.startswith("tr-") and store.name == "E2E laptop"
    again = asyncio.run(pair(Store(tmp_path / "second"), offer, "again"))
    assert not again.ok  # the code works once

    # the owner changes the recording rules on the server before the tray first reports
    assert ow.put("/api/v1/recording-rules", json={"silence_s": 300, "min_speech_s": 5}).status_code == 200

    # 2. the simulated wearable, paired to this tray as the phone pairs it
    clock = Clock(start_ms=int(time.time() * 1000))
    layer = SimBleLayer(store.relay_id)
    dev = layer.add(SimDevice(capability(device_id="dk2-e2e"), clock, segment_s=60))
    store.paired["dk2-e2e"] = "DK2 e2e"
    store.addresses["dk2-e2e"] = "dk2-e2e"
    store.save()
    dev.speak(120)

    watched = tmp_path / "Call recordings"
    watched.mkdir()
    audio = tone_ogg(1.0)
    (watched / "Voice 20241125_143012.ogg").write_bytes(audio)
    (watched / "notes.txt").write_text("not audio")

    async def scenario():
        service = Service(store, layer, stable_s=0.5, rescan_s=1.0)
        runner = asyncio.create_task(service.run())
        try:
            await until(lambda: service.loop is not None, 5)
            service.watcher.add_folder(str(watched))

            # the wearable: heard, held, read, uploaded, and the server has it complete
            async def get(path: str):
                return (await asyncio.to_thread(ow.get, path)).json()

            held = None
            for _ in range(60):
                dev.advance(1)
                layer.sight("dk2-e2e", -60)
                snap = await get("/api/v1/devices")
                row = next((d for d in snap.get("devices", []) if d["id"] == "dk2-e2e"), None)
                if row and (row.get("held_by") or {}).get("id") == store.relay_id:
                    held = row
                    break
                await asyncio.sleep(0.5)
            assert held, "the server never saw the wearable held by this tray"
            assert store.rules and store.rules["silence_s"] == 300 and store.rules["min_speech_s"] == 5, "the reply carried the rules the owner saved"

            # the watched file: imported, once
            imported = await until(lambda: [r for r in service.watcher.records if r.status == "imported"], 30)
            assert imported and imported[0].name == "Voice 20241125_143012.ogg"
            skipped = [r for r in service.watcher.records if r.status == "skipped"]
            assert skipped and skipped[0].name == "notes.txt"
            await service.watcher.scan()
            await asyncio.sleep(1.5)
            assert len([r for r in service.watcher.records if r.status == "imported"]) == 1  # a rescan sends nothing again
            assert (watched / "Voice 20241125_143012.ogg").read_bytes() == audio  # the original is untouched

            # the same bytes under another name: the server already has it
            (watched / "copy of the call.ogg").write_bytes(audio)
            already = await until(lambda: [r for r in service.watcher.records if r.status == "already_imported"], 30)
            assert already, [(r.name, r.status, r.reason) for r in service.watcher.records]

            # the server lists the recordings: the wearable's and the imported file's
            for _ in range(40):
                dev.advance(1)
                layer.sight("dk2-e2e", -60)
                listed = await get("/api/v1/recordings")
                if len(listed) >= 2:
                    break
                await asyncio.sleep(0.5)
            return listed, await get("/api/v1/devices")
        finally:
            service.stop()
            await asyncio.wait_for(runner, 10)

    listed, snap = asyncio.run(scenario())
    assert len(listed) >= 2, listed
    mine = next(r for r in snap["relays"] if r["id"] == store.relay_id)
    assert mine["kind"] == "tray" and mine["name"] == "E2E laptop" and mine["form"] in ("laptop", "desktop")
