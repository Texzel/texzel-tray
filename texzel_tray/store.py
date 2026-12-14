"""The tray's own settings and what it has not finished: where the server is, the token, the recorders the owner paired, the relay order of each, the
recording rules, the uploads in flight, the segments waiting for the server's confirmation, and the watch folders. One JSON file, written whole to a
sibling and renamed over the old one, so a kill never leaves half a file. The token is in the keyring of the system (vault.py); only when there is no
keyring does it stay in this file, which is readable by its owner only. The queue (the uploads in flight and the segments to confirm) is in its own
sealed file, `queue.sealed`."""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

from . import brand
from .vault import SealError, Vault

# The signed release list (the texzel-updates repository), as raw files: `<mirror>/metadata/` and `<mirror>/targets/`.
# After the public release a GitHub Pages mirror is added after this one.
DEFAULT_MIRRORS = ["https://raw.githubusercontent.com/Texzel/texzel-updater/main"]


def default_home() -> Path:
    """The settings folder: the variable TRAY_HOME with the brand's prefix (`TEXZEL_TRAY_HOME`), else the platform's own place."""
    b = brand.get()
    env = os.environ.get(b.env_name("TRAY_HOME"))
    if env:
        return Path(env)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", str(Path.home())))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return base / b.command


def write_atomic(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # one temporary file per writer: two threads saving at once (the service loop and the window) must not share it, or the second rename finds it gone
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Store:
    FILE = "state.json"

    def __init__(self, home: Path | str | None = None):
        self.home = Path(home) if home else default_home()
        self.path = self.home / self.FILE
        self.server = ""
        self.token = ""
        self.relay_id = ""
        self.name = ""
        self.paired: dict[str, str] = {}  # recorder id -> the name the owner gave it
        self.addresses: dict[str, str] = {}  # recorder id -> the address this computer's Bluetooth knows it by
        self.orders: dict[str, dict] = {}  # recorder id -> {version, relays}
        self.policy: dict | None = None
        self.policy_version = 0
        self.rules: dict | None = None  # the recording rules as the server last sent them; kept while the server is away
        self.save_battery: list[str] = []  # the recorders the server says are on Save battery: they sync in bursts, the rest as they record
        self.release_pins: dict[str, str] = {}  # the server's firmware release keys this tray trusts: key id (SHA-256 of the DER) to the public key as PEM (firmware_gate.py)
        self.pins: list[str] = []  # `k` and `k2` of the pairing link (pins.py): the server is trusted only when its key matches one
        self.plans: dict[str, dict] = {}  # uploads in flight, by server recording id (sealed on disk)
        self.to_confirm: dict[str, dict] = {}  # recorder id -> {"rec/seq": {rec, seq}} the server holds, not yet confirmed to the recorder (sealed on disk)
        self.folders: list[dict] = []
        self.hold_stock = True
        self.hotkey = False
        self.capture = False  # the tray is a capture source for meetings. Off until the owner turns it on: the server can then ask it to record
        self.update_mirrors: list[str] = list(DEFAULT_MIRRORS)  # where the signed release list is served, in the order to try; empty means no update check at all
        self.update_channel = "stable"  # `stable`, or `beta` to take the beta versions too
        self.vault = Vault(self.home)
        self.queue_error = ""  # words for the owner when the sealed queue did not open
        self.load()

    # ---- the file
    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        for key in self.KEYS + self.QUEUE_KEYS:  # the queue keys in this file are from an older version
            if key in data:
                setattr(self, key, data[key])
        self._token_in_file = bool(self.token)
        if not self.token:
            self.token = self.vault.read_token()
        self._load_queue()

    KEYS = ("server", "token", "relay_id", "name", "paired", "addresses", "orders", "policy", "policy_version", "rules", "save_battery", "pins", "release_pins", "folders", "hold_stock", "hotkey", "capture", "update_mirrors", "update_channel")
    QUEUE_KEYS = ("plans", "to_confirm")
    QUEUE_FILE = "queue.sealed"

    def _load_queue(self) -> None:
        path = self.home / self.QUEUE_FILE
        if not path.exists():
            return
        try:
            data = json.loads(self.vault.unseal(path.read_bytes(), self.QUEUE_FILE.encode()))
        except (OSError, ValueError, SealError):
            self.queue_error = "The queue of unsent recordings did not open. It stays on disk, sealed. The key may have changed."
            return
        for key in self.QUEUE_KEYS:
            if key in data:
                setattr(self, key, data[key])

    @property
    def token_storage(self) -> str:
        """`keyring`, `file` (no keyring on this computer: the status says so) or empty when there is no token."""
        return "" if not self.token else ("file" if self._token_in_file else "keyring")

    def save(self) -> None:
        in_keyring = self.vault.write_token(self.token)  # an empty token removes the entry
        self._token_in_file = bool(self.token) and not in_keyring
        state = {k: getattr(self, k) for k in self.KEYS}
        if self.token and not self._token_in_file:
            state["token"] = ""  # the keyring holds it
        write_atomic(self.path, json.dumps(state, sort_keys=True, indent=1).encode())
        if not self.queue_error:  # never overwrite a queue that did not open: its owner may bring the key back
            queue = json.dumps({k: getattr(self, k) for k in self.QUEUE_KEYS}, sort_keys=True).encode()
            write_atomic(self.home / self.QUEUE_FILE, self.vault.seal(queue, self.QUEUE_FILE.encode()))

    @property
    def is_paired(self) -> bool:
        return bool(self.server and self.token and self.relay_id)

    def update_mirror_order(self) -> list[str]:
        """The servers of the signed release list in the order to try them: the owner's own server (it mirrors the list), then the settings.
        An empty setting turns update checks off. A server that has no mirror yet is passed over like any server that is down."""
        if not self.update_mirrors:
            return []
        return ([f"{self.server.rstrip('/')}/updates"] if self.is_paired else []) + list(self.update_mirrors)

    def unpair(self) -> None:
        self.server = self.token = self.relay_id = self.name = ""
        self.pins = []
        self.release_pins = {}
        self.orders.clear()
        self.policy, self.policy_version, self.rules, self.save_battery = None, 0, None, []
        self.save()

    def order_of(self, device_id: str) -> list[str]:
        o = self.orders.get(device_id)
        return list(o["relays"]) if isinstance(o, dict) else []
