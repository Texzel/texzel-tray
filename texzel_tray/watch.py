"""Watch folders on the tray: any audio file that lands in a folder the owner names becomes a recording.

The rules are the shared import rules (the import contract of the Texzel server), the same as the server's own folders and the phone's:

* native file system events (watchdog: inotify, FSEvents, ReadDirectoryChangesW) wake a scan at once, and a full rescan every 5 minutes is always on;
* a name starting with `.` or `~`, or ending `.tmp`, `.part` or `.crdownload`, is ignored;
* a file is taken only when its size and modified time have not changed for 10 seconds;
* a format outside the list is shown as skipped, with the reason;
* the file is hashed (SHA-256, cached by path, size and modified time) and the server is asked first; a known file is never sent;
* a new file goes in parts and is completed with its name, the folder's name and its modified time; the server decides the recording time and label;
* the original is never deleted; "move after import" moves it into `imported/` only after the server answered 200 or 201 to the completion.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import brand
from .api import NetworkFailure, ServerApi
from .store import Store, write_atomic
from .uploader import iso_with_offset

SUPPORTED = ("wav", "mp3", "m4a", "aac", "ogg", "opus", "flac", "webm", "amr", "3gp", "mp4", "mov", "mkv", "m4v")  # video too: the server takes its audio
TEMP_SUFFIXES = (".tmp", ".part", ".crdownload")
STABLE_S = 10.0
RESCAN_S = 300.0
PART_BYTES = 8 * 1024 * 1024
MAX_TRIES = 3  # a file the server could not read as audio is tried at a full rescan, three times in all
COMPLETE_ROUNDS = 3
RECORDS_KEPT = 200


class FolderRefused(ValueError):
    """The words the owner reads when a folder cannot be watched."""


def is_temp(name: str) -> bool:
    return name.startswith((".", "~")) or name.lower().endswith(TEMP_SUFFIXES)


def extension(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


@dataclass
class Folder:
    id: str
    path: str
    name: str
    paused: bool = False
    move: bool = False  # after the server confirms, move the original to an `imported/` subfolder
    formats: list[str] = field(default_factory=lambda: list(SUPPORTED))
    added_at: float = 0.0
    last_scan: float | None = None
    problem: str = ""


@dataclass
class ImportRecord:
    """One line of the import list. `status`: waiting, imported, already_imported, skipped or failed."""

    path: str
    name: str
    folder_id: str
    status: str
    reason: str = ""
    recording_id: str = ""
    url: str = ""
    at: float = 0.0
    time_from: str = ""
    size: int = 0


@dataclass
class _Seen:
    size: int
    mtime_ns: int
    since: float  # when this size and modified time were first seen


class Watcher:
    def __init__(self, store: Store, api_factory: Callable[[], ServerApi], clock: Callable[[], float] = time.time, stable_s: float = STABLE_S,
                 rescan_s: float = RESCAN_S, part_bytes: int = PART_BYTES):
        self.store, self.api_factory, self._clock = store, api_factory, clock
        self.stable_s, self.rescan_s, self.part_bytes = stable_s, rescan_s, part_bytes
        self._seen: dict[str, _Seen] = {}
        self._done: dict[str, str] = {}  # "path|size|mtime_ns|formats" -> what was decided, so an unchanged file is not asked about at every scan
        self._tries: dict[str, int] = {}
        self._retry_at: dict[str, float] = {}
        self._hashes: dict[str, list] = {}  # path -> [size, mtime_ns, sha256]
        self.records: list[ImportRecord] = []
        self.wake_event = asyncio.Event()
        self.changes: list[Callable[[], None]] = []
        self.offline = False
        self.suspended = False  # the tray menu's Pause watch folders: every folder, until it is resumed; not saved
        self._observer = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop = False
        self._load()

    # ---------------------------------------------------------------- the folder list

    @property
    def folders(self) -> list[Folder]:
        return [Folder(**f) for f in self.store.folders]

    def folder(self, folder_id: str) -> Folder | None:
        return next((f for f in self.folders if f.id == folder_id), None)

    def _save_folders(self, folders: list[Folder]) -> None:
        self.store.folders = [asdict(f) for f in folders]
        self.store.save()
        self._restart_events()
        self._changed()

    def check_path(self, path: str) -> Path:
        """Refuse what must not be watched: a folder that is not there, a drive root, the tray's own settings, or a folder that holds them."""
        p = Path(path).expanduser()
        if not p.is_dir():
            raise FolderRefused("That folder does not exist.")
        real = p.resolve()
        if real == Path(real.anchor):
            raise FolderRefused("The top of a drive cannot be watched. Choose a folder inside it.")
        home = self.store.home.resolve()
        if real == home or home in real.parents or real in home.parents:
            raise FolderRefused("That folder holds the tray's own settings.")
        if any(Path(f.path).resolve() == real for f in self.folders):
            raise FolderRefused("That folder is already watched.")
        return real

    def add_folder(self, path: str, move: bool = False, formats: list[str] | None = None) -> Folder:
        real = self.check_path(path)
        f = Folder(uuid.uuid4().hex[:8], str(real), real.name or str(real), move=move, formats=list(formats or SUPPORTED), added_at=self._clock())
        self._save_folders(self.folders + [f])
        self.wake()
        return f

    def remove_folder(self, folder_id: str) -> None:
        self._save_folders([f for f in self.folders if f.id != folder_id])

    def update_folder(self, folder_id: str, **changes) -> None:
        out = []
        for f in self.folders:
            if f.id == folder_id:
                for k in ("paused", "move", "formats"):
                    if k in changes:
                        setattr(f, k, changes[k])
            out.append(f)
        self._save_folders(out)
        self.wake()

    def pause(self, folder_id: str) -> None:
        self.update_folder(folder_id, paused=True)

    def resume(self, folder_id: str) -> None:
        self.update_folder(folder_id, paused=False)

    # ---------------------------------------------------------------- persistence of what was seen

    def _cache_path(self) -> Path:
        return self.store.home / "imports.json"

    def _load(self) -> None:
        try:
            data = json.loads(self._cache_path().read_text())
        except (OSError, ValueError):
            return
        self._hashes = data.get("hashes", {})
        self._done = data.get("done", {})
        self.records = [ImportRecord(**r) for r in data.get("records", [])][:RECORDS_KEPT]

    def _persist(self) -> None:
        data = {"hashes": self._hashes, "done": self._done, "records": [asdict(r) for r in self.records[:RECORDS_KEPT]]}
        write_atomic(self._cache_path(), json.dumps(data).encode())

    def _record(self, rec: ImportRecord) -> None:
        rec.at = self._clock()
        self.records = [r for r in self.records if not (r.path == rec.path and r.status in ("skipped", "failed", "waiting"))]
        self.records.insert(0, rec)
        del self.records[RECORDS_KEPT:]
        self._changed()

    def counts(self, folder_id: str) -> dict[str, int]:
        out = {"imported": 0, "already_imported": 0, "skipped": 0, "failed": 0, "waiting": 0}
        for r in self.records:
            if r.folder_id == folder_id and r.status in out:
                out[r.status] += 1
        out["waiting"] = sum(1 for p, s in self._seen.items() if s.since is not None and self._folder_of(p) == folder_id and self._clock() - s.since < self.stable_s)
        return out

    def _folder_of(self, path: str) -> str | None:
        parent = str(Path(path).parent)
        return next((f.id for f in self.folders if f.path == parent), None)

    def _changed(self) -> None:
        for cb in list(self.changes):
            cb()

    # ---------------------------------------------------------------- native events

    def wake(self) -> None:
        """Safe from any thread (the window's, a watchdog thread)."""
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self.wake_event.set)
        else:
            self.wake_event.set()

    def _restart_events(self) -> None:
        if self._observer is None or self._loop is None:
            return
        self._loop.call_soon_threadsafe(self._restart_now)

    def _restart_now(self) -> None:
        self._stop_events()
        self._start_events()

    def _start_events(self) -> None:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        loop = self._loop or asyncio.get_running_loop()
        watcher = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event):
                if event.event_type in ("opened", "closed_no_write"):
                    return  # reads of the file are not changes to it
                loop.call_soon_threadsafe(watcher.wake)

        obs = Observer()
        for f in self.folders:
            if not f.paused and Path(f.path).is_dir():
                try:
                    obs.schedule(Handler(), f.path, recursive=False)
                except OSError:
                    pass
        obs.start()
        self._observer = obs

    def _stop_events(self) -> None:
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=2)
            self._observer = None

    # ---------------------------------------------------------------- the loop

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._start_events()
        try:
            while not self._stop:
                await self.scan()
                wait = self._next_wait()
                try:
                    await asyncio.wait_for(self.wake_event.wait(), wait)
                except TimeoutError:
                    pass
                self.wake_event.clear()
                if self.wake_event.is_set():
                    continue
                await asyncio.sleep(0.2)  # let a burst of events settle into one scan
        finally:
            self._stop_events()

    def stop(self) -> None:
        self._stop = True
        self.wake()

    def _next_wait(self) -> float:
        t = self._clock()
        if self.offline:
            return 30.0
        waits = [s.since + self.stable_s - t for s in self._seen.values() if t - s.since < self.stable_s]
        return min(self.rescan_s, max(0.5, min(waits) + 0.1)) if waits else self.rescan_s

    # ---------------------------------------------------------------- one scan

    async def scan(self, folder_id: str | None = None) -> None:
        """One pass over the folders (or one folder), which is also the Scan now button."""
        if not self.store.is_paired or self.suspended:
            return
        t = self._clock()
        for f in self.folders:
            if folder_id and f.id != folder_id:
                continue
            if f.paused:
                continue
            await self._scan_folder(f, t)
            self._touch(f.id, t)
        self._persist()

    def _touch(self, folder_id: str, t: float) -> None:
        folders = self.folders
        for f in folders:
            if f.id == folder_id:
                f.last_scan = t
        self.store.folders = [asdict(f) for f in folders]
        self._changed()

    async def _scan_folder(self, f: Folder, t: float) -> None:
        root = Path(f.path)
        try:
            entries = await asyncio.to_thread(lambda: [e for e in os.scandir(root) if not is_temp(e.name)])
        except OSError as e:
            self._set_problem(f, f"The folder cannot be read: {e.strerror or e}")
            return
        self._set_problem(f, "")
        names = set()
        for e in sorted(entries, key=lambda e: e.name):
            try:
                if not e.is_file(follow_symlinks=True):
                    continue
                st = e.stat()
            except OSError:
                continue
            names.add(e.path)
            if self.offline and not await self._probe():
                return
            await self._consider(f, e.path, e.name, st.st_size, st.st_mtime_ns, t)
        for gone in [p for p in self._seen if self._folder_of(p) == f.id and p not in names]:
            del self._seen[gone]  # moved or deleted: nothing to wait for

    def _set_problem(self, f: Folder, why: str) -> None:
        if f.problem != why:
            folders = self.folders
            for x in folders:
                if x.id == f.id:
                    x.problem = why
            self.store.folders = [asdict(x) for x in folders]
            self._changed()

    async def _probe(self) -> bool:
        api = self.api_factory()
        try:
            await api.get_json("/api/v1/recordings/zz-test/chunks")
            self.offline = False
            return True
        except NetworkFailure:
            return False
        finally:
            await api.aclose()

    def _key(self, f: Folder, path: str, size: int, mtime_ns: int) -> str:
        return f"{path}|{size}|{mtime_ns}|{','.join(sorted(f.formats))}"

    async def _consider(self, f: Folder, path: str, name: str, size: int, mtime_ns: int, t: float) -> None:
        key = self._key(f, path, size, mtime_ns)
        decided = self._done.get(key)
        if decided in ("imported", "already_imported", "skipped"):
            return
        if extension(name) not in f.formats:
            self._done[key] = "skipped"
            self._record(ImportRecord(path, name, f.id, "skipped", f"Not an audio format {brand.get().name} reads (.{extension(name) or 'none'})", size=size))
            return
        seen = self._seen.get(path)
        if seen is None or (seen.size, seen.mtime_ns) != (size, mtime_ns):
            self._seen[path] = _Seen(size, mtime_ns, t)  # new, or it changed: the 10 seconds start again
            self._tries.pop(path, None)
            self._retry_at.pop(path, None)
            if not any(r.path == path and r.status == "waiting" for r in self.records):
                self._record(ImportRecord(path, name, f.id, "waiting", "Waiting until the file stops changing", size=size))
            return
        if t - seen.since < self.stable_s:
            return
        if self._tries.get(path, 0) >= MAX_TRIES or t < self._retry_at.get(path, 0):
            return
        await self._import(f, path, name, size, mtime_ns, key)

    # ---------------------------------------------------------------- one file

    async def _hash(self, path: str, size: int, mtime_ns: int) -> str | None:
        cached = self._hashes.get(path)
        if cached and cached[0] == size and cached[1] == mtime_ns:
            return cached[2]

        def work() -> str | None:
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                while chunk := fh.read(1024 * 1024):
                    h.update(chunk)
            st = os.stat(path)
            return h.hexdigest() if (st.st_size, st.st_mtime_ns) == (size, mtime_ns) else None  # it changed while it was read: it is still growing

        try:
            digest = await asyncio.to_thread(work)
        except OSError:
            return None
        if digest is not None:
            self._hashes[path] = [size, mtime_ns, digest]
        return digest

    async def _import(self, f: Folder, path: str, name: str, size: int, mtime_ns: int, key: str) -> None:
        digest = await self._hash(path, size, mtime_ns)
        if digest is None:
            self._seen.pop(path, None)  # changed under the hash: wait again
            return
        api = self.api_factory()
        try:
            res = await api.import_check([{"sha256": digest, "size": size, "name": name}])
            if res.status == 401:
                self._fail(f, path, name, size, "The server did not accept the sign in of this computer. Pair this computer again.", key, final=True)
                return
            if not res.ok:
                self._fail(f, path, name, size, f"The server refused the question ({res.status}).", key)
                return
            entry = (res.json.get("files") or [{}])[0]
            status = entry.get("status")
            if status == "unsupported":
                self._done[key] = "skipped"
                self._record(ImportRecord(path, name, f.id, "skipped", entry.get("reason") or f"Not an audio format {brand.get().name} reads", size=size))
                return
            if status == "already_imported":
                self._finish(f, path, name, size, key, "already_imported", entry)
                return
            held = set(entry.get("parts_held") or [])
            outcome = await self._send_parts(api, path, digest, held)
            if outcome is not None:
                self._fail(f, path, name, size, outcome, key)
                return
            body = {"parts": max(1, -(-size // self.part_bytes)), "name": name, "folder": f.name, "modified_at": iso_with_offset(mtime_ns // 1_000_000)}
            for _ in range(COMPLETE_ROUNDS):
                done = await api.import_complete(digest, body)
                if done.status in (200, 201):
                    self._finish(f, path, name, size, key, "imported" if done.status == 201 else "already_imported", done.json)
                    return
                if done.status == 409 and done.json.get("missing"):
                    again = await self._send_parts(api, path, digest, set(range(body["parts"])) - set(done.json["missing"]))
                    if again is not None:
                        self._fail(f, path, name, size, again, key)
                        return
                    continue
                if done.status in (415, 422):
                    self._fail(f, path, name, size, done.error or f"{brand.get().name} could not read the file as audio", key, tries=True)
                    return
                self._fail(f, path, name, size, f"The server refused the file ({done.status}).", key)
                return
            self._fail(f, path, name, size, "The server kept losing parts of the file.", key)
        except NetworkFailure:
            self.offline = True  # nothing is lost: the file stays where it is and the next scan tries again
        finally:
            await api.aclose()

    async def _send_parts(self, api: ServerApi, path: str, digest: str, held: set[int]) -> str | None:
        """Send the parts the server lacks. None when all went; otherwise the words for the owner."""
        n = 0
        with open(path, "rb") as fh:
            while True:
                data = await asyncio.to_thread(fh.read, self.part_bytes)
                if not data and n > 0:
                    return None
                if n not in held:
                    res = await api.import_part(digest, n, data)
                    if res.status in (200, 201):
                        if res.json.get("status") == "already_imported":
                            return None
                    elif res.status == 401:
                        return "The server did not accept the sign in of this computer. Pair this computer again."
                    else:
                        return f"The server refused a part ({res.status}). {res.error}".strip()
                n += 1
                if len(data) < self.part_bytes:
                    return None

    def _finish(self, f: Folder, path: str, name: str, size: int, key: str, status: str, entry: dict) -> None:
        self._done[key] = status
        self._record(ImportRecord(path, name, f.id, status, "", entry.get("recording_id", ""), entry.get("url") or "", time_from=entry.get("time_from", ""), size=size))
        self._seen.pop(path, None)
        if f.move:
            self._move(f, path)  # only here: the server answered 200 or 201 (or "already imported", which is the same promise)
        self._persist()

    def _fail(self, f: Folder, path: str, name: str, size: int, why: str, key: str, tries: bool = False, final: bool = False) -> None:
        """A file the server could not read as audio is tried at a later full rescan, three times in all (or at once when the file changes); anything else
        is tried again in a minute."""
        self._tries[path] = MAX_TRIES if final else self._tries.get(path, 0) + (1 if tries else 0)
        self._retry_at[path] = self._clock() + (self.rescan_s if tries else 60.0)
        self._record(ImportRecord(path, name, f.id, "failed", why, size=size))

    def _move(self, f: Folder, path: str) -> None:
        dest = Path(f.path) / "imported"
        dest.mkdir(exist_ok=True)
        target = dest / Path(path).name
        n = 0
        while target.exists():
            n += 1
            stem, dot, ext = Path(path).name.rpartition(".")
            target = dest / (f"{stem}-{n}.{ext}" if dot else f"{Path(path).name}-{n}")
        try:
            shutil.move(path, target)
        except OSError as e:
            self._record(ImportRecord(path, Path(path).name, f.id, "failed", f"Imported, but the file could not be moved: {e.strerror or e}"))
        self._seen.pop(path, None)
