"""The relay rules as the tray follows them, against the simulated wearable and a fake server."""

from __future__ import annotations

import hashlib

from texzel_tray.oggopus import encode
from texzel_tray.protocol import segment_packets
from tests.conftest import Rig, run


def _bytes_of(rig: Rig, rec_id: str, seq: int) -> bytes:
    s = rig.dev.segment(rec_id, seq)
    return s.data


def test_a_recording_is_read_whole_sent_complete_and_only_then_confirmed(rig):
    """Connect, offer, read every segment byte for byte, the server holds the recording complete before `confirm` is sent."""

    async def go():
        rig.dev.speak(120)  # two sealed segments of 60 s
        await rig.settle(1)
        rec = rig.server.recordings["dk2-1-r1-0"]
        assert rec.closed and sorted(rec.pieces) == [0, 1]
        # the pieces are the segments' own Opus packets, unchanged
        for n in (0, 1):
            stored = rig.dev.segment("r1", n).data
            assert rec.pieces[n] == encode(segment_packets(stored))
        assert rec.close_body["capture_mode"] == "continuous" and "class" not in rec.close_body
        assert rec.headers[0]["x-device"] == "dk2-1" and rec.headers[0]["x-relay"] == "tr-0001"
        # confirmation only after the server held it complete: the segments were `sent`, then `confirmed` by the next pass
        await rig.settle(2)
        assert [s.rec.state for s in rig.dev.segments] == ["confirmed", "confirmed"]
        assert rig.store.to_confirm == {}

    run(go())


def test_a_segment_the_server_does_not_hold_is_never_confirmed(rig):
    async def go():
        rig.dev.speak(60)
        rig.server.fail_close = 99  # the server cannot close: nothing is complete
        await rig.settle(3)
        assert [s.rec.state for s in rig.dev.segments] == ["sent"]  # read and marked sent, but not confirmed
        assert rig.store.to_confirm == {}

    run(go())


def test_bytes_that_do_not_hash_to_the_index_entry_are_never_sent_or_marked(rig):
    """A hash that does not match sends nothing and marks nothing sent: the recorder keeps the audio and offers it again."""

    async def go():
        rig.dev.speak(60)
        rig.layer.devices[rig.id][1].fill()
        s = rig.dev.segment("r1", 0)
        s.data = s.data[:-1] + bytes([s.data[-1] ^ 0xFF])  # the stored bytes no longer match the sha256 the recorder offered
        await rig.settle(3)
        assert rig.server.recordings == {} and s.rec.state == "new"

    run(go())


# ---------------------------------------------------------------- handover rules


def test_a_better_ranked_relay_takes_a_recorder_only_after_10_s_at_minus_75(rig):
    async def go():
        rig.store.orders["dk2-1"] = {"version": 1, "relays": ["tr-0001", "ph-1"]}
        rig.dev.held_by = "ph-1"
        rig.dev.relays = ["tr-0001", "ph-1"]
        # a weak signal never takes it
        for _ in range(15):
            await rig.step(1, rssi=-80)
        assert rig.dev.held_by == "ph-1"
        # a strong signal for 9 s does not; for 10 s it does
        for _ in range(9):
            await rig.step(1, rssi=-70)
        assert rig.dev.held_by == "ph-1"
        await rig.step(1, rssi=-70)
        await rig.step(1, rssi=-70)
        assert rig.dev.held_by == "tr-0001"

    run(go())


def test_a_break_in_the_signal_starts_the_count_again(rig):
    async def go():
        rig.store.orders["dk2-1"] = {"version": 1, "relays": ["tr-0001", "ph-1"]}
        rig.dev.held_by = "ph-1"
        rig.dev.relays = ["tr-0001", "ph-1"]
        for _ in range(8):
            await rig.step(1, rssi=-70)
        await rig.step(1, rssi=-80)  # a dip
        for _ in range(8):
            await rig.step(1, rssi=-70)
        assert rig.dev.held_by == "ph-1"
        for _ in range(3):
            await rig.step(1, rssi=-70)
        assert rig.dev.held_by == "tr-0001"

    run(go())


def test_a_lower_ranked_relay_never_takes_a_held_recorder(rig):
    async def go():
        rig.store.orders["dk2-1"] = {"version": 1, "relays": ["ph-1", "tr-0001"]}
        rig.dev.held_by = "ph-1"
        rig.dev.relays = ["ph-1", "tr-0001"]
        for _ in range(60):
            await rig.step(1, rssi=-40)
        assert rig.dev.held_by == "ph-1"

    run(go())


def test_a_relay_that_lost_a_recorder_waits_30_s_before_it_reclaims_it(rig):
    async def go():
        rig.store.policy = {"upload": {"mode": "immediate", "burst_minutes": 30}}
        await rig.settle(2)
        assert rig.dev.held_by == "tr-0001"
        # the recorder walks out of range: the link drops
        rig.layer.links["dk2-1"].drop()
        await rig.step(1, rssi=None)
        assert rig.dev.held_by == "tr-0001"  # the device model does not know the link died; the relay does
        rig.dev.disconnect()
        for _ in range(28):
            await rig.step(1)
            assert "dk2-1" not in rig.layer.links
        for _ in range(4):
            await rig.step(1)
        assert "dk2-1" in rig.layer.links

    run(go())


