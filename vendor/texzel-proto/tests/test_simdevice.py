"""WP-26: the simulated wearable. Runs the firmware plan's offline criteria and the priority plan's device criteria (13 and 14, simulator halves)."""

from __future__ import annotations

import json
from pathlib import Path

from texzel_proto import advert, make_fixtures, models as m
from texzel_proto.sim import SimDevice, capability, ptt, step
from texzel_proto.sim.cli import main as cli_main


def refs(segs):
    out = {}
    for s in segs:
        out.setdefault(s.recording_id, []).append(s.seq)
    return [m.SegmentRef(recording_id=r, seqs=q) for r, q in out.items()]


def with_policy(dev, **blocks):
    dev.policy = dev.policy.model_copy(update=blocks)
    return dev


def upload(dev, mode):
    return with_policy(dev, upload=dev.policy.upload.model_copy(update={"mode": mode}))


# ---------------------------------------------------------------- the memo gesture


def test_a_memo_is_its_own_recording_in_the_priority_class():
    dev = SimDevice(segment_s=60)
    dev.speak(90)
    ptt(dev, 8)
    memo = [s for s in dev.segments if s.rec.klass == "instruction"]
    assert len(memo) == 1
    r = memo[0].rec
    assert r.ptt_pressed_at.mono_ms < r.ptt_released_at.mono_ms and r.recording_id not in {s.rec.recording_id for s in dev.segments if s.rec.klass != "instruction"}
    assert dev.feedback[-2:] == ["pulse", "double"]
    assert dev.pending().instruction == 1


def test_context_is_marked_and_linked_to_the_memo():
    dev = SimDevice(segment_s=60)
    dev.speak(180)  # three ambient segments, all inside the 10 minute window
    ptt(dev, 5)
    memo = next(s.rec for s in dev.segments if s.rec.klass == "instruction")
    ctx = [s.rec for s in dev.segments if s.rec.klass == "context"]
    assert len(ctx) == 3 and all(c.context_for == memo.recording_id for c in ctx)
    assert dev.pending().context == 3


def test_ambient_written_during_the_capture_carries_a_ptt_span():
    dev = SimDevice(segment_s=60)
    dev.speak(20)
    ptt(dev, 6)
    dev.speak(60)
    spans = [s.rec.ptt_span for s in dev.segments if s.rec.ptt_span]
    assert len(spans) == 1 and spans[0].start_ms == 0 and spans[0].end_ms >= 6000


def test_no_pre_roll_the_memo_starts_at_the_press():
    dev = SimDevice()
    dev.speak(30)
    ptt(dev, 5)
    r = next(s.rec for s in dev.segments if s.rec.klass == "instruction")
    assert r.start == r.ptt_pressed_at


def test_a_pocket_tap_without_speech_in_5s_is_discarded_with_a_long_pulse():
    dev = SimDevice()
    dev.press()
    dev.advance(6)
    assert dev.capture is None and dev.feedback == ["pulse", "long"] and not dev.segments  # priority criterion 14, host half


def test_a_double_tap_is_record_start_and_leaves_no_memo():
    dev = SimDevice()
    dev.press()
    dev.advance(0.2)
    dev.press()
    assert dev.capture is None and dev.pending().instruction == 0


def test_a_capture_that_is_never_stopped_ends_at_the_cap_and_is_still_kept():
    dev = SimDevice()
    dev.press()
    dev.advance(0.6)
    dev.speak(5)
    dev.advance(120)
    memo = next(s.rec for s in dev.segments if s.rec.klass == "instruction")
    assert memo.length_ms == 60_000 and dev.capture is None


def test_hold_gesture_records_exactly_while_held():
    dev = with_policy(SimDevice(), ptt=m.default_policy().ptt.model_copy(update={"gesture": "hold"}))
    dev.press()
    dev.speak(4)
    dev.advance(1)
    dev.release()
    memo = next(s.rec for s in dev.segments if s.rec.klass == "instruction")
    assert 4900 <= memo.length_ms <= 5100  # plan criterion 8


