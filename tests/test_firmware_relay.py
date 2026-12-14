"""The tray as a firmware relay, against a simulated recorder (tests/support/fakefw.py) and a fake server.

The tray must apply the gate of the phone before it sends one byte of an image (firmware_gate.py, texzel-fw docs/ota-ble.md): the owner's signed release manifest with the
pinned release key, the board, the version against the running version and the floor, the hash of the image, the signed `update_mode`, and the cable and the cell. Each
refusal here is checked for the plain reason and for the proof that nothing was sent: the recorder never opened its update door and never saw an SMP frame.

The Bluetooth link of smpclient is a stand in (`FakeSmpTransport`); smpclient itself (the upload, the resume, the answers) runs for real. Nothing here touches a radio, a board
or a real key."""

from __future__ import annotations

import hashlib

import pytest

from texzel_tray import cli
from texzel_tray.firmware import SmpInstaller
from texzel_tray.firmware_gate import fingerprint
from tests.conftest import Rig, run
from tests.support.fakefw import FwSimBleLayer, OwnerKey, ServerKey, Transports, mcuboot

BOARD, DEVICE = "cv1", "cv1-1"


class Fw:
    """A tray, a simulated CV1 on firmware 4.0.0 (floor 4.0.0, cable in, cell 80 percent), a fake server, a server key and an owner release key."""

    def __init__(self, store, server, installer_kw: dict | None = None, **cap):
        self.ks, self.owner = ServerKey(), OwnerKey()
        self.transports = Transports(None)  # the recorder is set below
        self.rig = Rig(store, server, device_id=DEVICE, layer_cls=FwSimBleLayer, installer=SmpInstaller(self.transports, pause=0, **(installer_kw or {})),
                       model="Texzel CV1", board=BOARD, **{"fw_version": "4.0.0", "fw_floor": "4.0.0", **cap})
        self.rec = self.rig.layer.attach(DEVICE, self.ks)
        self.transports.recorder = self.rec
        self.rig.dev.set_charging(True)
        self.rig.dev.battery_pct = 80
        self.rig.store.policy = {"upload": {"mode": "immediate", "burst_minutes": 30}}
        self.server = server
        server.release_keys = self.owner.keys_reply()
        self.store = store

    def offer(self, version="4.1.0", *, image=None, header_version=None, manifest_board=None, signer=None, raw_sig=False, size=3000, fill=7,
              mode="good", served=None, sha=None, image_id=7) -> dict:
        """One entry of the server's firmware list for this recorder, as `texzel_server/firmware.py` writes it, and the image behind its url."""
        image = image or mcuboot(header_version or version, size, fill)
        text = self.owner.manifest(manifest_board or BOARD, version, image)
        sig = (signer or self.owner).sign(text, raw=raw_sig)
        a = {"device_id": DEVICE, "image_id": image_id, "board": BOARD, "version": version, "sha256": sha or hashlib.sha256(image).hexdigest(), "size": len(image),
             "url": f"/api/v1/firmware/{image_id}/image", "state": "assigned", "force": False, "manifest": None, "manifest_sig": sig, "manifest_text": text,
             "key_sha256": self.owner.id, "update_mode": self.ks.update_command(DEVICE, image, BOARD, version)}
        a["manifest"] = {"v": 1, "board": manifest_board or BOARD, "version": version}
        self.server.firmware_images[a["url"]] = served if served is not None else image
        self.image = image
        self.server.firmware_updates = [a]
        return a

    async def run(self) -> list[str]:
        """The recorder is held, the server lists the update, the tray takes it. Returns the states the tray told the server."""
        await self.rig.settle(2)
        await self.rig.engine.report()
        await self.rig.engine.wait_firmware()
        return [p["state"] for p in self.server.firmware_posts]

    @property
    def last(self) -> dict:
        return self.server.firmware_posts[-1]

    def nothing_was_sent(self) -> None:
        r = self.rec
        assert r.commands == [] and not r.door_open and r.connects == 0 and r.frames == 0 and r.image_bytes_received == 0, "the recorder was touched"
        assert self.transports.made == 0

    def refused_with(self, words: str) -> None:
        assert self.last["state"] == "failed" and self.last["error"] == words, self.last
        self.nothing_was_sent()


