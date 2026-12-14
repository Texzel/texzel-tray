"""The update on every surface of the tray: the status output, the Status page of the window (Qt offscreen), the menu of the icon, and the `check` and
`update` commands. The words match design/tray/index.html (figures 9 to 12)."""

from __future__ import annotations

import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QLabel, QPushButton  # noqa: E402

from texzel_tray import cli, healthcheck, update  # noqa: E402
from texzel_tray.gui.app import MainWindow, Tray, make_app  # noqa: E402
from texzel_tray.service import Service, run_in_thread  # noqa: E402
from texzel_tray.store import DEFAULT_MIRRORS, Store  # noqa: E402
from texzel_tray.testing.simble import SimBleLayer  # noqa: E402
from tests.support.fakeserver import FakeServer  # noqa: E402
from tests.support.tufsite import TufSite  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return make_app([])


def texts(widget) -> list[str]:
    return [w.text() for w in widget.findChildren(QLabel) if w.text()] + [b.text() for b in widget.findChildren(QPushButton) if b.text()]


def pump(app, seconds: float = 0.3, until=None) -> None:
    end = time.time() + seconds
    while time.time() < end or (until and not until() and time.time() < end + 8):
        app.processEvents()
        time.sleep(0.02)
        if until and until():
            break


@pytest.fixture
def rs(tmp_path):
    s = TufSite(tmp_path / "site")
    yield s
    s.close()


@pytest.fixture
def world(app, tmp_path, rs):
    server = FakeServer()
    store = Store(tmp_path / "home")
    store.server, store.token, store.relay_id, store.name = "https://fake.test", "mt_test", "tr-0001", "Laptop tray"
    store.update_mirrors = [rs.url]
    store.save()
    factory = lambda: update.Updater(store.home, store.update_mirrors, root=tmp_path / "root", installed="0.1.0", trusted_root=rs.root_file)  # noqa: E731
    service = Service(store, SimBleLayer("tr-0001"), api_factory=server.api, updater_factory=factory)
    run_in_thread(service)
    for _ in range(100):
        if service.loop is not None:
            break
        time.sleep(0.02)
    window = MainWindow(service)
    yield service, store, window
    service.stop()
    window.timer.stop()
    time.sleep(0.2)


def test_the_status_says_there_is_no_update_and_the_menu_has_no_entry(app, world, rs):
    service, store, window = world
    window.show_page("Status")
    pump(app, 1.2)
    window.refresh()
    t = texts(window.pages[3])
    assert {"Update", "Texzel tray is up to date", "Check Now"} <= set(t) and "Update" in t
    assert not any(x.startswith("Version") and x.endswith("is ready") for x in t)
    tray = Tray(window, app)
    assert [a.text() for a in tray.menu.actions() if a.text()] == ["Texzel", "Connected to fake.test", "Record Memo", "Recorders", "Watch Folders", "Status", "Pause Watch Folders", "Quit Texzel tray"]
    assert not tray.update_entry.isVisible() and tray.update_entry.text() == ""
    tray.timer.stop()
    st = service.status()
    assert st["update_available"] is False and st["update_version"] == "" and st["version"]
    assert rs.hits == []  # nothing asked the feed: a check runs only on a click, or once a day when the service is told to (the commands do)


def test_check_now_shows_the_update_and_the_menu_entry_appears(app, world, rs, wheel_for):
    service, store, window = world
    rs.release(wheel_for("0.2.0"), "0.2.0")
    window.show_page("Status")
    page = window.pages[3]
    next(b for b in page.findChildren(QPushButton) if b.text() == "Check Now").click()
    pump(app, 0.5, until=lambda: service.status()["update_available"])
    window.refresh()
    pump(app, 1.2)
    window.refresh()
    t = texts(page)
    assert "Version 0.2.0 is ready" in t and "Update" in t and "Check Now" in t
    assert any(x.startswith("You have version") for x in t)
    assert any(x.startswith("The update is checked before it installs.") for x in t)
    st = service.status()
    assert st["update_available"] and st["update_version"] == "0.2.0" and st["update_url"].endswith("/rel/v0.2.0") and isinstance(st["update_checked_at"], float)
    tray = Tray(window, app)
    assert tray.update_entry.text() == "Update Available: Version 0.2.0" and tray.update_entry.isVisible() and tray.update_entry.isEnabled()
    assert [a.text() for a in tray.menu.actions() if a.text() and a.isVisible()][2] == "Update Available: Version 0.2.0"
    tray.update_entry.trigger()
    assert window.stack.currentIndex() == 3  # it opens the Status page, where the Update button is
    tray.timer.stop()


def test_a_refused_update_says_why_in_the_window_and_the_old_version_stays(app, world, rs, wheel_for):
    service, store, window = world
    wheel = wheel_for("0.2.0")
    path = rs.release(wheel, "0.2.0")
    folder, _, name = path.rpartition("/")
    rs.replace["/targets/" + next((rs.repo.targets_dir / folder).glob(f"*.{name}")).relative_to(rs.repo.targets_dir).as_posix()] = wheel.read_bytes() + b"x"  # a forged file
    window.show_page("Status")
    page = window.pages[3]
    service_check = service.updater().check(force=True)
    assert service_check.status == "available"
    pump(app, 1.2)
    window.refresh()
    next(b for b in page.findChildren(QPushButton) if b.text() == "Update").click()
    pump(app, 0.5, until=lambda: any("does not match the signed list" in x for x in texts(page)))
    assert "The file does not match the signed list. The file may be damaged or changed. The tray installed nothing." in texts(page)
    assert not (store.home.parent / "root" / "versions").exists()


