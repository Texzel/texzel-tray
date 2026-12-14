"""The update side of a recorder, for the firmware relay tests. `texzel_proto.sim` has no signed `update_mode` and no SMP service over Bluetooth (its SMP client
talks UDP to a native_sim build of texzel-fw, which is not part of this tree), so the tray tests have their own small stand in. It is checked against the same document the
firmware is (texzel-fw `docs/ota-ble.md`) and it keeps the same order of events:

1. the signed `update_mode` arrives on the relay link. The recorder checks the server key (Ks) signature, the life of the command, the counter, the hash and the copy guard
   (cable in, cell at 50 percent or more) and answers `ack` or `refused` with a reason,
2. after `ack` an SMP service is open (ten minutes). It speaks real SMP frames (the `smp` package of smpclient, CBOR): the OS parameters, the image list, the upload with
   resume, `image test` and `reset`. A request before `ack` is refused,
3. the upload checks the first chunk (magic, version against the floor and the running version) and `image test` checks the hash of the second slot against the command.

Nothing here is a model of timing, radio loss or the real flash. Those are board checks."""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from dataclasses import dataclass, field

import cbor2
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from smp import header as smphdr
from smpclient.transport import SMPTransportDisconnected
from smpclient.transport.ble import SMPBLETransportDeviceNotFound

from texzel_tray.ble import BleError
from texzel_tray.firmware_gate import key_id
from texzel_tray.testing.simble import SimBleLayer, SimLink

MAGIC = 0x96F3B83D


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def mcuboot(version: str = "0.2.0", size: int = 4096, fill: int = 7) -> bytes:
    """An image with an MCUboot header (the version, the length) and a body."""
    major, minor, rev = (int(x) for x in version.split("."))
    return struct.pack("<IIHHIIBBHI", MAGIC, 0, 32, 0, size, 0, major, minor, rev, 0) + bytes(4) + bytes([fill]) * size


def new_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def public_pem(key: ec.EllipticCurvePrivateKey) -> str:
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


@dataclass
class OwnerKey:
    """The owner's release key on the server: signs a manifest the way `texzel_server/ownersigning.py` does (ECDSA P-256 over `texzel-release-v1` + 0x00 + text, DER)."""

    key: ec.EllipticCurvePrivateKey = field(default_factory=new_key)

    @property
    def pem(self) -> str:
        return public_pem(self.key)

    @property
    def id(self) -> str:
        return key_id(self.pem)

    def manifest(self, board: str, version: str, image: bytes, *, key: str | None = None) -> str:
        return canonical({"board": board, "key": key or self.id, "sha256": hashlib.sha256(image).hexdigest(), "size": len(image), "v": 1, "version": version})

    def sign(self, text: str, raw: bool = False) -> str:
        der = self.key.sign(b"texzel-release-v1\x00" + text.encode(), ec.ECDSA(hashes.SHA256()))
        if raw:  # the 64 byte form the phone's gate reads
            r, s = decode_dss_signature(der)
            return b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        return b64url(der)

    def keys_reply(self) -> dict:
        return {"keys": [{"name": "release-1", "sha256": self.id, "public_key": self.pem, "state": "active"}], "active": self.id}


@dataclass
class ServerKey:
    """Ks: signs the commands to the recorder (`texzel_server/cmdsign.py`)."""

    key: ec.EllipticCurvePrivateKey = field(default_factory=new_key)
    ctr: int = 0

    @property
    def public(self) -> ec.EllipticCurvePublicKey:
        return self.key.public_key()

    def envelope(self, device_id: str, m: dict, *, now: int = 1_790_000_000, life: int = 3600, kid: str = "s", sign_with: ec.EllipticCurvePrivateKey | None = None) -> str:
        self.ctr += 1
        text = canonical(m)
        dev = device_id.encode()
        pre = b"cmd-sig-v1\x00" + kid.encode() + bytes([len(dev)]) + dev + self.ctr.to_bytes(8, "big") + now.to_bytes(8, "big") + (now + life).to_bytes(8, "big") + text.encode()
        r, s = decode_dss_signature((sign_with or self.key).sign(pre, ec.ECDSA(hashes.SHA256())))
        sig = b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        return '{"cmd":"signed","ctr":%d,"exp":%d,"iat":%d,"kid":"%s","m":%s,"sig":"%s"}' % (self.ctr, now + life, now, kid, text, sig)

    def update_command(self, device_id: str, image: bytes, board: str, version: str, **kw) -> dict:
        """What the server puts in `update_mode` of an assignment: `{name, ctr, exp, wire}`."""
        m = {"board": board, "cmd": "update_mode", "confirmed": True, "sha256": hashlib.sha256(image).hexdigest(), "size": len(image), "target": "ble", "version": version}
        m.update(kw.pop("m_over", {}))
        wire = self.envelope(device_id, m, **kw)
        env = json.loads(wire)
        return {"name": "update_mode", "ctr": env["ctr"], "exp": env["exp"], "wire": wire}


