"""Write the capture fixtures and schemas: `python -m texzel_proto.capture_fixtures` (add `--check` to only compare).

Fixtures go to `fixtures/capture/` and schemas to `schemas/capture_<kind>.json`. The tray and the phone app copy `fixtures/capture/` and test their own
messages against it, the same way the firmware copies the wearable fixtures. `fixtures/capture/invalid/` holds messages that must be refused; the
first word of the name is the message kind."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .capture import KINDS, json_schema, validate
from .models import canonical

HERE = Path(__file__).parent
DIR = HERE / "fixtures" / "capture"
SCHEMAS = HERE / "schemas"

TRACKS = [
    dict(track_id="t1", recording_id="mtg1-t1", input_id="mic:default", kind="mic", role="you", label="Built-in microphone"),
    dict(track_id="t2", recording_id="mtg1-t2", input_id="system", kind="system", role="others", label="Computer sound"),
]


def good() -> dict[str, dict]:
    return {
        "capture_inputs_tray": dict(relay_id="tray-1", source="tray", inputs=[
            dict(id="mic:default", kind="mic", label="Built-in microphone", channels=1, present=True, note=""),
            dict(id="mic:usb-1", kind="mic", label="USB headset", channels=1, present=True, note=""),
            dict(id="system", kind="system", label="Computer sound", channels=2, present=True, note="")]),
        "capture_inputs_phone": dict(relay_id="phone-1", source="phone", inputs=[
            dict(id="mic:default", kind="mic", label="Phone microphone", channels=1, present=True, note=""),
            dict(id="system", kind="system", label="Media only", channels=2, present=True, note="Android asks you each time. It does not record call audio."),
            dict(id="system:call", kind="system", label="Call audio", channels=1, present=False, note="Needs Shizuku. Start Shizuku first.")]),
        "capture_inputs_browser": dict(relay_id="browser-1", source="browser", inputs=[
            dict(id="mic:default", kind="mic", label="Microphone", channels=1, present=True, note=""),
            dict(id="tab", kind="tab", label="Sound of a tab", channels=2, present=True, note="")]),
        "capture_command_start": dict(command_id="c1", action="start", meeting_id="mtg1", source_id="mtg1-s1", issued_at_ms=1_700_000_000_000, tracks=TRACKS,
                                      consent_text="Tell everyone that this meeting is recorded.", max_s=14400, rules_version=1),
        "capture_command_stop": dict(command_id="c2", action="stop", meeting_id="mtg1", source_id="mtg1-s1", issued_at_ms=1_700_000_600_000),
        "capture_command_status": dict(command_id="c3", action="status", meeting_id="mtg1", source_id="mtg1-s1", issued_at_ms=1_700_000_030_000),
        "capture_state_capturing": dict(meeting_id="mtg1", source_id="mtg1-s1", state="capturing", at_ms=1_700_000_005_000, tracks=[
            dict(track_id="t1", state="capturing", level_db=-31, pieces=1), dict(track_id="t2", state="capturing", level_db=-44, pieces=1)]),
        "capture_state_fallback": dict(meeting_id="mtg1", source_id="mtg1-s1", state="capturing", at_ms=1_700_000_005_000, tracks=[
            dict(track_id="t1", state="capturing", level_db=-31, pieces=1),
            dict(track_id="t2", state="capturing", level_db=-50, pieces=1, fell_back_to="mic:default",
                 note="Android does not let apps record call audio. Using the microphone.")],
            note="One input is not available."),
        "capture_state_refused": dict(meeting_id="mtg1", source_id="mtg1-s1", state="refused", at_ms=1_700_000_002_000, tracks=[
            dict(track_id="t1", state="refused", note="The person at the device said no.")]),
        "capture_hint_zoom": dict(relay_id="tray-1", app="zoom", since_ms=1_700_000_000_000),
    }


def bad() -> dict[str, dict]:
    start = good()["capture_command_start"]
    return {
        "capture_inputs_stereo_track": dict(relay_id="tray-1", source="tray", inputs=[dict(id="system", kind="system", label="x", channels=6, present=True)]),
        "capture_inputs_unknown_kind": dict(relay_id="tray-1", source="tray", inputs=[dict(id="x", kind="speaker", label="x", channels=1, present=True)]),
        "capture_command_unknown_action": {**start, "action": "pause"},
        "capture_command_bad_recording_id": {**start, "tracks": [{**TRACKS[0], "recording_id": "a b/c"}]},
        "capture_command_extra_field": {**start, "wanted": "everything"},
        "capture_state_float_level": dict(meeting_id="mtg1", source_id="s", state="capturing", at_ms=1, tracks=[dict(track_id="t1", state="capturing", level_db=-31.5)]),
        "capture_state_unknown_state": dict(meeting_id="mtg1", source_id="s", state="paused", at_ms=1, tracks=[]),
        "capture_hint_negative_time": dict(relay_id="tray-1", app="zoom", since_ms=-1),
    }


def kind_of(name: str) -> str:
    return "_".join(name.split("_")[:2])


def main(argv: list[str]) -> int:
    check = "--check" in argv
    files: dict[Path, str] = {}
    for name, data in good().items():
        files[DIR / f"{name}.json"] = canonical(validate(kind_of(name), data)) + "\n"
    for name, data in bad().items():
        files[DIR / "invalid" / f"{name}.json"] = canonical(data) + "\n"
    for kind in KINDS:
        files[SCHEMAS / f"{kind}.json"] = json.dumps(json_schema(kind), indent=2, sort_keys=True) + "\n"
    stale = [p for p, text in files.items() if not p.exists() or p.read_text() != text]
    if check:
        if stale:
            print("out of date:", ", ".join(p.name for p in stale))
        return 1 if stale else 0
    for p in stale:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(files[p])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
