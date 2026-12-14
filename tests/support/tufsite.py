"""A stand in update server for the tests: a real signed TUF repository made by the real release tool (vendor/texzel-updates), served over local HTTP.

Every key is made fresh in memory for the test. No real key is read or written. The clock is a parameter, so a test builds a repository as it was 10 days
ago (a frozen timestamp) with no waiting."""

from __future__ import annotations

import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from securesystemslib.signer import CryptoSigner
from texzel_updates.config import Expiry
from texzel_updates.custom import TargetSpec
from texzel_updates.repo import Repository

COMMIT = "0123456789abcdef0123456789abcdef01234567"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def days(n: float) -> timedelta:
    return timedelta(days=n)


@dataclass
class Keys:
    root_a: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    root_b: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    root_c: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    targets: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    spare: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    online: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)


class TufSite:
    """`TufSite(tmp_path)` makes a repository (root 2 of 3, targets with a spare, one online key) and serves it.

    `release(wheel, "0.2.0")` signs a release in. `down` makes the server answer 503. `replace` serves other bytes for a path. `hits` lists the requests."""

    def __init__(self, folder: Path, *, at: datetime | None = None):
        self.folder, self.keys = Path(folder), Keys()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.now = at or utc_now()
        self.repo = Repository(self.folder / "repo", Expiry())
        self.repo.init(
            root_keys=[self.keys.root_a.public_key, self.keys.root_b.public_key, self.keys.root_c.public_key], root_threshold=2,
            targets_keys=[self.keys.targets.public_key, self.keys.spare.public_key], online_key=self.keys.online.public_key,
            signers=[self.keys.root_a, self.keys.root_b, self.keys.targets, self.keys.online], now=self.now,
        )
        self.root_file = self.folder / "root.json"
        shutil.copyfile(self.repo.metadata_dir / "1.root.json", self.root_file)
        self.down = False
        self.replace: dict[str, bytes] = {}
        self.hits: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.hits.append(self.path)
                if outer.down:
                    self.send_response(503)
                    self.end_headers()
                    return
                file = outer.repo.path / self.path.lstrip("/")
                if self.path in outer.replace:
                    body = outer.replace[self.path]
                elif file.is_file():
                    body = file.read_bytes()
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.refresh()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def refresh(self, at: datetime | None = None) -> None:
        """Sign the snapshot and the timestamp again, as the daily timer does."""
        self.repo.refresh([self.keys.online], at or self.now)

    def release_fw(self, image: bytes, board: str, version: str, *, channel: str = "stable", refresh: bool = True) -> str:
        """Sign a firmware image in, as `texzel-release` does: `fw/<board>/<channel>/texzel-fw-<version>.bin`. Returns the target path."""
        local = self.folder / "stage" / f"texzel-fw-{version}.bin"
        local.parent.mkdir(exist_ok=True)
        local.write_bytes(image)
        spec = TargetSpec(part="fw", version=version, channel=channel, commit=COMMIT, board=board, released=self.now.date().isoformat())
        self.repo.stage(spec, local)
        self.repo.add_target(spec, local, target_base_url=f"{self.url}/targets", signers=[self.keys.targets], now=self.now)
        if refresh:
            self.refresh()
        return Repository.target_path(spec, local)

    def release(self, wheel: Path, version: str, *, channel: str = "stable", requires: dict | None = None, security: bool = False, notes: str | None = "auto",
                file_name: str | None = None, at: datetime | None = None, refresh: bool = True) -> str:
        """Sign a tray release in. The file is the wheel, named for the release (or `file_name`). Returns the target path."""
        local = self.folder / "stage" / (file_name or f"texzel_tray-{version}-py3-none-any.whl")
        local.parent.mkdir(exist_ok=True)
        shutil.copyfile(wheel, local)
        spec = TargetSpec(part="tray", version=version, channel=channel, commit=COMMIT, requires=requires or {}, security=security, floor=version if security else None,
                          notes=f"{self.url}/rel/v{version}" if notes == "auto" else notes, released=(at or self.now).date().isoformat())
        self.repo.stage(spec, local)
        self.repo.add_target(spec, local, target_base_url=f"{self.url}/targets", signers=[self.keys.targets], now=at or self.now)
        if refresh:
            self.refresh(at)
        return Repository.target_path(spec, local)
