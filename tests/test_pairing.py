"""The tray's half of pairing: the QR link and the typed code are the same offer; a wrong, used or throttled code is refused in words; the token is kept once."""

from __future__ import annotations

import json
import os
import stat

import pytest

from texzel_tray import pairing
from texzel_tray.pairing import PairingOffer, normal_code
from texzel_tray.store import Store
from tests.conftest import run

LINK = "texzel://pair?s=https%3A%2F%2Ffake.test&c=K7M2QXRT"


def test_the_qr_link_and_the_typed_code_are_one_offer():
    a = PairingOffer.from_link(LINK)
    b = PairingOffer.typed("https://fake.test/", "k7m2-qxrt")
    c = PairingOffer.parse(LINK)
    d = PairingOffer.parse("https://fake.test", "K7M2 QXRT")
    assert a == b == c == d == PairingOffer("https://fake.test", "K7M2QXRT")


def test_an_address_without_a_scheme_is_https():
    assert PairingOffer.typed("texzel.example.com", "K7M2QXRT").server == "https://texzel.example.com"


@pytest.mark.parametrize("address,code", [("", "K7M2QXRT"), ("https://fake.test", "SHORT"), ("ftp://x", "K7M2QXRT"), ("texzel://other?s=https://a&c=K7M2QXRT", "")])
def test_what_cannot_be_right_is_not_an_offer(address, code):
    assert PairingOffer.parse(address, code) is None


def test_normal_code():
    assert normal_code("k7m2-qxrt ") == "K7M2QXRT"


def test_a_good_code_pairs_once_and_the_token_is_kept_for_its_owner_only(store, server, tmp_path):
    async def go():
        fresh = Store(tmp_path / "fresh")
        server.codes.add("K7M2QXRT")
        res = await pairing.pair(fresh, PairingOffer.from_link(LINK), "Desk", api=server.api())
        assert res.ok and res.relay_id == "tr-0001" and fresh.is_paired and fresh.token == "mt_test"
        saved = json.loads((tmp_path / "fresh" / "state.json").read_text())
        assert saved["relay_id"] == "tr-0001" and Store(tmp_path / "fresh").is_paired
        if os.name == "posix":
            assert stat.S_IMODE((tmp_path / "fresh" / "state.json").stat().st_mode) == 0o600
        # the code works once
        again = await pairing.pair(Store(tmp_path / "other"), PairingOffer.from_link(LINK), "Desk", api=server.api())
        assert not again.ok and "not valid" in again.error

    run(go())


def test_a_wrong_code_is_refused_in_words_and_five_wrong_codes_say_to_wait(store, server, tmp_path):
    async def go():
        s = Store(tmp_path / "x")
        for _ in range(5):
            r = await pairing.pair(s, PairingOffer("https://fake.test", "AAAAAAAA"), api=server.api())
            assert not r.ok and "It works one time and expires after 10 minutes" in r.error
        r = await pairing.pair(s, PairingOffer("https://fake.test", "AAAAAAAA"), api=server.api())
        assert "Wait a minute" in r.error and not s.is_paired

    run(go())


def test_a_server_that_does_not_answer_is_said_in_words(tmp_path, server):
    async def go():
        server.down = True
        r = await pairing.pair(Store(tmp_path / "x"), PairingOffer("https://fake.test", "AAAAAAAA"), api=server.api())
        assert r.error.startswith("Cannot reach the server")

    run(go())


def test_the_pair_request_says_tray_and_carries_the_form(store, server, tmp_path, monkeypatch):
    async def go():
        seen = {}
        real = server.handle

        async def spy(req):
            if req.url.path.endswith("/pair"):
                seen["body"], seen["headers"] = json.loads(req.content), dict(req.headers)
            return await real(req)

        server.handle = spy
        server.codes.add("K7M2QXRT")
        import httpx

        from texzel_tray.api import ServerApi

        api = ServerApi("https://fake.test", "", client=httpx.AsyncClient(transport=httpx.MockTransport(spy)))
        monkeypatch.setattr("texzel_tray.machine.form", lambda: "desktop")
        await pairing.pair(Store(tmp_path / "x"), PairingOffer.from_link(LINK), "Desk", api=api)
        assert seen["body"] == {"code": "K7M2QXRT", "name": "Desk", "kind": "tray"}
        assert seen["headers"]["x-relay-form"] == "desktop" and seen["headers"]["x-relay-app"].startswith("Texzel tray")

    run(go())


def test_unpair_forgets_the_server_and_the_token(store):
    store.unpair()
    again = Store(store.home)
    assert not again.is_paired and again.token == "" and again.server == ""
