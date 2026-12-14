"""Real certificates and a real TLS server for the key check tests. A test CA signs leaf certificates that the tray does not trust by any list.
The server speaks TLS 1.3 on 127.0.0.1 and records what it received, so a test can prove that a refused server never saw the token."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import ssl
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from texzel_tray.pins import spki_pin


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


@dataclass
class Leaf:
    key: ec.EllipticCurvePrivateKey
    cert: x509.Certificate
    cert_path: Path
    key_path: Path

    @property
    def der(self) -> bytes:
        return self.cert.public_bytes(serialization.Encoding.DER)

    @property
    def pin(self) -> str:
        return spki_pin(self.der)


class TestCA:
    __test__ = False  # not a test class

    def __init__(self, folder: Path):
        self.folder = folder
        self.key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.UTC)
        self.cert = (
            x509.CertificateBuilder().subject_name(_name("Texzel test CA")).issuer_name(_name("Texzel test CA")).public_key(self.key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(self.key, hashes.SHA256())
        )

    def leaf(self, name: str, days_from: int = -1, days_to: int = 365) -> Leaf:
        """A server certificate for 127.0.0.1 with a key of its own. `days_from` and `days_to` are relative to now (an expired one has both below zero)."""
        key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.UTC)
        cert = (
            x509.CertificateBuilder().subject_name(_name(name)).issuer_name(self.cert.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now + dt.timedelta(days=days_from)).not_valid_after(now + dt.timedelta(days=days_to))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]), critical=False)
            .sign(self.key, hashes.SHA256())
        )
        cert_path, key_path = self.folder / f"{name}.pem", self.folder / f"{name}.key"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        return Leaf(key, cert, cert_path, key_path)


@dataclass
class Seen:
    paths: list[str] = field(default_factory=list)
    auth: list[str] = field(default_factory=list)


class TlsServer:
    """`https://127.0.0.1:<port>` with the leaf's key. `GET /api/v1/tls` answers with `pins`; `POST /api/v1/relays/pair` answers with a token."""

    def __init__(self, leaf: Leaf, pins_answer: list[str] | None = None, min_version: ssl.TLSVersion = ssl.TLSVersion.TLSv1_3, max_version: ssl.TLSVersion | None = None):
        self.seen = Seen()
        seen, answer = self.seen, pins_answer or []

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _note(self) -> None:
                seen.paths.append(self.path)
                seen.auth.append(self.headers.get("Authorization", ""))

            def do_GET(self):
                self._note()
                if self.path == "/api/v1/tls":
                    self._reply(200, {"pins": answer})
                else:
                    self._reply(200, {})

            def do_POST(self):
                self._note()
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self._reply(200, {"token": "mt_pinned", "relay_id": "tr-0001", "name": "Desk"})

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = min_version
        if max_version is not None:
            ctx.maximum_version = max_version
        ctx.load_cert_chain(leaf.cert_path, leaf.key_path)
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.url = f"https://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> TlsServer:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)
