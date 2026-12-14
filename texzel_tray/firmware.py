"""Puts a firmware image on a recorder over Bluetooth with mcumgr's SMP, using `smpclient`. It runs only after the gate (`firmware_gate.py`) passed and the
recorder said `ack` to the signed `update_mode` (texzel-fw `docs/ota-ble.md`), so the SMP service is open for ten minutes.

The steps are the ones the phone's installer takes (`mcumgr_installer.dart`) and `mcumgr image upload`, `image test <hash>`, `reset` take:

1. connect to the SMP service (smpclient reads the buffer size of the recorder and fills each request with it),
2. upload the image. smpclient's first request carries the length and the SHA-256, and the recorder answers with the offset it already holds of that very image, so a cut
   link is resumed by connecting again and calling `upload` again (the recorder checks the first chunk, and the hash at `image test`),
3. read the image list, find the image in the second slot, and `image test` it with the hash the recorder reports,
4. `reset`. The stock bootloader copies the image. The recorder confirms the new image itself after it starts (or the old one stays).

Nothing is confirmed from here (no `image confirm`, no `upgrade=True`). This file has never run on a recorder: it still needs checks on a real board (docs/bringup-tray.md)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Protocol

from .firmware_gate import FirmwareFailure, is_release_key, key_id, same_version

log = logging.getLogger(__name__)

# What the recorder answers when its update gate refuses (texzel-fw docs/ota-ble.md, "The checks, in order").
SMP_REFUSALS = {
    257: "Plug in the cable to update",
    258: "Charge the recorder to update",
    259: "The recorder refused this image: its version is too old",
    260: "The recorder refused this file: it is not a firmware image",
    261: "The recorder refused the image: it is not the image that was approved",
}

Progress = Callable[[int, int], None]


class FirmwareInstaller(Protocol):
    async def install(self, address: str, image: bytes, version: str, progress: Progress) -> None:
        """Upload `image`, start the test boot, and reset. Raises FirmwareFailure with the owner's words when it did not go through."""


async def fetch_release_keys(api) -> dict[str, str]:
    """The server's active release key as `{id: PEM}` (`GET /api/v1/release-keys`). The id is worked out here from the key: an id the server states that does not match its
    key is a key that is not taken. Empty when the server has no key or does not answer."""
    res = await api.get_json("/api/v1/release-keys")
    if not res.ok:
        return {}
    out: dict[str, str] = {}
    for k in res.json.get("keys") or []:
        pem = k.get("public_key") if isinstance(k, dict) else None
        if not isinstance(pem, str) or k.get("state") != "active" or not is_release_key(pem):
            continue
        try:
            kid = key_id(pem)
        except ValueError:
            continue
        if k.get("sha256") in (None, kid):
            out[kid] = pem
    return out


def _rc(e: Exception) -> int | None:
    """The `rc` of the error answer that smpclient carries in `SMPUploadError` (the old and the new error format)."""
    for arg in e.args:
        rc = getattr(arg, "rc", None)
        if rc is None:
            rc = getattr(getattr(arg, "err", None), "rc", None)
        if isinstance(rc, int):
            return rc
    return None


def _default_transport():
    from smpclient.transport.ble import SMPBLETransport

    return SMPBLETransport()


class _Tap:
    """Wraps an smpclient transport and keeps the last frame it received. The recorder refuses an update with its own codes (257 to 261, `ota-ble.md`), which are not in the
    error tables of the `smp` package, so smpclient can not parse that answer and raises `SMPValidationException`. The frame is read here instead, to give the owner the reason."""

    def __init__(self, inner):
        self._inner = inner
        self.last_frame = b""

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def send_and_receive(self, data: bytes) -> bytes:
        self.last_frame = await self._inner.send_and_receive(data)
        return self.last_frame

    async def receive(self) -> bytes:
        self.last_frame = await self._inner.receive()
        return self.last_frame


def _rc_of_frame(frame: bytes) -> int | None:
    """The error code in an SMP answer: `rc` (error format 1) or `err.rc` (format 2). The header is 8 bytes, the body is CBOR."""
    import cbor2

    try:
        body = cbor2.loads(frame[8:])
    except Exception:
        return None
    if not isinstance(body, dict):
        return None
    rc = body.get("rc")
    if rc is None and isinstance(body.get("err"), dict):
        rc = body["err"].get("rc")
    return rc if isinstance(rc, int) and rc else None


