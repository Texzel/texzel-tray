"""`texzel-tray check`: starts the parts of the tray without running them, and says what is wrong. The updater runs it on a new install before it keeps it."""

from __future__ import annotations

import json
from pathlib import Path

from . import __version__
from .store import Store


def problems(home: Path | None, expect_version: str = "") -> list[str]:
    found: list[str] = []
    if expect_version and __version__ != expect_version:
        found.append(f"This install is version {__version__}, not version {expect_version}.")
    try:
        from .ble_bleak import BleakLayer
        from .service import Service

        store = Store(home)
        if store.path.exists():
            json.loads(store.path.read_text())  # Store.load skips a bad file, so read it here
        service = Service(store, BleakLayer())
        service.status()
        service.api_factory()
    except Exception as e:  # any failure at all means this install must not be kept
        found.append(f"The tray could not start: {type(e).__name__}: {e}")
    return found
