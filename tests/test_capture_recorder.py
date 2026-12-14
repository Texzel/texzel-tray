"""The recorder and the command handling of the capture source: fake `pw-record` processes, a fake `pactl`, the fake server and a fake clock."""

from __future__ import annotations

import asyncio

import pytest
import soundfile as sf

from texzel_tray import oggopus
from texzel_tray.capture import messages
from texzel_tray.capture.recorder import PIECE_BYTES
from tests.support.capturefakes import CaptureRig, dominant_hz, other_cmd, source, spec, start_cmd, tone, until

run = asyncio.run
MIC_HZ, SYSTEM_HZ, OTHER_HZ = 440, 880, 1320


@pytest.fixture
def rig(store, server) -> CaptureRig:
    r = CaptureRig(store, server)
    r.spawn.audio["mic-builtin"] = tone(35, MIC_HZ)  # 35 s: one full piece of 30 s and a short one
    r.spawn.audio["sink-a"] = tone(35, SYSTEM_HZ)
    return r


def pcm_of(server, rec_id: str) -> bytes:
    """What the server holds of a recording, decoded back to PCM."""
    rec = server.recordings[rec_id]
    packets = [p for n in sorted(rec.pieces) for p in oggopus.packets_of(rec.pieces[n])]
    import io

    data, rate = sf.read(io.BytesIO(oggopus.encode(packets)), dtype="int16")
    assert rate in (16000, 48000)
    return data.tobytes()


async def record_and_stop(rig: CaptureRig, settle_s: float = 0.5):
    await rig.src.on_command(start_cmd(rig.clock.now))
    # both tracks have read all their audio when each has cut its first full piece of 30 s
    await until(lambda: all(t.n >= 1 for t in rig.recorder.sessions["mtg1-s1"].tracks))
    await asyncio.sleep(settle_s)
    await rig.src.on_command(other_cmd("stop", rig.clock.now))


def test_two_tracks_are_recorded_uploaded_with_the_recording_ids_of_the_command_and_closed(rig, server):
    async def go():
        await record_and_stop(rig)
        return await rig.deliver()

    arrived = run(go())
    assert sorted(arrived) == ["mtg1-t1", "mtg1-t2"]
    for rec_id, hz in (("mtg1-t1", MIC_HZ), ("mtg1-t2", SYSTEM_HZ)):
        rec = server.recordings[rec_id]
        assert rec.closed and sorted(rec.pieces) == [0, 1] and rec.close_body["chunk_count"] == 2 and rec.close_body["capture_mode"] == "meeting"
        assert rec.close_body["relay"] == "tr-0001" and rec.close_body["started_at"].startswith("2026-")
        assert {h["x-relay"] for h in rec.headers.values()} == {"tr-0001"}
        pcm = pcm_of(server, rec_id)
        assert abs(len(pcm) / 2 / 16000 - 35) < 1.0  # about 35 seconds
        assert abs(dominant_hz(pcm[: 16000 * 2 * 4]) - hz) < 8  # each track holds its own sound and not the other
    assert rig.spawn.calls[0][-1] == "-" and "--raw" in rig.spawn.calls[0]
    assert "--target" not in rig.spawn.calls[0]  # the default microphone: PipeWire picks it
    assert rig.spawn.calls[1][rig.spawn.calls[1].index("--target") + 1] == "sink-a" and "stream.capture.sink=true" in rig.spawn.calls[1]


def test_the_pieces_are_sealed_on_disk_and_the_state_goes_to_the_server(rig, server):
    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now))
        await until(lambda: all(t.n >= 1 for t in rig.recorder.sessions["mtg1-s1"].tracks))
        first = next((rig.store.home / "capture" / "mtg1-t1").glob("0.ogg"))
        assert not first.read_bytes().startswith(b"OggS")  # not plain audio at rest
        await rig.src.flush_states()

    run(go())
    states = [messages.parse("capture_state", t) for t in server.capture_texts if '"meeting_id"' in t]
    assert states and states[0].state == "capturing" and [t.track_id for t in states[0].tracks] == ["t1", "t2"]
    assert set(server.capture_relay_headers) == {"tr-0001"}
    assert states[-1].tracks[0].pieces >= 1 and states[-1].tracks[0].level_db is not None and -120 <= states[-1].tracks[0].level_db <= 0


