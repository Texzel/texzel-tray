"""The wire format of the server (pieces, resume, reports, orders, firmware, pairing and the import contract) and nothing else: no retry, no deletion rule. The transfer and the
watcher decide what an answer means. The token goes into one request header and nowhere else: it is not part of any URL, error or log line."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

import httpx

from . import brand
from .pins import PinMismatch, PinnedTransport, clean_pins


@dataclass
class ApiResponse:
    status: int
    json: dict = field(default_factory=dict)
    data: object = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def is_server_failure(self) -> bool:
        return self.status >= 500

    @property
    def error(self) -> str:
        e = self.json.get("error")
        if isinstance(e, str):
            return e
        d = self.json.get("detail")
        if isinstance(d, str):
            return d
        return d.get("message", "") if isinstance(d, dict) else ""


PIN_CHANGED = "certificate changed"


class NetworkFailure(Exception):
    """The network or the server did not answer. Carries no URL, header or token, so it is safe to log and to show."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class StreamRefused(Exception):
    """The server answered a stream request with a status other than 200."""

    def __init__(self, status: int):
        super().__init__(f"the server answered {status}")
        self.status = status


LOOPBACK_HOSTS =("127.0.0.1", "localhost", "::1")


def allow_loopback_http() -> bool:
    """Plain `http://` to this computer, for development only: the variable `TEXZEL_ALLOW_LOOPBACK_HTTP=1` turns it on. It is off by default."""
    return os.environ.get(brand.get().env_name("ALLOW_LOOPBACK_HTTP")) == "1"


def normalize_base(raw: str) -> str:
    """`https://host:port/prefix/` becomes `https://host:port/prefix`. Anything that is not an https address is returned empty, so no request can be made
    to it. The one exception is `http://` to this computer, when the development variable is on."""
    text = (raw or "").strip().rstrip("/")
    u = urlsplit(text)
    if not u.hostname:
        return ""
    if u.scheme == "https":
        return text
    return text if u.scheme == "http" and u.hostname in LOOPBACK_HOSTS and allow_loopback_http() else ""


def enc(part: str) -> str:
    return quote(part, safe="")


