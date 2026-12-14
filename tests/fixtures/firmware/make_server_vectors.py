"""Makes `server_firmware.json`: what the Texzel server really sends to a firmware relay (and the shape check of the relay gate).

The bytes are made by the server's own code, not written by hand: the owner's release key (`ownersigning`), the signed manifest (`ownersigning.sign_image`),
the signed `update_mode` (`devicesec.update_command`) and the two routes a relay reads (`GET /api/v1/relays/<id>/firmware` and `GET /api/v1/release-keys`).
The test below is the flow of `tests/test_sec14_signing.py::test_a_relay_assignment_carries_the_manifest_and_a_signed_update_mode`, run once with the first
release key and once more after the owner rotated it.

The Texzel server is not public yet, so only its owner can run this file. The result (`server_firmware.json`) is committed, and the tests that use it need no server.

It runs inside the server repository, with the server's own test helpers, so it is a pytest file and not a plain script:

    cd <texzel server repository>
    HOME=<scratch folder> PYTHONDONTWRITEBYTECODE=1 TEXZEL_VECTOR_OUT=<out file> \\
        <python 3.12 venv of the server>/bin/python -m pytest -p no:cacheprovider -p tests.conftest -k sqlite <this file>

`HOME` points at a scratch folder so nothing lands in a real home. Every key is made fresh in the test (the server's `make_cfg` gives it a master key in a
temporary folder) and no private key is written: only the public key, the signatures and the image reach the output. The keys are random, so a new run
writes new bytes. What the fixture says about shapes does not change.

Output (JSON):
    board, version, image_hex           the image the relay downloads
    first / second                      for the first key and after the rotation:
        release_keys                    the answer of GET /api/v1/release-keys, as it is
        assignment                      the entry of GET /api/v1/relays/<id>/firmware, as it is
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from tests.devicefix import rig  # noqa: F401
from tests.test_sec10_server import DEV, enrol  # noqa: F401
from tests.test_sec14_signing import BASE, PHRASE, board, image, make_ready, owner  # noqa: F401

VERSION = (0, 2, 0)


def assignment(owner, relay_id: str) -> dict:
    r = owner.client.get(f"/api/v1/relays/{relay_id}/firmware", headers=owner.headers)
    assert r.status_code == 200, r.text
    return r.json()["updates"][0]


def release_keys(owner) -> dict:
    r = owner.client.get("/api/v1/release-keys", headers=owner.headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_make_server_firmware_vectors(owner):
    phone, omi, kd, srv = enrol(owner)
    make_ready(owner)
    img = image(owner, VERSION)
    assert owner.client.post(f"{BASE}/releases/{img['id']}/sign", headers=owner.headers).status_code == 200
    assert owner.client.post(f"/api/v1/devices/{DEV}/install", json={"image_id": img["id"]}, headers=owner.headers).status_code == 200
    first = {"release_keys": release_keys(owner), "assignment": assignment(owner, phone.relay_id)}
    body = owner.client.get(f"/api/v1/firmware/{img['id']}/image", headers=owner.headers)
    assert body.status_code == 200, body.text

    # the owner rotates the key, saves the backup of the new one and signs the same image again
    assert owner.client.post(f"{BASE}/key/rotate", json={"confirmed": True}, headers=owner.headers).status_code == 200
    assert owner.client.post(f"{BASE}/export", json={"passphrase": PHRASE}, headers=owner.headers).status_code == 200
    assert owner.client.post(f"{BASE}/releases/{img['id']}/sign", headers=owner.headers).status_code == 200
    second = {"release_keys": release_keys(owner), "assignment": assignment(owner, phone.relay_id)}
    assert first["release_keys"]["active"] != second["release_keys"]["active"]
    assert first["assignment"]["sha256"] == second["assignment"]["sha256"]

    out = {"board": board(owner), "version": ".".join(str(n) for n in VERSION), "image_hex": body.content.hex(), "first": first, "second": second}
    Path(os.environ["TEXZEL_VECTOR_OUT"]).write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
