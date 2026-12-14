"""The tray's half of the transport rules: the key check with real certificates, no plain http, the token in the keyring and the sealed queue."""

from __future__ import annotations

import json
import ssl
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import keyring
import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from keyring.backends.fail import Keyring as FailKeyring

from texzel_tray import brand, pairing, pins
from texzel_tray.api import PIN_CHANGED, NetworkFailure, ServerApi, normalize_base
from texzel_tray.memo import MemoRecorder
from texzel_tray.pairing import PairingOffer
from texzel_tray.store import Store
from texzel_tray.vault import SealError, Vault
from tests.conftest import run
from tests.support.tlsrig import TestCA, TlsServer
from tests.test_memo import Tone
from tests.test_watch import Clock


@pytest.fixture
def ca(tmp_path):
    folder = tmp_path / "certs"
    folder.mkdir()
    return TestCA(folder)


def get(api: ServerApi, path: str = "/healthz"):
    async def go():
        try:
            return await api.get_json(path)
        finally:
            await api.aclose()

    return run(go())


# ---------------------------------------------------------------- the pin


def test_the_pin_is_the_server_formula_base64url_sha256_of_the_spki_without_padding(ca):
    leaf = ca.leaf("a")
    spki = leaf.cert.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    assert leaf.pin == urlsafe_b64encode(sha256(spki).digest()).decode().rstrip("=")
    assert len(leaf.pin) == 43 and pins.PIN_FORMAT.match(leaf.pin)


def test_a_pin_that_is_not_43_url_safe_characters_is_dropped():
    good = "A" * 43
    assert pins.clean_pins([good, "short", "B" * 44, "", good, "C" * 42 + "+"]) == [good]


# ---------------------------------------------------------------- a real TLS 1.3 server


def test_the_key_of_the_first_pin_is_accepted_and_the_token_is_sent(ca):
    leaf = ca.leaf("now")
    with TlsServer(leaf) as srv:
        res = get(ServerApi(srv.url, "mt_secret", pins=[leaf.pin, "N" * 43]))
        assert res.ok and srv.seen.auth == ["Bearer mt_secret"]


def test_a_key_that_matches_no_pin_is_refused_before_the_token_is_sent(ca):
    real, impostor = ca.leaf("real"), ca.leaf("impostor")
    with TlsServer(impostor) as srv:
        api = ServerApi(srv.url, "mt_secret", pins=[real.pin, "N" * 43])
        with pytest.raises(NetworkFailure) as e:
            get(api)
        assert e.value.reason == PIN_CHANGED
        assert srv.seen.paths == [] and srv.seen.auth == []  # not one request line reached the wrong server


def test_the_second_pin_is_accepted_during_a_rotation_and_the_api_says_so(ca):
    old, new = ca.leaf("old"), ca.leaf("new")
    with TlsServer(new, pins_answer=[new.pin, "N" * 43]) as srv:
        api = ServerApi(srv.url, "mt_secret", pins=[old.pin, new.pin])

        async def go():
            try:
                assert (await api.get_json("/healthz")).ok
                assert api.rotated
                return await api.current_pins()
            finally:
                await api.aclose()

        assert run(go()) == [new.pin, "N" * 43]


def test_the_first_pin_is_not_a_rotation(ca):
    leaf = ca.leaf("now")
    with TlsServer(leaf) as srv:
        api = ServerApi(srv.url, "t", pins=[leaf.pin, "N" * 43])
        assert get(api).ok and not api.rotated


def test_the_tray_keeps_the_new_pins_after_a_rotation(store, ca):
    old, new = ca.leaf("old"), ca.leaf("new")
    answer = [new.pin, "N" * 43]
    with TlsServer(new, pins_answer=answer) as srv:
        from tests.conftest import Rig
        from tests.support.fakeserver import FakeServer

        store.server, store.pins = srv.url, [old.pin, new.pin]
        rig = Rig(store, FakeServer())
        rig.engine.api_factory = lambda: ServerApi(store.server, store.token, pins=store.pins)

        async def go():
            await rig.engine.report()

        run(go())
        # the test server answers the report with {} (not the contract), so only the rotation step is checked here
        assert store.pins == answer


def test_a_certificate_that_has_ended_is_refused_even_with_the_right_key(ca):
    old = ca.leaf("old", days_from=-30, days_to=-1)
    with TlsServer(old) as srv, pytest.raises(NetworkFailure) as e:
        get(ServerApi(srv.url, "t", pins=[old.pin, "N" * 43]))
    assert e.value.reason == PIN_CHANGED


def test_a_server_that_speaks_tls_12_only_is_refused(ca):
    leaf = ca.leaf("old")
    with TlsServer(leaf, min_version=ssl.TLSVersion.TLSv1_2, max_version=ssl.TLSVersion.TLSv1_2) as srv, pytest.raises(NetworkFailure) as e:
        get(ServerApi(srv.url, "t", pins=[leaf.pin, "N" * 43]))
    assert e.value.reason != PIN_CHANGED and srv.seen.paths == []


