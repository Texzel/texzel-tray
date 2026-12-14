"""The package version has one source, pyproject.toml. The module, the changelog and the wire version must agree with it."""

import re
from pathlib import Path

import texzel_proto
from texzel_proto.models import VERSION

ROOT = Path(__file__).resolve().parents[1]


def project_version():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1)


def test_the_module_version_equals_the_project_version():
    assert texzel_proto.__version__ == project_version()


def test_the_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", project_version())


def test_the_major_version_equals_the_wire_version():
    assert int(project_version().split(".")[0]) == VERSION


def test_the_changelog_has_an_entry_for_the_version():
    assert re.search(rf"^## {re.escape(project_version())}\b", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