class ServerApi:
    def __init__(self, base_url: str, token: str = "", client: httpx.AsyncClient | None = None, timeout: float = 30.0, pins: Iterable[str] = ()):
        self.base = normalize_base(base_url)
        self._token = token
        self._owns = client is None
        self.pins = clean_pins(pins)
        # With pins the server is known by its key (the link of Add a computer gave them). Without pins the computer's own trust list decides.
        self._transport = PinnedTransport(self.pins) if client is None and self.pins else None
        self._client = client or httpx.AsyncClient(transport=self._transport)
        self.timeout = timeout

    @property
    def rotated(self) -> bool:
        """The last connection matched the second pin: the server now uses its next key."""
        return bool(self._transport and len(self.pins) > 1 and self._transport.backend.matched == self.pins[1])

    async def current_pins(self) -> list[str] | None:
        """`GET /api/v1/tls`: the pair of pins the server holds now. None when the server does not give them to this token (the owner's token alone reads it)."""
        res = await self.get_json("/api/v1/tls")
        pins = res.json.get("pins") if res.ok else None
        return clean_pins(pins) if isinstance(pins, list) else None

    async def aclose(self) -> None:
        if self._owns:
            await self._client.aclose()

    @property
    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self._token}"}

    async def _send(self, method: str, path: str, *, headers: dict | None = None, content: bytes | str | None = None, json_body=None, timeout: float | None = None) -> ApiResponse:
        if not self.base:
            raise NetworkFailure("no server address")
        try:
            r = await self._client.request(method, self.base + path, headers=headers, content=content, json=json_body, timeout=timeout or self.timeout)
        except PinMismatch:
            raise NetworkFailure(PIN_CHANGED) from None
        except httpx.TimeoutException:
            raise NetworkFailure("timed out") from None
        except httpx.ConnectError:
            raise NetworkFailure("no connection") from None
        except httpx.TransportError:
            raise NetworkFailure("no connection") from None
        try:
            body = r.json() if r.content else None
        except (ValueError, json.JSONDecodeError):
            body = None
        return ApiResponse(r.status_code, body if isinstance(body, dict) else {}, body)

    # ---- pieces, resume, close
    async def put_piece(self, recording_id: str, n: int, data: bytes, sha256: str, device: str = "", relay: str = "", segments: str | None = None,
                        rules_version: int | None = None) -> ApiResponse:
        headers = {**self._auth, "Content-Type": "audio/ogg", "X-Content-SHA256": sha256}
        if device:
            headers["X-Device"] = device[:64]
        if relay:
            headers["X-Relay"] = relay
        if segments is not None:
            headers["X-Segments"] = segments
        if rules_version is not None:
            headers["X-Rules-Version"] = str(rules_version)  # the recording rules the recording was started under
        return await self._send("PUT", f"/api/v1/recordings/{enc(recording_id)}/chunks/{n}", headers=headers, content=data)

    async def chunks(self, recording_id: str) -> ApiResponse:
        return await self._send("GET", f"/api/v1/recordings/{enc(recording_id)}/chunks", headers=self._auth)

    async def close_recording(self, recording_id: str, body: dict) -> ApiResponse:
        return await self._send("POST", f"/api/v1/recordings/{enc(recording_id)}/close", headers=self._auth, json_body=body)

    # ---- the rest of /api/v1
    async def get_json(self, path: str) -> ApiResponse:
        return await self._send("GET", path, headers=self._auth)

    async def post_json(self, path: str, body: dict) -> ApiResponse:
        return await self._send("POST", path, headers=self._auth, json_body=body)

    async def put_json(self, path: str, body: dict) -> ApiResponse:
        return await self._send("PUT", path, headers=self._auth, json_body=body)

    async def message(self, method: str, path: str, text: str, relay: str = "", timeout: float = 15) -> ApiResponse:
        """Send one capture message as the exact canonical text the caller made (the bytes of the fixtures). `relay` goes in the `X-Relay` header."""
        headers = {**self._auth, "Content-Type": "application/json"}
        if relay:
            headers["X-Relay"] = relay
        return await self._send(method, path, headers=headers, content=text, timeout=timeout)

    async def stream_lines(self, path: str, open_timeout: float = 20, read_timeout: float = 60):
        """The lines of a server sent events stream (`GET`). The server sends a comment line every 15 seconds, so `read_timeout` finds a dead link.
        Raises `StreamRefused` for an answer other than 200 and `NetworkFailure` when the network or the key check fails."""
        if not self.base:
            raise NetworkFailure("no server address")
        headers = {**self._auth, "Accept": "text/event-stream", "Cache-Control": "no-cache"}
        try:
            async with self._client.stream("GET", self.base + path, headers=headers, timeout=httpx.Timeout(read_timeout, connect=open_timeout)) as r:
                if r.status_code != 200:
                    raise StreamRefused(r.status_code)
                async for line in r.aiter_lines():
                    yield line
        except PinMismatch:
            raise NetworkFailure(PIN_CHANGED) from None
        except httpx.TimeoutException:
            raise NetworkFailure("timed out") from None
        except httpx.TransportError:
            raise NetworkFailure("no connection") from None

    async def get_bytes(self, path: str) -> bytes | None:
        if not self.base:
            raise NetworkFailure("no server address")
        try:
            r = await self._client.get(self.base + path, headers=self._auth, timeout=300)
        except PinMismatch:
            raise NetworkFailure(PIN_CHANGED) from None
        except httpx.TransportError:
            raise NetworkFailure("no connection") from None
        return r.content if r.status_code == 200 else None

    async def relay_report(self, relay_id: str, body: str, platform: str = "", app: str = "", form: str = "") -> ApiResponse:
        """`POST /api/v1/relays/<id>/report`. A short timeout: the next report is due soon and a wedged connection must not hold the relay."""
        headers = {**self._auth, "Content-Type": "application/json"}
        if platform:
            headers["X-Relay-Platform"] = platform
        if app:
            headers["X-Relay-App"] = app
        if form:
            headers["X-Relay-Form"] = form
        return await self._send("POST", f"/api/v1/relays/{enc(relay_id)}/report", headers=headers, content=body, timeout=15)

    async def pair(self, code: str, name: str = "", platform: str = "", app: str = "", form: str = "") -> ApiResponse:
        """`POST /api/v1/relays/pair`: trade the code of the Add a computer dialog for a token (no sign in, the code is the proof)."""
        headers = {}
        if platform:
            headers["X-Relay-Platform"] = platform
        if app:
            headers["X-Relay-App"] = app
        if form:
            headers["X-Relay-Form"] = form
        return await self._send("POST", "/api/v1/relays/pair", headers=headers, json_body={"code": code, "name": name, "kind": "tray"})

    # ---- the import contract
    async def import_check(self, files: list[dict]) -> ApiResponse:
        return await self._send("POST", "/api/v1/imports/check", headers=self._auth, json_body={"files": files})

    async def import_held(self, sha256: str) -> ApiResponse:
        return await self._send("GET", f"/api/v1/imports/{enc(sha256)}", headers=self._auth)

    async def import_part(self, sha256: str, n: int, data: bytes) -> ApiResponse:
        return await self._send("PUT", f"/api/v1/imports/{enc(sha256)}/parts/{n}", headers={**self._auth, "Content-Type": "application/octet-stream"}, content=data, timeout=180)

    async def import_complete(self, sha256: str, body: dict) -> ApiResponse:
        return await self._send("POST", f"/api/v1/imports/{enc(sha256)}/complete", headers=self._auth, json_body=body, timeout=180)

    async def test(self) -> str:
        """The Test of the Pairing window: `connected`, `cannot_reach`, `token_rejected` or `certificate_changed`."""
        try:
            health = await self._send("GET", "/healthz")
            if not health.ok:
                return "cannot_reach"
            probe = await self.chunks("zz-test")
            if probe.status == 401:
                return "token_rejected"
            return "connected" if probe.status == 404 or probe.ok else "cannot_reach"
        except NetworkFailure as e:
            return "certificate_changed" if e.reason == PIN_CHANGED else "cannot_reach"
