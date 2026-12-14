"""Private keys live in age encrypted files. They are opened in memory and never written back in clear.

`KeyVault` is the small interface the command line needs. `AgeVault` is the real one (pyrage, passphrase mode).
The files are standard age files, so `age --decrypt key.age` opens them too. Tests use their own vault.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable, Protocol

import pyrage
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from securesystemslib.signer import CryptoSigner, Signer, SSlibKey

KEY_SUFFIX = ".key.age"
PUB_SUFFIX = ".pub.json"


class VaultError(Exception):
    """A key file is missing, has the wrong passphrase or is not a key."""


class KeyVault(Protocol):
    def create(self, key_path: Path) -> SSlibKey: ...

    def load_signer(self, key_path: Path) -> Signer: ...


def pub_path(key_path: Path) -> Path:
    """`root-a.key.age` has its public half in `root-a.pub.json`, next to it."""
    name = key_path.name
    stem = name[: -len(KEY_SUFFIX)] if name.endswith(KEY_SUFFIX) else name
    return key_path.with_name(stem + PUB_SUFFIX)


def write_public(key_path: Path, key: SSlibKey) -> Path:
    target = pub_path(key_path)
    target.write_text(json.dumps({"keyid": key.keyid, **key.to_dict()}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target


def read_public(path: Path) -> SSlibKey:
    """Read a `.pub.json` file written by `keygen`."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        keyid = data.pop("keyid")
        return SSlibKey.from_dict(keyid, data)
    except (OSError, KeyError, ValueError) as exc:
        raise VaultError(f"{path} is not a public key file: {exc}") from exc


def fingerprint(key: SSlibKey) -> str:
    """The key id is the SHA-256 of the key's canonical form, so it is the fingerprint to write in keys.md."""
    return key.keyid


class AgeVault:
    """Passphrase protected age files. `passphrase` is asked once per key file."""

    def __init__(self, passphrase: Callable[[Path], str]):
        self._passphrase = passphrase

    def create(self, key_path: Path) -> SSlibKey:
        key_path = Path(key_path)
        signer = CryptoSigner.generate_ed25519()
        encrypted = pyrage.passphrase.encrypt(signer.private_bytes, self._passphrase(key_path))
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # refuses to overwrite a key
        with os.fdopen(fd, "wb") as handle:
            handle.write(encrypted)
        write_public(key_path, signer.public_key)
        return signer.public_key

    def load_signer(self, key_path: Path) -> Signer:
        key_path = Path(key_path)
        try:
            encrypted = key_path.read_bytes()
        except OSError as exc:
            raise VaultError(f"cannot read key file {key_path}: {exc}") from exc
        try:
            pem = pyrage.passphrase.decrypt(encrypted, self._passphrase(key_path))
        except pyrage.DecryptError as exc:
            raise VaultError(f"cannot open {key_path}: wrong passphrase or not an age file") from exc
        try:
            signer = CryptoSigner(load_pem_private_key(pem, None))
        except (ValueError, TypeError) as exc:
            raise VaultError(f"{key_path} does not hold a private key: {exc}") from exc
        if signer.public_key.keytype != "ed25519":
            raise VaultError(f"{key_path} is a {signer.public_key.keytype} key. Texzel uses Ed25519 for every role.")
        return signer


def passphrase_from(passphrase_file: Path | None, env: dict[str, str], prompt: Callable[[str], str]) -> Callable[[Path], str]:
    """Where the passphrase comes from: a file (a systemd credential), the environment, or a prompt."""

    def get(key_path: Path) -> str:
        if passphrase_file:
            return Path(passphrase_file).read_text(encoding="utf-8").rstrip("\r\n")
        if env.get("TEXZEL_UPDATES_PASSPHRASE"):
            return env["TEXZEL_UPDATES_PASSPHRASE"]
        return prompt(f"Passphrase for {key_path.name}: ")

    return get
