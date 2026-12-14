"""The firmware gate against the bytes that the Texzel server's own code makes (`tests/fixtures/firmware/server_firmware.json`, from `make_server_vectors.py`): a DER signature,
`manifest_text` next to the `manifest` object, `update_mode` as an object with a `wire`, and a release key as PEM with its id. The same file and the same generator are in the
app (`texzel-app/app/test/fixtures/firmware/`), so the phone and the tray are tested on the same server bytes. The fixture is made once for the first release key and once more
after the owner rotated it.

Nothing here is made by the tray's own test helpers (`tests/support/fakefw.py` writes the same shapes by hand for the relay flows)."""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from texzel_tray import firmware_gate as g
from texzel_tray.firmware import fetch_release_keys

FIXTURE = Path(__file__).parent / "fixtures" / "firmware" / "server_firmware.json"
APP_FIXTURE = Path(__file__).resolve().parents[2] / "texzel-app" / "app" / "test" / "fixtures" / "firmware"
DATA = json.loads(FIXTURE.read_text())
IMAGE = bytes.fromhex(DATA["image_hex"])
BOARD = DATA["board"]


def keys(which: str) -> dict[str, str]:
    """The release keys the way the tray pins them: what `fetch_release_keys` reads from the server's answer."""

    class Api:
        async def get_json(self, path):
            assert path == "/api/v1/release-keys"
            return SimpleNamespace(ok=True, json=DATA[which]["release_keys"])

    return asyncio.run(fetch_release_keys(Api()))


def assignment(which: str) -> dict:
    return copy.deepcopy(DATA[which]["assignment"])


def check(a: dict, pinned: dict[str, str], *, image: bytes = IMAGE, board: str = BOARD, running: str = "0.1.0", charging: bool = True, battery: int = 80):
    return g.check(image=image, assignment=a, pinned=pinned, board=board, running_version=running, floor=None, battery_pct=battery, charging=charging)


def refused(a: dict, pinned: dict[str, str], part: str, **kw) -> None:
    with pytest.raises(g.FirmwareFailure) as e:
        check(a, pinned, **kw)
    assert part in e.value.message, e.value.message


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_the_fixture_is_the_shape_of_the_server_api():
    a = assignment("first")
    assert isinstance(a["manifest"], dict) and isinstance(a["manifest_text"], str) and isinstance(a["update_mode"], dict) and isinstance(a["update_mode"]["wire"], str)
    assert set(a["update_mode"]) >= {"name", "ctr", "exp", "wire"}
    der = unb64u(a["manifest_sig"])
    assert 68 <= len(der) <= 72 and der[0] == 0x30, "ECDSA P-256 in DER, not 64 bytes r || s"
    assert json.loads(a["manifest_text"]) == a["manifest"], "the object is the parsed signed text"
    assert hashlib.sha256(IMAGE).hexdigest() == a["sha256"] and len(IMAGE) == a["size"]


def test_the_release_keys_answer_gives_the_active_key_with_the_id_the_server_names():
    first, second = keys("first"), keys("second")
    assert list(first) == [DATA["first"]["release_keys"]["active"]]
    assert list(second) == [DATA["second"]["release_keys"]["active"]], "a retired key is never pinned"
    assert [k["state"] for k in DATA["second"]["release_keys"]["keys"]].count("retired") >= 1
    assert all(g.key_id(pem) == kid and g.is_release_key(pem) for kid, pem in {**first, **second}.items())


def test_a_real_assignment_passes_every_check():
    for which in ("first", "second"):
        ok = check(assignment(which), keys(which))
        assert (ok.sha256, ok.version, ok.board) == (hashlib.sha256(IMAGE).hexdigest(), DATA["version"], BOARD), which


def test_the_second_key_does_not_sign_for_the_first_pin_and_the_first_not_for_the_second():
    refused(assignment("second"), keys("first"), "not signed by the release key")
    refused(assignment("first"), keys("second"), "not signed by the release key")


def test_only_the_signed_text_counts():
    a = assignment("first")
    a["manifest"]["version"] = "9.9.9"  # the object is only a copy
    check(a, keys("first"))
    a["manifest_text"] = a["manifest_text"].replace(DATA["version"], "9.9.9")
    refused(a, keys("first"), "not signed by the release key")


def test_a_manifest_given_as_the_object_only_is_refused():
    a = assignment("first")
    del a["manifest_text"]
    refused(a, keys("first"), "no signed release manifest")
    a["manifest"] = json.dumps(a["manifest"])  # the older form: the text in `manifest`
    refused(a, keys("first"), "no signed release manifest")


