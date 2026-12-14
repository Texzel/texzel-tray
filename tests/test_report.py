"""The report lists every held recorder with its rssi and every seen recorder with its rssi, sends the capability once per connect, and matches the
report schema of texzel-proto (its pydantic model is the source of truth)."""

from __future__ import annotations

from texzel_proto import models as m

from tests.conftest import Rig, run
from tests.support.fakeserver import FakeServer


def _check(body: dict) -> m.RelayReport:
    return m.validate("report", body)


def test_a_held_recorder_reports_its_signal_status_and_capability_once(rig):
    async def go():
        rig.store.policy = {"upload": {"mode": "immediate", "burst_minutes": 30}}
        rig.dev.speak(60)
        await rig.settle(2, rssi=-58)
        await rig.engine.report()
        await rig.engine.report()
        reports = rig.server.reports
        for body in reports:
            _check(body)
        held = [next(d for d in r["devices"] if d["device_id"] == "dk2-1") for r in reports if r["devices"]]
        assert all(d["held"] and d["rssi"] == -58 and d["status"]["device_id"] == "dk2-1" for d in held)
        assert sum("capability" in d for d in held) == 1  # the first report after the connect only
        assert reports[-1]["kind"] == "tray" and reports[-1]["relay_id"] == "tr-0001"
        assert rig.server.report_headers[-1]["x-relay-form"] == "laptop" and rig.server.report_headers[-1]["x-relay-platform"] == "Linux 7"

    run(go())


def test_a_reconnect_sends_the_capability_again(rig):
    async def go():
        rig.store.policy = {"upload": {"mode": "immediate", "burst_minutes": 30}}
        await rig.settle(2)
        await rig.engine.report()
        rig.layer.links["dk2-1"].drop()
        rig.dev.disconnect()
        await rig.settle(40)
        await rig.engine.report()
        held = [d for r in rig.server.reports for d in r["devices"] if d["device_id"] == "dk2-1" and d["held"]]
        assert sum("capability" in d for d in held) == 2  # once for each connect

    run(go())


def test_a_recorder_only_seen_reports_its_signal_and_is_not_held(store, server: FakeServer):
    async def go():
        rig = Rig(store, server)
        rig.store.policy = {"upload": {"mode": "manual", "burst_minutes": 30}}
        rig.dev.held_by = "ph-1"  # held by the phone: this tray only hears it
        rig.dev.relays = ["ph-1", "tr-0001"]
        rig.store.orders["dk2-1"] = {"version": 1, "relays": ["ph-1", "tr-0001"]}
        await rig.step(1, rssi=-66)
        await rig.engine.report()
        e = next(d for d in server.reports[-1]["devices"] if d["device_id"] == "dk2-1")
        assert e == {"device_id": "dk2-1", "held": False, "rssi": -66, "pending_priority": {"context": 0, "instruction": 0, "oldest_instruction_at": None}} or (
            e["held"] is False and e["rssi"] == -66 and "status" not in e)
        _check(server.reports[-1])

    run(go())


def test_a_recorder_that_is_out_of_range_is_not_listed(rig):
    async def go():
        rig.layer.sight("dk2-1", -60)
        await rig.engine.tick()
        rig.clock.advance(120)
        await rig.engine.tick()
        await rig.engine.report()
        assert rig.server.reports[-1]["devices"] == []

    run(go())


def test_the_reply_policy_is_kept_and_its_version_reported_next(rig):
    async def go():
        policy = m.default_policy(7).model_dump(mode="json", by_alias=True)
        rig.server.reply = {"policy": policy}
        await rig.engine.report()
        assert rig.store.policy_version == 7
        await rig.engine.report()
        assert rig.server.reports[-1]["policy_version"] == 7

    run(go())
