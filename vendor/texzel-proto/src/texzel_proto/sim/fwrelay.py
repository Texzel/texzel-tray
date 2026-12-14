"""The firmware update as a relay carries it out, against a simulated recorder (WP-U1): the phone relay stand in of the update tests.

What the phone's installer does (`mcumgr_installer.dart`, docs/bringup-phone-relay.md) in the order it does it: ask the server what is assigned to it, fetch the image
and check the sha256 the server named, refuse an image that is not newer than what the recorder runs, upload over SMP (a cut link resumes where the recorder says it
holds the image), `image test`, `reset`, read the version that runs after the reboot, `image confirm` when it is the one asked for, and say each step to the
server. The server then confirms from the recorder's next report (its capability record carries the new `fw_version`), or calls it a rollback when the old one is back.

Only the transport differs from the phone (UDP on the loopback instead of GATT) and the bootloader (mfbootsim, MCUboot's code, in `nativesim.py`)."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field

from .nativesim import NativeRecorder, version_of
from .smp import LinkLost, Smp, SmpError

CHUNK = 240  # bytes of image in a request (the SMP buffers of native_sim are small; a phone uses the MTU)


def image_version(data: bytes) -> str | None:
    """The version in an MCUboot header, as the server reads it. None when it is not an image."""
    if len(data) < 28:
        return None
    magic, _load, _hdr, _prot, _size, _flags, major, minor, rev, _build = struct.unpack("<IIHHIIBBHI", data[:28])
    return f"{major}.{minor}.{rev}" if magic == 0x96F3B83D else None


def vkey(v: str) -> tuple:
    return tuple(int(p) for p in (version_of(v) + ".0.0").split(".")[:3])


@dataclass
class Result:
    ok: bool
    state: str  # what the relay told the server last: installing, rebooting, failed
    error: str = ""
    running: str = ""  # the version that runs at the end
    resumed_from: list = field(default_factory=list)  # the offsets the recorder said it held when a cut upload was resumed
    requests: int = 0


class CutLink(Exception):
    """Raised by a test's fault hook to stand for the phone walking out of range."""


class FirmwareRelay:
    """`relay` is a tests/devicefix.py Relay (its id, headers and the test client), `wearable` the simulated recorder the server knows (its capability record),
    `device` the native_sim process that really runs the image."""

    def __init__(self, relay, wearable, device: NativeRecorder):
        self.relay, self.wearable, self.device = relay, wearable, device
        self.client, self.headers = relay.rig.client, relay.rig.headers

    # ---- the server's side
    def assigned(self) -> list[dict]:
        r = self.client.get(f"/api/v1/relays/{self.relay.relay_id}/firmware", headers=self.headers)
        assert r.status_code == 200, r.text
        return [u for u in r.json()["updates"] if u["device_id"] == self.wearable.cap.device_id]

    def say(self, state: str, error: str = "") -> None:
        body = {"relay": self.relay.relay_id, "state": state}
        if error:
            body["error"] = error
        r = self.client.post(f"/api/v1/devices/{self.wearable.cap.device_id}/firmware", json=body, headers=self.headers)
        assert r.status_code == 200, r.text

    def fail(self, error: str, **kw) -> Result:
        self.say("failed", error)
        return Result(False, "failed", error, **kw)

    def report_version(self) -> str:
        """The recorder's capability record says what it runs; the relay sends it in its next report (as it does after any reconnect)."""
        running = self.device.running_version()
        self.wearable.cap = self.wearable.cap.model_copy(update={"fw_version": running})
        self.relay.sent_capability.discard(self.wearable.cap.device_id)
        self.relay.report()
        return running

    # ---- the whole update
    def install(self, update: dict, *, fault=None, confirm: bool = True, power_cut_after_test: bool = False) -> Result:
        """Carry out one assigned update. `fault(smp, off)` may raise CutLink before a request (the link goes), `confirm=False` leaves the new image on trial
        (the test boot of an image that never confirms itself), `power_cut_after_test` pulls the battery instead of an orderly reset."""
        self.say("fetching")
        got = self.client.get(update["url"], headers=self.headers)
        if got.status_code != 200:
            return self.fail(f"The server did not give the image ({got.status_code})")
        data = got.content
        if hashlib.sha256(data).hexdigest() != update["sha256"]:
            return self.fail("The image did not match its checksum, so it was not installed")
        new = image_version(data)
        if new is None:
            return self.fail("That file is not a firmware image")
        have = self.device.running_version()
        if vkey(new) == vkey(have):
            return self.fail(f"The recorder already runs {have}")
        if vkey(new) < vkey(have) and not update.get("force"):  # the server only sets `force` when the owner chose a step back
            return self.fail(f"The recorder already runs {have}, an update to {new} would be a step back")
        self.say("installing")
        res = Result(True, "installing")
        err = self.upload(data, update["sha256"], fault, res)
        if err:
            return self.fail(err, resumed_from=res.resumed_from, requests=res.requests)
        link = self.device.link()
        try:
            held = [i for i in link.images() if i["slot"] == 1]
            if not held or version_of(held[0]["version"]) != new:
                return self.fail("The recorder does not hold the image it was sent", resumed_from=res.resumed_from, requests=res.requests)
            link.test(held[0]["hash"])
            self.say("rebooting")
            if power_cut_after_test:
                self.device.power_cut()
            else:
                link.reset()
                self.device.wait_reset()
        finally:
            link.close()
        self.device.power_on()
        running = self.device.running_version()
        res.running = running
        if version_of(running) != new:
            # The bootloader refused or reverted it: the old image is back. The relay reports what the recorder says; the server records the rollback.
            self.report_version()
            return Result(False, "rebooting", f"The recorder came back on {running}", running, res.resumed_from, res.requests)
        if not confirm:
            # The new image failed the relay's health check: it is not confirmed and the recorder is reset, so the bootloader puts the old image back.
            link = self.device.link()
            try:
                link.reset()
                self.device.wait_reset()
            finally:
                link.close()
            self.device.power_on()
            back = self.report_version()
            return Result(False, "rebooting", f"The new image did not confirm, the recorder is back on {back}", running, res.resumed_from, res.requests)
        link = self.device.link()
        try:
            link.confirm()
        finally:
            link.close()
        self.report_version()
        res.state = "rebooting"
        return res

    def upload(self, data: bytes, sha: str, fault, res: Result) -> str:
        """Upload with resume: when the link is cut, reconnect, send the first request again, and carry on from the offset the recorder reports."""
        sha_b = bytes.fromhex(sha)
        smp: Smp | None = None
        off = 0
        tries = 0
        while True:
            try:
                if smp is None:
                    smp = self.device.link()
                    off = smp.upload_start(len(data), sha_b, data[:CHUNK])
                    res.requests += 1
                    if tries:
                        res.resumed_from.append(off)
                while off < len(data):
                    if fault:
                        fault(smp, off)
                    off = smp.upload_next(off, data[off : off + CHUNK])
                    res.requests += 1
                smp.close()
                return ""
            except (CutLink, LinkLost):
                if smp is not None:
                    smp.close()
                smp = None
                tries += 1
                if tries > 3:
                    return "The link kept dropping, the update was stopped"
            except SmpError as e:
                if smp is not None:
                    smp.close()
                return f"The recorder refused the upload ({e})"
