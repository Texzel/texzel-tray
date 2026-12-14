"""The checks the tray makes before it puts one byte of firmware on a recorder. A port of the phone's `firmware_gate.dart`, so the two relays apply one
gate (texzel-fw `docs/ota-ble.md`, texzel `docs/sec14-server-api.md`). Every check that fails ends the update with a reason in plain words, and the relay does not try
that image again.

What the server sends for each image it assigns (`GET /api/v1/relays/<id>/firmware`): the release manifest, as the text the owner's release key signed (`manifest_text`),
its signature (`manifest_sig`, ECDSA P-256 in DER, base64url), and the signed `update_mode` command (`update_mode`, `{name, ctr, exp, wire}`; `wire` is the text for the
recorder). The gate reads only these shapes: the older forms (a manifest as a string, a 64 byte signature, a bare string for `update_mode`) are refused, because no server
sends them. The manifest names the `board`, the `version`, the `sha256` and the `size` of the image and the `key` that signed it (the SHA-256 of the public key, as DER).

The release key is not read from the server for each update. The tray keeps a pin of it (`Store.release_pins`, see `engine.py`), so a server that changes its key can not
hand the tray a release it signed with the new one until the owner says yes (`texzel-tray firmware trust`)."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature

DOMAIN = b"texzel-release-v1"  # what the release key signs, before the manifest text: DOMAIN + 0x00 + text
MIN_BATTERY_PCT = 50  # the firmware's own copy guard: the cable in AND the cell at 50 percent or more


class FirmwareFailure(Exception):
    """An update that must not go on. The message is the owner's words."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def preimage(manifest_text: str) -> bytes:
    return DOMAIN + b"\x00" + manifest_text.encode()


def key_id(pem: str) -> str:
    """The id of a release public key: the SHA-256 of its DER (SubjectPublicKeyInfo), as the server names it."""
    key = serialization.load_pem_public_key(pem.encode())
    return hashlib.sha256(key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def is_release_key(pem: str) -> bool:
    """True when the PEM is an ECDSA P-256 public key, the only kind of release key there is."""
    try:
        key = serialization.load_pem_public_key(pem.encode())
    except (ValueError, TypeError):
        return False
    return isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1)


def _signed_by(manifest_text: str, signature: str, pem: str) -> bool:
    """True when the signature verifies with this key. The server writes ECDSA P-256 in DER, and exactly that is read: minimal integers and no byte after it. A 64 byte
    `r || s` is not what the server writes and is not taken."""
    if not is_release_key(pem):
        return False
    try:
        key = serialization.load_pem_public_key(pem.encode())
        der = _unb64url(signature)
        r, s = decode_dss_signature(der)
    except (ValueError, TypeError):
        return False
    if encode_dss_signature(r, s) != der:  # not the one canonical DER form (a padded integer, a long length, a byte after the end)
        return False
    try:
        key.verify(der, preimage(manifest_text), ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError):
        return False


def parse_version(text: str) -> list[int] | None:
    """`1.2.3` or `v1.2.3-rc1`: the numbers before the first `-` or `+`. A version with a part that is not a number is not read."""
    s = (text or "").strip()
    if s.startswith("v"):
        s = s[1:]
    core = s.replace("+", "-").split("-")[0]
    if not core:
        return None
    out = []
    for p in core.split("."):
        if not p.isdigit():
            return None
        out.append(int(p))
    return out


def compare(a: list[int], b: list[int]) -> int:
    for i in range(max(len(a), len(b))):
        x, y = a[i] if i < len(a) else 0, b[i] if i < len(b) else 0
        if x != y:
            return -1 if x < y else 1
    return 0


def same_version(a: str, b: str) -> bool:
    """The version an image list shows (MCUboot writes `4.1.0` or `4.1.0.0`) against the version of the manifest."""
    pa, pb = parse_version(a), parse_version(b)
    return pa is not None and pb is not None and compare(pa, pb) == 0


@dataclass(frozen=True)
class Approved:
    """What the gate let through: the hash of the image and the manifest's words about it."""

    sha256: str
    version: str
    board: str


def update_wire(update_mode) -> str | None:
    """The text of the signed command that goes to the recorder, as the server sent it. The server sends `{name, ctr, exp, wire}`, and nothing else is read."""
    if isinstance(update_mode, dict) and isinstance(update_mode.get("wire"), str):
        return update_mode["wire"]
    return None


