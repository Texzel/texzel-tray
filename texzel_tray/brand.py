"""The brand source: the name, the slug and the colour tokens, read from `brand.json` (next to this file).

Every text that people read gets the name from here (`brand.get().name`), never from a literal. A test selects another brand with the
environment variable TRAY_BRAND_FILE (a path to a file like `brand.json`); nothing else reads it.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DEFAULT = Path(__file__).with_name("brand.json")
TEST_ENV = "TRAY_BRAND_FILE"


@dataclass(frozen=True)
class Brand:
    name: str
    short_name: str
    slug: str
    domain: str
    mark: dict
    colors: dict

    @property
    def tray_name(self) -> str:
        """The name of this program: "<name> tray"."""
        return f"{self.name} tray"

    @property
    def command(self) -> str:
        """The command that starts it."""
        return f"{self.slug}-tray"

    def env_name(self, suffix: str) -> str:
        """The environment variable `<SLUG>_<suffix>` (for example TRAY_HOME) that this program reads."""
        return f"{self.slug.upper()}_{suffix}"

    @property
    def link_scheme(self) -> str:
        """The scheme of the pairing link the server shows."""
        return self.slug

    @property
    def example_host(self) -> str:
        """The server address a person might type, as an example in a field."""
        return f"{self.slug}.example.com"


@lru_cache(maxsize=8)
def _read(path: str) -> Brand:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Brand(**{k: data[k] for k in Brand.__dataclass_fields__})


def load(path: str | os.PathLike | None = None) -> Brand:
    return _read(str(path or DEFAULT))


def get() -> Brand:
    """The brand in force: the real one, or the test brand named by TRAY_BRAND_FILE."""
    return load(os.environ.get(TEST_ENV) or None)
