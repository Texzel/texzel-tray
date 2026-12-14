"""The main checks of the repository, plus the threshold, rollback and tamper checks.

Each test builds a real repository in a temp folder and checks it with tuf.ngclient, the reference client.
Time moves by passing `at=` to the tool. Nothing sleeps."""

from __future__ import annotations

import copy
import hashlib
import json

import pytest
from conftest import COMMIT, days, make_repo, now
from tuf.api.exceptions import (
    BadVersionNumberError,
    ExpiredMetadataError,
    LengthOrHashMismatchError,
    UnsignedMetadataError,
)
from tuf.api.metadata import MetaFile, Metadata, Snapshot, Timestamp
from tuf.ngclient import Updater

from texzel_updates.repo import NotLive, ReleaseError


def fetch(client: Updater, path: str, into):
    info = client.get_targetinfo(path)
    assert info is not None, f"{path} is not listed"
    return info, client.download_target(info, filepath=str(into))


def test_a_repository_with_all_four_roles_verifies_with_ngclient(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    site.release(tmp_path, "4.1.0", security=True, floor="4.1.0", notes="https://example.com/notes")
    repo.refresh([keys.online], now())

    client = site.client(tmp_path / "cache")
    client.refresh()
    info, downloaded = fetch(client, "fw/cv1/stable/texzel-fw-4.1.0.bin", tmp_path / "got.bin")
    assert (tmp_path / "got.bin").read_bytes() == b"firmware " + b"4.1.0" * 50

    body = info.custom["texzel"]
    assert body["part"] == "fw" and body["board"] == "cv1" and body["channel"] == "stable"
    assert body["version"] == "4.1.0" and body["security"] is True and body["floor"] == "4.1.0"
    assert body["requires"] == {"proto": 1} and body["commit"] == COMMIT

    # All four roles exist, with their thresholds.
    root = repo.load("root").signed
    assert root.consistent_snapshot is True
    assert (root.roles["root"].threshold, len(root.roles["root"].keyids)) == (2, 3)
    assert (root.roles["targets"].threshold, len(root.roles["targets"].keyids)) == (1, 2)
    assert root.roles["snapshot"].keyids == root.roles["timestamp"].keyids == [keys.online.public_key.keyid]
    for role in ("targets", "snapshot"):
        assert repo.versions(role)
    assert (repo.metadata_dir / "timestamp.json").exists()
    # Expiries: root 1 year, targets 3 months, snapshot 30 days, timestamp 7 days.
    status = repo.status(now())["roles"]
    assert round(status["root"]["days_left"]) == 365
    assert round(status["targets"]["days_left"]) == 90
    assert round(status["snapshot"]["days_left"]) == 30
    assert round(status["timestamp"]["days_left"]) == 7


def test_a_target_added_before_its_file_is_live_is_refused(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    before = repo.versions("targets")

    file = tmp_path / "texzel-fw-4.1.0.bin"
    file.write_bytes(b"image")
    spec = site.spec("4.1.0")
    with pytest.raises(NotLive, match="does not download yet"):
        repo.add_target(spec, file, target_base_url=site.base_url + "/targets", signers=[keys.targets], now=now())
    assert repo.versions("targets") == before  # nothing was listed

    # A file that downloads but is not this file is refused too.
    wrong = repo.targets_dir / "fw/cv1/stable" / f"{hashlib.sha256(b'image').hexdigest()}.texzel-fw-4.1.0.bin"
    wrong.parent.mkdir(parents=True)
    wrong.write_bytes(b"not the image")
    with pytest.raises(NotLive, match="not the file you are adding"):
        repo.add_target(spec, file, target_base_url=site.base_url + "/targets", signers=[keys.targets], now=now())
    assert repo.versions("targets") == before

    # Once the right file is live, the same call works.
    wrong.write_bytes(b"image")
    repo.add_target(spec, file, target_base_url=site.base_url + "/targets", signers=[keys.targets], now=now())
    assert repo.versions("targets") == [*before, before[-1] + 1]


def test_after_eight_days_with_no_refresh_a_client_fails_with_expired(tmp_path, keys, serve):
    # Time travel: the repository is signed 8 days ago and never refreshed. Its timestamp lived 7 days.
    repo = make_repo(tmp_path / "repo", keys, at=now() - days(8))
    site = serve(repo, keys)
    site.release(tmp_path, at=now() - days(8))
    repo.refresh([keys.online], now() - days(8))

    with pytest.raises(ExpiredMetadataError, match="expired"):
        site.client(tmp_path / "cache1").refresh()

    # The daily timer would have saved it: one refresh today and the same client works.
    repo.refresh([keys.online], now())
    site.client(tmp_path / "cache2").refresh()


def test_six_days_without_a_refresh_is_still_fine(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys, at=now() - days(6))
    site = serve(repo, keys)
    repo.refresh([keys.online], now() - days(6))
    site.client(tmp_path / "cache").refresh()


def test_two_of_three_root_keys_are_needed(tmp_path, keys, serve):
    # One root signature: the root waits in pending/ and is not published.
    repo = make_repo(tmp_path / "repo", keys, root_signers=[keys.root_a])
    assert repo.versions("root") == []
    assert (repo.pending_dir / "root.json").exists()
    assert repo.status(now())["pending_root"] == {"version": 1, "signatures": 1, "needed": 2}

    # A key that is not a root key is refused.
    with pytest.raises(ReleaseError, match="not a root key"):
        repo.sign([keys.targets])
    # The same key twice does not count twice.
    repo.sign([keys.root_a])
    assert repo.versions("root") == []

    # The second root key makes it live.
    state = repo.sign([keys.root_c])
    assert state.published and repo.versions("root") == [1]
    assert not (repo.pending_dir / "root.json").exists()
    site = serve(repo, keys)
    repo.refresh([keys.online], now())
    site.client(tmp_path / "cache").refresh()


def test_a_client_refuses_a_root_with_one_signature(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    root_file = repo.metadata_dir / "1.root.json"
    data = json.loads(root_file.read_text())
    assert len(data["signatures"]) == 2
    data["signatures"] = data["signatures"][:1]
    stripped = tmp_path / "stripped.root.json"
    stripped.write_text(json.dumps(data))
    site = serve(repo, keys)
    with pytest.raises(UnsignedMetadataError, match="1/2"):
        site.client(tmp_path / "cache", root=stripped)


def test_a_client_refuses_a_rolled_back_targets_version(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    site.release(tmp_path, "4.1.0")
    repo.refresh([keys.online], now())
    site.release(tmp_path, "4.2.0")
    repo.refresh([keys.online], now())
    assert repo.load("targets").signed.version == 3

    cache = tmp_path / "cache"
    site.client(cache).refresh()  # the client now trusts targets version 3

    # An attacker who holds the online key signs a newer snapshot and timestamp that point back to targets version 2.
    snapshot = Metadata[Snapshot].from_dict(copy.deepcopy(repo.load("snapshot").to_dict()))
    snapshot.signed.version += 1
    snapshot.signed.meta = {"targets.json": MetaFile(version=2)}
    snapshot.sign(keys.online)
    timestamp = Metadata(Timestamp(version=repo.load("timestamp").signed.version + 1, expires=now() + days(7), snapshot_meta=MetaFile(version=snapshot.signed.version)))
    timestamp.sign(keys.online)
    repo._write("snapshot", snapshot)
    repo._write("timestamp", timestamp)
    # The signatures are valid. Only the targets version is old.

    with pytest.raises(BadVersionNumberError, match="targets"):
        site.client(cache).refresh()


def test_a_client_refuses_an_old_timestamp_replayed(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    repo.refresh([keys.online], now())
    old_timestamp = (repo.metadata_dir / "timestamp.json").read_bytes()
    repo.refresh([keys.online], now())
    cache = tmp_path / "cache"
    site.client(cache).refresh()
    (repo.metadata_dir / "timestamp.json").write_bytes(old_timestamp)
    with pytest.raises(BadVersionNumberError):
        site.client(cache).refresh()


def test_a_changed_byte_in_a_target_file_is_refused(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    staged = site.release(tmp_path, "4.1.0")
    repo.refresh([keys.online], now())

    data = bytearray(staged.read_bytes())
    data[10] ^= 0x01  # one bit, same length
    staged.write_bytes(bytes(data))

    client = site.client(tmp_path / "cache")
    client.refresh()
    info = client.get_targetinfo("fw/cv1/stable/texzel-fw-4.1.0.bin")
    with pytest.raises(LengthOrHashMismatchError):
        client.download_target(info, filepath=str(tmp_path / "got.bin"))


def test_a_file_of_another_length_is_refused(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    staged = site.release(tmp_path, "4.1.0")
    repo.refresh([keys.online], now())
    staged.write_bytes(staged.read_bytes() + b"extra")
    client = site.client(tmp_path / "cache")
    client.refresh()
    info = client.get_targetinfo("fw/cv1/stable/texzel-fw-4.1.0.bin")
    with pytest.raises(Exception, match="(?i)length|size|bytes|mismatch"):
        client.download_target(info, filepath=str(tmp_path / "got.bin"))