@pytest.fixture
def fw(store, server) -> Fw:
    return Fw(store, server)


# ---------------------------------------------------------------- a good update


def test_a_good_update_is_checked_sent_tested_and_reported(fw):
    async def go():
        fw.offer("4.1.0")
        seen = []
        fw.rig.engine.changes.append(lambda: seen.append(dict(fw.rig.engine.firmware_status().get(DEVICE) or {})))
        assert await fw.run() == ["fetching", "installing", "rebooting"]
        assert all(p["relay"] == "tr-0001" for p in fw.server.firmware_posts)
        r = fw.rec
        assert [c["note"] for c in r.commands] == ["ack"] and r.door_open
        assert bytes(r.slot1) == fw.image and r.uploads_started == 1 and r.image_bytes_received == len(fw.image)
        assert r.tested == hashlib.sha256(fw.image).hexdigest() and r.reset_done
        # the tray let go of the recorder before it opened the service (a second connection would not find it), and it sent no `image confirm`: the recorder does that itself
        assert fw.rig.layer.links == {} and r.connects == 1
        # progress: the percent rose to 100 while the image went
        pcts = [s["pct"] for s in seen if s.get("state") == "installing" and s.get("pct") is not None]
        assert pcts == sorted(pcts) and pcts[0] < 50 and pcts[-1] == 100
        view = fw.rig.engine.recorders()[0]
        assert view.firmware_state == "rebooting" and view.firmware_words() == "Updating to 4.1.0: the recorder restarts"
        # the recorder starts on the new image and connects again: its capability record says so
        fw.rig.dev.cap = fw.rig.dev.cap.model_copy(update={"fw_version": "4.1.0"})
        await fw.rig.settle(3)
        view = fw.rig.engine.recorders()[0]
        assert view.firmware_state == "done" and view.firmware_words() == "Updated to 4.1.0" and view.firmware == "4.1.0"
        assert fw.rig.engine.firmware_status()[DEVICE]["state"] == "done"

    run(go())


def test_the_release_key_is_pinned_the_first_time_and_kept(fw):
    async def go():
        fw.offer("4.1.0")
        await fw.run()
        assert fw.store.release_pins == {fw.owner.id: fw.owner.pem}
        fw.store.save()
        from texzel_tray.store import Store

        assert Store(fw.store.home).release_pins == {fw.owner.id: fw.owner.pem}

    run(go())


def test_a_signature_in_the_64_byte_form_is_not_what_the_server_writes_and_is_refused(fw):
    async def go():
        fw.offer("4.1.0", raw_sig=True)
        await fw.run()
        fw.refused_with("The release manifest is not signed by the release key this tray trusts")

    run(go())


# ---------------------------------------------------------------- the refusals: each one before any byte is sent


def test_a_manifest_for_another_board_is_refused(fw):
    async def go():
        fw.offer("4.1.0", manifest_board="clip")
        await fw.run()
        fw.refused_with("This image is for the board clip, and this recorder is the board cv1")

    run(go())


@pytest.mark.parametrize("version,running", [("3.9.0", "4.0.0"), ("4.0.0", "4.0.0")])
def test_an_image_that_is_not_newer_is_refused_even_when_the_server_forces_it(store, server, version, running):
    async def go():
        fw = Fw(store, server, fw_version=running)
        a = fw.offer(version)
        a["force"] = True  # the server allows a step back for the owner; the tray, like the phone, never takes one
        await fw.run()
        fw.refused_with(f"Version {version} is not newer than the version {running} on the recorder")

    run(go())


