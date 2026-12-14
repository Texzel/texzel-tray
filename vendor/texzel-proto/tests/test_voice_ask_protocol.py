"""WP-V2: the voice Ask protocol, the Buttons map, and the `cue` and `listen` messages.

The firmware repository made the first fixtures (WP-V1, docs/voice-ask-protocol.md there); `make_fixtures.py` writes the same bytes. The sync check at the end
compares both folders when the firmware repository is next to this one."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from texzel_proto import canonical, default_policy, make_fixtures, validate
from texzel_proto import models as m

FIX = Path(make_fixtures.DIR)
VOICE = FIX / "voice_ask"
INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}
FIRMWARE = Path(os.environ.get("TEXZEL_FIRMWARE_DIR") or Path(__file__).resolve().parents[2] / "texzel-fw")


def kind_of(path: Path) -> str:
    return path.stem.split("_")[0]


# ---------- the fixtures ----------
@pytest.mark.parametrize("path", sorted(VOICE.glob("*.json")), ids=lambda p: p.name)
def test_every_voice_fixture_validates_and_is_canonical(path):
    text = path.read_text().rstrip("\n")
    assert canonical(validate(kind_of(path), text)) == text


@pytest.mark.parametrize("path", sorted((VOICE / "invalid").glob("*.json")), ids=lambda p: p.name)
def test_every_invalid_voice_fixture_is_refused(path):
    with pytest.raises(ValidationError):
        validate(kind_of(path), path.read_text())


def test_the_fixtures_are_the_ones_the_script_writes():
    assert make_fixtures.main(["--check"]) == 0


@pytest.mark.skipif(not (FIRMWARE / "tests" / "fixtures" / "voice_ask").is_dir(), reason="the firmware repository is not next to this one")
def test_the_fixtures_match_the_firmware_repository_byte_for_byte():
    """The sync check. A fixture only one side has, or a different byte, fails here and in the firmware's `tools/sync_fixtures.py --check`."""
    theirs = FIRMWARE / "tests" / "fixtures"
    for sub in ("voice_ask", "voice_ask/invalid"):
        ours, other = sorted(p.name for p in (FIX / sub).glob("*.json")), sorted(p.name for p in (theirs / sub).glob("*.json"))
        assert ours == other, sub
        for name in ours:
            assert (FIX / sub / name).read_bytes() == (theirs / sub / name).read_bytes(), f"{sub}/{name}"
    for path in sorted(FIX.glob("capability_*.json")):
        assert path.read_bytes() == (theirs / path.name).read_bytes(), path.name


# ---------- capability ----------
def test_every_board_reports_the_four_presses_and_what_it_can_do():
    got = {p.stem: validate("capability", p.read_text()) for p in FIX.glob("capability_*.json")}
    assert {c.presses[-1] for c in got.values()} == {"hold"} and all(c.presses == ["single", "double", "triple", "hold"] for c in got.values())
    assert {k: c.outputs for k, c in got.items()} == {"capability_dk2": ["tone", "led"], "capability_dk1": ["led"], "capability_cv1": ["haptic"], "capability_clip": ["haptic"],
                                                      "capability_xiao_esp32s3": []}
    assert got["capability_clip"].buttons == 1 and got["capability_cv1"].ptt.haptic is True


def test_a_recorder_with_no_presses_reads_only_the_old_gesture_and_is_still_valid():
    old = json.loads((FIX / "capability_dk2.json").read_text())
    del old["presses"], old["outputs"]
    cap = validate("capability", old)
    assert cap.presses is None and cap.outputs is None and "presses" not in canonical(cap)
    for bad in ({**old, "outputs": ["led"]}, {**old, "presses": []}, {**old, "presses": ["single", "single"]}, {**old, "presses": ["triple_hold"]}):
        with pytest.raises(ValidationError):
            validate("capability", bad)


def test_the_capability_reports_how_an_update_ended_and_why_the_chip_started():
    base = json.loads((FIX / "capability_cv1.json").read_text())
    for update in ({"state": "kept"}, {"state": "trial", "version": "0.2.0"}, {"state": "rolled_back", "version": "0.2.0", "why": "hang"}):
        assert validate("capability", {**base, "update": update}).update.state == update["state"]
    boot = {"cause": "watchdog", "count": 2, "stuck": ["app"]}
    cap = validate("capability", {**base, "protection": "secure", "bootloader": "own", "boot_reason": boot})
    assert cap.boot_reason.count == 2 and cap.boot_reason.stuck == ["app"] and cap.protection == "secure"
    assert canonical(validate("capability", {**base, "boot_reason": {"cause": "power"}})).count('"cause":"power"') == 1
    for bad in ({"update": {"state": "later"}}, {"update": {}}, {"boot_reason": {"cause": "ghost"}}, {"boot_reason": {"cause": "watchdog", "count": 0}}):
        with pytest.raises(ValidationError):
            validate("capability", {**base, **bad})


# ---------- the Buttons policy ----------
def test_a_policy_with_no_buttons_block_is_valid_and_the_default_map_is_the_plans():
    plain = default_policy()
    assert plain.buttons is None and '"buttons"' not in canonical(plain)
    d = m.default_buttons()
    assert (d.single.action, d.double.action, d.triple.action, d.hold.action) == ("memo", "ask", "off", "off") and d.tap_window_ms == 400
    assert (d.double.silence_end_ms, d.double.listen_after_reply, d.single.silence_end_ms) == (1500, True, 0)
    assert d.triple.model_dump(exclude_none=True) == {"action": "off"}