def test_a_start_older_than_60_seconds_is_dropped(rig, server):
    async def go():
        old = start_cmd(rig.clock.now, issued_at_ms=int((rig.clock.now - 61) * 1000))
        await rig.src.on_command(old)
        fresh = start_cmd(rig.clock.now, issued_at_ms=int((rig.clock.now - 59) * 1000), command_id="other:start", source_id="mtg1-s2")
        await rig.src.on_command(fresh)
        await rig.recorder.stop_all()

    run(go())
    assert len(rig.spawn.calls) == 2  # only the fresh start made processes (two tracks)
    assert [s.cmd.source_id for s in rig.recorder.sessions.values()] == ["mtg1-s2"]


def test_a_repeated_start_does_nothing(rig, server):
    async def go():
        cmd = start_cmd(rig.clock.now)
        await rig.src.on_command(cmd)
        await rig.src.on_command(cmd)  # the server says it again on a new connection
        await rig.src.on_command(start_cmd(rig.clock.now, command_id="new-id:start"))  # same source, another id: the meeting is already recording
        await rig.recorder.stop_all()

    run(go())
    assert len(rig.spawn.calls) == 2  # one start, two tracks, two processes


def test_a_stop_for_a_meeting_the_tray_does_not_know_is_answered_with_stopped(rig, server):
    async def go():
        await rig.src.on_command(other_cmd("stop", rig.clock.now, "mtg9-s1"))
        await rig.src.on_command(other_cmd("status", rig.clock.now, "mtg9-s1"))

    run(go())
    states = [messages.parse("capture_state", t) for t in server.capture_texts]
    assert [s.state for s in states] == ["stopped", "stopped"] and states[0].tracks == ()


def test_the_system_track_follows_the_default_output_within_2_seconds_in_the_same_recording(rig, server):
    rig.spawn.audio["sink-b"] = tone(3, OTHER_HZ)
    rig.spawn.audio["sink-a"] = tone(3, SYSTEM_HZ)
    rig.spawn.latency = 0.5  # the new process takes half a second to deliver sound

    async def go():
        cmd = start_cmd(rig.clock.now, tracks=[spec(1, "system", "system", "others")])
        await rig.src.on_command(cmd)
        track = rig.recorder.sessions["mtg1-s1"].tracks[0]
        await until(lambda: track.meter.last is not None or track.buf)
        await until(lambda: len(track.buf) >= 3 * 16000 * 2)  # the first output played its 3 seconds
        task = asyncio.create_task(rig.src._changes_loop())
        try:
            rig.src._defaults = await rig.backend.defaults()
            changed_at = rig.clock.now
            rig.pactl.sink = "sink-b"  # the owner puts on a headset
            rig.pactl.emit("server")
            await until(lambda: len(rig.spawn.calls) == 2 and len(track.buf) >= 6 * 16000 * 2)
            took = rig.clock.now - changed_at
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await rig.src.on_command(other_cmd("stop", rig.clock.now))
        return took

    took = run(go())
    assert took <= 2.0  # the 0.2 s wait for more events, the 0.5 s start of the process
    assert rig.spawn.calls[1][rig.spawn.calls[1].index("--target") + 1] == "sink-b" and rig.spawn.streams[0].closed
    run(rig.deliver())
    rec = server.recordings["mtg1-t1"]
    assert rec.closed and sorted(rec.pieces) == [0]  # one recording, from start to stop
    pcm = pcm_of(server, "mtg1-t1")
    seconds = len(pcm) / 2 / 16000
    assert 6.2 < seconds < 7.4  # 3 s + the gap of the switch as silence + 3 s
    assert abs(dominant_hz(pcm[: 16000 * 2 * 2]) - SYSTEM_HZ) < 8 and abs(dominant_hz(pcm[-16000 * 2 * 2 :]) - OTHER_HZ) < 8


def test_a_change_of_the_default_output_without_an_event_is_found_by_the_check_every_2_seconds(rig, server):
    rig.spawn.audio["sink-b"] = tone(2, OTHER_HZ)

    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now, tracks=[spec(1, "system", "system", "others")]))
        track = rig.recorder.sessions["mtg1-s1"].tracks[0]
        await until(lambda: len(track.buf) >= 16000 * 2)
        rig.src._defaults = await rig.backend.defaults()
        rig.pactl.sink = "sink-b"
        await rig.src.check_defaults()  # what the tick does every 2 seconds, with no event
        await until(lambda: len(rig.spawn.calls) == 2)
        await rig.recorder.stop_all()

    run(go())
    assert rig.spawn.calls[1][rig.spawn.calls[1].index("--target") + 1] == "sink-b"