def test_a_64_byte_signature_is_not_what_the_server_writes_and_is_refused():
    a = assignment("first")
    r, s = decode_dss_signature(unb64u(a["manifest_sig"]))
    a["manifest_sig"] = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    refused(a, keys("first"), "not signed by the release key")


@pytest.mark.parametrize("damage", ["trailing", "cut", "not_a_sequence", "padded", "empty", "not_base64"])
def test_a_signature_that_is_not_exactly_the_der_form_is_refused(damage):
    a = assignment("first")
    der = unb64u(a["manifest_sig"])
    a["manifest_sig"] = {
        "trailing": b64u(der + b"\x00"), "cut": b64u(der[:-1]), "not_a_sequence": b64u(b"\x31" + der[1:]), "empty": "", "not_base64": "***",
        # a leading zero the integer does not need: the same numbers, not the form the server writes
        "padded": b64u(bytes([0x30, der[1] + 1, 0x02, der[3] + 1, 0x00]) + der[4:4 + der[3]] + der[4 + der[3]:]) if der[2] == 0x02 else "",
    }[damage]
    refused(a, keys("first"), "not signed by the release key")


def test_update_mode_as_a_plain_string_is_not_the_server_shape_and_is_refused():
    a = assignment("first")
    a["update_mode"] = a["update_mode"]["wire"]
    refused(a, keys("first"), "no signed update command")
    assert g.update_wire(a["update_mode"]) is None and g.update_wire({"wire": 5}) is None and g.update_wire(None) is None


def _with_command(a: dict, edit) -> dict:
    env = json.loads(a["update_mode"]["wire"])
    edit(env["m"])
    a["update_mode"]["wire"] = json.dumps(env)
    return a


@pytest.mark.parametrize("field,value", [("size", 1), ("size", "4128"), ("version", "0.3.0"), ("board", "cv1"), ("sha256", "0" * 64)])
def test_a_command_that_says_another_board_version_size_or_image_is_refused(field, value):
    a = _with_command(assignment("first"), lambda m: m.__setitem__(field, value))
    refused(a, keys("first"), "for another image")


@pytest.mark.parametrize("field", ["board", "version", "size"])
def test_a_command_that_leaves_out_the_board_version_or_size_is_refused(field):
    a = _with_command(assignment("first"), lambda m: m.pop(field))
    refused(a, keys("first"), "for another image")


def test_a_command_for_another_target_or_without_one_is_refused():
    refused(_with_command(assignment("first"), lambda m: m.__setitem__("target", "wifi")), keys("first"), "not for Bluetooth")
    refused(_with_command(assignment("first"), lambda m: m.pop("target")), keys("first"), "not for Bluetooth")


def test_the_board_of_the_recorder_the_version_it_runs_and_the_cable_are_still_checked_on_the_real_entry():
    refused(assignment("first"), keys("first"), "cv1", board="cv1")
    refused(assignment("first"), keys("first"), "not newer", running=DATA["version"])
    refused(assignment("first"), keys("first"), "Plug in the cable", charging=False)
    refused(assignment("first"), keys("first"), "at least 50 percent", battery=49)


def test_a_key_that_is_not_a_p256_public_key_is_not_a_release_key():
    assert not g.is_release_key("not a key")
    assert not g.is_release_key("-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    other = ec.generate_private_key(ec.SECP384R1()).public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    assert not g.is_release_key(other)
    answer = copy.deepcopy(DATA["first"]["release_keys"])
    answer["keys"][0]["public_key"] = other

    class Api:
        async def get_json(self, path):
            return SimpleNamespace(ok=True, json=answer)

    assert asyncio.run(fetch_release_keys(Api())) == {}
    answer["keys"][0]["public_key"], answer["keys"][0]["sha256"] = DATA["first"]["release_keys"]["keys"][0]["public_key"], "f" * 64
    assert asyncio.run(fetch_release_keys(Api())) == {}, "a stated id that is not the hash of the key is not taken"


def test_the_app_and_the_tray_test_the_same_server_bytes():
    """When the app repository is next to this one, its copy of the fixture and of the generator must be the same file. Regenerate with `make_server_vectors.py` and copy
    both to the other repository (see docs/update-tray.md)."""
    if not APP_FIXTURE.is_dir():
        pytest.skip("the app repository is not next to this one")
    for name in ("server_firmware.json", "make_server_vectors.py"):
        assert (APP_FIXTURE / name).read_bytes() == (FIXTURE.parent / name).read_bytes(), f"{name} differs from the app's copy"
