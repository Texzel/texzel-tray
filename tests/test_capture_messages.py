"""The capture messages against the fixtures of the server (tests/fixtures/capture, refreshed with tools/sync-capture-fixtures.sh)."""

from __future__ import annotations

from pathlib import Path

import pytest

from texzel_tray.capture import messages

FIXTURES = Path(__file__).parent / "fixtures" / "capture"
VALID = sorted(FIXTURES.glob("*.json"))
INVALID = sorted((FIXTURES / "invalid").glob("*.json"))


def kind_of(path: Path) -> str:
    """The first words of the file name are the message kind: `capture_inputs_tray.json` is a `capture_inputs`."""
    return "_".join(path.stem.split("_")[:2])


def test_the_fixtures_are_there():
    assert len(VALID) >= 10 and len(INVALID) >= 8
    assert {kind_of(p) for p in VALID} == set(messages.KINDS)


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_each_valid_fixture_reads_and_writes_back_the_same_bytes(path):
    raw = path.read_text()
    msg = messages.parse(kind_of(path), raw)
    assert msg.text() + "\n" == raw


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_each_invalid_fixture_is_refused(path):
    with pytest.raises(ValueError):
        messages.parse(kind_of(path), path.read_text())


def test_a_message_that_is_not_json_is_refused():
    with pytest.raises(ValueError):
        messages.parse("capture_hint", "{not json")


def test_a_float_a_bool_and_a_protocol_from_the_future_are_refused():
    base = {"relay_id": "tr-1", "app": "zoom", "since_ms": 5}
    assert messages.CaptureHint.of(base).since_ms == 5
    for bad in ({**base, "since_ms": 5.0}, {**base, "since_ms": True}, {**base, "protocol": 2}):
        with pytest.raises(ValueError):
            messages.CaptureHint.of(bad)