class SmpInstaller:
    """`transport_factory` makes one smpclient transport (the Bluetooth one by default). A test gives one that talks to a simulated recorder."""

    def __init__(self, transport_factory: Callable[[], object] | None = None, connect_timeout: float = 20.0, request_timeout: float = 15.0, retries: int = 3, pause: float = 1.0):
        self._make = transport_factory or _default_transport
        self.connect_timeout, self.request_timeout, self.retries, self.pause = connect_timeout, request_timeout, retries, pause

    async def install(self, address: str, image: bytes, version: str, progress: Progress) -> None:
        from smpclient import SMPClient
        from smpclient.exceptions import SMPClientException, SMPUploadError, SMPValidationException
        from smpclient.transport import SMPTransportDisconnected

        try:
            from bleak.exc import BleakError
        except Exception:  # pragma: no cover - bleak is a dependency
            BleakError = OSError  # noqa: N806

        # a link that is cut, a recorder that does not answer, or one that is not found: connect again and go on from what the recorder holds
        again = (TimeoutError, SMPTransportDisconnected, BleakError, OSError, SMPClientException)
        client = None
        uploaded = False
        failures = 0
        try:
            while True:
                try:
                    if client is None:
                        tap = _Tap(self._make())
                        client = SMPClient(tap, address, timeout_s=self.request_timeout)
                        await client.connect(self.connect_timeout)
                    if not uploaded:
                        async for off in client.upload(image, image=0, subsequent_timeout_s=self.request_timeout):
                            progress(off, len(image))
                        uploaded = True
                    digest = await self._held_hash(client, version)
                    await self._test(client, digest)
                    await self._reset(client)
                    return
                except SMPUploadError as e:
                    rc = _rc(e)
                    raise FirmwareFailure(SMP_REFUSALS.get(rc, "The recorder refused the upload") if rc is not None else "The recorder refused the upload") from None
                except FirmwareFailure:
                    raise
                except SMPValidationException:
                    rc = _rc_of_frame(tap.last_frame)  # the recorder's own refusal: it is final, trying again would only get the same answer
                    if rc is not None:
                        raise FirmwareFailure(SMP_REFUSALS.get(rc, "The recorder refused the update")) from None
                    failures += 1
                    await self._drop(client)
                    client = None
                    if failures > self.retries:
                        raise FirmwareFailure("The recorder answered in a way this tray does not understand. The update was stopped") from None
                    await asyncio.sleep(self.pause)
                except again as e:
                    failures += 1
                    log.info("firmware: the link to the recorder broke (%s), try %d of %d", type(e).__name__, failures, self.retries)
                    await self._drop(client)
                    client = None
                    if failures > self.retries:
                        raise FirmwareFailure("The link to the recorder kept breaking. The update was stopped, and the recorder is as it was") from None
                    await asyncio.sleep(self.pause)
        finally:
            await self._drop(client)

    @staticmethod
    async def _drop(client) -> None:
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception:
            pass

    async def _held_hash(self, client, version: str) -> bytes:
        from smpclient.generics import error, success
        from smpclient.requests.image_management import ImageStatesRead

        res = await client.request(ImageStatesRead())
        if error(res) or not success(res):
            raise FirmwareFailure("The recorder did not say which images it holds")
        for state in res.images:
            if state.slot == 1 and state.hash is not None and same_version(state.version, version):
                return bytes(state.hash)
        raise FirmwareFailure("The recorder does not hold the image it was sent")

    async def _test(self, client, digest: bytes) -> None:
        from smpclient.generics import error, success
        from smpclient.requests.image_management import ImageStatesWrite

        res = await client.request(ImageStatesWrite(hash=digest, confirm=False))
        if error(res) or not success(res):
            raise FirmwareFailure("The recorder did not take the image for a test start")

    async def _reset(self, client) -> None:
        """The recorder restarts at once, so an answer may never come. That is the expected end."""
        from smpclient.requests.os_management import ResetWrite

        try:
            await client.request(ResetWrite(), timeout_s=5.0)
        except Exception:
            pass
        await self._drop(client)