def check(*, image: bytes, assignment: dict, pinned: dict[str, str], board: str, running_version: str, floor: str | None, battery_pct: int | None, charging: bool) -> Approved:
    """Raises FirmwareFailure when the image must not go on the recorder. Returns what was approved when it may.

    `assignment` is one entry of the server's firmware list. `pinned` is the release keys this tray trusts: key id to PEM. `board`, `running_version` and `floor` come from
    the recorder's capability record, `battery_pct` and `charging` from its status."""
    text, sig = assignment.get("manifest_text"), assignment.get("manifest_sig")  # the signed text, and the object `manifest` next to it that is not read
    if not isinstance(text, str) or not isinstance(sig, str):
        raise FirmwareFailure("The server sent no signed release manifest")
    if not pinned:
        raise FirmwareFailure("This tray has no release key of the server to check the update against")
    try:
        m = json.loads(text)
    except ValueError:
        raise FirmwareFailure("The release manifest can not be read") from None
    if not isinstance(m, dict):
        raise FirmwareFailure("The release manifest can not be read")
    named = m.get("key")
    candidates = [pem for kid, pem in pinned.items() if named is None or kid == named]
    if not any(_signed_by(text, sig, pem) for pem in candidates):
        raise FirmwareFailure("The release manifest is not signed by the release key this tray trusts")

    m_board, m_version, m_sha, m_size = m.get("board"), m.get("version"), m.get("sha256"), m.get("size")
    if not (isinstance(m_board, str) and isinstance(m_version, str) and isinstance(m_sha, str) and isinstance(m_size, int) and not isinstance(m_size, bool)):
        raise FirmwareFailure("The release manifest can not be read")
    if m_board != board:
        raise FirmwareFailure(f"This image is for the board {m_board}, and this recorder is the board {board}")
    listed = assignment.get("version")
    if listed is not None and listed != m_version:
        raise FirmwareFailure("The version in the list is not the version in the signed manifest")
    v, running = parse_version(m_version), parse_version(running_version)
    if v is None:
        raise FirmwareFailure("The version in the release manifest can not be read")
    if running is None:
        raise FirmwareFailure("The recorder did not say which version it runs")
    if compare(v, running) <= 0:
        raise FirmwareFailure(f"Version {m_version} is not newer than the version {running_version} on the recorder")
    if floor:
        f = parse_version(floor)
        if f is None or compare(v, f) < 0:
            raise FirmwareFailure(f"Version {m_version} is older than the lowest version {floor} that the recorder takes")

    digest = hashlib.sha256(image).hexdigest()
    if len(image) != m_size or digest != m_sha.lower():
        raise FirmwareFailure("The image does not match the signed release manifest")

    _check_command(update_wire(assignment.get("update_mode")), digest, m)

    if not charging:
        raise FirmwareFailure("Plug in the cable to update")
    if battery_pct is None or battery_pct < MIN_BATTERY_PCT:
        raise FirmwareFailure("Charge the recorder to at least 50 percent to update")
    return Approved(digest, m_version, m_board)


def _check_command(wire: str | None, digest: str, manifest: dict) -> None:
    """The signed `update_mode` carries the SHA-256 of the approved image. The text is the server's and goes to the recorder as it is: the tray reads it only to compare. The
    recorder is the one that checks the signature (Ks) and refuses a forged one before it opens its update door."""
    if wire is None:
        raise FirmwareFailure("The server sent no signed update command")
    try:
        env = json.loads(wire)
    except ValueError:
        raise FirmwareFailure("The signed update command can not be read") from None
    inner = env.get("m") if isinstance(env, dict) else None
    if not isinstance(env, dict) or env.get("cmd") != "signed" or not isinstance(inner, dict) or inner.get("cmd") != "update_mode" or not isinstance(env.get("sig"), str):
        raise FirmwareFailure("The signed update command can not be read")
    sha = inner.get("sha256")
    if not isinstance(sha, str):
        raise FirmwareFailure("The signed update command does not name the image")
    if sha.lower() != digest:
        raise FirmwareFailure("The signed update command is for another image")
    # the server names the board, the version, the size and the target in the signed command. All must be there and must agree with the signed manifest: a command that
    # leaves one out or says another is not for this image.
    for field in ("board", "version", "size"):
        if inner.get(field) != manifest[field] or type(inner.get(field)) is not type(manifest[field]):
            raise FirmwareFailure("The signed update command is for another image")
    if inner.get("target") != "ble":
        raise FirmwareFailure("The signed update command is not for Bluetooth")


def door_refusal(reason) -> str:
    """The words for the reasons a recorder gives when it refuses the signed `update_mode` (texzel-fw `docs/ota-ble.md`)."""
    return {
        "need_cable": "Plug in the cable to update",
        "battery": "Charge the recorder to update",
        "recording": "The recorder is recording. Update when it is not",
        "unsupported": "This recorder can not be updated over Bluetooth",
        "downgrade": "The recorder refuses an older version",
        "bad_image": "The recorder did not accept the image hash",
        "no_hash": "The recorder did not accept the signed update command",
        "role": "The recorder did not accept the signed update command",
        "expired": "The recorder did not accept the signed update command",
        "format": "The recorder did not accept the signed update command",
        "counter": "The recorder did not accept the signed update command",
    }.get(reason, "The recorder refused the update command")


def fingerprint(pem: str) -> str:
    """A key id in groups of four, for the owner to compare with the server's page."""
    kid = key_id(pem)
    return " ".join(kid[i:i + 4] for i in range(0, 32, 4))
