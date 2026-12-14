"""Drive a simulated wearable from JSON lines: `python -m texzel_proto.sim script.jsonl` (or `-` for standard input).

Each line is one step and prints one JSON result line. Steps:

    {"do": "advance", "s": 90}                  move the fake clock
    {"do": "speak", "s": 30}                    speech the detector keeps
    {"do": "ptt", "speak_s": 8}                 the memo gesture: press, speak, press (hold gesture: press, speak, release)
    {"do": "press"} / {"do": "release"}         raw button edges
    {"do": "connect", "relay": "phone-1"}       a relay connects; the result is the capability record and status
    {"do": "pull", "reason": "connect"}         what the device offers, in send order
    {"do": "cmd", "command": {...}}             a protocol command (confirm, mark_sent, ack_priority, set_policy, set_time, ...)
    {"do": "charge", "on": true}
    {"do": "adv"} / {"do": "status"} / {"do": "notes"}"""

from __future__ import annotations

import json
import sys

from pydantic import TypeAdapter

from texzel_proto import canonical
from texzel_proto.models import Command

from .device import SimDevice

_COMMAND = TypeAdapter(Command)


def ptt(dev: SimDevice, speak_s: float = 8.0, lead_s: float = 0.6, tail_s: float = 0.5) -> None:
    """The memo gesture as the owner does it: press, speak, press (or hold, then let go)."""
    dev.press()
    dev.advance(lead_s)  # past the 400 ms tap window, so a second tap is the stop and not a double tap
    dev.speak(speak_s)
    dev.advance(tail_s)
    dev.release() if dev.policy.ptt.gesture == "hold" else dev.press()


def step(dev: SimDevice, s: dict) -> dict:
    do = s["do"]
    if do == "advance":
        dev.advance(s["s"])
    elif do == "speak":
        dev.speak(s["s"])
    elif do == "ptt":
        ptt(dev, s.get("speak_s", 8.0))
    elif do == "press":
        dev.press()
    elif do == "release":
        dev.release()
    elif do == "charge":
        dev.set_charging(s["on"])
    elif do == "connect":
        cap, status = dev.connect(s["relay"])
        return {"capability": json.loads(canonical(cap)), "status": json.loads(canonical(status))}
    elif do == "disconnect":
        dev.disconnect()
    elif do == "pull":
        return {"segments": [json.loads(canonical(r)) for r in dev.pull(s.get("reason", "connect"))]}
    elif do == "cmd":
        return dev.apply(_COMMAND.validate_json(json.dumps(s["command"])))
    elif do == "adv":
        a = dev.adv()
        return {"phase": a.phase, "interval_ms": a.interval_ms}
    elif do == "status":
        return json.loads(canonical(dev.status()))
    elif do == "notes":
        return {"notes": [json.loads(canonical(n)) for n in dev.take_notes()]}
    else:
        raise ValueError(f"unknown step {do!r}")
    return {"ok": True, "feedback": dev.feedback[-3:]}


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    dev = SimDevice()
    src = sys.stdin if argv[0] == "-" else open(argv[0])
    for line in src:
        line = line.strip()
        if line and not line.startswith("#"):
            print(json.dumps(step(dev, json.loads(line)), sort_keys=True))
    return 0
