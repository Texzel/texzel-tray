"""Saving the store from several threads at once (the service loop, the window and a folder scan all do) must never fail: each writer has its own temporary file."""

import json
import threading

from texzel_tray.store import Store


def test_many_threads_saving_at_once_never_lose_the_rename(tmp_path):
    store = Store(tmp_path / "home")
    store.server, store.token = "https://x.test", "mt_t"
    errors = []

    def hammer():
        try:
            for _ in range(200):
                store.save()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=hammer) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors[:1]
    assert json.loads(store.path.read_text())["server"] == "https://x.test"
    assert sorted(p.name for p in store.home.iterdir()) == ["queue.sealed", "state.json"]
