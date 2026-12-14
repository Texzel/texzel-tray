"""The revocation list as a target of the `extensions-verified` role (`revoke-list`).

The reader is texzel-ext's `tufkeys.fetch_revoked`, loaded from the sibling checkout (see test_delegate_extensions). The Texzel extension key here is made
fresh in the test with texzel-ext's own `keygen`, so the secret key file has the real minisign layout. No real key is read or written.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from conftest import FakeVault, now
from test_delegate_extensions import tufkeys  # noqa: F401  (a fixture)
from test_delegate_extensions import MiniKey, delegate, refresh, site  # noqa: F401  (fixtures and helpers)

from texzel_updates.cli import main
from texzel_updates.minisign import MinisignKey, MinisignKeyError, load_secret
from texzel_updates.repo import REVOKED_TARGET, ReleaseError
from texzel_updates.verify import verify_repo

FAST = (32768, 8 * 1024 * 1024)
ENTRY = "  - id: io.github.mallory.notes\n    version: 0.4.1\n    sha256: " + "9" * 64 + "\n    reason: Sends transcripts to a host it does not declare.\n    at: 2026-12-05\n"


class ExtKey:
    """A Texzel extension key: a minisign secret key file and its public file, made by texzel-ext's keygen."""

    def __init__(self, tufkeys, tmp: Path, name: str = "ext", password: str = "", limits=FAST):
        self.secret, self.pub = tmp / f"{name}.key", tmp / f"{name}.pub"
        self.key_id = tufkeys.signing.keygen(self.secret, self.pub, password, limits=limits)
        self.password = password
        self.line = tufkeys.signing.key_text_for_index(self.pub)
        self.signer = load_secret(self.secret, password)[1]


def lst(version: int, *, expires: str | None = None, signed: str | None = None, entries: str = ENTRY) -> str:
    head = f"version: {version}\n"
    head += f"signed: {signed}\n" if signed else ""
    head += f"expires: {expires}\n" if expires else ""
    return head + "revoked:\n" + entries


