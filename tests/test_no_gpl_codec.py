"""No GPL codec library comes with the tray. PyAV's wheel bundled libx264 and libx265 (GPL-2.0-or-later). The memo recorder now writes Opus
through soundfile (libsndfile, LGPL), so the memo extra pulls no GPL codec."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GPL_LIBS = ("libx264", "libx265", "libxvid", "libfdk")


def test_the_lock_file_and_the_project_have_no_pyav():
    assert not re.search(r'^name = "av"$', (ROOT / "uv.lock").read_text(), re.M)
    assert not re.search(r'"av[>=<~ ]', (ROOT / "pyproject.toml").read_text())


def test_no_source_file_imports_pyav():
    bad = [p.relative_to(ROOT).as_posix() for d in ("texzel_tray", "tools", "tests") for p in (ROOT / d).rglob("*.py")
           if p.name != Path(__file__).name and re.search(r"^\s*(import av|from av\b)", p.read_text(errors="ignore"), re.M)]
    assert not bad, bad


def test_the_installed_wheels_carry_no_gpl_codec():
    found = []
    for base in {Path(p) for p in sys.path if p.endswith("site-packages")}:
        found += [f.name for f in base.rglob("*") if f.is_file() and any(f.name.startswith(g) for g in GPL_LIBS)]
        found += [d.name for d in base.iterdir() if d.is_dir() and d.name in ("av", "av.libs")]
    assert not found, found
