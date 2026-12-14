"""Minisign public keys, as the `extensions-verified` delegation needs them.

A minisign public key file has a comment line and one base64 line of 42 bytes: `Ed`, the 8 byte key id and the 32 byte Ed25519 key.
The delegation lists the Ed25519 key as a TUF key and adds `minisign_id`, the key id as minisign prints it (16 hex characters,
upper case, the 8 bytes in reverse order). Together they are the minisign key again, which is what texzel-ext reads back.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from securesystemslib.signer import CryptoSigner, Key, SSlibKey


class MinisignKeyError(ValueError):
    """The file is not a minisign public key."""


@dataclass(frozen=True)
class MinisignKey:
    key_id: str
    raw: bytes

    @classmethod
    def parse(cls, text: str) -> MinisignKey:
        lines = [line.strip() for line in text.strip().splitlines() if line.strip() and not line.startswith("untrusted comment:")]
        if len(lines) != 1:
            raise MinisignKeyError("a minisign public key has one base64 line after its comment")
        try:
            blob = base64.b64decode(lines[0], validate=True)
        except binascii.Error as exc:
            raise MinisignKeyError("the key line is not base64") from exc
        if len(blob) != 42 or blob[:2] != b"Ed":
            raise MinisignKeyError("this is not a minisign public key (42 bytes starting with Ed)")
        return cls(blob[2:10][::-1].hex().upper(), blob[10:])

    @classmethod
    def read(cls, path: Path) -> MinisignKey:
        try:
            return cls.parse(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise MinisignKeyError(f"cannot read {path}: {exc}") from exc
        except MinisignKeyError as exc:
            raise MinisignKeyError(f"{path}: {exc}") from exc

    def tuf_key(self) -> Key:
        """The Ed25519 key as a TUF key that also carries `minisign_id`."""
        base = SSlibKey.from_crypto(Ed25519PublicKey.from_public_bytes(self.raw))
        return Key.from_dict(base.keyid, {**base.to_dict(), "minisign_id": self.key_id})


def _scrypt_params(opslimit: int, memlimit: int) -> tuple[int, int, int]:
    """libsodium's pickparams for scrypt: (N, r, p), as texzel-ext writes the key."""
    opslimit = max(opslimit, 32768)
    r = 8
    if opslimit < memlimit // 32:
        p, max_n = 1, opslimit // (r * 4)
    else:
        p, max_n = 1, memlimit // (r * 128)
    n_log2 = 1
    while n_log2 < 63 and (1 << n_log2) <= max_n // 2:
        n_log2 += 1
    if opslimit >= memlimit // 32:
        p = max(min((opslimit // 4) // (1 << n_log2), 0x3FFFFFFF) // r, 1)
    return 1 << n_log2, r, p


def load_secret(path: Path, password: str) -> tuple[str, CryptoSigner]:
    """Open a minisign secret key file (`texzel ext keygen` writes it) in memory. Returns the key id as minisign prints it and a TUF signer for the same Ed25519 key.

    This is the Texzel extension key. The role `extensions-verified` lists its public half, so the signer can sign the role's metadata. Nothing is written back."""
    try:
        lines = Path(path).read_text(encoding="utf-8").strip().splitlines()
        raw = base64.b64decode(lines[-1], validate=True)
    except (OSError, UnicodeDecodeError, IndexError, binascii.Error) as exc:
        raise MinisignKeyError(f"cannot read the minisign secret key {path}: {exc}") from exc
    if raw[:2] != b"Ed" or len(raw) != 158:
        raise MinisignKeyError(f"{path} is not a minisign secret key")
    kdf, salt, (ops, mem), body = raw[2:4], raw[6:38], struct.unpack("<QQ", raw[38:54]), raw[54:]
    if kdf == b"\0\0":
        plain = body
    else:
        n, r, p = _scrypt_params(ops, mem)
        stream = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=max(128 * n * r * 2, 64 * 1024 * 1024), dklen=104)
        plain = bytes(a ^ b for a, b in zip(body, stream))
    key_id, sk, checksum = plain[:8], plain[8:72], plain[72:]
    if hashlib.blake2b(b"Ed" + key_id + sk, digest_size=32).digest() != checksum:
        raise MinisignKeyError(f"cannot open {path}: wrong passphrase or damaged key file")
    return key_id[::-1].hex().upper(), CryptoSigner(Ed25519PrivateKey.from_private_bytes(sk[:32]))