def test_a_rolled_back_update_is_said_in_words_and_survives_a_restart(app, world, rs, wheel_for):
    service, store, window = world
    rs.release(wheel_for("0.2.0"), "0.2.0")
    service.updater().check(force=True)
    st = update.load_state(store.home)
    st["last_result"] = {"status": "rolled_back", "reason": "Version 0.2.0 did not start. It stopped with code 1. Texzel tray went back to version 0.1.0.", "version": "0.2.0", "at": 1.0}
    update.save_state(store.home, st)
    window.show_page("Status")
    pump(app, 1.2)
    window.refresh()
    t = texts(window.pages[3])
    assert "Version 0.2.0 did not start. It stopped with code 1. Texzel tray went back to version 0.1.0." in t and "Version 0.2.0 is ready" in t


def test_after_an_update_the_window_offers_the_way_back(app, world, rs, wheel_for):
    service, store, window = world
    update.save_state(store.home, {"checked_at": 5.0, "latest": None, "previous": {"version": "0.0.9", "path": "/x"}, "last_result": {"status": "updated", "version": "0.2.0", "reason": ""}})
    window.show_page("Status")
    pump(app, 1.2)
    window.refresh()
    t = texts(window.pages[3])
    assert "Texzel tray is up to date" in t and "Go Back" in t and "Version 0.0.9 is kept" in t
    assert any(x.startswith("Version 0.2.0 is active. Restart the tray to use it.") for x in t)


def test_the_service_does_not_look_at_the_feed_unless_told_to(rs, tmp_path):
    store = Store(tmp_path / "home")
    store.update_mirrors = [rs.url]
    s = Service(store, SimBleLayer("tr-0001"))
    assert s.auto_check_updates is False and Store(tmp_path / "x").update_mirrors == DEFAULT_MIRRORS and Store(tmp_path / "x").update_channel == "stable"


def test_the_servers_of_the_list_are_tried_in_order_and_an_empty_setting_turns_checks_off(tmp_path):
    store = Store(tmp_path / "home")
    assert store.update_mirror_order() == DEFAULT_MIRRORS  # not paired: only the settings
    store.server, store.token, store.relay_id = "https://fake.test/", "mt_test", "tr-0001"
    assert store.update_mirror_order() == ["https://fake.test/updates", *DEFAULT_MIRRORS]  # the owner's own server first
    store.update_mirrors = []
    assert store.update_mirror_order() == []
    store.update_mirrors, store.update_channel = ["https://a.test", "https://b.test"], "beta"
    store.save()
    again = Store(tmp_path / "home")
    assert again.update_mirrors == ["https://a.test", "https://b.test"] and again.update_channel == "beta"


# ---------------------------------------------------------------- the commands


def test_check_passes_on_a_good_install_and_says_what_is_wrong_otherwise(tmp_path, capsys):
    home = tmp_path / "home"
    assert healthcheck.problems(home) == []
    assert cli.main(["--home", str(home), "check", "--expect-version", healthcheck.__version__]) == 0
    assert "starts." in capsys.readouterr().out
    assert cli.main(["--home", str(home), "check", "--expect-version", "9.9.9"]) == 1
    assert "This install is version" in capsys.readouterr().err
    home.mkdir(exist_ok=True)
    (home / "state.json").write_text("{not json")
    assert any("could not start" in p for p in healthcheck.problems(home))


def test_the_version_flag(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and capsys.readouterr().out.startswith("texzel-tray ")


def test_the_update_command_through_main(tmp_path, rs, wheel_for, capsys, monkeypatch):
    monkeypatch.setenv(update.KEY_ENV, str(rs.root_file))
    rs.release(wheel_for("0.2.0"), "99.0.0")
    rs.release(wheel_for("0.2.0"), "99.1.0-beta.1", channel="beta")
    home = str(tmp_path / "home")
    code = cli.main(["--home", home, "update", "--check", "--json", "--mirror", rs.url])
    body = json.loads(capsys.readouterr().out)
    assert code == update.EXIT_AVAILABLE and body["status"] == "available" and body["release"]["version"] == "99.0.0"
    code = cli.main(["--home", home, "update", "--check", "--json", "--mirror", rs.url, "--channel", "beta"])
    assert code == update.EXIT_AVAILABLE and json.loads(capsys.readouterr().out)["release"]["version"] == "99.1.0-beta.1"
    assert cli.main(["--home", home, "update", "--check", "--mirror", ""]) == update.EXIT_NO_CHECK
    assert cli.main(["--home", home, "update", "--rollback"]) == update.EXIT_REFUSED
    assert "There is no earlier version to go back to." in capsys.readouterr().out
    # the settings are used when no --mirror is given
    s = Store(home)
    s.update_mirrors = [rs.url]
    s.update_channel = "beta"
    s.save()
    code = cli.main(["--home", home, "update", "--check", "--json"])
    assert code == update.EXIT_AVAILABLE and json.loads(capsys.readouterr().out)["release"]["version"] == "99.1.0-beta.1"
    s.update_mirrors = []
    s.save()
    assert cli.main(["--home", home, "update", "--check"]) == update.EXIT_NO_CHECK
    assert "Update checks are off." in capsys.readouterr().out
