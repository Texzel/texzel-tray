"""The command stream (server sent events), the reminders of the server, and the meeting app hint."""

from __future__ import annotations

import asyncio

import pytest

from texzel_tray.capture import messages
from texzel_tray.capture.hint import HintWatcher, is_foreign_mic
from texzel_tray.capture.backend import MicStream
from texzel_tray.capture.stream import CommandStream, SseEvent, is_stale_start, parse_sse
from tests.support.capturefakes import CaptureRig, FakeClock, other_cmd, source_output, start_cmd, tone, spec, until

run = asyncio.run


def frame(cmd) -> str:
    return f"id: {cmd.command_id}\nevent: command\ndata: {cmd.text()}\n\n"


async def lines(text: str):
    for line in text.split("\n"):
        yield line


def test_the_events_are_read_from_the_lines():
    text = "retry: 2000\n\n: keepalive\n\nid: a\nevent: command\ndata: {\"x\":1}\n\n"

    async def go():
        return [e async for e in parse_sse(lines(text.rstrip("\n") + "\n"))]

    events = run(go())
    assert events[0] == SseEvent("message", "", "", 2000) or events[0].retry_ms == 2000
    assert [(e.id, e.event, e.data) for e in events if e.data] == [("a", "command", '{"x":1}')]


def test_a_start_is_stale_after_60_seconds_and_a_stop_never_is():
    c = start_cmd(1000.0)
    assert not is_stale_start(c, 1_059_000) and is_stale_start(c, 1_061_000)
    assert not is_stale_start(other_cmd("stop", 1000.0), 9_999_999)


