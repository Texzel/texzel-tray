"""The `extensions-verified` delegation: the Texzel extension keys in targets.json.

The reader is texzel-ext's own `tufkeys` module, loaded from its source folder (see `tufkeys` below), so the two tools are tested against each other.
Every key here is made in memory for the test. Only public minisign keys are needed, and the targets key is a test signer.
"""

from __future__ import annotations

import base64
import os
import sys
import types
from pathlib import Path

import pytest
from conftest import make_repo, now
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from texzel_updates.cli import main
from texzel_updates.minisign import MinisignKey, MinisignKeyError
from texzel_updates.repo import ReleaseError
from texzel_updates.verify import verify_repo

# texzel-ext is a sibling checkout. Its `tufkeys` needs only httpx, tuf and its own `signing`, so the test loads that folder as a package
# without running its __init__ (which pulls in the whole SDK). Set TEXZEL_EXT_SRC to its `src` folder when the checkout is elsewhere.
EXT_SRC = Path(os.environ.get("TEXZEL_EXT_SRC") or Path(__file__).resolve().parents[2] / "texzel-ext" / "src")


@pytest.fixture(scope="module")
def tufkeys():
    package = EXT_SRC / "texzel_ext"
    if not (package / "tufkeys.py").is_file():
        # In CI a missing texzel-ext is an error, so these tests never vanish silently. On a laptop they skip with the reason.
        if os.environ.get("CI"):
            pytest.fail(f"texzel-ext is not at {EXT_SRC}; the CI job must check it out (set TEXZEL_EXT_SRC)")
        pytest.skip(f"texzel-ext is not at {EXT_SRC} (set TEXZEL_EXT_SRC)")
    before = set(sys.modules)
    stub = types.ModuleType("texzel_ext")
    stub.__path__ = [str(package)]
    sys.modules["texzel_ext"] = stub
    try:
        import texzel_ext.tufkeys as module

        yield module
    finally:
        for name in set(sys.modules) - before:
            if name.startswith("texzel_ext"):
                del sys.modules[name]
        sys.modules.pop("texzel_ext", None)


class MiniKey:
    """A minisign public key file, as `texzel ext keygen` writes it. The key id is stored reversed in the file and printed in the usual order."""

    def __init__(self, tmp: Path, name: str):
        self.file_id = os.urandom(8)
        self.key_id = self.file_id[::-1].hex().upper()
        raw = Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.line = base64.b64encode(b"Ed" + self.file_id + raw).decode()
        self.path = tmp / f"{name}.pub"
        self.path.write_text(f"untrusted comment: minisign public key: {self.key_id}\n{self.line}\n")


def delegate(site, tmp, *, add=(), remove=(), replace=False):
    return site.repo.delegate_extensions(
        add=[MinisignKey.read(k.path) for k in add], remove=[k.key_id for k in remove], replace=replace, signers=[site.keys.targets], now=now()
    )


def refresh(site) -> None:
    site.repo.refresh([site.keys.online], now())


def read_keys(tufkeys, site, cache: Path) -> list[str]:
    return tufkeys.fetch_keys([site.base_url], (site.repo.metadata_dir / "1.root.json").read_bytes(), cache)


@pytest.fixture
def site(tmp_path, keys, serve):
    return serve(make_repo(tmp_path / "repo", keys), keys)


# ---- the key file ---------------------------------------------------------------------------------------------------


def test_a_minisign_public_key_gives_its_id_and_raw_key(tmp_path):
    k = MiniKey(tmp_path, "a")
    parsed = MinisignKey.read(k.path)
    assert parsed.key_id == k.key_id and len(parsed.raw) == 32
    assert parsed == MinisignKey.parse(k.line)  # a bare key line works too, as in texzel-ext
    tuf_key = parsed.tuf_key()
    assert tuf_key.keytype == "ed25519" and tuf_key.keyval["public"] == parsed.raw.hex()
    assert tuf_key.unrecognized_fields["minisign_id"] == k.key_id


