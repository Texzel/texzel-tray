"""The key check of the encrypted connection. The pairing link holds two pins: `k`, the key the server uses, and `k2`, the next key.
A pin is `base64url(SHA-256(SubjectPublicKeyInfo))` without padding, the same value the server prints (`texzel-server tls fingerprint`).

The tray trusts a server only when the key of its certificate matches a pin. The check runs inside the connection, after the TLS handshake and before
the first byte of the request, so a wrong server never receives the token. The pin is the whole proof: the chain, the name and the CA are not used,
because the owner's own CA is not on the computer's trust list. The check does refuse a certificate that is not yet valid or has ended."""

from __future__ import annotations

import re
import ssl
from base64 import urlsafe_b64encode
from collections.abc import Iterable
from datetime import UTC, datetime
from hashlib import sha256

import httpcore
import httpx
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from httpcore._backends.anyio import AnyIOBackend

PIN_FORMAT = re.compile(r"^[A-Za-z0-9_-]{43}$")

MISMATCH_TEXT = "This server's certificate changed. Pair again."


class PinMismatch(Exception):
    """The server's key matches no pin, or its certificate is out of date. Carries no address, key or token."""


def spki_pin(cert_der: bytes) -> str:
    cert = x509.load_der_x509_certificate(cert_der)
    spki = cert.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return urlsafe_b64encode(sha256(spki).digest()).decode().rstrip("=")


def clean_pins(values: Iterable[str]) -> list[str]:
    """The well formed pins, in order, once each. A link with a bad pin keeps the good one."""
    out: list[str] = []
    for v in values:
        v = (v or "").strip()
        if PIN_FORMAT.match(v) and v not in out:
            out.append(v)
    return out[:2]


def check_certificate(cert_der: bytes, pins: Iterable[str], now: datetime | None = None) -> str:
    """Returns the pin that matched. Raises [PinMismatch] when none does, or when the certificate is outside its dates."""
    try:
        cert = x509.load_der_x509_certificate(cert_der)
    except ValueError:
        raise PinMismatch from None
    when = now or datetime.now(UTC)
    if not (cert.not_valid_before_utc <= when <= cert.not_valid_after_utc):
        raise PinMismatch
    pin = spki_pin(cert_der)
    if pin not in list(pins):
        raise PinMismatch
    return pin


class _PinnedStream(httpcore.AsyncNetworkStream):
    """Wraps a connection: once TLS is up it checks the key, and closes the connection when the key is wrong."""

    def __init__(self, inner: httpcore.AsyncNetworkStream, backend: PinnedBackend):
        self._inner, self._backend = inner, backend

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._inner.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._inner.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def start_tls(self, ssl_context: ssl.SSLContext, server_hostname: str | None = None, timeout: float | None = None) -> httpcore.AsyncNetworkStream:
        tls = await self._inner.start_tls(ssl_context, server_hostname, timeout)
        ssl_object = tls.get_extra_info("ssl_object")
        der = ssl_object.getpeercert(binary_form=True) if ssl_object is not None else None
        try:
            if not der:
                raise PinMismatch
            self._backend.matched = check_certificate(der, self._backend.pins)
        except PinMismatch:
            await tls.aclose()
            raise
        return tls

    def get_extra_info(self, info: str):
        return self._inner.get_extra_info(info)


class PinnedBackend(AnyIOBackend):
    def __init__(self, pins: Iterable[str]):
        self.pins = clean_pins(pins)
        self.matched = ""  # the pin of the last good handshake: `k2` here means the server has rotated

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        stream = await super().connect_tcp(host, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
        return _PinnedStream(stream, self)


def tls_context() -> ssl.SSLContext:
    """TLS 1.3 only. No chain or name check: the pin is the check (see the top of this file)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class PinnedTransport(httpx.AsyncHTTPTransport):
    """An httpx transport whose connections pass the key check. httpx has no setting for a network backend, so the pool is built here."""

    def __init__(self, pins: Iterable[str]):
        ctx = tls_context()
        super().__init__(verify=ctx)
        self.backend = PinnedBackend(pins)
        self._pool = httpcore.AsyncConnectionPool(ssl_context=ctx, network_backend=self.backend, max_connections=20, max_keepalive_connections=5, keepalive_expiry=5.0)


def pinned_client(pins: Iterable[str]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=PinnedTransport(pins))
