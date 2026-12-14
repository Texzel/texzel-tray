"""A fake texzel-server for the unit tests: the endpoints for pieces, reports, orders, firmware, pairing and the import contract, in
memory, behind an httpx mock transport. It keeps what it was sent so a test can ask. The real server is used by the end to end run (tests/e2e)."""

from __future__ import annotations

import hashlib
import json
import re

import httpx

from texzel_tray.api import ServerApi

AUDIO = ("wav", "mp3", "m4a", "aac", "ogg", "opus", "flac", "webm", "amr", "3gp", "mp4", "mov", "mkv", "m4v")


class Rec:
    def __init__(self) -> None:
        self.pieces: dict[int, bytes] = {}
        self.headers: dict[int, dict] = {}
        self.closed = False
        self.close_body: dict = {}


class FakeServer:
    def __init__(self) -> None:
        self.recordings: dict[str, Rec] = {}
        self.reports: list[dict] = []
        self.report_headers: list[dict] = []
        self.reply: dict = {}
        self.revoked = False
        self.down = False
        self.firmware_updates: list[dict] = []
        self.firmware_posts: list[dict] = []
        self.firmware_images: dict[str, bytes] = {}  # url path -> the image the server hands out
        self.release_keys: dict | None = None  # the answer of GET /api/v1/release-keys
        self.release_key_asks = 0
        self.device_rows: list[dict] = []
        self.orders: dict[str, dict] = {}
        self.codes: set[str] = set()
        self.misses = 0
        self.known: dict[str, dict] = {}  # sha256 -> the recording the server already holds
        self.parts: dict[str, dict[int, bytes]] = {}
        self.completes: list[dict] = []
        self.checks: list[list[dict]] = []
        self.calls: list[tuple[str, str]] = []
        self.fail_close = 0  # answer the next closes with 500
        self.refuse_audio = False  # complete answers 422 "not audio"
        # the capture routes: what the tray sent, and the scripted command streams (one text for each connection, the last one is kept)
        self.capture_inputs: list[dict] = []
        self.capture_states: list[dict] = []
        self.capture_hints: list[dict] = []
        self.capture_texts: list[str] = []  # the exact bytes of each capture message, as sent
        self.capture_relay_headers: list[str] = []
        self.capture_streams: list[str] = []
        self.capture_stream_status = 200
        self.stream_connections = 0

    def api(self, token: str = "mt_test") -> ServerApi:
        return ServerApi("https://fake.test", token, client=httpx.AsyncClient(transport=httpx.MockTransport(self.handle)))

    # ------------------------------------------------------------------ routing

    async def handle(self, req: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down", request=req)
        path, m = req.url.path, req.method
        self.calls.append((m, path))

        def j(status: int, body: dict | None = None) -> httpx.Response:
            return httpx.Response(status, json=body if body is not None else {})

        if path == "/healthz":
            return j(200, {"ok": True})
        if path == "/api/v1/relays/pair" and m == "POST":
            return self._pair(json.loads(req.content))
        if req.headers.get("authorization") != "Bearer mt_test":
            return j(401, {"error": "bad token"})
        if match := re.fullmatch(r"/api/v1/recordings/([^/]+)/chunks/(\d+)", path):
            return self._piece(req, match.group(1), int(match.group(2)))
        if match := re.fullmatch(r"/api/v1/recordings/([^/]+)/chunks", path):
            rec = self.recordings.get(match.group(1))
            if rec is None:
                return j(404, {"error": "unknown recording"})
            count = rec.close_body.get("chunk_count", 0)
            return j(200, {"received": sorted(rec.pieces), "complete": rec.closed and all(i in rec.pieces for i in range(count))})
        if match := re.fullmatch(r"/api/v1/recordings/([^/]+)/close", path):
            return self._close(match.group(1), json.loads(req.content))
        if match := re.fullmatch(r"/api/v1/relays/([^/]+)/report", path):
            if self.revoked:
                return j(403, {"detail": "revoked"})
            self.reports.append(json.loads(req.content))
            self.report_headers.append(dict(req.headers))
            reply, self.reply = self.reply, {}
            return j(200, {"protocol": 1, "policy": None, "order": [], "commands": [], **reply})
        if re.fullmatch(r"/api/v1/relays/([^/]+)/firmware", path):
            return j(200, {"updates": self.firmware_updates})
        if path == "/api/v1/release-keys":
            self.release_key_asks += 1
            return j(200, self.release_keys) if self.release_keys is not None else j(200, {"keys": [], "active": None})
        if path in self.firmware_images:
            return httpx.Response(200, content=self.firmware_images[path])
        if match := re.fullmatch(r"/api/v1/devices/([^/]+)/firmware", path):
            self.firmware_posts.append({"device": match.group(1), **json.loads(req.content)})
            return j(200, {"ok": True})
        if match := re.fullmatch(r"/api/v1/devices/([^/]+)/order", path):
            body = json.loads(req.content)
            version = self.orders.get(match.group(1), {"version": 0})["version"] + 1
            self.orders[match.group(1)] = {"version": version, "relays": body["relays"]}
            return j(200, {"ok": True, "order": self.orders[match.group(1)]})
        if path == "/api/v1/devices" and m == "GET":
            return j(200, {"devices": self.device_rows})
        if path.startswith("/api/v1/capture/"):
            return self._capture(req, path, m)
        if path == "/api/v1/imports/check":
            return self._check(json.loads(req.content))
        if match := re.fullmatch(r"/api/v1/imports/([0-9a-f]{64})/parts/(\d+)", path):
            self.parts.setdefault(match.group(1), {})[int(match.group(2))] = req.content
            return j(201)
        if match := re.fullmatch(r"/api/v1/imports/([0-9a-f]{64})/complete", path):
            return self._complete(match.group(1), json.loads(req.content))
        return j(404, {"error": f"no route {m} {path}"})

    # ------------------------------------------------------------------ the parts

    def _capture(self, req: httpx.Request, path: str, m: str) -> httpx.Response:
        if path == "/api/v1/capture/stream" and m == "GET":
            self.stream_connections += 1
            if self.capture_stream_status != 200:
                return httpx.Response(self.capture_stream_status, json={"error": "refused"})
            text = (self.capture_streams.pop(0) if len(self.capture_streams) > 1 else (self.capture_streams[0] if self.capture_streams else "retry: 2000\n\n"))
            return httpx.Response(200, content=text.encode(), headers={"content-type": "text/event-stream"})
        body = json.loads(req.content)
        self.capture_texts.append(req.content.decode())
        self.capture_relay_headers.append(req.headers.get("x-relay", ""))
        if re.fullmatch(r"/api/v1/capture/relays/([^/]+)/inputs", path) and m == "PUT":
            self.capture_inputs.append(body)
            return httpx.Response(200, json={"ok": True})
        if path == "/api/v1/capture/state" and m == "POST":
            self.capture_states.append(body)
            return httpx.Response(200, json={"ok": True, "meeting_state": "live"})
        if path == "/api/v1/capture/hint" and m == "POST":
            self.capture_hints.append(body)
            return httpx.Response(200, json={"started": False, "why": "auto_start_off"})
        return httpx.Response(404, json={"error": f"no route {m} {path}"})

    def _pair(self, body: dict) -> httpx.Response:
        if self.misses >= 5:
            return httpx.Response(429, json={"detail": {"message": "Too many wrong codes."}})
        code = re.sub(r"[^A-Z0-9]", "", body["code"].upper())
        if code not in self.codes or body.get("kind") != "tray":
            self.misses += 1
            return httpx.Response(404, json={"detail": {"message": "That code is not valid. It works one time and expires after 10 minutes."}})
        self.codes.discard(code)
        return httpx.Response(200, json={"token": "mt_test", "relay_id": "tr-0001", "name": body.get("name") or "Computer"})

    def _piece(self, req: httpx.Request, rec_id: str, n: int) -> httpx.Response:
        sha = req.headers.get("x-content-sha256", "")
        if hashlib.sha256(req.content).hexdigest() != sha:
            return httpx.Response(422, json={"error": "checksum"})
        rec = self.recordings.setdefault(rec_id, Rec())
        if n in rec.pieces:
            return httpx.Response(200 if rec.pieces[n] == req.content else 409, json={"error": "piece changed"})
        if rec.closed:
            return httpx.Response(409, json={"error": "recording is already closed"})
        rec.pieces[n], rec.headers[n] = req.content, {k: v for k, v in req.headers.items() if k.startswith("x-")}
        return httpx.Response(201, json={})

    def _close(self, rec_id: str, body: dict) -> httpx.Response:
        if self.fail_close:
            self.fail_close -= 1
            return httpx.Response(500, json={})
        rec = self.recordings.setdefault(rec_id, Rec())
        missing = [i for i in range(body["chunk_count"]) if i not in rec.pieces]
        if missing:
            return httpx.Response(409, json={"error": "chunks missing", "missing": missing})
        rec.closed, rec.close_body = True, body
        return httpx.Response(200, json={"ok": True})

    def _check(self, body: dict) -> httpx.Response:
        self.checks.append(body["files"])
        out = []
        for f in body["files"]:
            ext = f["name"].rsplit(".", 1)[-1].lower()
            if ext not in AUDIO:
                out.append({"sha256": f["sha256"], "known": False, "status": "unsupported", "supported": False, "reason": f"A .{ext} file is not audio", "parts_held": []})
            elif f["sha256"] in self.known:
                out.append({"sha256": f["sha256"], "known": True, "status": "already_imported", "supported": True, "reason": "", **self.known[f["sha256"]]})
            else:
                out.append({"sha256": f["sha256"], "known": False, "status": "new", "supported": True, "reason": "", "parts_held": sorted(self.parts.get(f["sha256"], {}))})
        return httpx.Response(200, json={"files": out})

    def _complete(self, sha: str, body: dict) -> httpx.Response:
        if sha in self.known:
            return httpx.Response(200, json={"status": "already_imported", "sha256": sha, **self.known[sha]})
        held = self.parts.get(sha, {})
        missing = [i for i in range(body["parts"]) if i not in held]
        if missing:
            return httpx.Response(409, json={"error": "Parts are missing", "missing": missing})
        data = b"".join(held[i] for i in range(body["parts"]))
        if hashlib.sha256(data).hexdigest() != sha:
            return httpx.Response(422, json={"error": "not the file the id names"})
        if self.refuse_audio:
            return httpx.Response(422, json={"error": "Texzel could not read the file as audio"})
        info = {"recording_id": "i" + sha[:8], "url": "/recordings/i" + sha[:8], "where": "recording", "title": body["name"]}
        self.known[sha] = info
        self.completes.append({"sha": sha, **body, "data": data})
        return httpx.Response(201, json={"status": "imported", "sha256": sha, **info, "time_from": "mtime", "source": f"Imported · {body['folder']}"})
