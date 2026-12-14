"""The inputs of this computer: read from `pactl -f json`, sent on connect and on hot plug, and the pieces that read them."""

from __future__ import annotations

import asyncio

import pytest

from texzel_tray.capture import messages
from texzel_tray.capture.inputs import mic_id, parse_inputs
from tests.support.capturefakes import CaptureRig, monitor_of, source

run = asyncio.run


@pytest.fixture
def rig(store, server) -> CaptureRig:
    return CaptureRig(store, server)


def test_the_list_has_the_default_microphone_each_real_microphone_and_the_computer_sound():
    sources = [source("usb-mic", "USB headset", 2), source("mic-builtin", "Built-in microphone", 1), monitor_of("sink-a")]
    inputs, names = parse_inputs(sources, {"default_source_name": "mic-builtin", "default_sink_name": "sink-a"})
    assert [i.id for i in inputs] == ["mic:default", "mic:mic-builtin", "mic:usb-mic", "system"]  # the monitor of a sink is not a microphone
    assert [i.kind for i in inputs] == ["mic", "mic", "mic", "system"]
    assert all(i.present for i in inputs) and names == {"mic:mic-builtin": "mic-builtin", "mic:usb-mic": "usb-mic"}
    assert inputs[2].label == "USB headset" and inputs[3].label == "Computer sound"


def test_a_computer_with_no_microphone_and_no_output_says_so_in_plain_words():
    inputs, _ = parse_inputs([], {})
    assert [(i.id, i.present) for i in inputs] == [("mic:default", False), ("system", False)]
    assert inputs[0].note == "No microphone was found." and inputs[1].note == "No sound output was found."


def test_a_long_device_name_gets_an_id_of_at_most_64_characters_that_stays_the_same():
    name = "alsa_input.usb-Shenzhen_Hollyland_Technology_Co._Ltd_Wireless_microphone_25GX252K554-01.analog-stereo"
    assert len(mic_id(name)) <= 64 and mic_id(name) == mic_id(name) and mic_id(name) != mic_id(name + "x")


def test_the_inputs_go_to_the_server_on_connect_and_only_again_when_they_change(rig, server):
    async def go():
        assert await rig.src.inputs.sync(force=True)
        assert len(server.capture_inputs) == 1
        await rig.src.inputs.sync()  # nothing changed: nothing is sent
        assert len(server.capture_inputs) == 1
        await rig.src.inputs.sync(force=True)  # a connection that opened again: sent again
        assert len(server.capture_inputs) == 2

    run(go())
    sent = messages.parse("capture_inputs", server.capture_texts[0])
    assert sent.relay_id == "tr-0001" and sent.source == "tray" and [i.id for i in sent.inputs] == ["mic:default", "mic:mic-builtin", "system"]
    assert set(server.capture_relay_headers) == {"tr-0001"}
    assert ("PUT", "/api/v1/capture/relays/tr-0001/inputs") in server.calls


def test_a_plugged_in_microphone_and_an_unplugged_one_update_the_list(rig, server):
    async def go():
        await rig.src.inputs.sync(force=True)
        rig.pactl.sources.append(source("usb-mic", "USB headset", 2))
        rig.pactl.emit("source", "new", 2)
        await rig.src.handle_changes({"source"})
        assert [i["id"] for i in server.capture_inputs[-1]["inputs"]] == ["mic:default", "mic:mic-builtin", "mic:usb-mic", "system"]
        rig.pactl.sources.pop()
        await rig.src.handle_changes({"source"})
        assert [i["id"] for i in server.capture_inputs[-1]["inputs"]] == ["mic:default", "mic:mic-builtin", "system"]
        n = len(server.capture_inputs)
        await rig.src.handle_changes({"source"})  # the same list again
        assert len(server.capture_inputs) == n

    run(go())


def test_the_hot_plug_loop_reads_the_events_of_pactl_subscribe(rig, server):
    async def go():
        await rig.src.inputs.sync(force=True)
        task = asyncio.create_task(rig.src._changes_loop())
        try:
            rig.pactl.sources.append(source("usb-mic", "USB headset", 2))
            rig.pactl.emit("source", "new", 2)
            rig.pactl.emit("server")
            for _ in range(200):
                if len(server.capture_inputs) >= 2:
                    break
                await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert len(server.capture_inputs) == 2 and "mic:usb-mic" in [i["id"] for i in server.capture_inputs[1]["inputs"]]


def test_a_server_that_is_down_is_tried_again_at_the_next_sync(rig, server):
    async def go():
        server.down = True
        assert not await rig.src.inputs.sync(force=True)
        server.down = False
        assert await rig.src.inputs.sync()  # still unsent, so it goes now

    run(go())
    assert len(server.capture_inputs) == 1
