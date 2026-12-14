"""A small SMP (mcumgr) client over UDP, for the update tests (WP-U1).

The phone relay installs firmware with mcumgr's SMP over Bluetooth (`lib/integrations/texzel/relay/mcumgr_installer.dart` in the app). The firmware's native_sim image
serves the same SMP groups on a UDP socket (texzel-fw `docs/mcumgr-sim.md`), so this client speaks the same messages the phone does: the eight byte header,
a CBOR body, the image management group (state, upload, erase) and the OS group (echo, reset). Only the carrier differs; the GATT service, the MTU and the
notification pacing are what the bring up still has to prove. No CBOR library: the messages use maps, byte strings, text, integers and booleans only."""

from __future__ import annotations

import socket
import struct

OP_READ, OP_READ_RSP, OP_WRITE, OP_WRITE_RSP = 0, 1, 2, 3
GROUP_OS, GROUP_IMG = 0, 1
OS_ECHO, OS_RESET = 0, 5
IMG_STATE, IMG_UPLOAD, IMG_ERASE = 0, 1, 5


class SmpError(Exception):
    """The device answered with an error code (`rc`), or with something that is not SMP."""

    def __init__(self, message: str, rc: int | None = None):
        super().__init__(message)
        self.rc = rc


class LinkLost(Exception):
    """The transport went away (the phone walked out of range, the socket closed). The device is not at fault; the upload can resume."""


# ---------------------------------------------------------------------------- CBOR (RFC 8949), the part SMP uses


def dumps(v) -> bytes:
    def head(major: int, n: int) -> bytes:
        if n < 24:
            return bytes([major << 5 | n])
        if n < 256:
            return bytes([major << 5 | 24, n])
        if n < 65536:
            return bytes([major << 5 | 25]) + struct.pack(">H", n)
        return bytes([major << 5 | 26]) + struct.pack(">I", n)

    if v is True:
        return b"\xf5"
    if v is False:
        return b"\xf4"
    if v is None:
        return b"\xf6"
    if isinstance(v, int):
        return head(0, v) if v >= 0 else head(1, -1 - v)
    if isinstance(v, (bytes, bytearray)):
        return head(2, len(v)) + bytes(v)
    if isinstance(v, str):
        b = v.encode()
        return head(3, len(b)) + b
    if isinstance(v, (list, tuple)):
        return head(4, len(v)) + b"".join(dumps(x) for x in v)
    if isinstance(v, dict):
        return head(5, len(v)) + b"".join(dumps(k) + dumps(x) for k, x in v.items())
    raise TypeError(f"cannot encode {type(v)}")


def loads(data: bytes):
    v, end = _read(data, 0)
    return v


def _read(d: bytes, i: int):
    b = d[i]
    major, info = b >> 5, b & 31
    i += 1
    if info < 24:
        n = info
    elif info == 24:
        n, i = d[i], i + 1
    elif info == 25:
        n, i = struct.unpack(">H", d[i : i + 2])[0], i + 2
    elif info == 26:
        n, i = struct.unpack(">I", d[i : i + 4])[0], i + 4
    elif info == 27:
        n, i = struct.unpack(">Q", d[i : i + 8])[0], i + 8
    elif info == 31:  # indefinite length: maps and arrays end with a break
        n = None
    else:
        raise SmpError(f"unsupported CBOR byte {b:#x}")
    if major == 0:
        return n, i
    if major == 1:
        return -1 - n, i
    if major == 2:
        return bytes(d[i : i + n]), i + n
    if major == 3:
        return d[i : i + n].decode(), i + n
    if major in (4, 5):
        out: list | dict = [] if major == 4 else {}
        count = 0
        while n is None or count < n:
            if n is None and d[i] == 0xFF:
                i += 1
                break
            k, i = _read(d, i)
            if major == 4:
                out.append(k)
            else:
                val, i = _read(d, i)
                out[k] = val
            count += 1
        return out, i
    if major == 7:
        return {20: False, 21: True, 22: None}.get(info, n), i
    raise SmpError(f"unsupported CBOR item {b:#x}")