def test_the_stream_gives_each_command_to_the_handler_and_opens_again_after_the_server_ends_it(server, store):
    got: list = []
    clock = FakeClock()
    connected: list[int] = []
    cmd = start_cmd(clock.now)
    server.capture_streams = ["retry: 2000\n\n" + frame(cmd) + ": keepalive\n\n", "retry: 2000\n\n" + frame(cmd)]  # the second connection hears the open start again

    async def on_command(c):
        got.append(c)

    async def on_connect():
        connected.append(1)

    stream = CommandStream(server.api, lambda: "tr-0001", on_command, on_connect, clock.sleep)

    async def go():
        task = asyncio.create_task(stream.run())
        await until(lambda: len(got) >= 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert {c.command_id for c in got} == {"mtg1-s1:start"} and len(got) >= 2 and len(connected) >= 2 and server.stream_connections >= 2
    assert ("GET", "/api/v1/capture/stream") in server.calls


def test_a_command_that_is_not_valid_is_refused_and_the_stream_goes_on(server, caplog):
    got: list = []
    clock = FakeClock()
    bad = 'id: x\nevent: command\ndata: {"action":"pause"}\n\n'
    server.capture_streams = ["retry: 2000\n\n" + bad + frame(other_cmd("stop", clock.now))]

    async def on_command(c):
        got.append(c)

    stream = CommandStream(server.api, lambda: "tr-0001", on_command, None, clock.sleep)
    with caplog.at_level("WARNING", logger="texzel_tray"):
        run(stream.once())
    assert [c.action for c in got] == ["stop"] and "was refused" in caplog.text


def test_a_failure_waits_2_5_10_30_and_then_60_seconds(server):
    clock = FakeClock()
    waits: list[float] = []

    async def sleep(s):
        waits.append(s)
        await clock.sleep(s)
        if len(waits) >= 6:
            raise asyncio.CancelledError

    server.capture_stream_status = 500
    stream = CommandStream(server.api, lambda: "tr-0001", lambda c: None, None, sleep)
    with pytest.raises(asyncio.CancelledError):
        run(stream.run())
    assert waits == [2.0, 5.0, 10.0, 30.0, 60.0, 60.0] and "500" in stream.error


def test_a_server_that_is_down_is_tried_again_and_a_token_that_is_not_accepted_is_said_in_plain_words(server):
    clock = FakeClock()
    waits: list[float] = []

    async def sleep(s):
        waits.append(s)
        if len(waits) >= 2:
            raise asyncio.CancelledError

    server.down = True
    stream = CommandStream(server.api, lambda: "tr-0001", lambda c: None, None, sleep)
    with pytest.raises(asyncio.CancelledError):
        run(stream.run())
    assert waits == [2.0, 5.0] and "no connection" in stream.error
    server.down, server.capture_stream_status, waits[:] = False, 401, []
    stream = CommandStream(server.api, lambda: "tr-0001", lambda c: None, None, sleep)
    with pytest.raises(asyncio.CancelledError):
        run(stream.run())
    assert "sign in" in stream.error


def test_a_stream_is_opened_again_after_its_longest_time_even_when_the_server_does_not_end_it(server):
    class Endless:
        """A connection that stays open: it says `retry` and then nothing."""

    async def go():
        async def never(*a, **k):
            await asyncio.sleep(3600)
            yield ""

        api = server.api()
        api.stream_lines = lambda path: never()
        stream = CommandStream(lambda: api, lambda: "tr-0001", lambda c: None, None, asyncio.sleep, max_open=0.05)
        await stream.once()  # ends by itself after max_open

    run(asyncio.wait_for(go(), 5))


def test_the_source_runs_end_to_end_on_the_fake_server_the_stream_starts_it_and_stops_it(store, server):
    rig = CaptureRig(store, server)
    rig.spawn.audio["mic-builtin"] = tone(2, 440)
    rig.spawn.audio["sink-a"] = tone(2, 880)
    start = start_cmd(rig.clock.now)
    stop = other_cmd("stop", rig.clock.now)
    server.capture_streams = ["retry: 2000\n\n" + frame(start), "retry: 2000\n\n" + frame(start) + frame(stop)]

    async def go():
        task = asyncio.create_task(rig.src.run())
        try:
            await until(lambda: all(getattr(server.recordings.get(r), "closed", False) for r in ("mtg1-t1", "mtg1-t2")), 20)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert server.capture_inputs and server.capture_inputs[0]["relay_id"] == "tr-0001"  # sent on connect
    assert sorted(server.recordings) == ["mtg1-t1", "mtg1-t2"] and all(r.closed for r in server.recordings.values())
    assert [messages.parse("capture_state", t).state for t in server.capture_texts if '"meeting_id"' in t][-1] == "stopped"


# ---------------------------------------------------------------- the hint


def test_our_own_streams_and_the_streams_of_the_sound_system_are_not_a_meeting_app():
    ours = MicStream(1, "pw-record", pid=4000)
    assert not is_foreign_mic(ours, {4000})
    assert not is_foreign_mic(MicStream(2, "obs", role="production"), set())
    assert not is_foreign_mic(MicStream(3, "pw-record", capture_sink=True), set())
    assert not is_foreign_mic(MicStream(4, "zoom", corked=True), set())
    assert is_foreign_mic(MicStream(5, "zoom", pid=4242), {4000})


def test_an_app_that_opens_a_mic_gives_one_hint_and_our_own_streams_give_none(store, server):
    rig = CaptureRig(store, server)
    rig.spawn.audio["mic-builtin"] = tone(1, 440)
    rig.pactl.outputs = [source_output(1, "firefox")]  # open before the tray looked: not new

    async def go():
        await rig.src.hints.scan()
        assert not server.capture_hints
        # a meeting of ours opens a mic stream: the pid is the one of our own pw-record
        await rig.src.on_command(start_cmd(rig.clock.now, tracks=[spec(1, "mic:default", "mic", "you")]))
        own_pid = next(iter(rig.recorder.pids()))
        rig.pactl.outputs += [source_output(2, "pw-record", pid=own_pid), source_output(3, "obs", pid=77, **{"media.role": "production"}),
                              source_output(4, "pw-record", pid=78, **{"stream.capture.sink": "true"})]
        rig.pactl.emit("source-output", "new", 2)
        await rig.src.handle_changes({"source-output"})
        assert not server.capture_hints  # none of them is a meeting app
        rig.pactl.outputs.append(source_output(5, "zoom", pid=4242))
        rig.pactl.emit("source-output", "new", 5)
        await rig.src.handle_changes({"source-output"})
        await rig.src.handle_changes({"source-output"})  # the same stream again: no second hint
        await rig.recorder.stop_all()

    run(go())
    assert len(server.capture_hints) == 1
    hint = messages.parse("capture_hint", [t for t in server.capture_texts if '"since_ms"' in t][0])
    assert hint.app == "zoom" and hint.relay_id == "tr-0001" and hint.since_ms == int(rig.clock.now * 1000)
    assert ("POST", "/api/v1/capture/hint") in server.calls and "tr-0001" in server.capture_relay_headers


def test_an_app_that_records_the_sound_of_a_sink_is_not_a_microphone_stream(store, server):
    rig = CaptureRig(store, server)

    async def go():
        await rig.src.hints.scan()
        rig.pactl.outputs.append(source_output(9, "obs", source_index=100))  # the monitor of the output
        return await rig.src.hints.scan()

    assert run(go()) == []


def test_the_hint_watcher_says_nothing_when_the_server_is_down_and_keeps_going(store, server):
    rig = CaptureRig(store, server)

    async def go():
        await rig.src.hints.scan()
        rig.pactl.outputs.append(source_output(5, "zoom"))
        server.down = True
        return await rig.src.hints.scan()

    assert run(go()) == []
    assert isinstance(rig.src.hints, HintWatcher)
