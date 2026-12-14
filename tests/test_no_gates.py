"""Nothing in the tray, its windows, its mock or its settings asks for a plan, a licence, a subscription or an account."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = re.compile(r"\b(pro (plan|tier|version|feature|only)|upgrade to|subscription|subscribe|paywall|premium|licen[cs]e key|trial|free tier|unlock|billing|pricing)\b", re.I)


def test_no_gate_words_in_the_code_the_windows_or_the_mock():
    files = [*ROOT.glob("texzel_tray/**/*.py"), *ROOT.glob("design/tray/*.html"), ROOT / "pyproject.toml"]
    files = [f for f in files if f != ROOT / "texzel_tray" / "capture" / "pactl.py"]  # it runs `pactl subscribe`: that word is the name of a sound system command, not a plan
    found = [(str(f.relative_to(ROOT)), m.group(0)) for f in files if f.is_file() for m in FORBIDDEN.finditer(f.read_text())]
    assert found == []


def test_the_settings_have_no_plan_or_licence_field(store):
    assert not {k for k in store.KEYS if re.search(r"plan|licen|tier|sub|trial", k)} - {"plans"}  # `plans` are uploads in flight