def test_an_image_below_the_floor_the_recorder_keeps_is_refused(store, server):
    async def go():
        fw = Fw(store, server, fw_version="3.5.0", fw_floor="4.0.0")
        fw.offer("3.9.0")
        await fw.run()
        fw.refused_with("Version 3.9.0 is older than the lowest version 4.0.0 that the recorder takes")

    run(go())


def test_an_image_whose_byte_was_changed_is_refused(fw):
    """Both ways of changing it: the server lists the original hash and serves another file, and the server lists the hash of the changed file but the manifest was signed for the original."""

    async def go():
        a = fw.offer("4.1.0")
        changed = bytearray(fw.image)
        changed[100] ^= 0xFF
        fw.server.firmware_images[a["url"]] = bytes(changed)
        await fw.run()
        fw.refused_with("The image does not match its checksum")

    run(go())


def test_a_listed_hash_that_follows_a_changed_image_does_not_help(store, server):
    async def go():
        fw = Fw(store, server)
        a = fw.offer("4.1.0")
        changed = bytearray(fw.image)
        changed[100] ^= 0xFF
        a["sha256"] = hashlib.sha256(bytes(changed)).hexdigest()
        fw.server.firmware_images[a["url"]] = bytes(changed)
        await fw.run()
        fw.refused_with("The image does not match the signed release manifest")

    run(go())


def test_a_manifest_not_signed_by_the_pinned_key_is_refused(fw):
    async def go():
        fw.store.release_pins = {fw.owner.id: fw.owner.pem}  # pinned earlier
        stranger = OwnerKey()
        fw.offer("4.1.0", signer=stranger)  # the manifest names the pinned key but the stranger signed it
        await fw.run()
        fw.refused_with("The release manifest is not signed by the release key this tray trusts")

    run(go())


def test_a_server_that_changed_its_release_key_is_not_trusted_until_the_owner_says_so(store, server, monkeypatch):
    async def go():
        fw = Fw(store, server)
        fw.offer("4.1.0")
        assert (await fw.run())[-1] == "rebooting"
        fw.rig.dev.cap = fw.rig.dev.cap.model_copy(update={"fw_version": "4.1.0"})
        # the server makes a new release key and signs the next image with it
        fw.owner = OwnerKey()
        server.release_keys = fw.owner.keys_reply()
        fw.rec.door_open = False
        fw.server.firmware_posts.clear()
        fw.rig.engine._devs[DEVICE].firmware_refused.clear()
        fw.offer("4.2.0", image_id=8)
        await fw.rig.settle(3)
        await fw.rig.engine.report()
        await fw.rig.engine.wait_firmware()
        assert fw.last["state"] == "failed" and fw.last["error"] == "The release manifest is not signed by the release key this tray trusts"
        assert fw.rec.uploads_started == 1  # only the first update ever reached the recorder
        return fw

    fw = run(go())
    # the owner compares the fingerprint and trusts the new key
    monkeypatch.setattr(cli, "ServerApi", lambda base, token, pins=(): server.api())
    assert cli.trust_release_key(store, False, ask=lambda _p: "n") == 1 and store.release_pins != {fw.owner.id: fw.owner.pem}
    assert cli.trust_release_key(store, False, ask=lambda _p: "y") == 0 and store.release_pins == {fw.owner.id: fw.owner.pem}
    assert fingerprint(fw.owner.pem).replace(" ", "") == fw.owner.id[:32]


def test_a_manifest_that_was_changed_after_it_was_signed_is_refused(fw):
    async def go():
        a = fw.offer("4.1.0")
        a["manifest_text"] = a["manifest_text"].replace('"version":"4.1.0"', '"version":"4.1.1"')
        await fw.run()
        fw.refused_with("The release manifest is not signed by the release key this tray trusts")

    run(go())


def test_no_manifest_is_refused(fw):
    async def go():
        a = fw.offer("4.1.0")
        a["manifest_text"] = a["manifest_sig"] = a["manifest"] = None
        await fw.run()
        fw.refused_with("The server sent no signed release manifest")

    run(go())


