"""Watch folders on the tray against a fake server, on a clock the test moves."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import os
from pathlib import Path

import pytest

from texzel_tray.store import Store
from texzel_tray.watch import FolderRefused, Watcher, extension, is_temp
from tests.conftest import run
from tests.support.fakeserver import FakeServer


class Clock:
    def __init__(self) -> None:
        self.t = 1_000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def folder(tmp_path) -> Path:
    p = tmp_path / "Call recordings"
    p.mkdir()
    return p


@pytest.fixture
def w(store: Store, server: FakeServer, clock: Clock) -> Watcher:
    return Watcher(store, server.api, clock, stable_s=10, rescan_s=300, part_bytes=16)


def audio(folder: Path, name: str, size: int = 40, seed: int = 1) -> Path:
    p = folder / name
    p.write_bytes(bytes((seed + i) % 251 for i in range(size)))
    return p


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def statuses(w: Watcher) -> list[tuple[str, str]]:
    return [(r.name, r.status) for r in w.records]


def test_w_ac10_a_video_is_sent_as_it_is_once_each_and_the_original_is_never_changed(w, folder, server, clock):
    async def go():
        names = ["clip.mp4", "clip.mov", "clip.mkv", "clip.webm", "clip.m4v"]
        files = {n: audio(folder, n, seed=i + 1) for i, n in enumerate(names)}
        before = {n: f.read_bytes() for n, f in files.items()}
        w.add_folder(str(folder))
        await w.scan()
        clock.t += 11
        await w.scan()
        assert sorted(c["name"] for c in server.completes) == sorted(names)  # one recording each
        assert all(c["data"] == before[c["name"]] and c["modified_at"] for c in server.completes)  # the bytes untouched, the file's own time sent
        assert {n: f.read_bytes() for n, f in files.items()} == before and all(f.exists() for f in files.values())
        assert all(s == "imported" for _, s in statuses(w))

    run(go())


def test_w_ac1_a_file_whose_size_has_been_stable_for_10_s_is_imported_once(w, folder, server, clock):
    async def go():
        f = audio(folder, "Voice 20241125_143012.m4a")
        w.add_folder(str(folder))
        await w.scan()
        assert server.completes == [] and statuses(w) == [("Voice 20241125_143012.m4a", "waiting")]
        clock.t += 9
        await w.scan()
        assert server.completes == []
        clock.t += 2
        await w.scan()
        assert len(server.completes) == 1
        c = server.completes[0]
        assert c["name"] == "Voice 20241125_143012.m4a" and c["folder"] == "Call recordings" and c["data"] == f.read_bytes() and c["parts"] == 3
        # the file's modified time goes with it, with an offset
        mtime = dt.datetime.fromisoformat(c["modified_at"])
        assert mtime.utcoffset() is not None and abs(mtime.timestamp() - f.stat().st_mtime) < 1
        for _ in range(3):
            clock.t += 400
            await w.scan()
        assert len(server.completes) == 1 and f.exists()  # never again, and the original is never deleted
        assert statuses(w) == [("Voice 20241125_143012.m4a", "imported")]

    run(go())


def test_w_ac2_a_growing_file_waits(w, folder, server, clock):
    async def go():
        f = audio(folder, "long.wav", 30)
        w.add_folder(str(folder))
        await w.scan()
        clock.t += 8
        with open(f, "ab") as fh:
            fh.write(b"more audio")
        os.utime(f, ns=(f.stat().st_atime_ns, f.stat().st_mtime_ns + 5_000_000_000))  # its modified time moves too
        await w.scan()
        clock.t += 8  # 16 s since the first sight, 8 since the change
        await w.scan()
        assert server.completes == []
        clock.t += 3
        await w.scan()
        assert len(server.completes) == 1 and server.completes[0]["data"] == f.read_bytes()

    run(go())


def test_w_ac3_the_same_file_in_two_folders_is_one_recording(w, folder, server, clock, tmp_path):
    async def go():
        other = tmp_path / "Dictaphone card"
        other.mkdir()
        audio(folder, "a.wav", seed=7)
        audio(other, "copy of a.wav", seed=7)
        w.add_folder(str(folder))
        w.add_folder(str(other))
        await w.scan()
        clock.t += 11
        await w.scan()
        assert len(server.completes) == 1
        st = dict(statuses(w))
        assert sorted(st.values()) == ["already_imported", "imported"]
        dup = next(r for r in w.records if r.status == "already_imported")
        assert dup.url.startswith("/recordings/")  # reported as "already imported", with a link

    run(go())


@pytest.mark.parametrize("name", [".hidden.wav", "~lock.wav", "song.wav.tmp", "x.part", "y.crdownload", "Z.CRDOWNLOAD"])
def test_w_ac4_temp_and_partial_names_are_ignored(name, w, folder, server, clock):
    async def go():
        audio(folder, name)
        w.add_folder(str(folder))
        for _ in range(3):
            await w.scan()
            clock.t += 20
        assert server.completes == [] and server.checks == [] and w.records == []

    assert is_temp(name)
    run(go())


def test_w_ac5_the_relay_sends_the_name_the_folder_and_the_modified_time_and_the_server_decides_the_rest(w, folder, server, clock):
    async def go():
        f = audio(folder, "Recording_2024-11-25T14:30:12.mp3")
        os.utime(f, (1_732_545_012, 1_732_545_012))
        w.add_folder(str(folder))
        await w.scan()
        clock.t += 11
        await w.scan()
        c = server.completes[0]
        assert c["name"] == "Recording_2024-11-25T14:30:12.mp3" and dt.datetime.fromisoformat(c["modified_at"]).timestamp() == 1_732_545_012
        assert set(c) == {"sha", "parts", "name", "folder", "modified_at", "data"}  # the time, the label and the class are the server's

    run(go())


def test_w_ac6_move_after_import_happens_only_after_the_server_confirms(w, folder, server, clock):
    async def go():
        f = audio(folder, "a.wav")
        w.add_folder(str(folder), move=True)
        server.down = True
        await w.scan()
        clock.t += 11
        await w.scan()
        assert f.exists() and not (folder / "imported").exists()  # a relay that cannot reach the server never moves anything
        server.down = False
        clock.t += 31
        await w.scan()
        assert not f.exists() and (folder / "imported" / "a.wav").read_bytes() == server.completes[0]["data"]
        # a second file under the same name does not overwrite the first
        audio(folder, "a.wav", seed=9)
        await w.scan()
        clock.t += 11
        await w.scan()
        assert (folder / "imported" / "a-1.wav").exists() and (folder / "imported" / "a.wav").exists()

    run(go())


def test_w_ac6_a_file_the_server_refuses_is_not_moved(w, folder, server, clock):
    async def go():
        f = audio(folder, "bad.wav")
        w.add_folder(str(folder), move=True)
        server.refuse_audio = True
        await w.scan()
        clock.t += 11
        await w.scan()
        assert f.exists() and statuses(w) == [("bad.wav", "failed")] and "audio" in w.records[0].reason

    run(go())


def test_w_ac6_a_duplicate_is_moved_too_because_the_server_has_that_content(w, folder, server, clock):
    async def go():
        f = audio(folder, "a.wav")
        server.known[sha(f)] = {"recording_id": "i1", "url": "/recordings/i1", "where": "recording", "title": "x"}
        w.add_folder(str(folder), move=True)
        await w.scan()
        clock.t += 11
        await w.scan()
        assert (folder / "imported" / "a.wav").exists() and server.completes == [] and server.recordings == {}

    run(go())


def test_w_ac7_an_unsupported_format_is_listed_as_skipped_with_the_reason(w, folder, server, clock):
    async def go():
        (folder / "notes.txt").write_text("hello")
        audio(folder, "movie.avi")
        w.add_folder(str(folder))
        await w.scan()
        clock.t += 20
        await w.scan()
        assert sorted(statuses(w)) == [("movie.avi", "skipped"), ("notes.txt", "skipped")]
        assert all("audio format" in r.reason for r in w.records) and server.completes == [] and server.checks == []
        n = len(w.records)
        await w.scan()
        assert len(w.records) == n  # said once

    run(go())


def test_w_ac7_a_folder_that_takes_fewer_formats_looks_again_when_the_list_changes(w, folder, server, clock):
    async def go():
        audio(folder, "a.flac")
        fo = w.add_folder(str(folder), formats=["wav"])
        await w.scan()
        assert statuses(w) == [("a.flac", "skipped")]
        w.update_folder(fo.id, formats=["wav", "flac"])
        await w.scan()
        clock.t += 11
        await w.scan()
        assert len(server.completes) == 1

    run(go())


def test_w_ac8_a_pause_stops_imports_and_a_resume_takes_what_arrived(w, folder, server, clock):
    async def go():
        fo = w.add_folder(str(folder))
        w.pause(fo.id)
        audio(folder, "a.wav")
        for _ in range(3):
            await w.scan()
            clock.t += 20
        assert server.completes == [] and server.checks == []
        w.resume(fo.id)
        await w.scan()
        clock.t += 11
        await w.scan()
        assert len(server.completes) == 1

    run(go())


def test_w_ac9_a_folder_the_tray_must_not_watch_is_refused(w, store, tmp_path, folder):
    for bad in ("/", str(tmp_path / "nowhere"), str(store.home), str(store.home.parent), str(store.home / "memos")):
        if bad == str(store.home / "memos"):
            (store.home / "memos").mkdir(parents=True, exist_ok=True)
        with pytest.raises(FolderRefused):
            w.add_folder(bad)
    w.add_folder(str(folder))
    with pytest.raises(FolderRefused, match="already"):
        w.add_folder(str(folder))
    link = tmp_path / "link"
    link.symlink_to("/")
    with pytest.raises(FolderRefused):
        w.add_folder(str(link))  # a link that leaves for the top of a drive is judged by where it points


def test_a_known_file_is_asked_about_once_and_never_sent(w, folder, server, clock):
    async def go():
        f = audio(folder, "a.wav")
        server.known[sha(f)] = {"recording_id": "i1", "url": "/recordings/i1", "where": "recording", "title": "x"}
        w.add_folder(str(folder))
        for _ in range(4):
            await w.scan()
            clock.t += 20
        assert len(server.checks) == 1 and server.parts == {} and server.completes == []
        assert statuses(w) == [("a.wav", "already_imported")]

    run(go())


def test_the_hash_is_cached_by_path_size_and_modified_time(w, folder, server, clock, monkeypatch):
    async def go():
        audio(folder, "a.wav")
        w.add_folder(str(folder))
        await w.scan()
        clock.t += 11
        await w.scan()
        calls = []
        real = hashlib.sha256
        monkeypatch.setattr("texzel_tray.watch.hashlib.sha256", lambda *a: calls.append(1) or real(*a))
        # a new Watcher over the same settings folder: the cache is on disk
        w2 = Watcher(w.store, server.api, clock, stable_s=10, part_bytes=16)
        assert list(w2._hashes)
        await w2.scan()
        clock.t += 11
        await w2.scan()
        assert calls == [] and len(server.completes) == 1

    run(go())


def test_parts_the_server_already_holds_are_not_sent_again(w, folder, server, clock):
    async def go():
        f = audio(folder, "big.wav", 40)
        server.parts[sha(f)] = {0: f.read_bytes()[:16]}  # an earlier try got part 0 across
        w.add_folder(str(folder))
        await w.scan()
        clock.t += 11
        await w.scan()
        puts = [p for m, p in server.calls if m == "PUT" and "/parts/" in p]
        assert [p.rsplit("/", 1)[1] for p in puts] == ["1", "2"] and len(server.completes) == 1

    run(go())


def test_a_server_that_misses_a_part_gets_it_again(w, folder, server, clock):
    async def go():
        f = audio(folder, "big.wav", 40)
        orig = server._complete
        dropped = []

        def lose_one(s, body):
            if not dropped:
                dropped.append(1)
                server.parts[s].pop(1)  # the server lost part 1 after it had been sent
            return orig(s, body)

        server._complete = lose_one
        w.add_folder(str(folder))
        await w.scan()
        clock.t += 11
        await w.scan()
        assert len(server.completes) == 1 and server.completes[0]["data"] == f.read_bytes()

    run(go())


def test_the_network_going_away_mid_import_loses_nothing(w, folder, server, clock):
    async def go():
        audio(folder, "a.wav")
        w.add_folder(str(folder))
        await w.scan()
        clock.t += 11
        server.down = True
        await w.scan()
        assert w.offline and server.completes == []
        server.down = False
        await w.scan()  # the probe finds the server back
        assert len(server.completes) == 1 and not w.offline

    run(go())


def test_an_unpaired_tray_imports_nothing(w, store, folder, server, clock):
    async def go():
        store.token = ""
        audio(folder, "a.wav")
        w.add_folder(str(folder))
        clock.t += 20
        await w.scan()
        assert server.calls == []

    run(go())


def test_a_folder_that_vanishes_says_why_and_touches_nothing(w, folder, server, clock):
    async def go():
        fo = w.add_folder(str(folder))
        folder.rmdir()
        await w.scan()
        assert "cannot be read" in w.folder(fo.id).problem

    run(go())


def test_the_formats_and_helpers():
    assert extension("A.M4A") == "m4a" and extension("noext") == "" and not is_temp("a.wav")


# ---------------------------------------------------------------- native events and the periodic rescan, on the real clock


def test_a_file_dropped_into_a_watched_folder_is_found_by_the_native_event_inside_2_s(store, server, folder):
    async def go():
        w = Watcher(store, server.api, stable_s=0.4, rescan_s=300, part_bytes=16)
        w.add_folder(str(folder))
        task = asyncio.create_task(w.run())
        await asyncio.sleep(0.5)  # the first scan is done; from here only an event can wake the loop
        audio(folder, "dropped.wav")
        for _ in range(40):
            await asyncio.sleep(0.05)
            if server.completes:
                break
        w.stop()
        await task
        assert len(server.completes) == 1

    run(go())


def test_the_periodic_rescan_finds_a_file_when_events_are_missing(store, server, folder, monkeypatch):
    """A network share misses events: with no observer at all, the rescan still finds the file."""

    async def go():
        monkeypatch.setattr(Watcher, "_start_events", lambda self: None)
        w = Watcher(store, server.api, stable_s=0.2, rescan_s=0.5, part_bytes=16)
        w.add_folder(str(folder))
        task = asyncio.create_task(w.run())
        await asyncio.sleep(0.3)
        audio(folder, "quiet.wav")
        for _ in range(60):
            await asyncio.sleep(0.05)
            if server.completes:
                break
        w.stop()
        await task
        assert len(server.completes) == 1

    run(go())
