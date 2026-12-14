"""A real BlueZ controller, no wearable needed (`pytest -m bluez`): the bleak layer starts a scan on the computer's own adapter and stops it again.
What needs a wearable (a recorder seen, held, and the rank byte read from the air) is written in docs/bringup-tray.md."""

from __future__ import annotations

import asyncio

import pytest

from texzel_tray.ble_bleak import BleakLayer

pytestmark = pytest.mark.bluez


def test_the_bleak_layer_scans_and_stops_on_the_real_adapter():
    async def go() -> int:
        layer = BleakLayer()
        seen: list = []
        layer.on_sighting(seen.append)
        await layer.start()
        await asyncio.sleep(4)
        await layer.stop()
        return len(seen)

    # a room full of other Bluetooth devices gives no Texzel sightings, and that is fine: the scan itself must run clean
    assert asyncio.run(go()) >= 0
