"""The tray's codecs against the shared fixtures of texzel-proto (the same files the firmware and the phone app test against), and its Ogg writer against an
independent reader."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import texzel_proto
from texzel_proto.sim import Clock, SimDevice, capability

from texzel_tray import oggopus
from texzel_tray.ble import BleLink, Inbox
from texzel_tray.protocol import (
    COMMAND, DATA, EVENT, SERVICE, Commands, Reassembler, SegmentReader, canonical, chunk_message, decode_frame, parse_advert, ref, segment_packets,
)
from tests.conftest import run
from tests.support.refopus import read_ogg_opus

FIX = Path(texzel_proto.__file__).parent / "fixtures"


def fixture(name: str) -> dict:
    return json.loads((FIX / name).read_text())


@pytest.mark.parametrize("name", sorted(p.name for p in FIX.glob("*.json")))
def test_every_fixture_is_its_own_canonical_text(name):
    text = (FIX / name).read_text().strip()
    assert canonical(json.loads(text)) == text


def test_the_commands_the_tray_writes_are_the_fixtures_byte_for_byte():
    assert canonical(Commands.set_time(**{"wall_ms": fixture("command_set_time.json")["wall_ms"]})) == (FIX / "command_set_time.json").read_text().strip()
    o = fixture("command_offer.json")
    assert canonical(Commands.offer(o["reason"], o["start"], o["tag"])) == (FIX / "command_offer.json").read_text().strip()
    r = fixture("command_read_segment.json")
    assert canonical(Commands.read_segment(r["recording_id"], r["seq"], r["offset"], r["length"], r["chunk"], r["tag"])) == (FIX / "command_read_segment.json").read_text().strip()
    s = fixture("command_set_order.json")
    assert canonical(Commands.set_order(s["relays"], s["version"])) == (FIX / "command_set_order.json").read_text().strip()
    a = fixture("command_ack_priority.json")
    assert canonical(Commands.ack_priority(a["recording_ids"])) == (FIX / "command_ack_priority.json").read_text().strip()
    for kind, build in (("mark_sent", Commands.mark_sent), ("confirm", Commands.confirm)):
        c = fixture(f"command_{kind}.json")
        assert canonical(build([ref(x["recording_id"], x["seqs"]) for x in c["segments"]])) == (FIX / f"command_{kind}.json").read_text().strip()


def test_the_gatt_identifiers_are_the_servers():
    rows = {r.split()[0]: r.split()[2] for r in (FIX / "gatt_uuids.tsv").read_text().splitlines() if not r.startswith("#")}
    assert rows == {"service": SERVICE, "command": COMMAND, "event": EVENT, "data": DATA}


def test_the_tray_reads_the_advertisement_of_the_simulated_wearable():
    dev = SimDevice(capability(device_id="dk-sim-0001"), Clock(), segment_s=60)
    assert parse_advert(dev.adv_payload()) is not None


def test_the_advertisement_table_reads_back_to_its_holder_and_rank():
    for line in (FIX / "advert_layout.tsv").read_text().splitlines():
        if line.startswith("#"):
            continue
        holder, _memos, _ctx, _backlog, _pressure, rank, ad = line.split()
        payload = bytes.fromhex(ad)[4:]
        assert parse_advert(payload) == (None if holder == "-" else int(holder), int(rank, 16))
    assert parse_advert(None) is None and parse_advert(b"\x02\x00\x00") is None and parse_advert(b"\x01\x00") is None


def test_messages_are_chunked_with_a_flag_byte_and_rejoined():
    text = canonical({"cmd": "set_policy", "policy": {"a": "é" * 400}})
    for size in (19, 244, 509):
        pieces = chunk_message(text, size)
        assert all(p[0] == 0 for p in pieces[:-1]) and pieces[-1][0] == 1 and all(len(p) <= size + 1 for p in pieces)
        join = Reassembler()
        out = [join.add(p) for p in pieces]
        assert out[:-1] == [None] * (len(pieces) - 1) and out[-1] == text


def _transfer_table():
    segment = None
    reads = []
    for line in (FIX / "transfer_default.tsv").read_text().splitlines():
        if line.startswith("segment"):
            segment = dict(kv.split("=") for kv in line.split()[1:])
        elif line.startswith("read"):
            reads.append(({k: v for k, v in (kv.split("=") for kv in line.split()[1:])}, []))
        elif line.startswith("frame") and reads:
            reads[-1][1].append(bytes.fromhex(line.split()[1]))
    return segment, reads


def test_the_shared_transfer_frames_rebuild_the_segment_and_its_hash():
    segment, reads = _transfer_table()
    head, frames = reads[0]
    reader = SegmentReader(segment["sha256"])
    reader.begin(int(head["tag"]), int(head["size"]))
    assert all(reader.accept(f) for f in frames)
    assert reader.done and reader.verified() and len(reader.data) == int(segment["size"])
    assert len(segment_packets(bytes(reader.data))) == int(segment["packets"])


def test_a_frame_with_a_bad_crc_or_a_stale_tag_is_dropped_and_a_hole_is_asked_about_again():
    segment, reads = _transfer_table()
    head, frames = reads[0]
    reader = SegmentReader(segment["sha256"])
    reader.begin(int(head["tag"]), int(head["size"]))
    bad = bytearray(frames[0])
    bad[12] ^= 0xFF
    assert not reader.accept(bytes(bad)) and reader.next_offset == 0
    assert reader.accept(frames[0]) and not reader.accept(frames[2])  # a hole: frame 1 is missing
    assert reader.next_offset == decode_frame(frames[1]).offset  # where the next request starts
    stale = SegmentReader(segment["sha256"], tag=1)
    assert not stale.accept(frames[0])
    assert reader.dropped == 2 and not reader.verified()


def test_the_ogg_the_tray_writes_is_read_back_packet_for_packet_by_an_independent_reader(tmp_path):
    packets = [bytes([0xF8]) + bytes((i + j) & 0xFF for j in range(39 + i % 7)) for i in range(180)]  # more than one page, one packet over 255 bytes
    packets.append(bytes([0xF8]) + bytes(300))
    data = oggopus.encode(packets)
    path = tmp_path / "check.opus"
    path.write_bytes(data)
    s = read_ogg_opus(path)
    assert s.packets == packets and s.head.startswith(b"OpusHead") and s.pre_skip == 312 and s.channels == 1
    assert oggopus.piece(0, packets).sha256 == oggopus.piece(0, packets).sha256 and oggopus.encode([]) != b""


class _EchoLink(BleLink):
    """A link whose `offer` answers are scripted, for the offer client."""

    def __init__(self, pages: list[dict], answer: bool = True):
        super().__init__("x")
        self.pages, self.answer, self.asked = pages, answer, []
        self.capability = {"device_id": "dk2-1"}

    async def write(self, command: dict) -> None:
        self.asked.append(command)
        if self.answer and command["cmd"] == "offer":
            self.push_event({"note": "offer", "tag": command["tag"], **self.pages[command["start"] // 2]})

    async def read_status(self) -> dict:
        return {}


def _seg(n: int) -> dict:
    return {"recording_id": "r1", "seq": n, "state": "new", "class": "normal", "sha256": "0" * 64, "size": 10, "length_ms": 1000, "packets": 50, "start": {"clock_ms": 0, "mono_ms": 0}}


def test_the_offer_is_read_a_page_at_a_time_until_every_entry_is_in():
    async def go():
        link = _EchoLink([{"start": 0, "total": 3, "segments": [_seg(0), _seg(1)]}, {"start": 2, "total": 3, "segments": [_seg(2)]}])
        got = await link.offered("connect")
        assert [s["seq"] for s in got] == [0, 1, 2] and all(s["device_id"] == "dk2-1" and s["protocol"] == 1 for s in got)
        assert [c["start"] for c in link.asked] == [0, 2]

    run(go())


def test_a_recorder_that_never_answers_an_offer_is_marked_once_and_its_notified_records_are_used():
    async def go():
        BleLink.OFFER_PAGE_TIMEOUT = 0.05
        try:
            link = _EchoLink([], answer=False)
            link.push_event(_seg(0) | {"device_id": "dk2-1", "protocol": 1})  # a record notified after the connect
            got = await link.offered("connect")
            assert [s["seq"] for s in got] == [0] and not link._offer_supported
            n = len(link.asked)
            assert await link.offered("burst") == [] and len(link.asked) == n  # asked once per link
        finally:
            BleLink.OFFER_PAGE_TIMEOUT = 3.0

    run(go())


def test_an_inbox_waits_with_a_bound():
    async def go():
        box = Inbox()
        assert await box.next(0.05) is None
        box.add(1)
        assert await box.next(0.05) == 1

    run(go())
