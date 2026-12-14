"""The firmware gate on its own (texzel_tray/firmware_gate.py): what it reads, in which form, and the words of each refusal. The relay flows that use it are in
test_firmware_relay.py."""

from __future__ import annotations

import hashlib

import pytest

from texzel_tray import firmware_gate as g
from tests.support.fakefw import OwnerKey, ServerKey, mcuboot


def entry(owner, ks, version="4.1.0", board="cv1", image=None, **over):
    image = image or mcuboot(version, 500)
    text = owner.manifest(board, version, image)
    a = {"manifest_text": text, "manifest_sig": owner.sign(text), "version": version, "update_mode": ks.update_command("d1", image, board, version)}
    a.update(over)
    return image, a


def check(image, a, owner, **kw):
    args = dict(image=image, assignment=a, pinned={owner.id: owner.pem}, board="cv1", running_version="4.0.0", floor="4.0.0", battery_pct=90, charging=True)
    args.update(kw)
    return g.check(**args)


def test_a_good_entry_passes_and_gives_the_hash():
    owner, ks = OwnerKey(), ServerKey()
    image, a = entry(owner, ks)
    ok = check(image, a, owner)
    assert (ok.sha256, ok.version, ok.board) == (hashlib.sha256(image).hexdigest(), "4.1.0", "cv1")


def test_the_signed_command_as_a_bare_string_is_the_older_shape_and_is_refused():
    owner, ks = OwnerKey(), ServerKey()
    image, a = entry(owner, ks)
    a["update_mode"] = a["update_mode"]["wire"]
    with pytest.raises(g.FirmwareFailure, match="no signed update command"):
        check(image, a, owner)
    assert g.update_wire({"wire": 5}) is None and g.update_wire(None) is None and g.update_wire(a["update_mode"]) is None


def test_the_manifest_in_the_older_field_is_refused():
    owner, ks = OwnerKey(), ServerKey()
    image, a = entry(owner, ks)
    a["manifest"], a["manifest_text"] = a.pop("manifest_text"), None
    with pytest.raises(g.FirmwareFailure, match="no signed release manifest"):
        check(image, a, owner)


def test_a_key_the_server_states_does_not_become_trusted_by_saying_so():
    """The id of a key is worked out from the key. A manifest that names a pinned id but is signed by another key fails, and so does one that names an id that is not pinned."""
    owner, other, ks = OwnerKey(), OwnerKey(), ServerKey()
    image = mcuboot("4.1.0", 500)
    text = owner.manifest("cv1", "4.1.0", image, key=other.id)  # names the other key ...
    a = {"manifest_text": text, "manifest_sig": owner.sign(text), "update_mode": ks.update_command("d1", image, "cv1", "4.1.0")}
    with pytest.raises(g.FirmwareFailure, match="not signed by the release key this tray trusts"):
        check(image, a, owner)  # ... which is not pinned


@pytest.mark.parametrize("version,ok", [("4.0.1", True), ("4.0.0", False), ("3.9.9", False), ("4.1", True), ("v4.0.1", True)])
def test_only_a_newer_version_passes(version, ok):
    owner, ks = OwnerKey(), ServerKey()
    image = mcuboot("4.0.1", 500)
    text = owner.manifest("cv1", version, image)
    a = {"manifest_text": text, "manifest_sig": owner.sign(text), "update_mode": ks.update_command("d1", image, "cv1", version)}
    if ok:
        check(image, a, owner)
    else:
        with pytest.raises(g.FirmwareFailure, match="not newer"):
            check(image, a, owner)


def test_the_listed_version_must_be_the_signed_one():
    owner, ks = OwnerKey(), ServerKey()
    image, a = entry(owner, ks, version="4.1.0")
    a["version"] = "4.9.9"
    with pytest.raises(g.FirmwareFailure, match="The version in the list is not the version in the signed manifest"):
        check(image, a, owner)


def test_versions():
    assert g.parse_version("v1.2.3-rc1") == [1, 2, 3] and g.parse_version("1.x") is None and g.parse_version("") is None
    assert g.same_version("4.1.0.0", "4.1.0") and not g.same_version("4.1.1", "4.1.0") and not g.same_version("bad", "4.1.0")
    assert g.compare([1, 2], [1, 2, 0]) == 0 and g.compare([1, 2], [1, 10]) == -1


def test_the_words_for_each_reason_a_recorder_gives():
    assert g.door_refusal("need_cable") == "Plug in the cable to update" and g.door_refusal("battery") == "Charge the recorder to update"
    assert g.door_refusal("recording") == "The recorder is recording. Update when it is not"
    assert g.door_refusal("whatever") == "The recorder refused the update command"
