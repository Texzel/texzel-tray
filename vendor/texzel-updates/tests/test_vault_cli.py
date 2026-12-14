"""Key files, the command line and the settings."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pyrage
import pytest
from conftest import now
from securesystemslib.signer import CryptoSigner

from texzel_updates.cli import main
from texzel_updates.config import Settings
from texzel_updates.vault import AgeVault, VaultError, passphrase_from, pub_path, read_public

COMMIT = "0123456789abcdef0123456789abcdef01234567"
PEM_MARK = b"BEGIN " + b"PRIVATE KEY"  # the scrub check would flag the whole phrase


@pytest.fixture
def vault():
    return AgeVault(lambda path: "correct horse")


# ---- the key files ------------------------------------------------------------------------------------------------


def test_a_key_file_is_age_encrypted_and_opens_with_the_passphrase(tmp_path, vault):
    path = tmp_path / "root-a.key.age"
    public = vault.create(path)
    raw = path.read_bytes()
    assert raw.startswith(b"age-encryption.org/v1")
    assert b"PRIVATE" not in raw and b"BEGIN" not in raw
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    # It is a standard age file: the age format opens it with the same passphrase.
    assert PEM_MARK in pyrage.passphrase.decrypt(raw, "correct horse")

    signer = vault.load_signer(path)
    assert signer.public_key.keyid == public.keyid
    signature = signer.sign(b"payload")
    read_public(pub_path(path)).verify_signature(signature, b"payload")

    # A key is never overwritten, a wrong passphrase is refused, and so is a file that is not age.
    with pytest.raises(FileExistsError):
        vault.create(path)
    with pytest.raises(VaultError, match="wrong passphrase"):
        AgeVault(lambda p: "nope").load_signer(path)
    plain = tmp_path / "plain.key.age"
    plain.write_text("not an age file")
    with pytest.raises(VaultError):
        vault.load_signer(plain)
    with pytest.raises(VaultError, match="cannot read"):
        vault.load_signer(tmp_path / "missing.key.age")


def test_a_non_ed25519_key_is_refused(tmp_path):
    rsa = CryptoSigner.generate_rsa()
    path = tmp_path / "rsa.key.age"
    path.write_bytes(pyrage.passphrase.encrypt(rsa.private_bytes, "pw"))
    with pytest.raises(VaultError, match="Ed25519 for every role"):
        AgeVault(lambda p: "pw").load_signer(path)


def test_passphrase_sources(tmp_path):
    prompts = []
    file = tmp_path / "pw"
    file.write_text("from-file\n")
    key = Path("a.key.age")
    assert passphrase_from(file, {"TEXZEL_UPDATES_PASSPHRASE": "env"}, prompts.append)(key) == "from-file"
    assert passphrase_from(None, {"TEXZEL_UPDATES_PASSPHRASE": "env"}, prompts.append)(key) == "env"
    assert passphrase_from(None, {}, lambda text: prompts.append(text) or "typed")(key) == "typed"
    assert prompts == ["Passphrase for a.key.age: "]


# ---- the settings -------------------------------------------------------------------------------------------------


def test_settings_order_is_default_then_toml_then_env_then_flag(tmp_path):
    toml = tmp_path / "c.toml"
    toml.write_text('repo = "/from/toml"\ntarget_base_url = "https://toml.example/targets"\n[expiry_days]\ntimestamp = 3\n')
    assert Settings.load(env={}).repo == Path("repo")
    from_toml = Settings.load(toml, env={})
    assert (from_toml.repo, from_toml.target_base_url, from_toml.expiry.timestamp, from_toml.expiry.root) == (
        Path("/from/toml"), "https://toml.example/targets", 3, 365)
    assert Settings.load(toml, env={"TEXZEL_UPDATES_REPO": "/from/env"}).repo == Path("/from/env")
    assert Settings.load(toml, env={"TEXZEL_UPDATES_REPO": "/from/env"}, repo="/from/flag").repo == Path("/from/flag")
    assert Settings.load(env={"TEXZEL_UPDATES_CONFIG": str(toml)}).repo == Path("/from/toml")


# ---- the whole flow through the command line, with real age files ---------------------------------------------------


def run(argv, vault, capsys, env=None):
    code = main([str(a) for a in argv], env=env if env is not None else {}, vault=vault)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_command_line_end_to_end(tmp_path, fake_vault, serve, keys, capsys):
    vault = fake_vault
    k = tmp_path / "keys"
    k.mkdir()
    repo = tmp_path / "repo"
    code, out, _ = run(["keygen", *(k / f"{n}.key.age" for n in ("root-a", "root-b", "root-c", "targets", "online"))], vault, capsys)
    assert code == 0 and out.count("key id") == 5

    # init with only one root key: the root waits.
    init = ["init", "--repo", repo, "--root-pub", k / "root-a.pub.json", "--root-pub", k / "root-b.pub.json", "--root-pub", k / "root-c.pub.json",
            "--targets-pub", k / "targets.pub.json", "--online-pub", k / "online.pub.json"]
    code, out, _ = run([*init, "--key", k / "root-a.key.age", "--key", k / "targets.key.age", "--key", k / "online.key.age"], vault, capsys)
    assert code == 0 and "has 1 of 2 signatures" in out
    code, out, _ = run(["status", "--repo", repo], vault, capsys)
    assert "pending root version 1: 1 of 2" in out
    code, out, _ = run(["sign", "--repo", repo, "--key", k / "root-b.key.age"], vault, capsys)
    assert code == 0 and "is signed by enough keys and is live" in out

    # stage, serve, add, refresh, verify.
    release = tmp_path / "texzel-fw-4.1.0.bin"
    release.write_bytes(b"image bytes" * 100)
    spec = ["--part", "fw", "--board", "cv1", "--version", "4.1.0", "--channel", "stable", "--commit", COMMIT, "--security", "--floor", "4.1.0",
            "--requires", "proto=1", "--requires", "server_api=>=1.2", release]
    from texzel_updates.repo import Repository

    site = serve(Repository(repo), keys)
    code, out, _ = run(["add", "--repo", repo, "--target-base-url", site.base_url + "/targets", "--key", k / "targets.key.age", *spec], vault, capsys)
    assert code == 1  # not live yet
    code, out, err = run(["stage", "--repo", repo, *spec], vault, capsys)
    assert code == 0 and "/targets/fw/cv1/stable/" in out
    code, out, err = run(["add", "--repo", repo, "--target-base-url", site.base_url + "/targets", "--key", k / "targets.key.age", *spec], vault, capsys)
    assert code == 0, err
    code, out, err = run(["refresh", "--repo", repo, "--key", k / "online.key.age"], vault, capsys)
    assert code == 0 and "snapshot version 2 and timestamp version 2" in out, err

    code, out, err = run(["verify", "--repo", repo], vault, capsys)
    assert code == 0 and "1 targets download and match" in out, err
    code, out, err = run(["verify", "--url", site.base_url, "--root", repo / "metadata/1.root.json"], vault, capsys)
    assert code == 0, err
    code, out, _ = run(["status", "--repo", repo, "--json"], vault, capsys)
    info = json.loads(out)
    assert info["targets"]["fw/cv1/stable/texzel-fw-4.1.0.bin"]["floor"] == "4.1.0"
    assert info["roles"]["timestamp"]["days_left"] > 6.9

    code, out, _ = run(["bundle", "--repo", repo, tmp_path / "b.tar"], vault, capsys)
    assert code == 0 and (tmp_path / "b.tar").exists()


def test_time_travel_flag_and_a_wrong_key_give_a_clear_error(tmp_path, fake_vault, capsys):
    vault = fake_vault
    k = tmp_path / "keys"
    k.mkdir()
    run(["keygen", *(k / f"{n}.key.age" for n in ("a", "b", "c", "t", "o"))], vault, capsys)
    repo = tmp_path / "repo"
    base = ["--repo", repo, "--root-pub", k / "a.pub.json", "--root-pub", k / "b.pub.json", "--root-pub", k / "c.pub.json", "--targets-pub", k / "t.pub.json", "--online-pub", k / "o.pub.json"]
    keys_ = [x for n in "abto" for x in ("--key", k / f"{n}.key.age")]
    code, out, err = run(["init", *base, *keys_, "--now", "2026-01-01T00:00:00"], vault, capsys)
    assert code == 0
    code, out, _ = run(["status", "--repo", repo, "--now", "2026-01-10T00:00:00"], vault, capsys)
    assert "timestamp" in out and "EXPIRED" in out  # nine days after signing, the 7 day timestamp is gone
    code, out, err = run(["refresh", "--repo", repo, "--key", k / "t.key.age", "--now", "2026-01-10T00:00:00"], vault, capsys)
    assert code == 1 and "error:" in err and "online key" in err
    code, out, err = run(["refresh", "--repo", repo, "--key", k / "o.key.age", "--now", "2026-01-10T00:00:00"], vault, capsys)
    assert code == 0 and "timestamp version 2" in out
    code, out, err = run(["refresh", "--repo", repo, "--key", k / "missing.key.age"], vault, capsys)
    assert code == 1 and "cannot read key file" in err


def test_the_command_line_reads_the_passphrase_from_a_file(tmp_path, capsys):
    pw = tmp_path / "pw"
    pw.write_text("from a credential\n")
    code = main(["keygen", "--passphrase-file", str(pw), str(tmp_path / "x.key.age")], env={})
    assert code == 0
    assert PEM_MARK in pyrage.passphrase.decrypt((tmp_path / "x.key.age").read_bytes(), "from a credential")
    # And an unreadable passphrase file fails with a message, not a trace.
    code = main(["keygen", "--passphrase-file", str(tmp_path / "none"), str(tmp_path / "y.key.age")], env={})
    assert code == 1
    assert "none" in capsys.readouterr().err