def test_a_microphone_that_was_chosen_stays_pinned_and_falls_back_to_the_default_when_it_is_unplugged(rig, server):
    rig.pactl.sources.append(source("usb-mic", "USB headset", 2))
    rig.spawn.audio["usb-mic"] = tone(3, OTHER_HZ)

    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now, tracks=[spec(1, "mic:usb-mic", "mic", "you")]))
        track = rig.recorder.sessions["mtg1-s1"].tracks[0]
        assert rig.spawn.calls[0][rig.spawn.calls[0].index("--target") + 1] == "usb-mic"  # pinned, not the default
        rig.pactl.sources.pop()  # unplugged
        await rig.src.handle_changes({"source"})
        await until(lambda: len(rig.spawn.calls) == 2)
        await rig.src.flush_states()
        await rig.recorder.stop_all()
        return track

    track = run(go())
    assert "--target" not in rig.spawn.calls[1]  # the default microphone now
    assert track.fell_back_to == "mic:default" and "not plugged in" in track.note
    fell = [messages.parse("capture_state", t) for t in server.capture_texts if '"meeting_id"' in t]
    assert any(s.tracks[0].fell_back_to == "mic:default" and s.tracks[0].state == "capturing" and "not plugged in" in s.tracks[0].note for s in fell)


def test_the_default_microphone_follows_a_new_default(rig, server):
    rig.pactl.sources.append(source("usb-mic", "USB headset", 2))
    rig.spawn.audio["usb-mic"] = tone(2, OTHER_HZ)

    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now, tracks=[spec(1, "mic:default", "mic", "you")]))
        track = rig.recorder.sessions["mtg1-s1"].tracks[0]
        await until(lambda: len(track.buf) >= 16000 * 2)
        rig.src._defaults = await rig.backend.defaults()
        rig.pactl.source_name = "usb-mic"
        rig.pactl.emit("server")
        await rig.src.handle_changes({"server"})
        await until(lambda: len(rig.spawn.calls) == 2)
        await rig.recorder.stop_all()

    run(go())
    assert len(rig.spawn.calls) == 2 and rig.spawn.streams[0].closed


def test_an_input_the_tray_cannot_record_is_unavailable_and_the_others_still_record(rig, server):
    async def go():
        tracks = [spec(1, "mic:default", "mic", "you"), spec(2, "tab", "tab", "others")]
        await rig.src.on_command(start_cmd(rig.clock.now, tracks=tracks))
        await rig.src.flush_states()
        await rig.recorder.stop_all()

    run(go())
    first = messages.parse("capture_state", server.capture_texts[0])
    assert first.state == "capturing" and [t.state for t in first.tracks] == ["capturing", "unavailable"] and "browser" in first.tracks[1].note


def test_when_no_track_can_start_the_source_says_failed_in_plain_words(rig, server):
    rig.pactl.sources.clear()
    rig.pactl.sink = ""

    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now))

    run(go())
    state = messages.parse("capture_state", server.capture_texts[0])
    assert state.state == "failed" and state.note and not rig.spawn.calls


def test_a_capture_that_stays_silent_for_10_seconds_is_reported_failed_and_recovers(rig, server):
    rig.spawn.audio["mic-builtin"] = b""

    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now, tracks=[spec(1, "mic:default", "mic", "you")]))
        track = rig.recorder.sessions["mtg1-s1"].tracks[0]
        stream = rig.spawn.streams[0]
        stream.push(bytes(16000 * 2 * 4))
        await until(lambda: track.meter.silent_s >= 4)
        await rig.recorder.tick()
        assert track.state == "capturing"  # 4 seconds of silence is only a quiet room
        stream.push(bytes(16000 * 2 * 7))
        await until(lambda: track.meter.silent_s >= 11)
        await rig.recorder.tick()
        await rig.src.flush_states()
        failed = messages.parse("capture_state", server.capture_texts[-1])
        stream.push(tone(1, MIC_HZ))
        await until(lambda: track.meter.silent_s < 1)
        await rig.recorder.tick()
        await rig.src.flush_states()
        again = messages.parse("capture_state", server.capture_texts[-1])
        await rig.recorder.stop_all()
        return failed, again

    failed, again = run(go())
    assert failed.tracks[0].state == "failed" and "10 seconds" in failed.tracks[0].note
    assert again.tracks[0].state == "capturing" and again.tracks[0].note == ""