@pytest.mark.parametrize("change", [
    {"action": "off", "cue": "ask"}, {"action": "ask"}, {"action": "Bad Action!"}, {"action": "a" * 16, "cue": "ask", "listen_after_reply": True, "silence_end_ms": 1500},
    {"action": "ask", "cue": "done", "listen_after_reply": True, "silence_end_ms": 1500}, {"action": "ask", "cue": "ask", "listen_after_reply": True, "silence_end_ms": 999},
    {"action": "ask", "cue": "ask", "listen_after_reply": True, "silence_end_ms": 30001}, {"action": "ask", "cue": "ask", "listen_after_reply": True, "silence_end_ms": 1.5},
])
def test_a_button_action_the_recorder_would_refuse_is_refused_here(change):
    with pytest.raises(ValidationError):
        m.ButtonAction.model_validate(change)


def test_the_silence_wait_is_zero_or_one_to_thirty_seconds_and_the_window_is_150_to_1000_ms():
    ok = {"action": "ask", "cue": "ask", "listen_after_reply": True}
    for ms in (0, 1000, 30000):
        m.ButtonAction.model_validate({**ok, "silence_end_ms": ms})
    base = json.loads(canonical(m.default_buttons()))
    for window in (150, 1000):
        m.ButtonsPolicy.model_validate({**base, "tap_window_ms": window})
    for window in (149, 1001):
        with pytest.raises(ValidationError):
            m.ButtonsPolicy.model_validate({**base, "tap_window_ms": window})


# ---------- segment fields, commands and notes ----------
def test_a_segment_carries_the_press_the_action_the_cue_marks_and_the_thread():
    ask_seg = validate("segment", (VOICE / "segment_ask.json").read_text())
    assert (ask_seg.press, ask_seg.action, ask_seg.cue_marks[0].at_ms, ask_seg.cue_marks[0].len_ms) == ("double", "ask", 240, 410)
    turn = validate("segment", (VOICE / "segment_listen_turn.json").read_text())
    assert (turn.press, turn.thread_id, turn.turn) == (None, "t1", 2)
    old = validate("segment", (FIX / "segment_memo.json").read_text())
    assert old.press is None and old.action is None and old.cue_marks is None
    base = json.loads((VOICE / "segment_ask.json").read_text())
    for bad in ({"press": "long"}, {"cue_marks": []}, {"cue_marks": [{"at_ms": 1, "len_ms": 1}] * 4}, {"turn": 0}, {"thread_id": "has space"}):
        with pytest.raises(ValidationError):
            validate("segment", {**base, **bad})


def test_an_offer_entry_carries_the_same_fields_and_still_fits_the_device_message_limit():
    seg = make_fixtures.offered(klass="context", context_for="r4", wall_start_ms=1_700_000_100_000, ptt_span=m.PttSpan(start_ms=120_000, end_ms=135_000), size=4_194_304,
                                length_ms=600_000, packets=30_000, press="double", action="a" * 15, thread_id="t" * 15, turn=65535,
                                cue_marks=[m.CueMark(at_ms=4_194_304, len_ms=4_194_304)] * 3)
    full = m.NoteOffer(tag=65535, start=255, total=255, segments=[seg] * m.OFFER_PAGE)
    assert len(canonical(full)) <= 1536
    assert seg.record("dk2-0001").press == "double"


def test_the_commands_and_notes_of_cue_and_listen():
    assert validate("command", '{"cmd":"cue","kind":"conversation_over"}').kind == "conversation_over"
    listen = validate("command", (VOICE / "command_listen.json").read_text())
    assert (listen.thread_id, listen.wait_s, listen.action, listen.turn) == ("t1", 8, "ask", 2)
    assert validate("notification", (VOICE / "notification_cue_ack.json").read_text()).kind == "done"
    notes = {p.stem: validate("notification", p.read_text()) for p in VOICE.glob("notification_listen_*.json")}
    assert {k: (v.note, v.reason) for k, v in notes.items()} == {"notification_listen_started": ("started", None), "notification_listen_refused": ("refused", "busy"),
                                                                 "notification_listen_timeout": ("timeout", None), "notification_listen_stopped": ("stopped", "button")}
    for bad in ('{"cmd":"cue","kind":"memo"}', '{"cmd":"listen","thread_id":"t1","wait_s":8,"extra":1}',
                '{"cmd":"listen","note":"refused","thread_id":"t1"}', '{"cmd":"listen","note":"started","reason":"busy","thread_id":"t1"}',
                '{"cmd":"listen","note":"stopped","reason":"busy","thread_id":"t1"}', '{"cmd":"cue","note":"ack"}', '{"cmd":"confirm","kind":"done","note":"ack"}'):
        with pytest.raises(ValidationError):
            validate("notification" if '"note"' in bad else "command", bad)
    assert validate("notification", '{"cmd":"power_off","note":"ack"}').cmd == "power_off"  # the old acknowledgements read as before
