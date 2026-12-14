"""Build the wheels of this tree for the update tests: real builds of the project, as the version the test names."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import httpx

PROJECT = Path(__file__).resolve().parents[2]
NO_DEPENDENCIES = "# no dependencies: the test wheel declares none, so there is nothing to lock\n"


def build_wheel(out_dir: Path, version: str, patches: dict[str, tuple[str, str]] | None = None, lock: str | None = NO_DEPENDENCIES) -> Path:
    """Builds this tree as `version`. `patches` maps a path inside texzel_tray/ to (old text, new text), to make a version that breaks.
    `lock` is the text of the hash locked dependency list that goes into the wheel (None: a wheel with no list)."""
    src = out_dir / f"src-{version}-{len(list(out_dir.iterdir()))}"
    shutil.copytree(PROJECT / "texzel_tray", src / "texzel_tray", ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "requirements.lock"))
    text = (PROJECT / "pyproject.toml").read_text().replace('version = "0.1.0"', f'version = "{version}"', 1)
    # The test wheel declares no dependencies (an offline install cannot resolve them) and carries a .pth file that shows the new environment the
    # dependencies of the test run. What is under test is the update path, not the download of httpx and bleak.
    text = re.sub(r"^dependencies = \[.*?^\]\n", "dependencies = []\n", text, count=1, flags=re.M | re.S)
    text = re.sub(r"^(gui|memo) = .*$", r"\1 = []", text, flags=re.M)
    text += '\n[tool.hatch.build.targets.wheel.force-include]\n"deps.pth" = "deps.pth"\n'
    (src / "deps.pth").write_text(str(Path(httpx.__file__).resolve().parent.parent) + "\n")
    (src / "pyproject.toml").write_text(text)
    if lock is not None:
        (src / "texzel_tray" / "requirements.lock").write_text(lock)
    for rel, (old, new) in (patches or {}).items():
        f = src / "texzel_tray" / rel
        body = f.read_text()
        assert old in body, f"patch target not found in {rel}"
        f.write_text(body.replace(old, new, 1))
    dist = src / "dist"
    env = {**os.environ, "UV_OFFLINE": "1"}
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(dist), str(src)], check=True, capture_output=True, env=env)
    return next(dist.glob("*.whl"))