def test_without_pins_the_computers_own_trust_list_decides_and_a_private_ca_fails(ca):
    leaf = ca.leaf("now")
    with TlsServer(leaf) as srv, pytest.raises(NetworkFailure):
        get(ServerApi(srv.url, "t"))


def test_a_certificate_check_by_hand(ca):
    leaf = ca.leaf("now")
    assert pins.check_certificate(leaf.der, ["x" * 43, leaf.pin]) == leaf.pin
    with pytest.raises(pins.PinMismatch):
        pins.check_certificate(leaf.der, ["x" * 43])
    with pytest.raises(pins.PinMismatch):
        pins.check_certificate(leaf.der, [leaf.pin], now=datetime.now(UTC) + timedelta(days=4000))
    with pytest.raises(pins.PinMismatch):
        pins.check_certificate(b"not a certificate", [leaf.pin])


# ---------------------------------------------------------------- the pairing link and the words


def test_the_link_holds_k_and_k2_and_pairing_keeps_them(ca, tmp_path):
    leaf, nxt = ca.leaf("now"), ca.leaf("next")
    with TlsServer(leaf) as srv:
        link = f"texzel://pair?s={srv.url.replace(':', '%3A').replace('/', '%2F')}&c=K7M2QXRT&k={leaf.pin}&k2={nxt.pin}"
        offer = PairingOffer.from_link(link)
        assert offer is not None and offer.pins == [leaf.pin, nxt.pin]
        s = Store(tmp_path / "fresh")
        res = run(pairing.pair(s, offer, "Desk"))
        assert res.ok and s.pins == [leaf.pin, nxt.pin]
        assert Store(tmp_path / "fresh").pins == [leaf.pin, nxt.pin]


def test_a_wrong_pin_at_pairing_says_the_certificate_changed_and_sends_no_code(ca, tmp_path):
    leaf, other = ca.leaf("now"), ca.leaf("other")
    with TlsServer(leaf) as srv:
        res = run(pairing.redeem(PairingOffer(srv.url, "K7M2QXRT", [other.pin]), "Desk"))
        assert not res.ok and res.error == "This server's certificate changed. Pair again."
        assert srv.seen.paths == []


def test_the_words_have_no_dashes_as_punctuation():
    assert pins.MISMATCH_TEXT == "This server's certificate changed. Pair again."
    assert " - " not in pins.MISMATCH_TEXT and "—" not in pins.MISMATCH_TEXT


# ---------------------------------------------------------------- http is refused


def test_plain_http_is_refused_for_every_address(monkeypatch):
    monkeypatch.delenv("TEXZEL_ALLOW_LOOPBACK_HTTP", raising=False)
    for url in ("http://192.0.2.10:8765", "http://texzel.lan", "http://127.0.0.1:8765", "http://localhost:8765"):
        assert normalize_base(url) == ""
    assert normalize_base("https://texzel.lan:8765/") == "https://texzel.lan:8765"


def test_the_development_variable_opens_loopback_only(monkeypatch):
    monkeypatch.setenv("TEXZEL_ALLOW_LOOPBACK_HTTP", "1")
    assert normalize_base("http://127.0.0.1:8766") == "http://127.0.0.1:8766"
    assert normalize_base("http://localhost:8766") == "http://localhost:8766"
    assert normalize_base("http://192.0.2.10:8765") == ""
    assert normalize_base("http://texzel.lan") == ""


def test_a_refused_address_makes_no_request(monkeypatch):
    monkeypatch.delenv("TEXZEL_ALLOW_LOOPBACK_HTTP", raising=False)
    with pytest.raises(NetworkFailure) as e:
        get(ServerApi("http://192.0.2.10:8765", "t"))
    assert e.value.reason == "no server address"


# ---------------------------------------------------------------- the token in the keyring


def test_the_token_is_in_the_keyring_and_not_in_the_settings_file(tmp_path, memory_keyring):
    s = Store(tmp_path / "home")
    s.server, s.token, s.relay_id = "https://x.test", "mt_secret_value", "tr-1"
    s.save()
    assert "mt_secret_value" not in (tmp_path / "home" / "state.json").read_text()
    assert s.token_storage == "keyring"
    again = Store(tmp_path / "home")
    assert again.token == "mt_secret_value" and again.is_paired and again.token_storage == "keyring"


def test_with_no_keyring_the_token_stays_in_a_private_file_and_the_status_says_so(tmp_path):
    keyring.set_keyring(FailKeyring())
    s = Store(tmp_path / "home")
    s.server, s.token, s.relay_id = "https://x.test", "mt_secret_value", "tr-1"
    s.save()
    assert json.loads((tmp_path / "home" / "state.json").read_text())["token"] == "mt_secret_value"
    assert s.token_storage == "file"
    assert Store(tmp_path / "home").token == "mt_secret_value"
    from texzel_tray.service import Service

    assert "no keyring" in Service.storage_warning(type("S", (), {"store": s})())