# ------------------------------------------------------------------------------ the recorder


class FwRecorder:
    """The update gate of one recorder. Its facts (board, running version, floor, battery, cable) come from the simulated wearable, so the tray reads the same ones."""

    def __init__(self, sim, ks: ServerKey, now: int = 1_790_000_000):
        self.sim, self.ks_public, self.now = sim, ks.public, now
        self.last_ctr = 0
        self.door_open = False
        self.expect_sha = ""
        self.commands: list[dict] = []  # the answers it gave to signed commands
        # the SMP service
        self.slot1 = bytearray()
        self.slot1_len = 0
        self.slot1_sha = ""
        self.connects = 0
        self.frames = 0
        self.uploads_started = 0
        self.image_bytes_received = 0
        self.tested = ""
        self.reset_done = False

    # ---- the signed command
    def signed(self, env: dict) -> dict:
        def answer(note: str, reason: str = "") -> dict:
            out = {"cmd": "update_mode", "note": note, "target": "ble", **({"reason": reason} if reason else {})}
            self.commands.append(out)
            return out

        m = env.get("m") if isinstance(env, dict) else None
        if not isinstance(m, dict) or m.get("cmd") != "update_mode":
            return answer("refused", "format")
        dev = self.sim.cap.device_id.encode()
        pre = (b"cmd-sig-v1\x00" + str(env["kid"]).encode() + bytes([len(dev)]) + dev + env["ctr"].to_bytes(8, "big") + env["iat"].to_bytes(8, "big") + env["exp"].to_bytes(8, "big")
               + canonical(m).encode())
        raw = base64.urlsafe_b64decode(env["sig"] + "=" * (-len(env["sig"]) % 4))
        try:
            from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

            self.ks_public.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")), pre, ec.ECDSA(hashes.SHA256()))
        except Exception:
            return answer("refused", "role")
        if env["exp"] < self.now:
            return answer("refused", "expired")
        if env["ctr"] <= self.last_ctr:
            return answer("refused", "counter")
        sha = m.get("sha256")
        if sha is None:
            return answer("refused", "no_hash")
        if not isinstance(sha, str) or len(sha) != 64 or sha != sha.lower():
            return answer("refused", "bad_image")
        if not self.sim.charging:
            return answer("refused", "need_cable")
        if self.sim.battery_pct < 50:
            return answer("refused", "battery")
        self.last_ctr = env["ctr"]
        self.door_open, self.expect_sha = True, sha
        return answer("ack")

    # ---- the SMP service
    def error(self, req: smphdr.Header, rc: int) -> bytes:
        return self.reply(req, {"err": {"group": int(req.group_id), "rc": rc}})

    def reply(self, req: smphdr.Header, body: dict) -> bytes:
        payload = cbor2.dumps(body, canonical=True)
        h = smphdr.Header(op=smphdr.OP(int(req.op) + 1), version=req.version, flags=smphdr.Flag(0), length=len(payload), group_id=req.group_id, sequence=req.sequence, command_id=req.command_id)
        return bytes(h) + payload

    def running(self) -> str:
        return self.sim.cap.fw_version

    def smp(self, frame: bytes) -> bytes:
        self.frames += 1
        h = smphdr.Header.loads(frame[: smphdr.Header.SIZE])
        body = cbor2.loads(frame[smphdr.Header.SIZE:]) if h.length else {}
        group, cmd = int(h.group_id), int(h.command_id)
        if group == 0 and cmd == 6:  # MCUmgr parameters
            return self.reply(h, {"buf_size": 256, "buf_count": 4})
        if not self.door_open:
            return self.error(h, 11)  # access denied
        if group == 1 and cmd == 0 and int(h.op) == 0:  # image list
            return self.reply(h, {"images": self.images()})
        if group == 1 and cmd == 1:
            return self.upload(h, body)
        if group == 1 and cmd == 0:  # image test
            return self.test(h, body)
        if group == 0 and cmd == 5:  # reset
            self.reset_done = True
            return self.reply(h, {})
        return self.error(h, 8)

    def images(self) -> list[dict]:
        out = [{"slot": 0, "version": self.running() + ".0", "hash": hashlib.sha256(b"running").digest(), "active": True, "confirmed": True, "bootable": True}]
        if self.slot1_len and len(self.slot1) == self.slot1_len:
            hdr = parse_header(bytes(self.slot1[:32]))
            out.append({"slot": 1, "version": hdr[0] if hdr else "0.0.0", "hash": hashlib.sha256(bytes(self.slot1)).digest(), "bootable": True})
        return out

    def upload(self, h: smphdr.Header, body: dict) -> bytes:
        off, data = body.get("off", 0), body.get("data", b"")
        if off == 0:
            if "len" not in body or "sha" not in body:
                return self.error(h, 3)
            if body["sha"].hex() == self.slot1_sha and 0 < len(self.slot1) < self.slot1_len:
                return self.reply(h, {"off": len(self.slot1)})  # the same image again: say how much of it is held (the resume)
            hdr = parse_header(data)
            if hdr is None:
                return self.error(h, 260)  # not an image header
            floor = self.sim.cap.fw_floor
            if (floor and vkey(hdr[0]) < vkey(floor)) or vkey(hdr[0]) <= vkey(self.running()):
                return self.error(h, 259)  # version below the floor, or not newer
            self.uploads_started += 1
            self.slot1, self.slot1_len, self.slot1_sha = bytearray(), body["len"], body["sha"].hex()
        if off != len(self.slot1):
            return self.reply(h, {"off": len(self.slot1)})
        self.slot1 += data
        self.image_bytes_received += len(data)
        out = {"off": len(self.slot1)}
        if len(self.slot1) == self.slot1_len:
            out["match"] = hashlib.sha256(bytes(self.slot1)).hexdigest() == self.slot1_sha
        return self.reply(h, out)

    def test(self, h: smphdr.Header, body: dict) -> bytes:
        got = hashlib.sha256(bytes(self.slot1)).hexdigest()
        if got != self.expect_sha or body.get("hash", b"").hex() != got:
            return self.error(h, 261)  # the slot is not the image the signed command approved
        self.tested = got
        return self.reply(h, {"images": self.images()})


