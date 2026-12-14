"""A memo recorded on the computer arrives as class `instruction` through the same lane."""

from __future__ import annotations

import math
import struct

from texzel_tray.memo import MemoRecorder, encode_pcm
from tests.conftest import run
from tests.test_watch import Clock


def tone(seconds: float) -> bytes:
    n = int(16000 * seconds)
    return struct.pack(f"<{n}h", *(int(8000 * math.sin(2 * math.pi * 440 * i / 16000)) for i in range(n)))


class Tone:
    def __init__(self, seconds: float = 2.0):
        self.seconds = seconds

    def start(self) -> None:
        pass

    def stop(self) -> bytes:
        return tone(self.seconds)


def test_pcm_becomes_20_ms_opus_packets():
    packets = encode_pcm(tone(1.0))
    assert 48 <= len(packets) <= 52
    from tests.support.refopus import opus_packet_samples  # an independent reading of a packet's length: every one is 20 ms (960 samples at 48 kHz)

    assert {opus_packet_samples(p) for p in packets} == {960}


def test_the_hotkey_starts_then_stops_and_the_memo_is_sent_as_an_instruction(store, server, clock=None):
    async def go():
        clock = Clock()
        memo = MemoRecorder(store, server.api, clock, lambda: Tone(2.0))
        assert memo.toggle() is True and memo.recording
        clock.t += 2
        assert memo.toggle() is False and not memo.recording
        assert len(memo.pending()) == 1
        arrived = await memo.send_pending()
        assert arrived and memo.pending() == []
        rec = server.recordings[arrived[0]]
        b = rec.close_body
        assert rec.closed and b["class"] == "instruction" and b["capture_mode"] == "manual" and b["chunk_count"] == len(rec.pieces)
        assert b["relay"] == "tr-0001" and "ptt_pressed_at" in b and "ptt_released_at" in b

    run(go())


def test_a_memo_that_cannot_be_sent_is_kept_and_tried_on_the_memo_schedule(store, server):
    async def go():
        clock = Clock()
        memo = MemoRecorder(store, server.api, clock, lambda: Tone(1.0))
        memo.start()
        memo_id = memo.stop()
        server.down = True
        assert await memo.send_pending() == []  # at once, then after 2 s
        clock.t += 1
        n = len(server.calls)
        await memo.send_pending()
        assert len(server.calls) == n  # not before its time
        server.down = False
        clock.t += 1.5
        assert await memo.send_pending() == [memo_id]

    run(go())


def test_a_capture_that_is_never_stopped_ends_at_the_length_cap_and_is_still_sent(store, server):
    async def go():
        clock = Clock()
        store.policy = {"ptt": {"max_s": 10}}
        memo = MemoRecorder(store, server.api, clock, lambda: Tone(3.0))
        memo.start()
        clock.t += 9
        assert not memo.check_cap()
        clock.t += 2
        assert memo.check_cap() and not memo.recording and len(memo.pending()) == 1

    run(go())


def test_a_memo_with_nothing_heard_leaves_nothing_behind(store, server):
    memo = MemoRecorder(store, server.api, Clock(), lambda: Tone(0.0))
    memo.start()
    assert memo.stop() is None and memo.pending() == []


def test_a_memo_survives_a_restart(store, server):
    async def go():
        memo = MemoRecorder(store, server.api, Clock(), lambda: Tone(1.0))
        memo.start()
        memo_id = memo.stop()
        fresh = MemoRecorder(store, server.api, Clock())  # the tray was restarted
        assert fresh.pending() == [memo_id] and await fresh.send_pending() == [memo_id]

    run(go())
