"""WP-26: the relay protocol schemas and the fixtures the firmware tests share."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from texzel_proto import advert, canonical, default_policy, make_fixtures, schedule, schema, validate
from texzel_proto.models import CLASS_BYTE, KINDS, OFFER_PAGE, VERSION, NoteOffer, PttSpan

FIX = Path(make_fixtures.DIR)


def valid_files():
    return sorted(p for p in FIX.glob("*.json"))


def kind_of(path: Path) -> str:
    name = path.stem.split("_")[0]
    return {"capability": "capability", "status": "status", "segment": "segment", "policy": "policy", "command": "command", "notification": "notification", "report": "report", "reply": "reply"}[name]


@pytest.mark.parametrize("path", valid_files(), ids=lambda p: p.name)
def test_every_fixture_validates_and_is_canonical(path):
    text = path.read_text().rstrip("\n")
    msg = validate(kind_of(path), text)
    assert canonical(msg) == text  # the text the firmware must write, byte for byte


@pytest.mark.parametrize("path", sorted((FIX / "invalid").glob("*.json")), ids=lambda p: p.name)
def test_every_invalid_fixture_is_refused(path):
    with pytest.raises(ValidationError):
        validate(kind_of(path), path.read_text())


def test_fixtures_and_schemas_are_in_sync():
    assert make_fixtures.main(["--check"]) == 0
    assert schema.main(["--check"]) == 0


def test_a_schema_exists_for_every_kind():
    for kind in KINDS:
        s = json.loads((schema.DIR / f"{kind}.json").read_text())
        assert s["$id"].endswith(f"v{VERSION}/{kind}.json")


def test_every_board_has_a_capability_fixture():
    boards = {validate("capability", p.read_text()).board for p in FIX.glob("capability_*.json")}
    assert boards == {"xiao_sense", "omi_cv1", "respeaker_clip", "xiao_esp32s3"}


def test_capability_carries_the_priority_additions():
    cap = validate("capability", (FIX / "capability_cv1.json").read_text())
    assert cap.priority_classes == 3 and cap.ptt.gestures == ["tap_tap", "hold"] and cap.storage.kind == "sd_nand"


def test_segment_carries_class_stamps_and_context_link():
    memo = validate("segment", (FIX / "segment_memo.json").read_text())
    assert memo.klass == "instruction" and memo.ptt_pressed_at.mono_ms < memo.ptt_released_at.mono_ms
    ctx = validate("segment", (FIX / "segment_context.json").read_text())
    assert ctx.klass == "context" and ctx.context_for == memo.recording_id
    span = validate("segment", (FIX / "segment_ambient_ptt_span.json").read_text())
    assert span.ptt_span.end_ms > span.ptt_span.start_ms
    assert validate("segment", (FIX / "segment_ambient.json").read_text()).wall_start_ms  # the anchor


def test_class_byte_matches_the_plan():
    assert CLASS_BYTE == {"instruction": 0, "context": 1, "normal": 2}


def test_status_and_report_show_a_pending_memo():
    st = validate("status", (FIX / "status_memo_pending.json").read_text())
    assert st.pending.instruction == 1 and st.pending.oldest_instruction_at is not None
    rep = validate("report", (FIX / "report_phone.json").read_text())
    assert rep.devices[0].pending_priority.instruction == 1 and rep.devices[1].pending_priority.instruction == 0


def test_default_policy_is_the_plans_table():
    p = default_policy()
    assert [(s.until_s, s.interval_ms) for s in p.advertising.steps] == [(30, 100), (120, 500), (600, 1000), (1800, 2000)]
    assert (p.advertising.sleep.on_s, p.advertising.sleep.off_s, p.advertising.sleep.interval_ms) == (5, 55, 1000)
    assert [(s.until_s, s.interval_ms) for s in p.ptt.priority_advertising] == [(120, 100), (600, 250), (7200, 1000)]
    assert (p.ptt.gesture, p.ptt.max_s, p.ptt.context_window_s, p.ptt.discard_without_speech_s) == ("tap_tap", 60, 600, 5)
    assert (p.upload.mode, p.upload.burst_minutes, p.storage.warn_pct, p.storage.full_pct, p.storage.on_full) == ("bursts", 30, 80, 95, "stop")


def test_floats_are_not_part_of_the_protocol():
    data = json.loads((FIX / "segment_ambient.json").read_text())
    data["length_ms"] = 1000.5
    with pytest.raises(ValidationError):
        validate("segment", data)


def test_schedule_table_matches_the_reference():
    rows = [r.split() for r in (FIX / "schedule_default.tsv").read_text().splitlines() if not r.startswith("#")]
    assert len(rows) > 30
    pol = default_policy()
    for t, reset, press, phase, interval in rows:
        got = schedule.at(pol, int(t), None if reset == "-" else int(reset), None if press == "-" else int(press))
        assert (got.phase, got.interval_ms) == (phase, int(interval)), (t, reset, press)


def test_schedule_never_sleeps_while_a_memo_waits():
    pol = default_policy()
    for t in range(1800, 1800 + 120):
        assert schedule.at(pol, t, None, 300) == ("priority", 250)
    # after two hours the normal schedule (a sleep cycle here) resumes
    assert any(schedule.at(pol, t, None, 7200).interval_ms == 0 for t in range(5000, 5060))


# ---------------------------------------------------------------- the offer request and the advertisement rank byte (WP-29b)


def test_the_offer_fixtures_page_through_one_list():
    cmd = validate("command", (FIX / "command_offer.json").read_text())
    p0 = validate("notification", (FIX / "notification_offer.json").read_text())
    p1 = validate("notification", (FIX / "notification_offer_page2.json").read_text())
    assert (cmd.cmd, cmd.reason, cmd.start) == ("offer", "connect", 0) and p0.tag == cmd.tag == p1.tag
    assert (p0.start, len(p0.segments), p0.total) == (0, OFFER_PAGE, 3) and (p1.start, len(p1.segments)) == (OFFER_PAGE, 1)
    assert [s.klass for s in p0.segments + p1.segments] == ["instruction", "context", "normal"]
    assert p0.segments[0].record("dk2-0001").ptt_released_at == p0.segments[0].ptt_released_at
    assert validate("notification", (FIX / "notification_offer_empty.json").read_text()).segments == []


def test_an_offer_note_fits_the_device_message_limit():
    """The device writes a message of at most 1536 bytes (ports/zephyr/mf_zephyr.h MF_PORT_MSG_MAX, 1024 before WP-V1): a full page with every optional field is the worst case."""
    seg = make_fixtures.offered(klass="context", context_for="r4", wall_start_ms=1_700_000_100_000, ptt_span=PttSpan(start_ms=120_000, end_ms=135_000),
                                size=4_194_304, length_ms=600_000, packets=30_000)
    full = NoteOffer(tag=65535, start=255, total=255, segments=[seg] * OFFER_PAGE)
    assert len(canonical(full)) <= 1536


def test_the_advert_table_is_the_layout_and_parses_back():
    rows = [r.split() for r in (FIX / "advert_layout.tsv").read_text().splitlines() if not r.startswith("#")]
    assert len(rows) >= 10
    for holder, memos, ctx, backlog, pressure, rank, ad in rows:
        h = None if holder == "-" else int(holder)
        r = advert.rank(int(memos), int(ctx), int(backlog), pressure == "1")
        assert f"{r:02x}" == rank and advert.structure(h, r).hex() == ad
        raw = bytes.fromhex(ad)
        assert len(raw) == advert.AD_LEN and raw[0] == len(raw) - 1 and raw[1] == 0xFF and raw[2:4] == b"\xff\xff"
        assert advert.parse(raw[4:]) == (h, r)
    assert advert.parse(None) is None and advert.parse(b"\x02\x00\x00") is None and advert.parse(b"\x01\x00") is None


def test_a_31_byte_advertisement_has_room_for_the_service_flags_and_the_manufacturer_data():
    assert 3 + (2 + 16) + advert.AD_LEN <= 31  # flags, the 128 bit service UUID, this structure