def test_at_the_edge_of_range_there_are_at_most_two_handovers_in_five_minutes(rig):
    """The tray's side of handover when the signal flaps around -75 dBm for 5 minutes."""

    async def go():
        rig.store.orders["dk2-1"] = {"version": 1, "relays": ["tr-0001", "ph-1"]}
        rig.dev.relays = ["tr-0001", "ph-1"]
        rig.dev.held_by = "ph-1"
        takes = 0
        holder = "ph-1"
        for i in range(300):
            rssi = -70 if (i // 4) % 2 == 0 else -80  # 4 s good, 4 s bad: never 10 s steady
            await rig.step(1, rssi=rssi)
            if rig.dev.held_by != holder:
                takes += 1
                holder = rig.dev.held_by
        assert takes <= 2

    run(go())


# ---------------------------------------------------------------- memos


def _memo(rig: Rig, length_s: float = 4.0):
    rig.dev.press()
    rig.dev.advance(0.5)
    rig.dev.speak(length_s)
    rig.dev.press()
    rig.layer.devices[rig.id][1].flush()  # on an open link the recorder notifies `priority_ready` at once


def test_a_memo_is_forwarded_at_once_under_every_upload_policy(rig):
    async def go():
        rig.store.policy = {"upload": {"mode": "manual", "burst_minutes": 30}}
        rig.dev.speak(60)  # an ambient backlog the policy keeps back
        _memo(rig)
        rig.layer.sight("dk2-1", -60)  # the fast cadence of a waiting memo
        await rig.settle(2)
        memo = next(r for k, r in rig.server.recordings.items() if r.close_body.get("class") == "instruction")
        assert memo.closed and memo.close_body["capture_mode"] == "manual"
        # the backlog was not pulled
        assert not any(r.close_body.get("class") is None for r in rig.server.recordings.values())

    run(go())


def test_a_handover_waits_until_the_memo_and_its_context_are_delivered(rig):
    async def go():
        rig.store.policy = {"upload": {"mode": "immediate", "burst_minutes": 30}}
        await rig.settle(2)
        assert "dk2-1" in rig.layer.links
        rig.server.fail_close = 2  # the memo cannot be completed yet
        rig.dev.speak(30)
        _memo(rig)
        rig.server.reply = {"commands": [{"device_id": "dk2-1", "command": {"cmd": "handover", "relay_id": "ph-1"}}]}
        await rig.engine.report()
        assert rig.engine._devs["dk2-1"].deferred is not None  # held back
        assert rig.dev.held_by == "tr-0001"
        await rig.settle(10)
        # the memo got through, then the handover was carried out
        assert any(r.close_body.get("class") == "instruction" and r.closed for r in rig.server.recordings.values())
        assert rig.dev.held_by == "ph-1"

    run(go())


def test_a_handover_without_a_memo_pending_is_carried_out_at_once(rig):
    async def go():
        rig.store.policy = {"upload": {"mode": "immediate", "burst_minutes": 30}}
        await rig.settle(2)
        rig.server.reply = {"commands": [{"device_id": "dk2-1", "command": {"cmd": "handover", "relay_id": "ph-1"}}]}
        await rig.engine.report()
        assert rig.dev.held_by == "ph-1" and "dk2-1" not in rig.layer.links

    run(go())


def test_a_command_for_a_recorder_that_is_gone_is_dropped(rig):
    async def go():
        rig.server.reply = {"commands": [{"device_id": "dk2-1", "command": {"cmd": "release"}}]}
        await rig.engine.report()  # never connected
        assert rig.dev.held_by is None

    run(go())


# ---------------------------------------------------------------- the server being away


def test_with_the_server_off_recorders_are_still_taken_and_handed_over(rig):
    async def go():
        rig.server.down = True
        rig.store.orders["dk2-1"] = {"version": 1, "relays": ["tr-0001", "ph-1"]}
        rig.dev.relays = ["tr-0001", "ph-1"]
        rig.dev.held_by = "ph-1"
        for _ in range(12):
            await rig.step(1, rssi=-60)
        assert rig.dev.held_by == "tr-0001"
        assert not rig.engine.server_reachable
        rig.dev.speak(60)
        await rig.settle(3)
        assert rig.server.recordings == {}
        # the server returns: the unfinished upload and a report go through
        rig.server.down = False
        rig.engine._dirty = True
        await rig.settle(10)
        assert rig.engine.server_reachable
        assert rig.server.reports and any(rec.closed for rec in rig.server.recordings.values())

    run(go())


def test_the_relay_order_in_a_reply_is_written_to_the_recorder_it_holds(rig):
    async def go():
        rig.store.policy = {"upload": {"mode": "immediate", "burst_minutes": 30}}
        await rig.settle(2)
        rig.server.reply = {"order": [{"device_id": "dk2-1", "version": 4, "relays": ["ph-1", "tr-0001"]}]}
        await rig.engine.report()
        assert rig.dev.relays == ["ph-1", "tr-0001"] and rig.dev.order_version == 4
        assert rig.store.orders["dk2-1"]["version"] == 4

    run(go())


# ---------------------------------------------------------------- stock firmware


def test_a_stock_recorder_is_held_and_let_go_within_30_s_of_another_relay_holding_it(store, server):
    async def go():
        rig = Rig(store, server)
        rig.layer.add_stock("stock-1")
        store.paired["stock-1"], store.addresses["stock-1"] = "Omi 1", "stock-1"
        rig.engine._listen()
        rig.layer.sight("stock-1", -60)
        await rig.engine.tick()
        assert rig.layer.stock_connected("stock-1")
        await rig.engine.report()
        entry = next(d for d in server.reports[-1]["devices"] if d["device_id"] == "stock-1")
        assert entry["held"] is True and entry["capability"]["board"] == "stock"
        # the phone app reports that it holds it
        server.device_rows = [{"id": "stock-1", "held_by": {"id": "ph-1", "name": "Pixel"}}]
        for i in range(30):
            rig.clock.advance(1)
            await rig.engine.tick()
            if not rig.layer.stock_connected("stock-1"):
                break
        assert not rig.layer.stock_connected("stock-1") and i < 30

    run(go())


def test_a_stock_recorder_the_server_shows_as_free_stays_held(store, server):
    async def go():
        rig = Rig(store, server)
        rig.layer.add_stock("stock-1")
        store.paired["stock-1"], store.addresses["stock-1"] = "Omi 1", "stock-1"
        rig.engine._listen()
        rig.layer.sight("stock-1", -60)
        await rig.engine.tick()
        server.device_rows = [{"id": "stock-1", "held_by": {"id": "tr-0001", "name": "Desk"}}]
        for _ in range(40):
            rig.clock.advance(1)
            await rig.engine.tick()
        assert rig.layer.stock_connected("stock-1")

    run(go())


# ---------------------------------------------------------------- the rest


def test_a_403_to_a_report_stops_everything(rig):
    async def go():
        rig.server.revoked = True
        await rig.step(1)
        assert "removed from the server" in rig.engine.revoked
        rig.server.revoked = False
        n = len(rig.server.reports)
        await rig.settle(5)
        assert len(rig.server.reports) == n and "dk2-1" not in rig.layer.links

    run(go())


def test_a_firmware_update_that_fails_the_gate_is_refused_in_words_once(rig):
    """The tray takes firmware updates now (tests/test_firmware_relay.py). One that the server sends with no signed manifest is refused, and said so once."""

    async def go():
        rig.store.policy = {"upload": {"mode": "immediate", "burst_minutes": 30}}
        await rig.settle(2)
        image = b"x" * 10
        rig.server.firmware_images["/x"] = image
        rig.server.firmware_updates = [{"device_id": "dk2-1", "image_id": 7, "state": "assigned", "url": "/x", "size": len(image), "sha256": hashlib.sha256(image).hexdigest()}]
        await rig.engine.report()
        await rig.engine.wait_firmware()
        post = rig.server.firmware_posts[-1]
        assert post["state"] == "failed" and post["error"] == "The server sent no signed release manifest"
        n = len(rig.server.firmware_posts)
        await rig.engine.report()
        await rig.engine.wait_firmware()
        assert len(rig.server.firmware_posts) == n  # once

    run(go())


def test_connect_here_makes_the_tray_the_best_ranked_relay(rig):
    async def go():
        rig.store.orders["dk2-1"] = {"version": 1, "relays": ["ph-1", "tr-0001"]}
        rig.layer.sight("dk2-1", -60)
        await rig.engine.tick()
        await rig.engine.connect_here("dk2-1")
        assert rig.server.orders["dk2-1"]["relays"] == ["tr-0001", "ph-1"]
        assert rig.dev.held_by == "tr-0001" and rig.dev.relays == ["tr-0001", "ph-1"]

    run(go())


def test_a_recorder_on_firmware_without_offer_is_served_from_its_notified_records(store, server):
    async def go():
        rig = Rig(store, server)
        rig.layer.legacy.add("dk2-1")
        rig.dev.speak(60)
        store.policy = {"upload": {"mode": "immediate", "burst_minutes": 30}}
        await rig.settle(3)
        assert rig.server.recordings["dk2-1-r1-0"].closed

    run(go())


def test_the_server_is_never_given_a_token_in_a_url_or_a_report(rig):
    async def go():
        await rig.settle(2)
        for body in rig.server.reports:
            assert "mt_test" not in str(body)
        assert all("mt_test" not in path for _, path in rig.server.calls)

    run(go())