def test_no_release_key_on_the_server_and_none_pinned_is_refused(fw):
    async def go():
        fw.offer("4.1.0")
        fw.server.release_keys = None
        await fw.run()
        fw.refused_with("This tray has no release key of the server to check the update against")

    run(go())


def test_a_missing_update_mode_is_refused(fw):
    async def go():
        a = fw.offer("4.1.0")
        a["update_mode"] = None  # a recorder that is not enrolled has no signed command
        await fw.run()
        fw.refused_with("The server sent no signed update command")

    run(go())


@pytest.mark.parametrize("wire,words", [
    ("not json", "The signed update command can not be read"),
    ('{"cmd":"update_mode","target":"ble"}', "The signed update command can not be read"),  # a plain command, not a signed one
    ('{"cmd":"signed","m":{"cmd":"update_mode"},"sig":"x"}', "The signed update command does not name the image"),
])
def test_an_update_mode_that_is_not_a_signed_command_for_an_image_is_refused(fw, wire, words):
    async def go():
        a = fw.offer("4.1.0")
        a["update_mode"] = {"name": "update_mode", "ctr": 1, "exp": 2, "wire": wire}
        await fw.run()
        fw.refused_with(words)

    run(go())


def test_an_update_mode_for_another_image_is_refused(fw):
    async def go():
        a = fw.offer("4.1.0")
        a["update_mode"] = fw.ks.update_command(DEVICE, mcuboot("4.1.0", 3000, fill=9), BOARD, "4.1.0")  # signed by the server key, for a different file
        await fw.run()
        fw.refused_with("The signed update command is for another image")

    run(go())


def test_an_update_mode_that_names_another_version_is_refused(fw):
    async def go():
        a = fw.offer("4.1.0")
        a["update_mode"] = fw.ks.update_command(DEVICE, fw.image, BOARD, "4.0.9")
        await fw.run()
        fw.refused_with("The signed update command is for another image")

    run(go())


def test_an_update_mode_the_recorder_does_not_trust_is_refused_by_the_recorder_before_any_image_byte(fw):
    """The tray can not check the server key signature (the recorder holds Ks). A command signed with another key passes the tray and the recorder refuses it at the door."""

    async def go():
        a = fw.offer("4.1.0")
        a["update_mode"] = fw.ks.update_command(DEVICE, fw.image, BOARD, "4.1.0", sign_with=ServerKey().key)
        await fw.run()
        assert fw.last["state"] == "failed" and fw.last["error"] == "The recorder did not accept the signed update command"
        r = fw.rec
        assert [c["reason"] for c in r.commands] == ["role"] and not r.door_open and r.connects == 0 and r.frames == 0 and r.image_bytes_received == 0
        assert fw.transports.made == 0

    run(go())


def test_a_recorder_that_does_not_answer_the_command_ends_the_update(fw, monkeypatch):
    async def go():
        fw.offer("4.1.0")
        fw.rig.engine.rules.link_timeout = 0.1
        monkeypatch.setattr(fw.rec, "signed", lambda env: {"cmd": "something_else", "note": "ack"})
        await fw.run()
        assert fw.last["error"] == "The recorder did not answer the update command"
        assert fw.transports.made == 0 and fw.rec.frames == 0

    run(go())


@pytest.mark.parametrize("charging,pct,words", [(False, 80, "Plug in the cable to update"), (True, 49, "Charge the recorder to at least 50 percent to update"),
                                                  (False, 20, "Plug in the cable to update")])
def test_no_cable_or_a_low_cell_is_refused(store, server, charging, pct, words):
    async def go():
        fw = Fw(store, server)
        fw.offer("4.1.0")
        fw.rig.dev.set_charging(charging)
        fw.rig.dev.battery_pct = pct
        await fw.run()
        fw.refused_with(words)

    run(go())


