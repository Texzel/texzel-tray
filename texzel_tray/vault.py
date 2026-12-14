"""Where the tray keeps its secrets.

* The token is in the keyring of the operating system (Secret Service or KWallet on Linux, Credential Manager on Windows, Keychain on macOS). When
  there is no keyring, the token stays in the settings file (mode 0600) and the Status window says so.
* The queue (the uploads in flight and the memos that wait) is sealed: AES-256-GCM with a random key. The key is in the keyring too, or in a file next
  to the settings (mode 0600) when there is no keyring. A copy of the settings folder without the keyring opens nothing.

A sealed blob is `TXQ1`, a 12 byte nonce, then the cipher text with its tag. A file that does not start with `TXQ1` is read as plain (an older
version wrote it), and is sealed the next time the tray saves it."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

import keyring
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from keyring.errors import KeyringError

from . import brand

MAGIC = b"TXQ1"



class SealError(Exception):
    """A sealed blob that does not open: the wrong key, or a changed file. Carries no key or content."""


def keyring_available() -> bool:
    try:
        backend = keyring.get_keyring()
    except Exception:
        return False
    name = type(backend).__module__
    return not (name.startswith("keyring.backends.fail") or name.startswith("keyring.backends.null")) and getattr(backend, "priority", 1) > 0


def _get(name: str) -> str | None:
    try:
        return keyring.get_password(brand.get().command, name)
    except (KeyringError, RuntimeError, OSError):
        return None


def _set(name: str, value: str) -> bool:
    try:
        keyring.set_password(brand.get().command, name, value)
        return True
    except (KeyringError, RuntimeError, OSError):
        return False


def _delete(name: str) -> None:
    try:
        keyring.delete_password(brand.get().command, name)
    except (KeyringError, RuntimeError, OSError):
        pass


class Vault:
    """The token and the queue key of one settings folder. The keyring names carry the folder, so two trays on one computer do not meet."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self._name = str(self.home.resolve())
        self._key: bytes | None = None

    # ---- the token
    def read_token(self) -> str:
        return _get(f"token:{self._name}") or ""

    def write_token(self, token: str) -> bool:
        """True when the keyring holds the token now. False means the caller keeps it in the settings file."""
        if not token:
            _delete(f"token:{self._name}")
            return True
        return keyring_available() and _set(f"token:{self._name}", token) and self.read_token() == token

    # ---- the queue key
    @property
    def _key_file(self) -> Path:
        return self.home / "queue.key"

    def key(self) -> bytes:
        if self._key is not None:
            return self._key
        stored = _get(f"queue-key:{self._name}") if keyring_available() else None
        if stored:
            self._key = bytes.fromhex(stored)
            return self._key
        try:
            self._key = bytes.fromhex(self._key_file.read_text().strip())
            return self._key
        except (OSError, ValueError):
            pass
        fresh = secrets.token_bytes(32)
        if keyring_available() and _set(f"queue-key:{self._name}", fresh.hex()) and _get(f"queue-key:{self._name}") == fresh.hex():
            self._key = fresh
            return fresh
        self._key_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(fresh.hex())
        self._key = fresh
        return fresh

    @property
    def key_in_file(self) -> bool:
        return self._key_file.exists()

    def seal(self, data: bytes, context: bytes = b"") -> bytes:
        """`context` names what the blob is for (the file name). A blob moved to another name does not open."""
        nonce = secrets.token_bytes(12)
        return MAGIC + nonce + AESGCM(self.key()).encrypt(nonce, data, context)

    def unseal(self, blob: bytes, context: bytes = b"") -> bytes:
        if not blob.startswith(MAGIC):
            return blob  # written plain by an older version
        try:
            return AESGCM(self.key()).decrypt(blob[4:16], blob[16:], context)
        except Exception:
            raise SealError("the queue does not open with this key") from None

    @staticmethod
    def is_sealed(blob: bytes) -> bool:
        return blob.startswith(MAGIC)