def test_the_state_is_sent_when_it_changes_and_every_5_seconds_while_recording(rig, server):
    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now))  # sends the first state at once
        n = len(server.capture_states)
        assert n == 1
        await rig.src.flush_states()
        assert len(server.capture_states) == n  # nothing new
        rig.clock.now += 4.9
        await rig.src.flush_states()
        assert len(server.capture_states) == n
        rig.clock.now += 0.2
        await rig.src.flush_states()
        assert len(server.capture_states) == n + 1
        await rig.recorder.stop_all()

    run(go())


def test_the_meeting_stops_at_the_length_cap_by_itself(rig, server):
    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now, max_s=600))
        await until(lambda: all(t.n >= 1 for t in rig.recorder.sessions["mtg1-s1"].tracks))
        rig.clock.now += 599
        await rig.recorder.tick()
        assert rig.recorder.recording()
        rig.clock.now += 2
        await rig.recorder.tick()
        assert not rig.recorder.recording()
        await rig.src.flush_states()

    run(go())
    assert messages.parse("capture_state", server.capture_texts[-1]).state == "stopped"
    assert sorted(run(rig.deliver())) == ["mtg1-t1", "mtg1-t2"]
    assert server.recordings["mtg1-t1"].closed


def test_a_server_that_is_down_does_not_stop_the_recording_and_every_piece_arrives_later(rig, server):
    async def go():
        server.down = True
        await rig.src.on_command(start_cmd(rig.clock.now))  # the state cannot be sent
        await until(lambda: all(t.n >= 1 for t in rig.recorder.sessions["mtg1-s1"].tracks))
        await rig.src.queue.send_pending()
        await rig.src.on_command(other_cmd("stop", rig.clock.now))
        for _ in range(3):
            await rig.src.queue.send_pending()
            rig.clock.now += 70
        assert not server.recordings
        server.down = False
        await rig.src.flush_states()  # the state of the stopped meeting was kept until the server came back
        arrived = await rig.deliver()
        assert sorted(arrived) == ["mtg1-t1", "mtg1-t2"]

    run(go())
    for rec_id in ("mtg1-t1", "mtg1-t2"):
        assert server.recordings[rec_id].closed and sorted(server.recordings[rec_id].pieces) == [0, 1]
    assert [messages.parse("capture_state", t).state for t in server.capture_texts if '"meeting_id"' in t] == ["stopped"] and not rig.recorder.sessions
    assert not (rig.store.home / "capture").exists() or not list((rig.store.home / "capture").iterdir())


def test_a_recording_that_a_restart_cut_off_is_closed_with_the_pieces_it_has(rig, server):
    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now, tracks=[spec(1, "mic:default", "mic", "you")]))
        await until(lambda: rig.recorder.sessions["mtg1-s1"].tracks[0].n >= 1)
        # the tray dies here: nothing is stopped, the piece is on disk. A new run of the tray finds it.
        from texzel_tray.capture.queue import CaptureQueue

        again = CaptureQueue(rig.store, server.api, rig.clock)
        assert again.recover(set()) == ["mtg1-t1"]
        for _ in range(3):
            arrived = await again.send_pending()
            rig.clock.now += 70
            if arrived:
                break
        await rig.recorder.stop_all()
        return arrived

    assert run(go()) == ["mtg1-t1"]
    assert server.recordings["mtg1-t1"].closed and sorted(server.recordings["mtg1-t1"].pieces) == [0]


def test_a_refusal_is_a_state_with_every_track_refused(rig):
    state = rig.recorder.refused(start_cmd(rig.clock.now), "The person at this computer said no.")
    assert state.state == "refused" and [t.state for t in state.tracks] == ["refused", "refused"]
    assert messages.parse("capture_state", state.text()) == state


def test_the_reminder_of_the_meeting_is_shown_and_logged(rig, caplog):
    async def go():
        await rig.src.on_command(start_cmd(rig.clock.now))
        await rig.recorder.stop_all()

    with caplog.at_level("INFO", logger="texzel_tray"):
        run(go())
    assert list(rig.src.notices) == [("This meeting is recorded", "Tell everyone that this meeting is recorded.")]
    assert "Tell everyone that this meeting is recorded." in caplog.text


def test_the_piece_is_30_seconds_of_20_ms_packets():
    assert PIECE_BYTES == 30 * 16000 * 2