def test_a_token_from_an_older_version_moves_to_the_keyring_on_the_next_save(tmp_path, memory_keyring):
    home = tmp_path / "home"
    home.mkdir()
    (home / "state.json").write_text(json.dumps({"server": "https://x.test", "token": "mt_old", "relay_id": "tr-1"}))
    s = Store(home)
    assert s.token == "mt_old" and s.token_storage == "file"
    s.save()
    assert s.token_storage == "keyring" and json.loads((home / "state.json").read_text())["token"] == ""


def test_unpair_removes_the_token_from_the_keyring(tmp_path, memory_keyring):
    s = Store(tmp_path / "home")
    s.server, s.token, s.relay_id, s.pins = "https://x.test", "mt_t", "tr-1", ["A" * 43]
    s.save()
    s.unpair()
    assert Store(tmp_path / "home").token == "" and Store(tmp_path / "home").pins == [] and not memory_keyring.items.get((brand.get().command, f"token:{(tmp_path / 'home').resolve()}"))


# ---------------------------------------------------------------- the sealed queue


def test_the_queue_is_sealed_on_disk_and_comes_back(tmp_path):
    s = Store(tmp_path / "home")
    s.plans = {"rec-very-secret-id": {"device": "dk2-1", "segs": [{"rec": 7, "seq": 1}]}}
    s.to_confirm = {"dk2-1": {"7/1": {"rec": 7, "seq": 1}}}
    s.save()
    raw = (tmp_path / "home" / "queue.sealed").read_bytes()
    assert raw.startswith(b"TXQ1") and b"rec-very-secret-id" not in raw and b"dk2-1" not in raw
    assert "rec-very-secret-id" not in (tmp_path / "home" / "state.json").read_text()
    again = Store(tmp_path / "home")
    assert again.plans == s.plans and again.to_confirm == s.to_confirm and not again.queue_error


def test_a_queue_that_does_not_open_is_not_overwritten_and_the_owner_is_told(tmp_path, memory_keyring):
    s = Store(tmp_path / "home")
    s.plans = {"p": {"segs": []}}
    s.save()
    before = (tmp_path / "home" / "queue.sealed").read_bytes()
    memory_keyring.items.clear()  # the keyring is gone: a new key is made and the old blob does not open
    lost = Store(tmp_path / "home")
    assert lost.queue_error and lost.plans == {}
    lost.save()
    assert (tmp_path / "home" / "queue.sealed").read_bytes() == before


def test_a_sealed_blob_moved_to_another_name_does_not_open(tmp_path):
    v = Vault(tmp_path)
    blob = v.seal(b"audio", b"memo:a:0")
    assert v.unseal(blob, b"memo:a:0") == b"audio"
    with pytest.raises(SealError):
        v.unseal(blob, b"memo:b:0")
    with pytest.raises(SealError):
        v.unseal(blob[:-1] + bytes([blob[-1] ^ 1]), b"memo:a:0")


def test_a_queue_from_an_older_version_is_read_and_then_sealed(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "state.json").write_text(json.dumps({"plans": {"plan-xyz": {"segs": []}}, "to_confirm": {}}))
    s = Store(home)
    assert s.plans == {"plan-xyz": {"segs": []}}
    s.save()
    assert "plan-xyz" not in (home / "state.json").read_text() and (home / "queue.sealed").read_bytes().startswith(b"TXQ1")


def test_a_memo_waits_on_disk_as_ciphertext_and_still_arrives(store, server):
    async def go():
        clock = Clock()
        memo = MemoRecorder(store, server.api, clock, lambda: Tone(1.0))
        memo.start()
        memo_id = memo.stop()
        files = sorted((store.home / "memos" / memo_id).glob("*.ogg"))
        assert files and all(f.read_bytes().startswith(b"TXQ1") and b"OggS" not in f.read_bytes() for f in files)
        arrived = await memo.send_pending()
        assert arrived == [memo_id] and server.recordings[memo_id].closed

    run(go())


def test_a_memo_written_plain_by_an_older_version_is_still_sent(store, server):
    async def go():
        clock = Clock()
        memo = MemoRecorder(store, server.api, clock, lambda: Tone(1.0))
        memo.start()
        memo_id = memo.stop()
        v = store.vault
        for f in (store.home / "memos" / memo_id).glob("*.ogg"):
            n = int(f.stem)
            f.write_bytes(v.unseal(f.read_bytes(), f"memo:{memo_id}:{n}".encode()))
        assert (await memo.send_pending()) == [memo_id]

    run(go())