def test_priority_ready_is_sent_only_on_an_open_connection():
    dev = SimDevice()
    ptt(dev, 4)
    assert dev.take_notes() == []
    dev.connect("phone-1")
    ptt(dev, 4)
    notes = dev.take_notes()
    assert [type(n).__name__ for n in notes] == ["NotePriorityReady"]


# ---------------------------------------------------------------- upload order and policy bypass


def test_send_order_matches_the_shared_table():
    lines = (make_fixtures.DIR / "send_order.tsv").read_text().splitlines()
    assert any(l.startswith("expect") for l in lines)
    assert "\n".join(lines) + "\n" == make_fixtures.send_order()


def test_memo_and_its_context_bypass_every_upload_policy():
    for mode in ("immediate", "bursts", "charging", "manual"):
        dev = upload(SimDevice(segment_s=60), mode)
        dev.speak(120)
        ptt(dev, 5)
        dev.speak(60)
        dev._seal_ambient()
        got = dev.pull("connect")
        classes = [r.klass for r in got]
        assert classes[0] == "instruction" and classes[1:3] == ["context", "context"], mode
        assert got[1].start.mono_ms > got[2].start.mono_ms  # context newest first
        if mode in ("charging", "manual"):
            assert "normal" not in classes


def test_backlog_goes_oldest_first_after_the_memo_lane():
    dev = upload(SimDevice(segment_s=60), "immediate")
    dev.speak(180)
    dev._seal_ambient()
    starts = [r.start.mono_ms for r in dev.pull() if r.klass == "normal"]
    assert starts == sorted(starts) and len(starts) == 3


def test_bursts_send_the_backlog_only_when_due():
    dev = upload(SimDevice(segment_s=60), "bursts")
    dev.speak(60)
    assert dev.pull("connect")  # nothing pulled yet, so a burst is due
    dev.speak(60)
    assert dev.pull("connect") == [r for r in dev.pull("connect") if r.klass != "normal"]
    dev.advance(31 * 60)
    assert [r for r in dev.pull("connect") if r.klass == "normal"]


def test_a_memo_is_never_refused_for_space():
    cap = capability(storage_bytes=10_000_000)
    dev = SimDevice(cap=cap, segment_s=60)
    dev.policy = dev.policy.model_copy(update={"storage": m.StoragePolicy(warn_pct=50, full_pct=60, on_full="stop")})
    for _ in range(200):
        dev.speak(60)
        if dev.storage_state == "full":
            break
    assert dev.storage_state == "full"
    ptt(dev, 5)
    assert dev.pending().instruction == 1


# ---------------------------------------------------------------- the deletion chain and storage policy


def test_a_segment_is_deleted_only_after_the_server_confirmed_it():
    dev = upload(SimDevice(segment_s=60), "immediate")
    dev.speak(60)
    dev.connect("phone-1")
    sent = dev.pull()
    assert dev.segments[0].audio_held and dev.segments[0].rec.state == "new"
    dev.apply(m.CmdMarkSent(segments=refs(sent)))
    assert dev.segments[0].rec.state == "sent" and dev.segments[0].audio_held  # kept: the phone holds the only other copy
    dev.apply(m.CmdConfirm(segments=refs(sent)))
    assert dev.segments[0].rec.state == "confirmed" and dev.segments[0].audio_held  # deletion is batched
    dev.set_charging(True)
    assert not dev.segments[0].audio_held  # done while charging


def test_a_sent_segment_is_not_offered_twice():
    dev = upload(SimDevice(segment_s=60), "immediate")
    dev.speak(60)
    dev.apply(m.CmdMarkSent(segments=refs(dev.pull())))
    assert dev.pull() == []


def test_full_storage_with_stop_policy_never_overwrites():
    dev = SimDevice(cap=capability(storage_bytes=10_000_000), segment_s=60)
    dev.policy = dev.policy.model_copy(update={"storage": m.StoragePolicy(warn_pct=70, full_pct=90, on_full="stop")})
    for _ in range(400):
        dev.speak(60)
    assert dev.storage_state == "full" and dev.lost == 0
    assert all(s.audio_held for s in dev.segments) and any(isinstance(n, m.NoteStorage) and n.level == "warn" for n in dev.take_notes())


