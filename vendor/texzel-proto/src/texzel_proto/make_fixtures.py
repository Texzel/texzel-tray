"""Write the shared fixtures: `python -m texzel_proto.make_fixtures` (add `--check` to only compare).

The files in `fixtures/` are canonical JSON (sorted keys, no spaces) built from the models, plus a few flat tables the firmware tests
read without a JSON parser. The firmware repository copies the whole directory (`tools/sync_fixtures.py` there) and its host tests
rebuild every message from C structs and compare bytes, so a drift on either side fails a test.

`invalid/` holds messages that must be refused; the first word of the name is the message kind."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from . import advert, gatt, schedule, transfer
from .models import (
    ButtonAction, ButtonsPolicy, CapabilityRecord, CmdAckPriority, CmdCue, CmdListen, CueMark, NoteListen, default_buttons, CmdConfirm, CmdFormat, CmdHandover, CmdMarkSent, CmdOffer, CmdPowerOff, CmdReadSegment, CmdRelease, CmdSetOrder, CmdSetPolicy,
    CmdSetTime, DeviceCommand, DeviceStatus, NoteAck, NoteGap, NoteLost, NoteOffer, NotePriorityReady, NoteSegmentRead, NoteStorage, OfferedSegment,
    OrderEntry, Pending, PendingPriority, RelayReport, PttSpan, ReportDevice, ReportReply, SegmentRecord, SegmentRef, Stamp, StorageStatus, canonical,
    default_policy,
)

DIR = Path(__file__).parent / "fixtures"
SHA = "{:064x}"


def sha(n: int) -> str:
    return SHA.format(n)


def capabilities() -> dict[str, CapabilityRecord]:
    base = dict(fw_version="0.1.0", wifi=False, motion=True, battery_sensing=True, ptt=dict(gestures=["tap_tap", "hold"], max_s=120, haptic=False),
                presses=["single", "double", "triple", "hold"])  # WP-V1: every board reads the four patterns

    def cap(**kw):
        data = {**base, **kw}
        return CapabilityRecord.model_validate_json(json.dumps(data))

    return {
        "dk2": cap(device_id="dk2-0001", model="Omi DK2", board="xiao_sense", ram_tier="small", buttons=1, outputs=["tone", "led"],
                   storage=dict(kind="sd_card", bytes=32_000_000_000, removable=True, card_detect=False, hours=2133),
                   mic=dict(kind="pdm", hw_wake=False)),
        "dk1": cap(device_id="dk1-0001", model="Omi DK1", board="xiao_sense", ram_tier="small", buttons=1, outputs=["led"],
                   storage=dict(kind="flash", bytes=2_000_000, removable=False, card_detect=False, hours=0),
                   mic=dict(kind="pdm", hw_wake=False)),
        "cv1": cap(device_id="cv1-0001", model="Omi CV1", board="omi_cv1", ram_tier="medium", buttons=1, wifi=True, outputs=["haptic"],
                   storage=dict(kind="sd_nand", bytes=512_000_000, removable=False, card_detect=False, hours=34),
                   mic=dict(kind="t5838", hw_wake=True), ptt=dict(gestures=["tap_tap", "hold"], max_s=120, haptic=True)),  # the motor is wired
        "clip": cap(device_id="clip-0001", model="reSpeaker Clip", board="respeaker_clip", ram_tier="medium", buttons=1, wifi=True, outputs=["haptic"],
                    storage=dict(kind="sd_card", bytes=2_000_000_000, removable=False, card_detect=False, hours=133),
                    mic=dict(kind="pdm", hw_wake=False), ptt=dict(gestures=["tap_tap", "hold"], max_s=120, haptic=True), motion=False),
        "xiao_esp32s3": cap(device_id="esp-0001", model="XIAO ESP32S3 Sense", board="xiao_esp32s3", ram_tier="large", buttons=1, wifi=True,
                            storage=dict(kind="sd_card", bytes=32_000_000_000, removable=True, card_detect=False, hours=2133),
                            mic=dict(kind="pdm", hw_wake=False), motion=False, battery_sensing=False, outputs=[]),
    }


def voice_ask() -> dict[str, str]:
    """The fixtures of the voice Ask protocol (WP-V1 and WP-V2, docs/voice-ask-protocol.md). They are written by both sides: the firmware repository made them first and
    this module makes the same bytes, which `tests/test_voice_ask_protocol.py` checks against a copy of that repository when it is next to this one."""
    custom = ButtonsPolicy(
        single=ButtonAction(action="note", cue="memo", listen_after_reply=False, silence_end_ms=0),
        double=ButtonAction(action="ask", cue="ask", listen_after_reply=True, silence_end_ms=2500),
        triple=ButtonAction(action="off"), hold=ButtonAction(action="memo", cue="memo", listen_after_reply=False, silence_end_ms=0), tap_window_ms=600)
    plain = default_policy()
    out: dict[str, object] = {
        "policy_buttons_default": plain.model_copy(update={"buttons": default_buttons()}),
        "policy_buttons_custom": plain.model_copy(update={"version": 2, "buttons": custom}),
        "command_set_policy_buttons": CmdSetPolicy(policy=plain.model_copy(update={"buttons": default_buttons()})),
        **{f"command_cue_{k}": CmdCue(kind=k) for k in ("done", "error", "processing", "conversation_over")},
        "command_listen": CmdListen(thread_id="t1", wait_s=8, action="ask", turn=2),
        "command_listen_minimal": CmdListen(thread_id="t1", wait_s=8),
        "notification_cue_ack": NoteAck(cmd="cue", kind="done"),
        "notification_listen_started": NoteListen(note="started", thread_id="t1"),
        "notification_listen_refused": NoteListen(note="refused", thread_id="t1", reason="busy"),
        "notification_listen_timeout": NoteListen(note="timeout", thread_id="t1"),
        "notification_listen_stopped": NoteListen(note="stopped", thread_id="t1", reason="button"),
    }

    def seg(**kw):
        base = dict(device_id="dk2-0001", length_ms=3000, packets=150, state="new", klass="instruction")
        return SegmentRecord(**{**base, **kw})

    def span(at_s: int, secs: int):
        return dict(start=stamp(at_s), ptt_pressed_at=stamp(at_s), ptt_released_at=stamp(at_s + secs))

    out["segment_ask"] = seg(recording_id="r5", seq=0, sha256=sha(5), press="double", action="ask", cue_marks=[CueMark(at_ms=240, len_ms=410)], **span(7000, 3))
    out["segment_listen_turn"] = seg(recording_id="r6", seq=0, sha256=sha(6), length_ms=2000, packets=100, action="ask", thread_id="t1", turn=2, **span(9000, 2))
    out["segment_memo_single"] = seg(recording_id="r7", seq=0, sha256=sha(7), length_ms=4000, packets=200, press="single", action="memo", **span(11000, 4))
    files = {f"voice_ask/{k}.json": canonical(v) for k, v in out.items()}
    good = json.loads(canonical(out["policy_buttons_default"]))

    def with_buttons(**change):
        buttons = json.loads(canonical(default_buttons()))
        for key, value in change.items():
            if value is None:
                buttons.pop(key)
            elif isinstance(value, dict):
                buttons[key] = {**buttons[key], **value}
            else:
                buttons[key] = value
        return {**good, "buttons": buttons}

    bad = {
        "command_cue_start": {"cmd": "cue", "kind": "ask"},
        "command_listen_action_off": {"action": "off", "cmd": "listen", "thread_id": "t1", "wait_s": 8},
        "command_listen_no_thread": {"cmd": "listen", "wait_s": 8},
        "command_listen_wait_too_long": {"cmd": "listen", "thread_id": "t1", "wait_s": 31},
        "command_listen_wait_zero": {"cmd": "listen", "thread_id": "t1", "wait_s": 0},
        "policy_buttons_bad_action": with_buttons(double={"action": "Bad Action!"}),
        "policy_buttons_bad_cue": with_buttons(double={"cue": "done"}),
        "policy_buttons_missing_pattern": with_buttons(triple=None),
        "policy_buttons_silence_too_short": with_buttons(double={"silence_end_ms": 500}),
        "policy_buttons_window_out_of_range": with_buttons(tap_window_ms=50),
    }
    files.update({f"voice_ask/invalid/{k}.json": canonical(v) for k, v in bad.items()})
    return files


def stamp(s: float) -> Stamp:
    return Stamp(clock_ms=1_700_000_000_000 + int(s * 1000), mono_ms=int(s * 1000))


def statuses() -> dict[str, DeviceStatus]:
    quiet = StorageStatus(state="ok", used_bytes=4_200_000, total_bytes=32_000_000_000, worst_stall_ms=180, unconfirmed=0, lost_unconfirmed=0)
    return {
        "idle": DeviceStatus(device_id="dk2-0001", at=stamp(3600), battery_pct=82, charging=False, storage=quiet,
                             pending=Pending(instruction=0, context=0), adv_phase="slow", recording=False, policy_version=1),
        "memo_pending": DeviceStatus(device_id="dk2-0001", at=stamp(3700), battery_pct=81, charging=False,
                                     storage=quiet.model_copy(update={"unconfirmed": 5}),
                                     pending=Pending(instruction=1, context=2, oldest_instruction_at=stamp(3690)),
                                     adv_phase="priority", recording=True, policy_version=1),
    }


def segments() -> dict[str, SegmentRecord]:
    def seg(**kw):
        base = dict(device_id="dk2-0001", recording_id="r1", seq=0, start=stamp(100), length_ms=600_000, packets=30_000, sha256=sha(1), state="new", klass="normal")
        return SegmentRecord(**{**base, **kw})

    return {
        "ambient": seg(wall_start_ms=1_700_000_100_000),
        "ambient_ptt_span": seg(seq=3, sha256=sha(2), ptt_span=PttSpan(start_ms=120_000, end_ms=135_000)),
        "context": seg(seq=2, sha256=sha(3), state="sent", klass="context", context_for="r4"),
        "memo": seg(recording_id="r4", seq=0, start=stamp(3680), length_ms=9_500, packets=475, sha256=sha(4), klass="instruction",
                    ptt_pressed_at=stamp(3680), ptt_released_at=stamp(3689.5)),
    }


def commands() -> dict[str, DeviceCommand]:
    ref = SegmentRef(recording_id="r1", seqs=[0, 1, 2])
    cmds = {
        "confirm": CmdConfirm(segments=[ref]),
        "mark_sent": CmdMarkSent(segments=[ref]),
        "ack_priority": CmdAckPriority(recording_ids=["r4"]),
        "set_policy": CmdSetPolicy(policy=default_policy()),
        "set_order": CmdSetOrder(relays=["tray-home", "phone-1"], version=3),
        "handover": CmdHandover(relay_id="tray-home"),
        "release": CmdRelease(),
        "set_time": CmdSetTime(wall_ms=1_700_000_000_000),
        "format_card": CmdFormat(),
        "power_off": CmdPowerOff(confirmed=True),
        "read_segment": CmdReadSegment(recording_id="r1", seq=0, offset=1200, length=65536, chunk=200, tag=7),
        "offer": CmdOffer(reason="connect", start=0, tag=21),
    }
    return cmds


def offered(**kw) -> OfferedSegment:
    """An offer entry; `size` is what `read_segment` delivers (the same as the segment's stored bytes)."""
    base = dict(recording_id="r4", seq=0, start=stamp(3680), length_ms=9_500, packets=475, sha256=sha(4), state="new", klass="instruction",
                size=39_900, ptt_pressed_at=stamp(3680), ptt_released_at=stamp(3689.5))
    return OfferedSegment(**{**base, **kw})


def notifications() -> dict:
    return {
        "priority_ready": NotePriorityReady(recording_id="r4", segments=[0]),
        "storage_warn": NoteStorage(level="warn", used_pct=80),
        "storage_no_storage": NoteStorage(level="no_storage", used_pct=0),
        "lost": NoteLost(recording_id="r1", seqs=[7, 8]),
        "gap": NoteGap(start=stamp(5000), end=stamp(5400)),
        "segment_read": NoteSegmentRead(recording_id="r1", seq=0, tag=7, size=38000, offset=1200, length=36800, status="ok"),
        "ack": NoteAck(cmd="confirm", segments=[SegmentRef(recording_id="r1", seqs=[0, 1, 2])]),
        "power_off_ack": NoteAck(cmd="power_off"),  # sent before the recorder powers off, never after (WP-UP1, O7)
        # an offer of three entries (memo, its context, a backlog segment), page 0 and page 1, and an empty one
        "offer": NoteOffer(tag=21, start=0, total=3, segments=[
            offered(),
            offered(recording_id="r1", seq=2, start=stamp(100), length_ms=600_000, packets=30_000, sha256=sha(3), klass="context", context_for="r4", size=2_520_000,
                    ptt_pressed_at=None, ptt_released_at=None, wall_start_ms=1_700_000_100_000),
        ]),
        "offer_page2": NoteOffer(tag=21, start=2, total=3, segments=[
            offered(recording_id="r1", seq=3, start=stamp(700), length_ms=600_000, packets=30_000, sha256=sha(2), klass="normal", size=2_520_000,
                    ptt_pressed_at=None, ptt_released_at=None, ptt_span=PttSpan(start_ms=120_000, end_ms=135_000)),
        ]),
        "offer_empty": NoteOffer(tag=22, start=0, total=0, segments=[]),
    }


def report() -> RelayReport:
    return RelayReport(
        relay_id="phone-1", kind="phone", sent_at_ms=1_700_000_003_700, policy_version=1,
        devices=[
            ReportDevice(device_id="dk2-0001", held=True, rssi=-61, status=statuses()["memo_pending"], capability=capabilities()["dk2"],
                         pending_priority=PendingPriority(instruction=1, context=2, oldest_instruction_at=stamp(3690))),
            ReportDevice(device_id="cv1-0001", held=False, rssi=-88, pending_priority=PendingPriority(instruction=0, context=0)),
        ],
    )


def reply() -> ReportReply:
    return ReportReply(
        policy=default_policy(2),
        order=[OrderEntry(device_id="dk2-0001", version=3, relays=["tray-home", "phone-1"])],
        commands=[DeviceCommand(device_id="dk2-0001", command=CmdConfirm(segments=[SegmentRef(recording_id="r1", seqs=[0, 1])])),
                  DeviceCommand(device_id="dk2-0001", command=CmdAckPriority(recording_ids=["r4"]))],
    )


INVALID = {
    "segment_bad_class": {**json.loads(canonical(segments()["ambient"])), "class": "bulk"},
    "segment_float_length": {**json.loads(canonical(segments()["ambient"])), "length_ms": 1000.5},
    "segment_short_hash": {**json.loads(canonical(segments()["ambient"])), "sha256": "abc"},
    "segment_unknown_field": {**json.loads(canonical(segments()["ambient"])), "colour": "red"},
    "status_negative_pending": {**json.loads(canonical(statuses()["idle"])), "pending": {"instruction": -1, "context": 0}},
    "status_no_pending": {k: v for k, v in json.loads(canonical(statuses()["idle"])).items() if k != "pending"},
    "capability_wrong_classes": {**json.loads(canonical(capabilities()["dk2"])), "priority_classes": 4},
    "capability_no_ptt": {k: v for k, v in json.loads(canonical(capabilities()["dk2"])).items() if k != "ptt"},
    "policy_bad_gesture": {**json.loads(canonical(default_policy())), "ptt": {**json.loads(canonical(default_policy()))["ptt"], "gesture": "double_tap"}},
    "policy_future_version": {**json.loads(canonical(default_policy())), "protocol": 2},
    "command_unknown": {"cmd": "wipe"},
    "command_empty_confirm": {"cmd": "confirm", "segments": []},
    "notification_unknown": {"note": "hello"},
    "command_read_segment_small_chunk": {**json.loads(canonical(commands()["read_segment"])), "chunk": 8},
    "command_read_segment_no_tag": {k: v for k, v in json.loads(canonical(commands()["read_segment"])).items() if k != "tag"},
    "notification_segment_read_bad_status": {**json.loads(canonical(notifications()["segment_read"])), "status": "later"},
    "notification_ack_for_release": {**json.loads(canonical(notifications()["ack"])), "cmd": "release"},
    "command_power_off_unconfirmed": {"cmd": "power_off", "confirmed": False},
    "command_power_off_bare": {"cmd": "power_off"},
    "notification_power_off_ack_with_segments": {**json.loads(canonical(notifications()["ack"])), "cmd": "power_off"},
    "notification_confirm_ack_without_segments": {"cmd": "confirm", "note": "ack"},
    "report_no_pending_priority": {**json.loads(canonical(report())), "devices": [{"device_id": "dk2-0001", "held": True}]},
    "command_offer_bad_reason": {**json.loads(canonical(commands()["offer"])), "reason": "now"},
    "command_offer_no_tag": {k: v for k, v in json.loads(canonical(commands()["offer"])).items() if k != "tag"},
    "notification_offer_three_entries": {**json.loads(canonical(notifications()["offer"])), "segments": [json.loads(canonical(notifications()["offer"]))["segments"][0]] * 3},
    "notification_offer_no_size": {**json.loads(canonical(notifications()["offer"])), "segments": [{k: v for k, v in json.loads(canonical(notifications()["offer"]))["segments"][0].items() if k != "size"}]},
}


def tables() -> dict[str, str]:
    """Flat tables for the firmware tests. Columns are separated by one space; `-` is none."""
    pol = default_policy()

    def row(t, reset, press):
        a = schedule.at(pol, t, reset, press)
        f = lambda v: "-" if v is None else str(v)
        return f"{t} {f(reset)} {f(press)} {a.phase} {a.interval_ms}"

    head = "# since_relay_s since_reset_s since_press_s phase interval_ms (defaults of policy_default.json)"
    normal = [row(t, None, None) for t in (0, 10, 29, 30, 31, 119, 120, 121, 599, 600, 601, 1799, 1800, 1804, 1805, 1859, 1860, 1864, 1865, 5000, 5004, 5005)]
    resets = [row(3630, r, None) for r in (0, 29, 30)] + [row(0, 5, None), row(300, 29, None), row(300, 30, None)]
    prio = [row(3630, None, p) for p in (0, 119, 120, 599, 600, 7199, 7200)] + [row(0, None, 130), row(40, None, 130)]
    return {
        "schedule_default.tsv": "\n".join([head, *normal, *resets, *prio]) + "\n",
        "send_order.tsv": send_order(),
        "transfer_default.tsv": transfer_table(),
        "gatt_uuids.tsv": gatt.table(),
        "advert_layout.tsv": advert_table(),
    }


def advert_table() -> str:
    """The manufacturer data of the advertisement for what a recorder holds (advert.py): the whole 7 byte AD structure, in hex."""
    out = ["# holder memos context backlog pressure rank ad_structure   (holder - is none; pressure 1 is storage at or over the warn level; rank ff is nothing waiting)"]
    cases = [  # holder, memos, context, backlog, pressure
        (None, 0, 0, 0, 0), (None, 0, 0, 0, 1), (0, 0, 0, 0, 0), (None, 1, 0, 0, 0), (None, 1, 2, 5, 1), (3, 1, 0, 0, 0), (1, 0, 2, 0, 0),
        (None, 0, 1, 4, 1), (None, 0, 0, 4, 1), (None, 0, 0, 4, 0), (2, 0, 0, 1, 1),
    ]
    for holder, memos, ctx, backlog, pressure in cases:
        r = advert.rank(memos, ctx, backlog, bool(pressure))
        out.append(f"{'-' if holder is None else holder} {memos} {ctx} {backlog} {pressure} {r:02x} {advert.structure(holder, r).hex()}")
    return "\n".join(out) + "\n"


def transfer_table() -> str:
    """One segment and the reads of it: the frames the device must produce, byte for byte (WP-34c, `transfer.py`)."""
    packets = 24
    data = transfer.deterministic_segment(packets)
    out = [
        "# Segment byte transfer. The segment is r1 seq 0: packet i has 40 + i % 17 payload bytes, byte j is (i * 31 + j) & 255, stored as u16 length, u16 counter, payload.",
        "# A read line is the request and the answer (status, size of the segment, bytes that follow, frames), then its frames in hex, each the whole notification.",
        f"segment packets={packets} size={len(data)} sha256={hashlib.sha256(data).hexdigest()}",
    ]
    reads = [  # (seq, tag, offset, length, chunk)
        (0, 7, 0, transfer.RANGE_MAX, 200),     # the whole segment
        (0, 8, 600, 300, 100),                  # a resume: from where a relay stopped, a range inside the segment
        (0, 9, len(data) - 10, 4096, 64),       # the tail, clamped, with the end of the segment marked
        (0, 10, len(data), 10, 64),             # an offset at the end: one empty frame
        (0, 11, 5, 3, 16),                      # the smallest chunk, a range inside the first packet
        (0, 12, len(data) + 1, 10, 64),         # past the end
        (0, 13, 0, 0, 64),                      # an empty request
        (5, 14, 0, 100, 64),                    # a segment that does not exist
        (0, 15, 0, 100, 4096),                  # a chunk above the cap is lowered to 512
    ]
    for seq, tag, offset, length, chunk in reads:
        status, size, n, frames = (
            transfer.read_range(data, offset, length, chunk, tag) if seq == 0 else transfer.read_range(None, offset, length, chunk, tag)
        )
        out.append(f"read seq={seq} tag={tag} offset={offset} length={length} chunk={chunk} status={status} size={size} bytes={n} frames={len(frames)}")
        out += [f"frame {f.hex()}" for f in frames]
    return "\n".join(out) + "\n"


def send_order() -> str:
    """Segments in the order they were written, then the order the device offers them under each upload policy (from the simulator)."""
    from texzel_proto.sim import SimDevice, ptt

    out = ["# name class start_s state   (the segments, in the order written)"]
    lines = []
    dev = SimDevice(segment_s=60)
    dev.policy = dev.policy.model_copy(update={"upload": dev.policy.upload.model_copy(update={"mode": "charging"})})
    dev.speak(60)  # a
    dev.speak(60)  # b
    dev.speak(60)  # c
    ptt(dev, 6)  # a memo; the segments above end inside its context window and become context
    dev.speak(60)  # d, written after the memo, stays normal
    dev._seal_ambient()
    names = {}
    for i, s in enumerate(dev.segments):
        names[s.key] = f"s{i}"
        lines.append(f"s{i} {s.rec.klass} {s.rec.start.mono_ms // 1000} {s.rec.state}")
    out += lines
    for mode, reason, charging in (("charging", "connect", False), ("charging", "connect", True), ("manual", "connect", False), ("manual", "manual", False), ("immediate", "connect", False)):
        dev.policy = dev.policy.model_copy(update={"upload": dev.policy.upload.model_copy(update={"mode": mode})})
        dev.charging = charging
        dev.last_pull_ms = None
        order = " ".join(names[(r.recording_id, r.seq)] for r in dev.pull(reason))
        out.append(f"expect {mode} {reason} charging={int(charging)}: {order}")
    return "\n".join(out) + "\n"


def build() -> dict[str, str]:
    files: dict[str, str] = {}
    for k, v in capabilities().items():
        files[f"capability_{k}.json"] = canonical(v)
    for k, v in statuses().items():
        files[f"status_{k}.json"] = canonical(v)
    for k, v in segments().items():
        files[f"segment_{k}.json"] = canonical(v)
    files["policy_default.json"] = canonical(default_policy())
    for k, v in commands().items():
        files[f"command_{k}.json"] = canonical(v)
    for k, v in notifications().items():
        files[f"notification_{k}.json"] = canonical(v)
    files["report_phone.json"] = canonical(report())
    files["reply_default.json"] = canonical(reply())
    for k, v in INVALID.items():
        files[f"invalid/{k}.json"] = canonical(v)
    files.update(voice_ask())
    files.update(tables())
    return {k: (v if k.endswith(".tsv") else v + "\n") for k, v in files.items()}


def main(argv: list[str]) -> int:
    check = "--check" in argv
    bad = []
    for name, text in build().items():
        path = DIR / name
        if check:
            if not path.exists() or path.read_text() != text:
                bad.append(name)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    if bad:
        print("out of date:", ", ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