# ---------------------------------------------------------------------------- the client


class Smp:
    """One SMP session on UDP. `close()` is what a lost link looks like to the caller: the next call raises LinkLost."""

    def __init__(self, host: str = "127.0.0.1", port: int = 1337, timeout: float = 2.0, retries: int = 3):
        self.addr = (host, port)
        self.timeout, self.retries = timeout, retries
        self.sock: socket.socket | None = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(timeout)
        self.seq = 0
        self.sent = 0  # requests sent: a test can cut the link after n of them

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def call(self, op: int, group: int, cmd: int, body: dict | None = None) -> dict:
        if self.sock is None:
            raise LinkLost("the link is closed")
        payload = dumps(body or {})
        self.seq = (self.seq + 1) & 0xFF
        frame = struct.pack(">BBHHBB", op, 0, len(payload), group, self.seq, cmd) + payload
        for _ in range(self.retries):
            self.sent += 1
            self.sock.sendto(frame, self.addr)
            try:
                while True:
                    data, _ = self.sock.recvfrom(4096)
                    if len(data) >= 8 and data[6] == self.seq:
                        break
            except socket.timeout:
                continue
            except OSError as e:
                raise LinkLost(str(e)) from None
            rop, _flags, length, rgroup, _seq, rcmd = struct.unpack(">BBHHBB", data[:8])
            if rgroup != group or rcmd != cmd:
                raise SmpError(f"answer for group {rgroup} id {rcmd}, asked group {group} id {cmd}")
            out = loads(data[8 : 8 + length]) if length else {}
            err = out.get("err") if isinstance(out, dict) else None
            rc = out.get("rc", 0) if isinstance(out, dict) else 0
            if err and err.get("rc"):
                raise SmpError(f"error {err}", err.get("rc"))
            if rc:
                raise SmpError(f"rc {rc}", rc)
            return out
        raise LinkLost("no answer from the device")

    # ---- OS group
    def echo(self, text: str = "hello") -> str:
        return self.call(OP_WRITE, GROUP_OS, OS_ECHO, {"d": text}).get("r", "")

    def reset(self) -> None:
        try:
            self.call(OP_WRITE, GROUP_OS, OS_RESET, {})
        except LinkLost:
            pass  # a device that reboots may not answer

    # ---- image group
    def images(self) -> list[dict]:
        """`image list`: one entry per slot with its version, hash and the flags the bootloader keeps (active, confirmed, pending, permanent)."""
        return self.call(OP_READ, GROUP_IMG, IMG_STATE).get("images", [])

    def test(self, sha: bytes) -> list[dict]:
        """`image test <hash>`: run it once at the next boot; without a confirm the bootloader goes back."""
        return self.call(OP_WRITE, GROUP_IMG, IMG_STATE, {"hash": sha, "confirm": False}).get("images", [])

    def confirm(self, sha: bytes | None = None) -> list[dict]:
        """`image confirm`: with no hash, make the running image permanent; with one, install that image for good."""
        body = {"confirm": True}
        if sha is not None:
            body["hash"] = sha
        return self.call(OP_WRITE, GROUP_IMG, IMG_STATE, body).get("images", [])

    def erase(self, slot: int = 1) -> None:
        self.call(OP_WRITE, GROUP_IMG, IMG_ERASE, {"slot": slot})

    def upload_start(self, size: int, sha: bytes, first: bytes) -> int:
        """The first request of an upload carries the length and the hash. The answer says how much of this very image the device already holds."""
        out = self.call(OP_WRITE, GROUP_IMG, IMG_UPLOAD, {"image": 0, "len": size, "off": 0, "sha": sha, "data": first})
        return out.get("off", 0)

    def upload_next(self, off: int, chunk: bytes) -> int:
        return self.call(OP_WRITE, GROUP_IMG, IMG_UPLOAD, {"off": off, "data": chunk}).get("off", off + len(chunk))
