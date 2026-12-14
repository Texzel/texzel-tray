"""Settings: defaults, then a TOML file, then environment variables, then command line flags."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping

ENV_PREFIX = "TEXZEL_UPDATES_"


@dataclass(frozen=True)
class Expiry:
    """Days each role stays valid after it is signed."""

    root: int = 365
    targets: int = 90
    snapshot: int = 30
    timestamp: int = 7


@dataclass(frozen=True)
class Settings:
    repo: Path = Path("repo")
    target_base_url: str | None = None
    passphrase_file: Path | None = None
    expiry: Expiry = field(default_factory=Expiry)

    @classmethod
    def load(
        cls,
        config_path: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        **overrides: object,
    ) -> "Settings":
        env = os.environ if env is None else env
        path = config_path or env.get(ENV_PREFIX + "CONFIG")
        data: dict = {}
        if path:
            with open(path, "rb") as handle:
                data = tomllib.load(handle)
        settings = cls()
        if "repo" in data:
            settings = replace(settings, repo=Path(data["repo"]).expanduser())
        if "target_base_url" in data:
            settings = replace(settings, target_base_url=data["target_base_url"])
        if "passphrase_file" in data:
            settings = replace(settings, passphrase_file=Path(data["passphrase_file"]).expanduser())
        if "expiry_days" in data:
            settings = replace(settings, expiry=Expiry(**{**vars(Expiry()), **data["expiry_days"]}))
        if env.get(ENV_PREFIX + "REPO"):
            settings = replace(settings, repo=Path(env[ENV_PREFIX + "REPO"]).expanduser())
        if env.get(ENV_PREFIX + "TARGET_BASE_URL"):
            settings = replace(settings, target_base_url=env[ENV_PREFIX + "TARGET_BASE_URL"])
        if env.get(ENV_PREFIX + "PASSPHRASE_FILE"):
            settings = replace(settings, passphrase_file=Path(env[ENV_PREFIX + "PASSPHRASE_FILE"]).expanduser())
        given = {k: v for k, v in overrides.items() if v is not None}
        if "repo" in given:
            given["repo"] = Path(given["repo"]).expanduser()
        if "passphrase_file" in given:
            given["passphrase_file"] = Path(given["passphrase_file"]).expanduser()
        return replace(settings, **given)