def parse_header(data: bytes) -> tuple[str, int] | None:
    if len(data) < 28:
        return None
    magic, _load, _hdr, _prot, size, _flags, major, minor, rev, _build = struct.unpack("<IIHHIIBBHI", data[:28])
    return (f"{major}.{minor}.{rev}", size) if magic == MAGIC else None


def vkey(v: str) -> tuple:
    return tuple(int(p) for p in (v.split("-")[0] + ".0.0").split(".")[:3])


class FakeSmpTransport:
    """The Bluetooth transport of smpclient (the same calls, `smpclient.transport.SMPTransport`) on a `FwRecorder`. `cut_after` ends the link after that many requests."""

    def __init__(self, recorder: FwRecorder, cut_after: int | None = None):
        self.recorder, self.cut_after, self.sent = recorder, cut_after, 0
        self._reply = b""
        self._buf: int | None = None
        self.mtu = 244

    async def connect(self, address: str, timeout_s: float) -> None:
        if not self.recorder.door_open:
            raise SMPBLETransportDeviceNotFound(f"Device '{address}' not found")  # the service is not in the GATT table
        self.recorder.connects += 1

    async def disconnect(self) -> None:
        pass

    async def send(self, data: bytes) -> None:
        if self.cut_after is not None and self.sent >= self.cut_after:
            raise SMPTransportDisconnected("the link was cut")
        self.sent += 1
        self._reply = self.recorder.smp(data)

    async def receive(self) -> bytes:
        return self._reply

    async def send_and_receive(self, data: bytes) -> bytes:
        await self.send(data)
        return await self.receive()

    def initialize(self, size: int) -> None:
        self._buf = size

    @property
    def max_unencoded_size(self) -> int:
        return self._buf or self.mtu


class Transports:
    """`factory` for `SmpInstaller`: one transport for each connection. `cuts` says after how many requests the first connections end (None: never)."""

    def __init__(self, recorder: FwRecorder, cuts: list[int | None] | None = None):
        self.recorder, self.cuts, self.made = recorder, list(cuts or []), 0

    def __call__(self) -> FakeSmpTransport:
        self.made += 1
        return FakeSmpTransport(self.recorder, self.cuts.pop(0) if self.cuts else None)


class FwSimBleLayer(SimBleLayer):
    """The simulated radio, with a recorder behind each simulated wearable that answers signed `update_mode` commands."""

    def __init__(self, relay_id: str = "tr-test"):
        super().__init__(relay_id)
        self.recorders: dict[str, FwRecorder] = {}

    def attach(self, device_id: str, ks: ServerKey) -> FwRecorder:
        sim = self.devices[device_id][0]
        self.recorders[device_id] = rec = FwRecorder(sim, ks)
        return rec

    async def connect(self, device_id: str, stock: bool = False):
        link = await super().connect(device_id, stock)
        if device_id in self.recorders and not stock:
            link.__class__ = FwLink  # the same link, with the recorder's answer to a signed command added
            link.recorder = self.recorders[device_id]
        return link


class FwLink(SimLink):
    recorder: FwRecorder

    async def write(self, command: dict) -> None:
        if command.get("cmd") == "signed":
            if not self.is_open:
                raise BleError("the link is closed")
            self.push_event(self.recorder.signed(command))  # the answer comes on the event characteristic, as a note
            return
        await super().write(command)
