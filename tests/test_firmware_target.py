"""The signed Texzel release list in the firmware gate (docs/update-tray.md): before the owner manifest, an image is checked against the list.

* an image the list names for another board, or at another version than the server says, is refused;
* a different file under a version the list has for this board is refused;
* an image the list does not name (an owner upload) goes on to the owner manifest, and so does a list that can not be read.

The lists are real: signed by the real release tool (vendor/texzel-updates), served by a local stub server (`tests/support/tufsite.py`) and read with python-tuf, with keys
made for the test. The images of the relay tests are the ones of `tests/test_firmware_relay.py`, the image of the unit tests is the one of the server fixture."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from tuf.api.metadata import TargetFile

from texzel_tray import firmware_target as ft
from texzel_tray.firmware_gate import FirmwareFailure
from tests.conftest import run
from tests.support.fakefw import mcuboot
from tests.support.tufsite import TufSite
from tests.test_firmware_relay import BOARD, DEVICE, Fw

DATA = json.loads((Path(__file__).parent / "fixtures" / "firmware" / "server_firmware.json").read_text())
SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION = bytes.fromhex(DATA["image_hex"]), DATA["board"], DATA["version"]
OTHER = b"another file of the same version\n" * 8


@pytest.fixture
def site(tmp_path):
    s = TufSite(tmp_path / "site")
    yield s
    s.close()


def targets(site: TufSite, tmp_path: Path) -> dict:
    listed = ft.listed_targets([site.url], site.root_file.read_bytes(), tmp_path / "fwcache", 5.0)
    assert listed is not None
    return listed


def entry(path: str, image: bytes, **custom) -> TargetFile:
    """A target as python-tuf hands it over, for the cases the release tool refuses to write."""
    return TargetFile(len(image), {"sha256": hashlib.sha256(image).hexdigest()}, path, {"custom": {"texzel": custom}})


# ---------------------------------------------------------------- the list, on the image of the server fixture


def test_an_image_the_list_names_for_this_board_and_version_passes(site, tmp_path):
    site.release_fw(SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION)
    t = targets(site, tmp_path)
    assert ft.check(t, SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION) == ft.RELEASE
    assert ft.check(t, SERVER_IMAGE, SERVER_BOARD) == ft.RELEASE  # the server named no version
    assert list(ft.releases(t).values()) == [(SERVER_BOARD, SERVER_VERSION, "stable")]


def test_an_image_the_list_names_for_another_board_is_refused(site, tmp_path):
    site.release_fw(SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION)
    with pytest.raises(FirmwareFailure) as e:
        ft.check(targets(site, tmp_path), SERVER_IMAGE, "cv1", SERVER_VERSION)
    assert e.value.message == f"The signed release list says this image is for the board {SERVER_BOARD}, and this recorder is the board cv1"


def test_an_image_the_list_names_at_another_version_than_the_server_says_is_refused(site, tmp_path):
    site.release_fw(SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION)
    with pytest.raises(FirmwareFailure) as e:
        ft.check(targets(site, tmp_path), SERVER_IMAGE, SERVER_BOARD, "0.3.0")
    assert e.value.message == "The version of the server is not the version in the signed release list"


def test_a_different_file_under_a_listed_version_is_refused(site, tmp_path):
    site.release_fw(SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION)
    with pytest.raises(FirmwareFailure) as e:
        ft.check(targets(site, tmp_path), OTHER, SERVER_BOARD, SERVER_VERSION)
    assert e.value.message == "The image is not the one in the signed release list for this version"
    changed = bytearray(SERVER_IMAGE)
    changed[100] ^= 0xFF  # one byte
    with pytest.raises(FirmwareFailure):
        ft.check(targets(site, tmp_path), bytes(changed), SERVER_BOARD, SERVER_VERSION)
    # the same version of another board is not this board's release: the owner manifest decides
    assert ft.check(targets(site, tmp_path), OTHER, "cv1", SERVER_VERSION) == ft.UNLISTED


def test_an_image_the_list_does_not_name_goes_on(site, tmp_path):
    site.release_fw(SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION)
    t = targets(site, tmp_path)
    assert ft.check(t, OTHER, SERVER_BOARD, "9.9.9") == ft.UNLISTED  # a version the list does not have
    assert ft.check(t, OTHER, SERVER_BOARD, None) == ft.UNLISTED
    assert ft.check({}, SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION) == ft.UNLISTED  # an empty list


def test_the_same_version_written_another_way_is_the_same_version(site, tmp_path):
    site.release_fw(SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION)
    with pytest.raises(FirmwareFailure):
        ft.check(targets(site, tmp_path), OTHER, SERVER_BOARD, SERVER_VERSION + ".0")


def test_an_entry_that_is_not_in_order_is_not_a_release():
    good = {"part": "fw", "board": "cv1", "channel": "stable", "version": "4.1.0"}
    image = mcuboot("4.1.0", 500)
    assert ft.releases({"fw/cv1/stable/texzel-fw-4.1.0.bin": entry("fw/cv1/stable/texzel-fw-4.1.0.bin", image, **good)})
    bad = {
        "fw/cv1/stable/other-name.bin": good,  # the name does not carry the version
        "fw/cv1/beta/texzel-fw-4.1.0.bin": {**good, "channel": "beta"},  # a stable version in the beta folder
        "fw/clip/stable/texzel-fw-4.1.0.bin": good,  # the fields say cv1, the folder says clip
        "app/stable/texzel-fw-4.1.0.bin": good,
        "fw/cv1/texzel-fw-4.1.0.bin": good,
        "fw/cv1/stable/texzel-fw-4.1.0.bin": {**good, "part": "app"},
        "fw/cv1/stable/texzel-fw-4.1.1.bin": {**good, "version": 5},
    }
    assert ft.releases({p: entry(p, image, **c) for p, c in bad.items()}) == {}


def test_an_entry_for_these_bytes_that_is_not_in_order_refuses_the_image():
    image = mcuboot("4.1.0", 500)
    t = {"fw/cv1/stable/some-other-name.bin": entry("fw/cv1/stable/some-other-name.bin", image, part="fw", board="cv1", channel="stable", version="4.1.0")}
    with pytest.raises(FirmwareFailure) as e:
        ft.check(t, image, "cv1", "4.1.0")
    assert e.value.message == "The signed release list has an entry for this image that is not in order"


def test_a_good_entry_for_the_bytes_wins_over_one_that_is_not_in_order():
    image = mcuboot("4.1.0", 500)
    custom = {"part": "fw", "board": "cv1", "channel": "stable", "version": "4.1.0"}
    t = {"fw/cv1/stable/a.bin": entry("fw/cv1/stable/a.bin", image, **custom), "fw/cv1/stable/texzel-fw-4.1.0.bin": entry("fw/cv1/stable/texzel-fw-4.1.0.bin", image, **custom)}
    assert ft.check(t, image, "cv1", "4.1.0") == ft.RELEASE


def test_a_list_that_can_not_be_trusted_is_none(site, tmp_path):
    site.release_fw(SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION)
    root = site.root_file.read_bytes()
    assert ft.listed_targets([site.url], root, tmp_path / "ok", 5.0) is not None
    site.down = True
    assert ft.listed_targets([site.url], root, tmp_path / "down", 5.0) is None
    other = TufSite(tmp_path / "other")  # a list signed by keys the shipped root does not name
    try:
        assert ft.listed_targets([other.url], root, tmp_path / "foreign", 5.0) is None
    finally:
        other.close()
    assert ft.listed_targets([], root, tmp_path / "none", 5.0) is None


def test_the_next_mirror_is_asked_when_the_first_is_down(site, tmp_path):
    site.release_fw(SERVER_IMAGE, SERVER_BOARD, SERVER_VERSION)
    dead = TufSite(tmp_path / "dead")
    dead.down = True
    try:
        assert ft.listed_targets([dead.url, site.url], site.root_file.read_bytes(), tmp_path / "c", 5.0) is not None
    finally:
        dead.close()


# ---------------------------------------------------------------- the relay: each refusal comes before one byte is sent


@pytest.fixture
def fw(store, server, site, tmp_path) -> Fw:
    f = Fw(store, server)
    root = site.root_file.read_bytes()
    f.rig.engine.firmware_targets = lambda: ft.listed_targets([site.url], root, tmp_path / "fwtuf", 5.0)
    return f


def image_of(version: str = "4.1.0") -> bytes:
    return mcuboot(version, 3000, 7)  # the image `Fw.offer` makes


def test_a_listed_image_goes_through(fw, site):
    async def go():
        site.release_fw(image_of(), BOARD, "4.1.0")
        fw.offer("4.1.0")
        assert (await fw.run())[-1] == "rebooting"

    run(go())


def test_an_image_listed_for_another_board_is_refused(fw, site):
    async def go():
        site.release_fw(image_of(), "clip", "4.1.0")  # the owner manifest says cv1, and is signed: only the list objects
        fw.offer("4.1.0")
        await fw.run()
        fw.refused_with("The signed release list says this image is for the board clip, and this recorder is the board cv1")

    run(go())


def test_an_image_listed_at_another_version_is_refused(fw, site):
    async def go():
        site.release_fw(image_of(), BOARD, "4.2.0")
        fw.offer("4.1.0")  # the server and the owner manifest say 4.1.0
        await fw.run()
        fw.refused_with("The version of the server is not the version in the signed release list")

    run(go())


def test_changed_bytes_under_a_listed_version_are_refused(fw, site):
    async def go():
        site.release_fw(mcuboot("4.1.0", 3000, 9), BOARD, "4.1.0")  # the list has this file for 4.1.0 ...
        fw.offer("4.1.0")  # ... and the server brings another one, even with a good owner signature
        await fw.run()
        fw.refused_with("The image is not the one in the signed release list for this version")

    run(go())


def test_an_image_the_list_does_not_name_falls_through_to_the_owner_manifest(fw, site):
    async def go():
        site.release_fw(mcuboot("4.0.5", 3000, 3), BOARD, "4.0.5")  # the list has other releases, not this image
        fw.offer("4.1.0")
        assert (await fw.run())[-1] == "rebooting"

    run(go())


def test_an_unlisted_image_still_needs_the_owner_manifest(fw, site):
    async def go():
        site.release_fw(mcuboot("4.0.5", 3000, 3), BOARD, "4.0.5")
        fw.offer("4.1.0", manifest_board="clip")
        await fw.run()
        fw.refused_with("This image is for the board clip, and this recorder is the board cv1")

    run(go())


def test_a_list_that_can_not_be_read_falls_through_to_the_owner_manifest(fw, site):
    async def go():
        site.release_fw(image_of(), "clip", "4.1.0")  # the list would refuse this image, if it could be read
        site.down = True
        fw.offer("4.1.0")
        assert (await fw.run())[-1] == "rebooting"

    run(go())


def test_a_fault_in_reading_the_list_falls_through_too(fw):
    def broken():
        raise RuntimeError("the folder of the list is not writable")

    async def go():
        fw.rig.engine.firmware_targets = broken
        fw.offer("4.1.0")
        assert (await fw.run())[-1] == "rebooting"

    run(go())


def test_a_refusal_by_the_list_is_not_tried_again(fw, site):
    async def go():
        site.release_fw(image_of(), "clip", "4.1.0")
        a = fw.offer("4.1.0")
        await fw.run()
        n = len(fw.server.firmware_posts)
        await fw.rig.engine.report()
        await fw.rig.engine.wait_firmware()
        assert len(fw.server.firmware_posts) == n and a["image_id"] in fw.rig.engine._devs[DEVICE].firmware_refused

    run(go())
