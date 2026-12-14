"""Recording rules in the tray: the rules in a reply are kept (and survive a restart and a server that is away), the version goes out
with the recordings it started, and Save battery syncs that recorder in bursts while the others stream."""

from __future__ import annotations

from texzel_tray.store import Store
from tests.conftest import Rig, run

LIVE = {"upload": {"mode": "immediate", "burst_minutes": 30}}


def rules(version: int = 3, silence: int = 300) -> dict:
    return {"version": version, "mode": "auto", "silence_s": silence, "min_speech_s": 3, "max_min": None, "phone_vad": True, "threshold": 0.5, "priority_max_min": 120}


def test_the_rules_in_a_reply_are_kept_and_the_version_is_reported_next_time(rig: Rig):
    async def go():
        rig.store.policy = LIVE
        await rig.settle(2)
        rig.server.reply = {"policy": {**LIVE, "version": 3}, "rules": rules()}
        await rig.step(61)
        assert rig.store.rules == rules() and rig.store.policy_version == 3
        await rig.step(61)
        assert rig.server.reports[-1]["policy_version"] == 3

    run(go())


def test_the_copy_survives_a_restart_and_a_server_that_is_away(rig: Rig):
    async def go():
        rig.store.policy = LIVE
        await rig.settle(2)
        rig.server.reply = {"rules": rules(4), "save_battery": []}
        await rig.step(61)
        rig.server.down = True
        await rig.step(61)
        await rig.step(61)
        assert rig.store.rules["version"] == 4
        again = Store(rig.store.home)
        assert again.rules == rules(4) and again.save_battery == []

    run(go())


def test_the_recording_is_sent_with_the_version_it_started_under(rig: Rig):
    async def go():
        rig.store.policy = LIVE
        rig.store.rules = rules(3)
        rig.dev.speak(60)
        await rig.settle(3)
        rec = rig.server.recordings["dk2-1-r1-0"]
        assert rec.closed and {h["x-rules-version"] for h in rec.headers.values()} == {"3"}
        rig.store.rules = rules(4)  # a later version does not move a recording that exists
        assert rec.headers[0]["x-rules-version"] == "3"

    run(go())


def test_a_recording_with_no_rules_held_sends_no_version(rig: Rig):
    async def go():
        rig.store.policy = LIVE
        rig.dev.speak(60)
        await rig.settle(3)
        assert "x-rules-version" not in rig.server.recordings["dk2-1-r1-0"].headers[0]

    run(go())


def test_save_battery_syncs_that_recorder_in_bursts_and_turning_it_off_puts_it_back(rig: Rig):
    async def go():
        rig.store.policy = LIVE
        await rig.settle(2)
        assert "dk2-1" in rig.layer.links  # live: the link stays
        rig.server.reply = {"save_battery": ["dk2-1"]}
        await rig.step(61)
        assert rig.store.save_battery == ["dk2-1"]
        await rig.step(125, rssi=None)  # the burst that began at the connect is over
        await rig.step(1)
        assert "dk2-1" not in rig.layer.links, "its burst is over and it is let go"
        rig.dev.speak(60)
        await rig.step(600)
        await rig.step(1)
        assert "dk2-1" not in rig.layer.links and rig.dev.segments[-1].rec.state == "new", "not due for another 20 minutes"
        rig.server.reply = {"save_battery": []}
        await rig.step(600)
        await rig.settle(4)
        assert rig.store.save_battery == [] and rig.engine._mode_of("dk2-1") == "immediate"
        await rig.step(300)
        await rig.step(1)
        assert "dk2-1" in rig.layer.links, "live again: the link is kept, no burst ends it"

    run(go())


def test_a_reply_without_the_list_leaves_the_last_one(rig: Rig):
    async def go():
        rig.store.policy = LIVE
        await rig.settle(2)
        rig.server.reply = {"save_battery": ["dk2-1"]}
        await rig.step(61)
        rig.server.reply = {}
        await rig.step(61)
        assert rig.store.save_battery == ["dk2-1"]

    run(go())