def test_overwrite_policy_takes_confirmed_then_sent_and_reports_what_it_lost():
    dev = SimDevice(cap=capability(storage_bytes=10_000_000), segment_s=60)
    dev.policy = dev.policy.model_copy(update={"storage": m.StoragePolicy(warn_pct=70, full_pct=90, on_full="overwrite_confirmed")})
    dev.speak(60 * 150)
    first = dev.segments[0]
    dev.apply(m.CmdMarkSent(segments=refs([first.rec])))
    dev.apply(m.CmdConfirm(segments=refs([first.rec])))
    dev.speak(60 * 200)
    assert not first.audio_held  # the confirmed one went first
    lost = [n for n in dev.take_notes() if isinstance(n, m.NoteLost)]
    assert dev.lost == len(lost) and dev.lost > 0  # a marker for anything unconfirmed that had to go


# ---------------------------------------------------------------- advertising (priority criterion 13, simulator half)


def test_advertising_backs_off_and_resets_on_speech():
    dev = SimDevice()
    assert dev.adv() == ("fast", 100)
    dev.advance(31)
    assert dev.adv() == ("quick", 500)
    dev.advance(60 * 60)
    assert dev.adv().phase == "sleep"
    dev.speak(1)
    assert dev.adv() == ("fast", 100)
    dev.advance(31)
    assert dev.adv().phase == "sleep"


def test_priority_schedule_after_a_memo_runs_until_a_relay_acknowledges_it():
    dev = SimDevice()
    dev.advance(3600)  # alone for an hour: a sleep cycle
    ptt(dev, 5)
    assert dev.adv() == ("priority", 100)
    dev.advance(125)
    assert dev.adv() == ("priority", 250)
    dev.advance(600)
    assert dev.adv() == ("priority", 1000)
    for _ in range(120):  # never a radio off gap while a memo waits
        dev.advance(1)
        assert dev.adv().interval_ms > 0
    dev.advance(2 * 3600)
    assert dev.adv().phase == "sleep"  # after 2 h the normal schedule resumes; the memo stays first in the queue
    assert dev.pending().instruction == 1


def test_an_acknowledged_memo_ends_the_priority_schedule():
    dev = SimDevice()
    dev.advance(3600)
    ptt(dev, 5)
    memo = next(s.rec for s in dev.segments if s.rec.klass == "instruction")
    dev.connect("phone-1")
    dev.apply(m.CmdMarkSent(segments=refs([memo])))
    dev.apply(m.CmdAckPriority(recording_ids=[memo.recording_id]))
    dev.disconnect()
    assert dev.press_ms is None and dev.adv().phase != "priority"


def test_the_advertisement_carries_a_rank_byte_and_no_count_and_the_status_read_has_the_numbers():
    """WP-29b: the manufacturer data says how much a recorder wants a relay (a level, never a count or a time); the status read gives the counts."""
    dev = SimDevice()
    assert not hasattr(dev.adv(), "pending")
    assert advert.parse(dev.adv_payload()) == (None, advert.RANK_NOTHING)
    ptt(dev, 4)
    assert advert.parse(dev.adv_payload()) == (None, advert.RANK_MEMO)
    cap, status = dev.connect("phone-1")
    assert status.pending.instruction == 1
    assert advert.parse(dev.adv_payload()) == (0, advert.RANK_MEMO), "a relay that connects joins the order list"
    dev.apply(m.CmdSetOrder(relays=["tray", "phone-1"], version=1))
    assert advert.parse(dev.adv_payload()) == (1, advert.RANK_MEMO)
    dev.apply(m.CmdSetOrder(relays=["tray"], version=2))
    assert advert.parse(dev.adv_payload()) == (1, advert.RANK_MEMO), "held by a relay that is not in the list: one past it"
    dev.apply(m.CmdHandover(relay_id="tray"))
    assert advert.parse(dev.adv_payload()) == (0, advert.RANK_MEMO)


