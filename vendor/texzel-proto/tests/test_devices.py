"""The device profiles: the schema is the one the cluster table makes, every profile is valid and complete, and no byte changed.

The firmware embeds the SHA-256 of a profile file, so `devices/SHA256SUMS` lists every file under `devices/` (paths from the repository root, so `sha256sum -c devices/SHA256SUMS` works there) and this test compares the list with the files."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator

from texzel_proto import devicecaps as dc

DEVICES = Path(__file__).resolve().parents[1] / "devices"
IDS = ["espressif/esp32s3-devkitc-i2s", "espressif/esp32s3-devkitm-pdm", "omi/cv1", "omi/dk1", "omi/dk2", "seeed/respeaker-clip", "seeed/xiao-esp32s3-sense"]


def profiles() -> dict[str, bytes]:
    return {p.relative_to(DEVICES).with_suffix("").as_posix(): p.read_bytes() for p in sorted(DEVICES.glob("*/*.json"))}


def test_the_schema_file_is_the_one_the_cluster_table_makes():
    assert (DEVICES / "profile.schema.json").read_text() == json.dumps(dc.profile_schema(), indent=2) + "\n"
    Draft202012Validator.check_schema(dc.profile_schema())


def test_every_board_has_a_profile_and_each_one_is_valid():
    assert sorted(profiles()) == IDS
    schema = Draft202012Validator(json.loads((DEVICES / "profile.schema.json").read_text()))
    for pid, raw in profiles().items():
        doc = json.loads(raw)
        assert list(schema.iter_errors(doc)) == [], pid
        assert dc.check_profile(doc) == [], pid


def test_every_profile_declares_every_cluster_exactly_once():
    for pid, raw in profiles().items():
        d = json.loads(raw)
        places = [*d["clusters"], *d["unconfirmed"], *d["absent"]]
        assert sorted(places) == sorted(dc.NAMES), pid


def test_the_sha256_list_matches_every_file_under_devices():
    listed = {}
    for line in (DEVICES / "SHA256SUMS").read_text().splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    files = {"devices/" + p.relative_to(DEVICES).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(DEVICES.rglob("*")) if p.is_file() and p.name != "SHA256SUMS"}
    assert listed == files
