"""The aliases that once kept the previous name are gone: the link scheme, the settings folder and variable, the update key variable, the wheel name,
the second command and the recorder name. The previous name is in this file only as bytes."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from texzel_tray import brand, oggopus, store, update
from texzel_tray.ble_bleak import BleakLayer
from texzel_tray.pairing import PairingOffer
from texzel_tray.protocol import SERVICE

ROOT = Path(__file__).resolve().parents[1]
OLD = bytes.fromhex("6d656d726969").decode()  # legacy value, see tests/test_old_name_gate.py
LINK = "://pair?s=https%3A%2F%2Ffake.test&c=K7M2QXRT"


def test_only_the_link_of_the_brand_is_a_pairing_offer():
    offer = PairingOffer.from_link("texzel" + LINK)
    assert offer is not None and offer.code == "K7M2QXRT"
    assert PairingOffer.from_link(OLD + LINK) is None
    assert PairingOffer.from_link("texzel://elsewhere?s=https%3A%2F%2Fx&c=K7M2QXRT") is None


def test_the_desktop_entry_and_the_commands_know_only_the_new_name():
    entry = (ROOT / "packaging" / "texzel-tray-pair.desktop").read_text(encoding="utf-8")
    assert "MimeType=x-scheme-handler/texzel;\n" in entry + "\n" and "Exec=texzel-tray pair %u" in entry
    scripts = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'texzel-tray = "texzel_tray.cli:main"' in scripts and f"{OLD}-tray" not in scripts
    assert not (ROOT / "packaging" / "bridge").exists() and not (ROOT / "tools" / "build_bridge.py").exists()


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    for name in ("TEXZEL_TRAY_HOME", f"{OLD.upper()}_TRAY_HOME", "TRAY_BRAND_FILE", "APPDATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def test_the_settings_folder_of_the_previous_name_is_not_used(clean_env, monkeypatch):
    old = clean_env / "cfg" / f"{OLD}-tray"
    old.mkdir(parents=True)
    (old / "state.json").write_text("{}")
    assert store.default_home() == clean_env / "cfg" / "texzel-tray"
    monkeypatch.setenv(f"{OLD.upper()}_TRAY_HOME", str(clean_env / "old"))
    assert store.default_home() == clean_env / "cfg" / "texzel-tray"
    monkeypatch.setenv("TEXZEL_TRAY_HOME", str(clean_env / "new"))
    assert store.default_home() == clean_env / "new"


def test_the_update_key_variable_of_the_previous_name_is_not_read(monkeypatch, tmp_path):
    one = tmp_path / "one.json"
    one.write_bytes(update.ROOT_FILE.read_bytes() + b"\n")  # another file than the one in the package, but still a root
    monkeypatch.delenv(update.KEY_ENV, raising=False)
    monkeypatch.setenv(f"{OLD.upper()}_TRAY_UPDATE_KEY", str(one))
    assert update.load_trusted_root() == update.ROOT_FILE.read_bytes()  # the old variable does not replace the root in the package
    monkeypatch.setenv(update.KEY_ENV, str(one))
    assert update.load_trusted_root() == one.read_bytes()
    assert update.KEY_ENV == "TEXZEL_TRAY_UPDATE_KEY"


def test_the_updater_takes_only_the_wheel_of_the_brand():
    assert update.WHEEL_RE.match("texzel_tray-0.2.0-py3-none-any.whl")
    for name in (f"{OLD}_tray-0.2.0-py3-none-any.whl", "other_tray-0.2.0-py3-none-any.whl"):
        assert not update.WHEEL_RE.match(name), name


def test_a_recorder_is_known_by_its_service_not_by_its_name():
    out = []
    ly = BleakLayer(client_factory=None, scanner_factory=lambda detection_callback: None)
    ly.on_sighting(out.append)

    def advert(address, name, service):
        device = SimpleNamespace(address=address, name=name)
        return device, SimpleNamespace(service_uuids=[service] if service else [], manufacturer_data={}, rssi=-60, local_name=name)

    ly._on_advert(*advert("AA:01", "Texzel", SERVICE))
    ly._on_advert(*advert("AA:02", OLD, SERVICE))  # a name the tray no longer recognises: the service still counts
    ly._on_advert(*advert("AA:03", "Texzel", None))  # the name alone does not count
    ly._on_advert(*advert("AA:04", OLD, None))
    assert [(s.device_id, s.name) for s in out] == [("AA:01", "Texzel"), ("AA:02", OLD)]


def test_the_ogg_vendor_string_is_the_brand():
    assert oggopus.tags() == b"OpusTags" + (6).to_bytes(4, "little") + b"texzel" + (0).to_bytes(4, "little")


def test_the_brand_is_texzel():
    b = brand.load()
    assert (b.name, b.slug, b.command, b.link_scheme, b.domain) == ("Texzel", "texzel", "texzel-tray", "texzel", "texzel.com")
    assert not hasattr(b, "legacy_link_schemes")