def test_the_rank_byte_follows_what_waits_and_storage_pressure():
    dev = SimDevice(segment_s=60)
    dev.speak(60)
    assert advert.parse(dev.adv_payload()) == (None, advert.RANK_BACKLOG)
    dev.policy = dev.policy.model_copy(update={"storage": dev.policy.storage.model_copy(update={"warn_pct": 50, "full_pct": 51})})
    dev.cap = capability(storage_bytes=dev.used_bytes() * 2)  # the segment fills half of the card: at the warn level
    assert advert.parse(dev.adv_payload()) == (None, advert.RANK_PRESSURE)
    ptt(dev, 4)
    ctx = [s for s in dev.segments if s.rec.klass == "context"]
    assert ctx and advert.parse(dev.adv_payload())[1] == advert.RANK_MEMO
    for s in dev.segments:
        if s.rec.klass == "instruction":
            dev.apply(m.CmdMarkSent(segments=refs([s.rec])))
    assert advert.parse(dev.adv_payload())[1] == advert.RANK_CONTEXT


def test_a_relay_prefers_the_recorder_with_a_memo_waiting_then_the_stronger_signal():
    memo = SimDevice(capability(device_id="a"))
    idle = SimDevice(capability(device_id="b"))
    backlog = SimDevice(capability(device_id="c"), segment_s=60)
    ptt(memo, 4)
    backlog.speak(60)
    adverts = {d.cap.device_id: (advert.parse(d.adv_payload())[1], rssi) for d, rssi in ((memo, -85), (idle, -40), (backlog, -50))}
    order = sorted(adverts, key=lambda k: (adverts[k][0], -adverts[k][1]))
    assert order == ["a", "c", "b"], "the memo wins at -85 dBm over a stronger idle one; an idle recorder is last"
    assert advert.prefer(0, -85, 3, -40) and not advert.prefer(3, -40, 0, -85) and advert.prefer(3, -40, 3, -70)


# ---------------------------------------------------------------- the offer request (WP-29b)


def test_offer_lists_what_pull_would_give_in_pages_with_sizes():
    dev = SimDevice(segment_s=60)
    dev.speak(180)
    ptt(dev, 5)
    dev.policy = dev.policy.model_copy(update={"upload": dev.policy.upload.model_copy(update={"mode": "immediate"})})
    expected = [r for r in dev.pull("connect")]
    got, start = [], 0
    while True:
        note = m.validate("notification", m.canonical(dev.apply(m.CmdOffer(reason="connect", start=start, tag=9))["offer"]))
        assert note.tag == 9 and note.total == len(expected) and note.start == start
        got += note.segments
        start += len(note.segments)
        if start >= note.total:
            break
    assert [(g.recording_id, g.seq) for g in got] == [(r.recording_id, r.seq) for r in expected]
    assert [g.klass for g in got][:1] == ["instruction"] and got[0].size == dev.segment(got[0].recording_id, got[0].seq).size
    ctx = [g for g in got if g.klass == "context"]
    assert [g.start.mono_ms for g in ctx] == sorted((g.start.mono_ms for g in ctx), reverse=True), "context newest first"
    rec = got[1].record(dev.cap.device_id)
    assert rec == next(r for r in expected if (r.recording_id, r.seq) == (got[1].recording_id, got[1].seq))


def test_offer_follows_the_upload_policy_for_the_backlog_and_never_for_a_memo():
    dev = SimDevice(segment_s=60)
    dev.speak(60)
    dev.advance(3600)
    ptt(dev, 5)
    dev.policy = dev.policy.model_copy(update={"upload": dev.policy.upload.model_copy(update={"mode": "charging"})})
    note = dev.apply(m.CmdOffer(reason="connect", start=0, tag=1))["offer"]
    assert note.total == 1 and note.segments[0].klass == "instruction", "charging keeps the backlog back, the memo goes"
    dev.set_charging(True)
    assert dev.apply(m.CmdOffer(reason="connect", start=0, tag=2))["offer"].total == 2


