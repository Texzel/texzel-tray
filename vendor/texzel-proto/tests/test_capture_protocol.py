"""The capture messages: the fixtures and schemas are in sync, each fixture reads and writes back the same bytes, and each invalid message is refused."""

from __future__ import annotations

import pytest

from texzel_proto import capture as cp
from texzel_proto import capture_fixtures
from texzel_proto.models import canonical


def test_the_capture_fixtures_and_schemas_are_in_sync():
    assert capture_fixtures.main(["--check"]) == 0


@pytest.mark.parametrize("path", sorted((capture_fixtures.DIR).glob("*.json")), ids=lambda p: p.name)
def test_each_fixture_reads_and_writes_back_the_same_bytes(path):
    kind = capture_fixtures.kind_of(path.stem)

    assert canonical(cp.validate(kind, path.read_text())) + "\n" == path.read_text()


@pytest.mark.parametrize("path", sorted((capture_fixtures.DIR / "invalid").glob("*.json")), ids=lambda p: p.name)
def test_each_invalid_message_is_refused(path):
    with pytest.raises(Exception):
        cp.validate(capture_fixtures.kind_of(path.stem), path.read_text())
