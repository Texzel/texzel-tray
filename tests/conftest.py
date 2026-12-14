"""Shared fixtures. The relay logic runs on a fake clock against the simulated wearable of texzel-server (texzel_tray.testing.simble) and a fake server."""

from __future__ import annotations

import asyncio

import keyring
import pytest
from keyring.backend import KeyringBackend

from texzel_tray.engine import RelayEngine
from texzel_tray.store import Store
from texzel_tray.testing.simble import Clock, SimBleLayer, SimDevice, capability
from tests.support.fakeserver import FakeServer

EPOCH_MS = 1_790_000_000_000  # a fixed "now" for the wearable's wall clock


def run(coro):
    return asyncio.run(coro)


class MemoryKeyring(KeyringBackend):
    """A keyring in memory, so no test touches the keyring of the computer that runs it."""

    priority = 1

    def __init__(self):
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.items.get((service, username))

    def set_password(self, service, username, password):
        self.items[(service, username)] = password

    def delete_password(self, service, username):
        self.items.pop((service, username), None)


@pytest.fixture(autouse=True)
def memory_keyring():
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend


@pytest.fixture(scope="session")
def wheel_for(tmp_path_factory):
    """`wheel_for("0.2.0")` builds this tree as that version once per run (a patched one under its own name). Small wheels in a pytest temp folder."""
    out = tmp_path_factory.mktemp("wheels")
    cache: dict = {}

    def build(version: str, name: str = "", patches: dict | None = None, **kw):
        from tests.support.release import build_wheel

        key = (version, name)
        if key not in cache:
            cache[key] = build_wheel(out, version, patches, **kw)
        return cache[key]

    return build


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def store(tmp_path) -> Store:
    s = Store(tmp_path / "home")
    s.server, s.token, s.relay_id, s.name = "https://fake.test", "mt_test", "tr-0001", "Desk"
    s.save()
    return s


class Rig:
    """A tray engine, a simulated wearable, a fake server and one clock that moves them all."""

    def __init__(self, store: Store, server: FakeServer, device_id: str = "dk2-1", rank_order: list[str] | None = None, layer_cls=SimBleLayer, installer=None, **dev_kw):
        self.clock = Clock(start_ms=EPOCH_MS)
        self.server, self.store = server, store
        self.layer = layer_cls(store.relay_id)
        self.dev = self.layer.add(SimDevice(capability(device_id=device_id, **dev_kw), self.clock, segment_s=60))
        self.id = device_id
        store.paired[device_id] = "Omi 2"
        store.addresses[device_id] = device_id
        if rank_order:
            store.orders[device_id] = {"version": 1, "relays": rank_order}
        self.engine = RelayEngine(self.layer, server.api, store, clock=lambda: self.clock.ms / 1000, platform="Linux 7", app="Texzel tray test", form="laptop",
                                  installer=installer)

    def now(self) -> float:
        return self.clock.ms / 1000

    async def step(self, seconds: float = 1.0, rssi: int | None = -60) -> None:
        """Time passes: the wearable's clock moves, an advertisement is heard (unless rssi is None), the relay takes a pass."""
        self.dev.advance(seconds)
        if rssi is not None:
            self.layer.sight(self.id, rssi)
        await self.engine.tick()

    async def settle(self, n: int = 3, rssi: int = -60) -> None:
        for _ in range(n):
            await self.step(1.0, rssi)


@pytest.fixture
def rig(store, server) -> Rig:
    return Rig(store, server)