def test_only_the_first_page_of_an_offer_counts_as_a_pull():
    dev = SimDevice(segment_s=60)
    dev.speak(180)
    dev.advance(60)
    total = dev.apply(m.CmdOffer(reason="connect", start=0, tag=1))["offer"].total
    first = dev.last_pull_ms
    assert first is not None and total == 3
    dev.advance(30)
    later = dev.apply(m.CmdOffer(reason="connect", start=2, tag=1))["offer"]
    assert dev.last_pull_ms == first
    assert later.total == total and len(later.segments) == 1, "page 0 moved the burst timer; the later pages still see the list it saw"
    assert dev.apply(m.CmdOffer(reason="connect", start=0, tag=2))["offer"].total == 0, "a second connect inside the burst interval offers no backlog"


def test_an_offer_past_the_end_is_an_empty_page():
    dev = SimDevice()
    note = dev.apply(m.CmdOffer(reason="manual", start=40, tag=3))["offer"]
    assert (note.total, note.segments, note.start, note.tag) == (0, [], 40, 3)


# ---------------------------------------------------------------- commands and anchors


def test_set_time_anchors_later_segments_and_set_policy_applies():
    dev = SimDevice(segment_s=60)
    dev.speak(60)
    assert dev.segments[0].rec.wall_start_ms is None  # uncorrected clock: no anchor yet
    dev.apply(m.CmdSetTime(wall_ms=1_700_000_000_000))
    dev.speak(60)
    assert dev.segments[1].rec.wall_start_ms >= 1_700_000_000_000
    dev.apply(m.CmdSetPolicy(policy=m.default_policy(7)))
    assert dev.status().policy_version == 7


def test_relay_order_keeps_four_and_handover_moves_the_hold():
    dev = SimDevice()
    dev.connect("phone-1")
    dev.apply(m.CmdSetOrder(relays=["a", "b", "c", "d"], version=2))
    assert dev.relays == ["a", "b", "c", "d"] and dev.order_version == 2
    dev.apply(m.CmdHandover(relay_id="b"))
    assert dev.held_by == "b"
    dev.apply(m.CmdRelease())
    assert dev.held_by is None


def test_a_foreign_card_waits_for_the_owner_to_confirm_the_format():
    dev = SimDevice()
    dev.storage_state = "foreign_card"
    dev.apply(m.CmdFormat())
    assert dev.storage_state == "ok"


def test_every_message_the_simulator_emits_validates():
    dev = SimDevice(segment_s=60)
    dev.speak(120)
    ptt(dev, 5)
    cap, status = dev.connect("phone-1")
    m.validate("capability", m.canonical(cap))
    m.validate("status", m.canonical(status))
    for r in dev.pull():
        m.validate("segment", m.canonical(r))
    for n in dev.take_notes():
        m.validate("notification", m.canonical(n))


def test_json_line_driver(tmp_path: Path, capsys):
    script = tmp_path / "s.jsonl"
    script.write_text("\n".join(json.dumps(s) for s in (
        {"do": "speak", "s": 30}, {"do": "ptt", "speak_s": 5}, {"do": "connect", "relay": "phone-1"}, {"do": "pull"}, {"do": "adv"},
    )))
    assert cli_main([str(script)]) == 0
    out = [json.loads(l) for l in capsys.readouterr().out.splitlines()]
    assert out[2]["status"]["pending"]["instruction"] == 1
    assert out[3]["segments"][0]["class"] == "instruction"
    assert step(SimDevice(), {"do": "adv"}) == {"phase": "fast", "interval_ms": 100}


def test_the_native_recorder_needs_a_firmware_checkout(tmp_path, monkeypatch):
    import pytest

    from texzel_proto.sim.nativesim import NativeRecorder

    monkeypatch.delenv("TEXZEL_FIRMWARE", raising=False)
    with pytest.raises(FileNotFoundError, match="TEXZEL_FIRMWARE"):
        NativeRecorder(tmp_path / "native")
