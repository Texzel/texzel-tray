"""Segment byte transfer and the final GATT identifiers (WP-34c). The firmware reads the same fixtures in its host and Twister tests."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from texzel_proto import gatt, transfer
from texzel_proto import models as m
from texzel_proto.sim import SimDevice

FIX = Path(__file__).resolve().parent.parent / "src" / "texzel_proto" / "fixtures"


def test_transfer_fixture_matches_the_frame_rules():
    lines = (FIX / "transfer_default.tsv").read_text().splitlines()
    seg = next(l for l in lines if l.startswith("segment "))
    data = transfer.deterministic_segment(int(seg.split()[1].split("=")[1]))
    assert hashlib.sha256(data).hexdigest() == seg.split("sha256=")[1]
    reads = 0
    for i, line in enumerate(lines):
        if not line.startswith("read "):
            continue
        kv = dict(p.split("=") for p in line.split()[1:])
        status, size, n, frames = transfer.read_range(
            data if kv["seq"] == "0" else None, int(kv["offset"]), int(kv["length"]), int(kv["chunk"]), int(kv["tag"])
        )
        assert (status, size, n, len(frames)) == (kv["status"], int(kv["size"]), int(kv["bytes"]), int(kv["frames"]))
        assert [f.hex() for f in frames] == [l.split()[1] for l in lines[i + 1 : i + 1 + len(frames)]]
        for f in frames:
            assert transfer.decode_frame(f).tag == int(kv["tag"])
        reads += 1
    assert reads == 9


def test_a_damaged_frame_is_refused_and_a_reader_resumes():
    data = transfer.deterministic_segment(24)
    _, size, _, frames = transfer.read_range(data, 0, transfer.RANGE_MAX, 100, 3)
    bad = bytearray(frames[2])
    bad[12] ^= 1
    with pytest.raises(transfer.FrameError):
        transfer.decode_frame(bytes(bad))
    r = transfer.SegmentReader(sha256=hashlib.sha256(data).hexdigest())
    r.begin(3, size)
    assert [r.accept(frames[0]), r.accept(frames[1]), r.accept(bytes(bad)), r.accept(frames[3])] == [True, True, False, False]
    assert r.next_offset == 200 and not r.verified()
    _, _, _, rest = transfer.read_range(data, r.next_offset, transfer.RANGE_MAX, 100, 4)
    r.begin(4, size)
    assert all(r.accept(f) for f in rest) and r.verified()


def test_gatt_uuids_are_one_base_and_match_the_fixture():
    rows = [l.split() for l in (FIX / "gatt_uuids.tsv").read_text().splitlines() if not l.startswith("#")]
    assert [(r[0], r[2]) for r in rows] == [(a.name, a.uuid) for a in gatt.ALL]
    assert gatt.uuid(4) == "7a1f0004-6d72-4969-9c3e-5b2d8f4a1c07"
    assert len({a.uuid for a in gatt.ALL}) == len(gatt.ALL)


def test_the_simulated_device_serves_a_read_a_resume_and_the_confirm_then_free_chain():
    dev = SimDevice(segment_s=10)
    dev.speak(30)
    rec = dev.segments[0].rec
    dev.attach_bytes(rec.recording_id, rec.seq, transfer.deterministic_segment(24))
    rec = dev.segment(rec.recording_id, rec.seq).rec
    data = dev.segment(rec.recording_id, rec.seq).data
    reader = transfer.SegmentReader(sha256=rec.sha256)

    def ask(offset: int, tag: int) -> list[bytes]:
        out = dev.apply(m.CmdReadSegment(recording_id=rec.recording_id, seq=rec.seq, offset=offset, length=4_194_304, chunk=100, tag=tag))
        assert out["read"].status == "ok" and out["read"].size == len(data)
        reader.begin(tag, out["read"].size)
        return out["frames"]

    for f in ask(0, 1)[:4]:  # the link drops after four frames
        assert reader.accept(f)
    assert not reader.verified() and reader.next_offset == 400
    for f in ask(reader.next_offset, 2):  # resumed from the first byte not held
        assert reader.accept(f)
    assert reader.verified()
    held = dev.segment(rec.recording_id, rec.seq)
    assert held.audio_held and held.rec.state == "new"  # reading deletes nothing

    ref = [m.SegmentRef(recording_id=rec.recording_id, seqs=[rec.seq])]
    assert dev.apply(m.CmdMarkSent(segments=ref))["ack"].cmd == "mark_sent"
    assert dev.segment(rec.recording_id, rec.seq).audio_held
    assert dev.apply(m.CmdConfirm(segments=ref))["ack"].cmd == "confirm"
    dev.set_charging(True)
    dev.reclaim()
    assert not dev.segment(rec.recording_id, rec.seq).audio_held
    out = dev.apply(m.CmdReadSegment(recording_id=rec.recording_id, seq=rec.seq, offset=0, length=10, chunk=100, tag=3))
    assert out["read"].status == "gone" and out["frames"] == []
