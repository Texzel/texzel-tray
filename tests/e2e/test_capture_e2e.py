"""A meeting started on a real (throwaway) server with the capture routes, recorded by a headless tray (`pytest -m e2e`). The tray runs for real: its pairing, its
pinned-style transport (plain http to this computer, for development), the command stream, the sealed queue and the resumable upload. Only the sound is fake: a fake
`pactl` and fake `pw-record` processes that play tones from memory."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from texzel_tray.capture.linux import PipewireBackend
from texzel_tray.pairing import PairingOffer, pair
from texzel_tray.service import Service
from texzel_tray.store import Store
from texzel_tray.testing.simble import SimBleLayer
from tests.support.capturefakes import FakeClock, FakePactl, FakeSpawn, tone

pytestmark = pytest.mark.e2e


def test_the_web_ui_starts_and_stops_a_meeting_on_a_headless_tray_and_the_meeting_is_done(live_capture, tmp_path):
    url, owner = live_capture
    ow = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {owner}"}, timeout=30)

    link = ow.post("/api/v1/relays/pair-code", params={"kind": "tray"}).json()["link"]
    store = Store(tmp_path / "tray-home")
    result = asyncio.run(pair(store, PairingOffer.parse(link), "E2E laptop"))
    assert result.ok, result.error

    pactl, clock = FakePactl(), FakeClock()
    spawn = FakeSpawn(pactl, clock)
    spawn.audio["mic-builtin"] = tone(4, 440)
    spawn.audio["sink-a"] = tone(4, 880)
    backend = PipewireBackend(pactl, spawn)

    async def get(path: str):
        return (await asyncio.to_thread(ow.get, path)).json()

    async def scenario():
        service = Service(store, SimBleLayer(store.relay_id), stable_s=0.5, rescan_s=1.0, capture=True, capture_backend=backend)
        runner = asyncio.create_task(service.run())
        try:
            # 1. the tray lists its inputs: the picker of the web UI shows the microphone and the computer sound
            async def listed():
                sources = (await get("/api/v1/capture/sources"))["sources"]
                return next((s for s in sources if s["id"] == store.relay_id and s["online"]), None)

            tray = None
            for _ in range(100):
                tray = await listed()
                if tray:
                    break
                await asyncio.sleep(0.2)
            assert tray, "the server never listed the tray as a capture source"
            assert [i["id"] for i in tray["inputs"]] == ["mic:default", "mic:mic-builtin", "system"]

            # 2. the owner starts a meeting with both inputs of the tray
            started = await asyncio.to_thread(ow.post, "/api/v1/meetings", json={"title": "E2E meeting", "sources": [{"source": store.relay_id, "inputs": ["mic:default", "system"]}]})
            assert started.status_code == 200, started.text
            meeting = started.json()
            recording_ids = [t["recording_id"] for t in meeting["sources"][0]["tracks"]]
            assert len(recording_ids) == 2

            async def meeting_now():
                return await get(f"/api/v1/meetings/{meeting['id']}")

            for _ in range(100):
                if (await meeting_now())["sources"][0]["state"] == "capturing":
                    break
                await asyncio.sleep(0.2)
            else:
                pytest.fail(f"the tray never said it was capturing: {await meeting_now()}")
            assert len(spawn.calls) == 2  # one process for each track
            assert "stream.capture.sink=true" in " ".join(spawn.calls[1])
            assert any("recording the meeting" in t or "recorded" in t for _, t in service.capture.notices)  # the reminder of the server was shown

            # 3. the owner stops it: both tracks close and the meeting is done
            stopped = await asyncio.to_thread(ow.post, f"/api/v1/meetings/{meeting['id']}/stop")
            assert stopped.status_code == 200, stopped.text
            done = None
            for _ in range(150):
                now = await meeting_now()
                if now["state"] == "done":
                    done = now
                    break
                await asyncio.sleep(0.2)
            assert done, f"the meeting did not end: {await meeting_now()}"
            return meeting["id"], recording_ids
        finally:
            service.stop()
            await asyncio.wait_for(runner, 30)

    meeting_id, recording_ids = asyncio.run(scenario())

    listed = ow.get("/api/v1/meetings").json()["meetings"]
    assert [m["id"] for m in listed] == [meeting_id] and listed[0]["state"] == "done"
    view = ow.get(f"/api/v1/meetings/{meeting_id}").json()
    tracks = view["sources"][0]["tracks"]
    assert [t["state"] for t in tracks] == ["closed", "closed"] and [t["role"] for t in tracks] == ["you", "others"]
    assert all("offset_ms" in t for t in tracks)  # its value comes after the server has processed the audio, and no worker runs here
    for rec_id in recording_ids:
        got = ow.get(f"/api/v1/recordings/{rec_id}/chunks").json()
        assert got["complete"] is True
    assert not (store.home / "capture").exists() or not list((store.home / "capture").iterdir())  # everything was sent and the queue is empty