@pytest.mark.parametrize("text", ["", "untrusted comment: x\n", "not base64 !!\n", base64.b64encode(b"Ed" + b"1" * 20).decode(), base64.b64encode(b"ED" + b"1" * 40).decode()])
def test_a_file_that_is_not_a_minisign_public_key_is_refused(text):
    with pytest.raises(MinisignKeyError):
        MinisignKey.parse(text)


# ---- what texzel-ext reads back -------------------------------------------------------------------------------------


def test_one_extension_key_is_read_back_with_its_minisign_id(site, tmp_path, tufkeys):
    k = MiniKey(tmp_path, "a")
    before = site.repo.load("targets").signed.version
    assert delegate(site, tmp_path, add=[k]) == before + 1
    refresh(site)

    # texzel-ext's client path (python-tuf from the shipped root, over HTTP) returns the key line of the .pub file
    assert read_keys(tufkeys, site, tmp_path / "cache") == [k.line]
    # and the id in targets.json is the one minisign prints, not the file order
    signed = site.repo.load("targets").signed
    role = signed.delegations.roles[tufkeys.ROLE]
    assert role.threshold == 1 and role.terminating and role.paths == ["ext/*"]
    assert [signed.delegations.keys[i].unrecognized_fields["minisign_id"] for i in role.keyids] == [k.key_id]
    assert tufkeys.keys_from_targets(site.repo.metadata_dir / f"{signed.version}.targets.json") == [k.line]
    # texzel-updates' own client still verifies the repository
    verify_repo(site.repo.path, root=site.repo.metadata_dir / "1.root.json")


def test_a_rotation_adds_a_second_key_and_then_removes_the_first(site, tmp_path, tufkeys):
    old, new = MiniKey(tmp_path, "old"), MiniKey(tmp_path, "new")
    cache = tmp_path / "cache"  # one client cache for the whole rotation, so a list that went back would be refused
    delegate(site, tmp_path, add=[old])
    refresh(site)
    assert read_keys(tufkeys, site, cache) == [old.line]

    delegate(site, tmp_path, add=[new])  # both keys sign for a while
    refresh(site)
    assert set(read_keys(tufkeys, site, cache)) == {old.line, new.line}

    delegate(site, tmp_path, remove=[old])
    refresh(site)
    assert read_keys(tufkeys, site, cache) == [new.line]
    # the dropped key is gone from targets.json, not only from the role
    assert len(site.repo.load("targets").signed.delegations.keys) == 1
    assert site.repo.status(now())["extension_keys"] == [new.key_id]
    verify_repo(site.repo.path, root=site.repo.metadata_dir / "1.root.json")


def test_replace_swaps_the_whole_set_in_one_version(site, tmp_path, tufkeys):
    a, b, c = (MiniKey(tmp_path, n) for n in "abc")
    delegate(site, tmp_path, add=[a, b])
    version = delegate(site, tmp_path, add=[c], replace=True)
    refresh(site)
    assert version == site.repo.versions("targets")[-1]
    assert read_keys(tufkeys, site, tmp_path / "cache") == [c.line]


def test_the_same_keys_again_change_nothing(site, tmp_path):
    k = MiniKey(tmp_path, "a")
    first = delegate(site, tmp_path, add=[k])
    assert delegate(site, tmp_path, add=[k]) == first
    assert site.repo.versions("targets")[-1] == first


def test_a_release_and_a_renew_keep_the_delegation(site, tmp_path, tufkeys):
    k = MiniKey(tmp_path, "a")
    delegate(site, tmp_path, add=[k])
    site.release(tmp_path)
    site.repo.renew_targets([site.keys.targets], now())
    refresh(site)
    assert read_keys(tufkeys, site, tmp_path / "cache") == [k.line]
    verify_repo(site.repo.path, root=site.repo.metadata_dir / "1.root.json")