def stamp(delta: timedelta) -> str:
    return (now() + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def root_of(site) -> bytes:
    return (site.repo.metadata_dir / "1.root.json").read_bytes()


def fetch(tufkeys, site, cache: Path):
    return tufkeys.fetch_revoked([site.base_url], root_of(site), cache)


def with_role(site, tmp_path, tufkeys, **kw) -> ExtKey:
    key = ExtKey(tufkeys, tmp_path, **kw)
    site.repo.delegate_extensions(add=[MinisignKey.read(key.pub)], remove=[], replace=False, signers=[site.keys.targets], now=now())
    return key


def publish(site, key: ExtKey, text: str, **kw):
    result = site.repo.publish_revoked(text, signers=[key.signer], now=now(), **kw)
    refresh(site)
    return result


# ---- the key file -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("password,limits", [("", FAST), ("a long test passphrase", FAST), ("another one", (1048576, 8388608))])
def test_the_minisign_secret_key_opens_and_matches_its_public_key(tufkeys, tmp_path, password, limits):
    key = ExtKey(tufkeys, tmp_path, password=password, limits=limits)
    key_id, signer = load_secret(key.secret, password)
    assert key_id == key.key_id
    assert signer.public_key.keyid == MinisignKey.read(key.pub).tuf_key().keyid


def test_a_wrong_passphrase_or_a_file_that_is_no_secret_key_is_refused(tufkeys, tmp_path):
    key = ExtKey(tufkeys, tmp_path, password="right", limits=FAST)
    with pytest.raises(MinisignKeyError, match="wrong passphrase"):
        load_secret(key.secret, "wrong")
    with pytest.raises(MinisignKeyError, match="not a minisign secret key"):
        load_secret(key.pub, "")


# ---- publishing and reading back --------------------------------------------------------------------------------------


def test_the_list_is_published_and_texzel_ext_reads_it_as_fresh(site, tmp_path, tufkeys):
    key = with_role(site, tmp_path, tufkeys)
    assert publish(site, key, lst(1)) == (1, 1)  # no `expires`: the nightly refresh supplies the freshness
    status = fetch(tufkeys, site, tmp_path / "cache")
    assert status.fresh and status.version == 1 and status.notice() == ""
    assert [e["id"] for e in status.entries] == ["io.github.mallory.notes"]
    # texzel-updates' own client and the bundle see the list too
    assert REVOKED_TARGET in verify_repo(site.repo.path, root=site.repo.metadata_dir / "1.root.json").targets
    bundle = tmp_path / "all.tar"
    assert any(name.endswith(".revoked.yaml") for name in site.repo.bundle(bundle))
    assert site.repo.status(now())["revoked_list"]["version"] == 1


def test_the_nightly_refresh_alone_keeps_the_list_fresh_with_nobody_signing_it_again(site, tmp_path, tufkeys):
    key = with_role(site, tmp_path, tufkeys)
    publish(site, key, lst(1))
    cache = tmp_path / "cache"
    assert fetch(tufkeys, site, cache).fresh
    role_version = site.repo.load(tufkeys.ROLE).signed.version
    for _ in range(3):
        refresh(site)  # the box's online timer: new snapshot and timestamp only
    assert site.repo.load(tufkeys.ROLE).signed.version == role_version
    assert fetch(tufkeys, site, cache).fresh
    site.release(tmp_path)  # a release changes targets.json and keeps the delegated role
    refresh(site)
    assert fetch(tufkeys, site, cache).fresh and fetch(tufkeys, site, cache).version == 1


def test_a_new_list_needs_the_extension_key_and_a_higher_version(site, tmp_path, tufkeys, keys):
    key = with_role(site, tmp_path, tufkeys)
    publish(site, key, lst(1))
    cache = tmp_path / "cache"
    fetch(tufkeys, site, cache)
    newer = lst(2, entries=ENTRY + ENTRY.replace("0.4.1", "0.5.0").replace("9" * 64, "8" * 64))
    assert publish(site, key, newer) == (2, 2)
    status = fetch(tufkeys, site, cache)
    assert status.fresh and status.version == 2 and len(status.entries) == 2
    # the same text again changes nothing, an older or equal version is refused, and so is a key that is not the role's
    before = site.repo.versions(tufkeys.ROLE)
    assert site.repo.publish_revoked(newer, signers=[key.signer], now=now()) == (2, 2)
    assert site.repo.versions(tufkeys.ROLE) == before
    with pytest.raises(ReleaseError, match="must never go back"):
        site.repo.publish_revoked(lst(2, entries=""), signers=[key.signer], now=now())
    with pytest.raises(ReleaseError, match="does not belong to extensions-verified"):
        site.repo.publish_revoked(lst(3), signers=[keys.targets], now=now())
    assert site.repo.versions(tufkeys.ROLE) == before


def test_an_expires_beyond_90_days_is_refused_before_it_is_signed(site, tmp_path, tufkeys):
    key = with_role(site, tmp_path, tufkeys)
    with pytest.raises(ReleaseError, match="more than 90 days"):
        site.repo.publish_revoked(lst(1, expires=stamp(timedelta(days=365))), signers=[key.signer], now=now())
    with pytest.raises(ReleaseError, match="more than 90 days"):  # signed long ago does not help: the cap is from the signing time
        site.repo.publish_revoked(lst(1, signed=stamp(timedelta(days=-10)), expires=stamp(timedelta(days=100))), signers=[key.signer], now=now())
    assert not site.repo.versions(tufkeys.ROLE)
    assert publish(site, key, lst(1, signed=stamp(timedelta()), expires=stamp(timedelta(days=60)))) == (1, 1)
    assert fetch(tufkeys, site, tmp_path / "cache").fresh


@pytest.mark.parametrize("text,message", [("revoked: []\n", "no `version`"), ("version: 0\nrevoked: []\n", "whole number"), ("version: 1\nrevoked:\n  - id: x\n", "64 lower case"),
                                          ("version: 1\nexpires: 2020-01-01T00:00:00Z\nrevoked: []\n", "in the past"), ("version: [\n", "not valid YAML")])
def test_a_list_texzel_ext_would_refuse_is_not_published(site, tmp_path, tufkeys, text, message):
    key = with_role(site, tmp_path, tufkeys)
    with pytest.raises(ReleaseError, match=message):
        site.repo.publish_revoked(text, signers=[key.signer], now=now())


def test_a_role_that_was_never_delegated_cannot_take_a_list(site, tmp_path, tufkeys):
    key = ExtKey(tufkeys, tmp_path)
    with pytest.raises(ReleaseError, match="Run delegate-extensions"):
        site.repo.publish_revoked(lst(1), signers=[key.signer], now=now())


def test_a_replayed_older_timestamp_is_stale_and_keeps_the_newer_list(site, tmp_path, tufkeys):
    key = with_role(site, tmp_path, tufkeys)
    publish(site, key, lst(1))
    old = (site.repo.metadata_dir / "timestamp.json").read_bytes()
    publish(site, key, lst(2))
    cache = tmp_path / "cache"
    assert fetch(tufkeys, site, cache).version == 2
    (site.repo.metadata_dir / "timestamp.json").write_bytes(old)
    status = fetch(tufkeys, site, cache)
    assert not status.fresh and status.version == 2 and "older" in status.reason


def test_a_key_rotation_needs_the_list_signed_again_and_refresh_says_so(site, tmp_path, tufkeys):
    old = with_role(site, tmp_path, tufkeys, name="old")
    publish(site, old, lst(1))
    new = ExtKey(tufkeys, tmp_path, "new")
    site.repo.delegate_extensions(add=[MinisignKey.read(new.pub)], remove=[old.key_id], replace=False, signers=[site.keys.targets], now=now())
    site.repo.warnings.clear()
    refresh(site)
    assert any("not signed by the current extension keys" in w for w in site.repo.warnings)
    # the snapshot still lists the role (a client refuses a snapshot that drops it), and the new key signs the list again
    assert site.repo.load("snapshot").signed.meta[f"{tufkeys.ROLE}.json"].version == 1
    assert publish(site, new, lst(2)) == (2, 2)
    site.repo.warnings.clear()
    refresh(site)
    assert not site.repo.warnings
    assert fetch(tufkeys, site, tmp_path / "cache").version == 2


# ---- the command ------------------------------------------------------------------------------------------------------


def test_the_command_signs_with_the_minisign_secret_key_and_the_passphrase_from_the_environment(site, tmp_path, tufkeys):
    key = with_role(site, tmp_path, tufkeys, name="cli", password="test passphrase")
    file = tmp_path / "revoked.yaml"
    file.write_text(lst(1))
    argv = ["revoke-list", "--repo", str(site.repo.path), "--file", str(file), "--key", str(key.secret)]
    assert main(argv, env={"TEXZEL_UPDATES_PASSPHRASE": "test passphrase"}, vault=FakeVault()) == 0
    assert main(argv, env={"TEXZEL_UPDATES_PASSPHRASE": "wrong"}, vault=FakeVault()) == 1
    assert main(["refresh", "--repo", str(site.repo.path), "--key", "online.key.age"], env={}, vault=_Online(site)) == 0
    status = fetch(tufkeys, site, tmp_path / "cache")
    assert status.fresh and status.version == 1
    assert main(["status", "--repo", str(site.repo.path)], env={}, vault=FakeVault()) == 0


class _Online(FakeVault):
    def __init__(self, site):
        super().__init__()
        self.site = site

    def load_signer(self, key_path):
        return self.site.keys.online
