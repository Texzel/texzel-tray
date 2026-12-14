"""The window and the menu match the mock (design/tray/index.html) in structure and words, in the Qt offscreen render. The pictures go to
~/.cache/texzel-shots/tray-qt for a look beside the mock's (`design/tray/shoot.py`)."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QLineEdit, QPushButton, QScrollArea  # noqa: E402

from texzel_tray.gui.app import MainWindow, Tray, make_app  # noqa: E402
from texzel_tray.service import Service, run_in_thread  # noqa: E402
from texzel_tray.store import Store  # noqa: E402
from texzel_tray.testing.simble import SimBleLayer, SimDevice, capability  # noqa: E402
from tests.support.fakeserver import FakeServer  # noqa: E402

SHOTS = Path.home() / ".cache" / "texzel-shots" / "tray-qt"


@pytest.fixture(scope="module")
def app():
    return make_app([])


def texts(widget) -> list[str]:
    out = [w.text() for w in widget.findChildren(QLabel) if w.text()]
    out += [b.text() for b in widget.findChildren(QPushButton) if b.text()]
    return out


def pump(app, seconds: float = 0.3, until=None) -> None:
    end = time.time() + seconds
    while time.time() < end or (until and not until() and time.time() < end + 6):
        app.processEvents()
        time.sleep(0.02)
        if until and until():
            break


def shot(window, name: str) -> None:
    """The picture is taken after the window has painted (a page that was just refreshed shows its new widgets only on the next turn of the event loop)."""
    SHOTS.mkdir(parents=True, exist_ok=True)
    window.show()
    pump(QApplication.instance(), 0.3)
    window.grab().save(str(SHOTS / f"{name}.png"))


@pytest.fixture
def world(app, tmp_path):
    server = FakeServer()
    store = Store(tmp_path / "home")
    layer = SimBleLayer("tr-0001")
    service = Service(store, layer, api_factory=server.api, stable_s=0.3, rescan_s=1.0)
    service.pair_api = lambda _addr: server.api()
    run_in_thread(service)
    for _ in range(100):
        if service.loop is not None:
            break
        time.sleep(0.02)
    window = MainWindow(service)
    window.resize(760, 500)
    yield server, store, layer, service, window
    service.stop()
    window.timer.stop()
    time.sleep(0.2)


def pair_up(server, store, service):
    store.server, store.token, store.relay_id, store.name = "https://fake.test", "mt_test", "tr-0001", "Laptop tray"
    store.save()


def test_the_nav_has_the_four_pages_and_opens_on_pairing_when_unpaired(world):
    server, store, layer, service, window = world
    assert [p.title for p in window.pages] == ["Pairing", "Recorders", "Watch Folders", "Status"]
    assert [i.text.text() for i in window.items] == ["Pairing", "Recorders", "Watch Folders", "Status"]
    assert window.stack.currentIndex() == 0
    t = texts(window.pages[0])
    assert "Pairing" in t and "Pair" in t and "Server address, or the pairing link" in t and "Pairing code" in t and "Name of this computer" in t
    assert "The code works one time. It expires after 10 minutes." in t
    assert any(x.startswith("Pair this computer first.") for x in t)
    for i in (1, 2, 3):
        window.show_page(window.pages[i].title)
        assert "Pair this computer first." in texts(window.pages[i])
    shot(window, "pairing")


def test_pairing_with_the_link_or_the_code_in_the_window(app, world):
    server, store, layer, service, window = world
    page = window.pages[0]
    page.address.setText("texzel://pair?s=https%3A%2F%2Ffake.test&c=K7M2QXRT")
    page.name.setText("Laptop tray")
    server.codes.add("K7M2QXRT")
    page.pair()
    pump(app, until=lambda: store.is_paired)
    assert store.is_paired and store.name == "Laptop tray"
    pump(app, 0.2)
    window.refresh()
    t = texts(window.pages[0])
    assert {"Server", "This computer", "Relay ID", "Connection", "Connected", "Test", "Unpair", "https://fake.test", "tr-0001"} <= set(t)
    assert window.items[1].count.isHidden() and window.items[2].count.isHidden()  # nothing paired and no folders yet: no count pills
    shot(window, "pairing-paired")
    page.unpair()
    assert not store.is_paired and "Pair" in texts(page)


def test_a_wrong_code_is_said_in_words(app, world):
    server, store, layer, service, window = world
    page = window.pages[0]
    page.address.setText("https://fake.test")
    page.code.setText("AAAAAAAA")
    page.pair()
    pump(app, until=lambda: "not valid" in page.result.text())
    assert "That code is not valid. It works one time and expires after 10 minutes." in page.result.text() and not store.is_paired
    page.address.setText("")
    page.pair()
    assert page.result.text().startswith("Enter the server address")


def test_recorders_rows_say_where_each_one_is(app, world):
    server, store, layer, service, window = world
    pair_up(server, store, service)
    layer.add(SimDevice(capability(device_id="dk2-1", model="Omi DK2"), segment_s=60))
    layer.devices["dk2-1"][0].held_by = "ph-1"
    layer.devices["dk2-1"][0].relays = ["ph-1", "tr-0001"]
    store.orders["dk2-1"] = {"version": 1, "relays": ["ph-1", "tr-0001"]}
    store.paired["dk2-1"] = "DK2 on desk"
    service.engine._listen()
    layer.sight("dk2-1", -81)
    store.paired["omi-old"] = "Omi 1"
    window.show_page("Recorders")
    pump(app, 1.2)
    window.refresh()
    page = window.pages[1]
    t = texts(page)
    assert "Recorders" in t and "Pair Recorder" in t and "Paired" in t
    assert "DK2 on desk" in t and "Omi 1" in t
    subs = " ".join(t)
    assert "Held by another relay" in subs and "Signal -81 dBm" in subs and "Not in range" in subs
    assert "Order: \u2068ph-1\u2069, \u2068tr-0001\u2069 (2nd)" in subs  # names are isolated (U+2068, U+2069)
    assert window.items[1].count.text() == "2"
    shot(window, "recorders")


def test_recorders_with_no_bluetooth_and_none_paired(app, world):
    server, store, layer, service, window = world
    pair_up(server, store, service)
    service.bluetooth_error = "No Bluetooth adapters found."
    window.show_page("Recorders")
    pump(app, 0.2)
    window.refresh()
    t = texts(window.pages[1])
    assert "Bluetooth is not available on this computer: No Bluetooth adapters found. Watch folders keep working." in t
    assert "No recorders yet. Turn Bluetooth on, then choose Pair Recorder." in t
    assert not next(b for b in window.pages[1].findChildren(QPushButton) if b.text() == "Pair Recorder").isEnabled()
    shot(window, "recorders-empty")


def test_watch_folders_add_import_pause_and_refuse(app, world, tmp_path):
    server, store, layer, service, window = world
    pair_up(server, store, service)
    page = window.pages[2]
    window.show_page("Watch Folders")
    pump(app, 0.2)
    assert "No folders yet. Choose Add Folder. The tray imports each audio file that you save in it." in texts(page)
    assert page.add_folder_path("/") is False
    assert "The top of a drive cannot be watched." in " ".join(texts(page))
    folder = tmp_path / "Call recordings"
    folder.mkdir()
    (folder / "Voice 20241125_143012.m4a").write_bytes(b"audio" * 20)
    (folder / "notes.txt").write_text("x")
    assert page.add_folder_path(str(folder)) is True
    pump(app, 0.5, until=lambda: any(r.status == "imported" for r in service.watcher.records))
    pump(app, 1.5)
    window.refresh()
    t = texts(page)
    assert "Call recordings" in t and "Voice 20241125_143012.m4a" in " ".join(t) and "Imported" in " ".join(t)
    assert "Skipped" in " ".join(t) and "Not an audio format Texzel reads (.txt)" in " ".join(t)
    assert {"Scan Now", "Pause", "Remove", "Add Folder"} <= set(t) and "Move to imported/ once the server has it" in [c.text() for c in page.findChildren(QCheckBox)]
    assert str(folder) in t
    shot(window, "watch")
    fo = service.watcher.folders[0]
    service.watcher.pause(fo.id)
    window.refresh()
    pump(app, 0.2)
    window.refresh()
    assert "Resume" in texts(page) and "Paused" in texts(page)


def test_status_says_what_the_tray_is_doing(app, world):
    server, store, layer, service, window = world
    pair_up(server, store, service)
    window.show_page("Status")
    pump(app, 1.5)
    window.refresh()
    t = texts(window.pages[3])
    assert {"Status", "Record Memo", "Server", "Reachable", "Last report", "Recording rules", "This computer", "Running for", "Memos", "None waiting", "Recent"} <= set(t)
    server.down = True
    service.engine._dirty = True
    pump(app, 2.5, until=lambda: not service.engine.server_reachable)
    window.refresh()
    t = texts(window.pages[3])
    assert "Cannot reach the server. The tray keeps your recordings and sends them when the server is back." in t and "Not reachable" in t
    shot(window, "status-offline")


def test_the_memo_button_toggles(app, world):
    server, store, layer, service, window = world
    pair_up(server, store, service)

    class Tone:
        def start(self): ...
        def stop(self):
            return b"\x00\x01" * 16000

    service.memo._source_factory = Tone
    window.show_page("Status")
    window.pages[3].memo()
    assert service.memo.recording and window.pages[3].memo_button.text() == "Stop Memo"
    window.pages[3].memo()
    assert not service.memo.recording
    pump(app, 0.5, until=lambda: any(r.close_body.get("class") == "instruction" for r in server.recordings.values()))  # the tray's memo lane sends it
    assert any(r.close_body.get("class") == "instruction" and r.closed for r in server.recordings.values())


def test_the_tray_menu_has_the_mock_s_entries(app, world):
    server, store, layer, service, window = world
    tray = Tray(window, app)
    names = [a.text() for a in tray.menu.actions() if a.text()]
    assert names == ["Texzel", "Not paired", "Record Memo", "Recorders", "Watch Folders", "Status", "Pause Watch Folders", "Quit Texzel tray"]
    pair_up(server, store, service)
    tray.refresh()
    assert tray.state.text() == "Connected to fake.test"
    tray.toggle_pause()
    assert tray.pause.text() == "Resume Watch Folders" and service.watcher.suspended
    tray.timer.stop()


# ---------------------------------------------------------------- a refresh does not throw the page away


def widget_ids(page) -> set[int]:
    from PySide6.QtWidgets import QWidget
    return {id(w) for w in page.findChildren(QWidget)}


def test_the_pairing_form_is_back_and_visible_after_unpair(app, world):
    """Unpair took the form away and put it back hidden: the page was blank (the form is kept, and a kept widget has to be shown again)."""
    server, store, layer, service, window = world
    pair_up(server, store, service)
    window.show_page("Pairing")
    pump(app, 0.4)
    page = window.pages[0]
    assert not page.form.isVisible()
    page.unpair()
    pump(app, 0.3)
    assert page.form.isVisible() and page.address.isVisible() and page.code.isVisible() and page.name.isVisible()
    pair_up(server, store, service)
    window.refresh()
    pump(app, 0.3)
    assert not page.form.isVisible()
    page.unpair()
    pump(app, 0.3)
    assert page.form.isVisible()  # and again


def test_a_new_page_is_visible_at_once_and_not_on_the_next_turn(app, world):
    server, store, layer, service, window = world
    pair_up(server, store, service)
    window.show()
    pump(app, 0.3)
    window.show_page("Status")
    window.refresh()
    page = window.pages[3]
    assert page.memo_button.isVisible() and all(w.isVisible() for w in page.findChildren(QLabel) if w.text() and not w.isHidden())


def test_a_refresh_with_nothing_changed_keeps_every_widget_the_focus_and_the_text(app, world):
    server, store, layer, service, window = world
    window.show()
    window.activateWindow()
    page = window.pages[0]
    page.address.setText("https://typed.exam")
    page.address.setFocus()
    pump(app, 0.3)
    page.address.setCursorPosition(4)
    before = widget_ids(page)
    for _ in range(4):
        window.refresh()
        pump(app, 0.05)
    assert widget_ids(page) == before
    assert page.address.text() == "https://typed.exam" and page.address.cursorPosition() == 4
    assert QApplication.focusWidget() is page.address


def test_every_page_keeps_its_widgets_between_refreshes(app, world, tmp_path):
    server, store, layer, service, window = world
    pair_up(server, store, service)
    layer.add(SimDevice(capability(device_id="dk2-1", model="Omi DK2"), segment_s=60))
    store.paired["dk2-1"] = "DK2 on desk"
    service.engine._listen()
    folder = tmp_path / "Calls"
    folder.mkdir()
    (folder / "a.m4a").write_bytes(b"audio" * 20)
    window.pages[2].add_folder_path(str(folder))
    pump(app, 1.5)
    for i in (1, 2, 3):
        window.show_page(window.pages[i].title)
        pump(app, 0.3)
        window.refresh()
        before = widget_ids(window.pages[i])
        for _ in range(3):
            window.refresh()
            pump(app, 0.05)
        assert widget_ids(window.pages[i]) == before, window.pages[i].title


def test_the_scroll_position_stays_when_the_page_refreshes(app, world):
    server, store, layer, service, window = world
    pair_up(server, store, service)
    real = service.status

    def status():
        s = real()
        s["log"] = [f"10:00:{n:02d} A line of the log" for n in range(60)]
        return s

    service.status = status
    window.show_page("Status")
    pump(app, 0.5)
    window.refresh()
    area = window.pages[3].findChild(QScrollArea)
    bar = area.verticalScrollBar()
    assert bar.maximum() > 100
    bar.setValue(150)
    before = widget_ids(window.pages[3])
    for _ in range(3):
        window.refresh()
        pump(app, 0.05)
    assert bar.value() == 150 and widget_ids(window.pages[3]) == before
    s = status()
    s["log"] = s["log"][1:] + ["10:01:00 One more line"]  # a new line of the log changes one label, not the page
    service.status = lambda: s
    window.refresh()
    pump(app, 0.1)
    assert bar.value() == 150 and widget_ids(window.pages[3]) == before


def test_the_count_pills_are_18_px_high_and_the_dot_sits_on_the_line_of_the_name(app, world):
    server, store, layer, service, window = world
    pair_up(server, store, service)
    store.paired["omi-old"] = "Omi 1"
    window.show_page("Recorders")
    pump(app, 0.6)
    window.refresh()
    assert window.items[1].count.height() == 18 and window.items[1].count.isVisible()
    from texzel_tray.gui.pages import Row
    row = window.pages[1].findChildren(Row)[0]
    dot_mid = row.dot.mapTo(row, row.dot.rect().center()).y()
    title_mid = row.title.mapTo(row, row.title.rect().center()).y()
    assert abs(dot_mid - title_mid) <= 1


def test_a_page_that_needs_pairing_leads_to_it(app, world):
    _server, _store, _layer, _service, window = world
    for i, title in ((1, "Recorders"), (2, "Watch Folders"), (3, "Status")):
        window.show_page(title)
        pump(app, 0.2)
        go = next(b for b in window.pages[i].findChildren(QPushButton) if b.text() == "Pair Computer")
        go.click()
        pump(app, 0.2)
        assert window.pages[0].isVisibleTo(window)