def test_a_refused_image_is_not_tried_again(fw):
    async def go():
        a = fw.offer("4.1.0", manifest_board="clip")
        await fw.run()
        n = len(fw.server.firmware_posts)
        await fw.rig.engine.report()
        await fw.rig.engine.wait_firmware()
        assert len(fw.server.firmware_posts) == n
        view = fw.rig.engine.recorders()[0]
        assert view.firmware_state == "failed" and view.firmware_words().startswith("Update to 4.1.0 failed: This image is for the board clip")
        assert a["image_id"] in fw.rig.engine._devs[DEVICE].firmware_refused

    run(go())


# ---------------------------------------------------------------- the upload: resume, and a clean failure


def test_a_cut_link_resumes_from_what_the_recorder_holds(fw):
    async def go():
        fw.offer("4.1.0")
        fw.transports.cuts = [8, 5]  # the first two connections end after 8 and 5 requests
        assert (await fw.run())[-1] == "rebooting"
        r = fw.rec
        assert fw.transports.made == 3 and r.connects == 3
        assert bytes(r.slot1) == fw.image and r.uploads_started == 1
        assert r.image_bytes_received == len(fw.image)  # no byte was written twice
        assert r.tested == hashlib.sha256(fw.image).hexdigest() and r.reset_done

    run(go())


def test_a_link_that_keeps_dropping_stops_cleanly(store, server):
    async def go():
        fw = Fw(store, server, installer_kw={"retries": 2})
        fw.offer("4.1.0")
        fw.transports.cuts = [6, 6, 6, 6, 6]
        states = await fw.run()
        assert states == ["fetching", "installing", "failed"]
        assert fw.last["error"] == "The link to the recorder kept breaking. The update was stopped, and the recorder is as it was"
        r = fw.rec
        assert r.tested == "" and not r.reset_done  # nothing was started on the recorder: it keeps the image it runs
        assert len(r.slot1) < len(fw.image)
        view = fw.rig.engine.recorders()[0]
        assert view.firmware_state == "failed" and not fw.rig.engine._devs[DEVICE].updating
        # a failed update leaves the tray free to hold the recorder again
        await fw.rig.settle(40)
        assert fw.rig.dev.held_by == "tr-0001"

    run(go())


def test_a_recorder_that_refuses_the_first_chunk_ends_the_update_with_its_reason(fw):
    """The manifest is genuine, but the image says it is 3.0.0 inside. The recorder's own check (version in the header against its floor) refuses it. Its code (259) is not in
    smpclient's error tables, so the answer is read from the frame."""

    async def go():
        fw.offer("4.1.0", header_version="3.0.0")
        await fw.run()
        assert fw.last["state"] == "failed" and fw.last["error"] == "The recorder refused this image: its version is too old"
        assert fw.rec.frames <= 3 and fw.rec.image_bytes_received == 0 and fw.rec.tested == "" and not fw.rec.reset_done
        assert fw.transports.made == 1  # a refusal is final, no second try

    run(go())


def test_an_update_service_that_is_not_there_ends_the_update(fw):
    async def go():
        fw.offer("4.1.0")
        fw.rec.signed = lambda env: {"cmd": "update_mode", "note": "ack", "target": "ble"}  # the recorder says ack but never opens the service
        await fw.run()
        assert fw.last["state"] == "failed" and "kept breaking" in fw.last["error"]

    run(go())


def test_a_stopped_update_is_never_a_reason_to_hold_other_work(fw):
    """While an update runs the recorder is left alone, and the relay goes on with its pass."""

    async def go():
        fw.offer("4.1.0")
        await fw.rig.settle(2)
        await fw.rig.engine.report()
        d = fw.rig.engine._devs[DEVICE]
        assert d.updating  # the task was started and has not been awaited yet
        await fw.rig.engine.tick()  # a pass with an update running does not touch the recorder
        await fw.rig.engine.wait_firmware()
        assert not d.updating

    run(go())