def test_an_unlisted_targets_key_cannot_change_the_delegation(site, tmp_path, keys):
    with pytest.raises(ReleaseError, match="not signed by a key that root trusts"):
        site.repo.delegate_extensions(add=[MinisignKey.read(MiniKey(tmp_path, "a").path)], remove=[], replace=False, signers=[keys.online], now=now())
    assert not site.repo.load("targets").signed.delegations


# ---- refusals ---------------------------------------------------------------------------------------------------------


def test_the_role_never_ends_with_no_key_or_three_keys(site, tmp_path):
    a, b, c = (MiniKey(tmp_path, n) for n in "abc")
    with pytest.raises(ReleaseError, match="give a key to add"):
        delegate(site, tmp_path)
    delegate(site, tmp_path, add=[a])
    with pytest.raises(ReleaseError, match="would have no key"):
        delegate(site, tmp_path, remove=[a])
    with pytest.raises(ReleaseError, match="not in extensions-verified"):
        delegate(site, tmp_path, remove=[b])
    delegate(site, tmp_path, add=[b])
    with pytest.raises(ReleaseError, match="At most 2"):
        delegate(site, tmp_path, add=[c])
    with pytest.raises(ReleaseError, match="--replace takes"):
        delegate(site, tmp_path, add=[c], remove=[a], replace=True)
    assert len(site.repo.load("targets").signed.delegations.keys) == 2  # nothing was half written


def test_one_minisign_id_cannot_name_two_keys(site, tmp_path):
    a = MiniKey(tmp_path, "a")
    delegate(site, tmp_path, add=[a])
    twin = MiniKey(tmp_path, "twin")
    twin.path.write_text(f"untrusted comment: minisign public key: {a.key_id}\n{base64.b64encode(b'Ed' + a.file_id + os.urandom(32)).decode()}\n")
    with pytest.raises(ReleaseError, match="already listed with another key"):
        delegate(site, tmp_path, add=[twin])


# ---- the command line --------------------------------------------------------------------------------------------------


def test_the_command_line_rotates_a_key(tmp_path, fake_vault, capsys, site, tufkeys):
    vault, k = fake_vault, tmp_path / "keys"
    k.mkdir()
    main(["keygen", str(k / "targets.key.age")], env={}, vault=vault)
    # The repository of `site` trusts the test targets key, so the command line signs with that one: register it under a file name.
    vault.signers[k / "targets.key.age"] = site.keys.targets
    old, new = MiniKey(tmp_path, "old"), MiniKey(tmp_path, "new")
    base = ["--repo", str(site.repo.path), "--key", str(k / "targets.key.age")]
    capsys.readouterr()

    assert main(["delegate-extensions", *base, "--add", str(old.path)], env={}, vault=vault) == 0
    assert "targets.json is now version 2. Run refresh next." in capsys.readouterr().out
    assert main(["delegate-extensions", *base, "--add", str(new.path)], env={}, vault=vault) == 0
    assert main(["delegate-extensions", *base, "--add", str(new.path)], env={}, vault=vault) == 0
    assert "already as asked" in capsys.readouterr().out.splitlines()[-1]
    assert main(["delegate-extensions", *base, "--remove", old.key_id.lower()], env={}, vault=vault) == 0
    refresh(site)
    assert read_keys(tufkeys, site, tmp_path / "cache") == [new.line]

    capsys.readouterr()
    assert main(["status", "--repo", str(site.repo.path)], env={}, vault=vault) == 0
    assert f"extension keys: {new.key_id}" in capsys.readouterr().out
    assert main(["delegate-extensions", *base, "--remove", old.key_id], env={}, vault=vault) == 1
    assert "not in extensions-verified" in capsys.readouterr().err
    bad = tmp_path / "bad.pub"
    bad.write_text("not a key\n")
    assert main(["delegate-extensions", *base, "--add", str(bad)], env={}, vault=vault) == 1
    assert "bad.pub" in capsys.readouterr().err
