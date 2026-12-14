"""Shared test setup. Every key here is made fresh in memory for the test. No real key is read or written."""

from __future__ import annotations

import functools
import http.server
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from securesystemslib.signer import CryptoSigner

from texzel_updates.config import Expiry
from texzel_updates.custom import TargetSpec
from texzel_updates.repo import Repository
from texzel_updates.vault import VaultError, write_public
from texzel_updates.verify import make_updater

COMMIT = "0123456789abcdef0123456789abcdef01234567"


def now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Keys:
    root_a: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    root_b: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    root_c: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    targets: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    spare: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)
    online: CryptoSigner = field(default_factory=CryptoSigner.generate_ed25519)

    @property
    def everything(self) -> list[CryptoSigner]:
        return [self.root_a, self.root_b, self.root_c, self.targets, self.spare, self.online]


@pytest.fixture
def keys() -> Keys:
    return Keys()


def make_repo(path: Path, keys: Keys, *, at: datetime | None = None, root_signers=None) -> Repository:
    """A repository with the four roles: root 2 of 3, targets with a spare, one online key."""
    repo = Repository(path, Expiry())
    signers = [keys.root_a, keys.root_b] if root_signers is None else root_signers
    repo.init(
        root_keys=[keys.root_a.public_key, keys.root_b.public_key, keys.root_c.public_key],
        root_threshold=2,
        targets_keys=[keys.targets.public_key, keys.spare.public_key],
        online_key=keys.online.public_key,
        signers=[*signers, keys.targets, keys.online],
        now=at or now(),
    )
    return repo


class Site:
    """A repository folder served over local HTTP, with helpers to release files into it."""

    def __init__(self, repo: Repository, base_url: str, keys: Keys):
        self.repo, self.base_url, self.keys = repo, base_url, keys

    def spec(self, version: str = "4.1.0", **extra) -> TargetSpec:
        values = dict(part="fw", board="cv1", version=version, channel="stable", commit=COMMIT, requires={"proto": 1})
        values.update(extra)
        return TargetSpec(**values)

    def release(self, tmp: Path, version: str = "4.1.0", content: bytes | None = None, at: datetime | None = None, **extra) -> Path:
        """Stage a release file and list it. Returns the path of the staged file."""
        file = tmp / f"texzel-fw-{version}.bin"
        file.write_bytes(content if content is not None else b"firmware " + version.encode() * 50)
        spec = self.spec(version, **extra)
        staged = self.repo.stage(spec, file)
        self.repo.add_target(spec, file, target_base_url=self.base_url + "/targets", signers=[self.keys.targets], now=at or now())
        return staged

    def client(self, cache: Path, root: Path | None = None):
        """A tuf.ngclient Updater that talks to the repository over HTTP, like a real part."""
        return make_updater(self.base_url, root=root or self.repo.metadata_dir / "1.root.json", cache=cache)


@pytest.fixture
def serve(tmp_path):
    """serve(repo, keys) -> Site. The repository folder is served until the test ends."""
    servers = []

    def start(repo: Repository, keys: Keys) -> Site:
        handler = functools.partial(_Quiet, directory=str(repo.path))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return Site(repo, f"http://127.0.0.1:{server.server_address[1]}", keys)

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass


class FakeVault:
    """A test double for KeyVault. age's scrypt costs over a second a key, so command line tests use this.

    It keeps signers in memory and writes only the public half, like the real vault."""

    def __init__(self):
        self.signers: dict[Path, CryptoSigner] = {}

    def create(self, key_path: Path):
        signer = CryptoSigner.generate_ed25519()
        self.signers[Path(key_path)] = signer
        Path(key_path).write_bytes(b"fake key file, no secret inside\n")
        write_public(Path(key_path), signer.public_key)
        return signer.public_key

    def load_signer(self, key_path: Path):
        try:
            return self.signers[Path(key_path)]
        except KeyError:
            raise VaultError(f"cannot read key file {key_path}: no such file") from None


@pytest.fixture
def fake_vault() -> FakeVault:
    return FakeVault()


def days(n: float) -> timedelta:
    return timedelta(days=n)
