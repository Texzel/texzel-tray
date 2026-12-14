"""The brand source, the lint test and the swap test.

1. Sync: the files made from `texzel_tray/brand.json` (the mock, the two .desktop files) are up to date.
2. Lint: no user facing string writes the product name as a bare word. It comes from the brand source. The few strings that must keep the
   name (identifiers that must write it) are in `tests/brand_allowlist.txt`, each with a reason.
3. Swap: with the test brand `Zorbix` (`tests/fixtures/brand_zorbix.json`, chosen by the variable TRAY_BRAND_FILE) every window, the menu of the
   icon, the tooltip, the command line, the .desktop files and the mock show Zorbix and do not show the name Texzel.
"""

from __future__ import annotations

import fnmatch
import os
import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from texzel_tray import brand  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ZORBIX = ROOT / "tests" / "fixtures" / "brand_zorbix.json"
ALLOWLIST = ROOT / "tests" / "brand_allowlist.txt"

sys.path.insert(0, str(ROOT / "tools"))
import gen_brand  # noqa: E402

# The name as a bare word: not touching a letter, a digit or an underscore. Stricter than the brief asks (it also catches `texzel-tray`
# and `texzel/rules`), because such strings are shown to people too.
NAME = "texzel"
BARE = re.compile(r"(?<![A-Za-z0-9_])" + NAME + r"(?![A-Za-z0-9_])", re.IGNORECASE)
EITHER = re.compile(NAME, re.IGNORECASE)


# ------------------------------------------------------------------------------------------------ which strings are user facing

def package_files() -> list[str]:
    return sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "texzel_tray").rglob("*.py")) + ["tools/gen_brand.py"]


TEMPLATES = ["design/tray/index.html.in", "packaging/tray.desktop.in", "packaging/tray-pair.desktop.in"]


def python_strings(text: str) -> list[tuple[int, str]]:
    """The string constants of Python source, docstrings left out (comments are never strings): (line number, text)."""
    import ast
    tree = ast.parse(text)
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docstrings.add(id(first.value))
    return [(n.lineno, n.value) for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings]


def user_text(kind: str, text: str) -> list[tuple[int, str]]:
    if kind == "py":
        return python_strings(text)
    if kind == "html":
        text = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.DOTALL)
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        if kind == "desktop" and line.startswith("#"):
            continue
        out.append((number, line))
    return out


def load_allowlist() -> list[dict]:
    entries = []
    for number, raw in enumerate(ALLOWLIST.read_text(encoding="utf-8").splitlines(), 1):
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) != 3 or not all(parts):
            raise ValueError("%s line %d: write `path glob | text on the line | reason`" % (ALLOWLIST.name, number))
        entries.append({"path": parts[0], "needle": parts[1], "reason": parts[2], "used": False, "line": number})
    return entries


def violations(kind: str, rel: str, text: str, allow: list[dict]) -> list[tuple[str, int, str]]:
    source_lines = text.splitlines()
    found = []
    for number, piece in user_text(kind, text):
        if not BARE.search(piece):
            continue
        source = source_lines[number - 1] if 0 < number <= len(source_lines) else piece
        covered = False
        for entry in allow:
            if fnmatch.fnmatch(rel, entry["path"]) and entry["needle"] in source:
                entry["used"] = True
                covered = True
        if not covered:
            found.append((rel, number, source.strip()))
    return found


def explain(found) -> str:
    return "\n".join(
        "%s:%d writes the product name as a bare word: %s\n    Read it from the brand source instead: `from . import brand` and `brand.get().name` "
        "(or `.tray_name`, `.command`). If it is an identifier that must write the name, add a line with a reason to "
        "tests/brand_allowlist.txt." % item for item in found)


# ------------------------------------------------------------------------------------------------ 1. sync

def test_generated_files_are_up_to_date():
    assert gen_brand.main(["--check"]) == 0


def test_brand_source_has_what_the_tools_need():
    b = brand.load()
    assert b.domain == "texzel.com" and b.mark["placeholder"] and "gui/icons" in b.mark["todo"]
    assert b.tray_name == f"{b.name} tray" and b.command == f"{b.slug}-tray"
    assert {"app", "main", "accent", "ok", "warn", "err"} <= set(b.colors)


def test_the_colour_tokens_of_the_window_are_the_brand_tokens():
    pytest.importorskip("PySide6")
    from texzel_tray.gui import theme
    c = brand.load().colors
    theme.apply_tone("dark")  # the brand source is the dark palette; the window follows the desktop (the offscreen one is light)
    assert (theme.APP, theme.MAIN, theme.ACCENT, theme.OK, theme.ERR) == (c["app"], c["main"], c["accent"], c["ok"], c["err"])
    assert theme.ACCENT == "#E5482B" and theme.APP == "#111318"  # palette A, dark (brand-kit tokens.json 1.1.0)


# ------------------------------------------------------------------------------------------------ 2. lint

def test_the_matcher():
    for text in ("texzel", "Texzel tray", 'say "texzel"', "texzel-tray", "texzel/rules", "the TEXZEL box", "(texzel)", "texzel.example.com"):
        assert BARE.search(text), text
    for text in ("texzel_tray", "texzel_server", "xtexzel", "texzel2", "TEXZEL_TRAY_HOME", "nothing"):
        assert not BARE.search(text), text


def test_a_bare_name_fails_with_file_line_and_a_fix():
    found = violations("py", "texzel_tray/x.py", 'import os\nlabel = "texzel tray"\n', [])
    assert [f[:2] for f in found] == [("texzel_tray/x.py", 2)]
    message = explain(found)
    assert "texzel_tray/x.py:2" in message and "brand.get().name" in message and "brand_allowlist.txt" in message
    assert violations("py", "texzel_tray/x.py", '"""texzel docstring"""\n# texzel comment\nlabel = brand.get().name\n', []) == []
    assert violations("html", "design/tray/index.html.in", "<b>texzel</b>\n", [])
    assert violations("html", "design/tray/index.html.in", "<!-- texzel -->\n<b>{{name}}</b>\n", []) == []
    assert violations("desktop", "packaging/tray.desktop.in", "Name=texzel tray\n", [])
    assert violations("desktop", "packaging/tray.desktop.in", "# texzel\nName={{tray_name}}\n", []) == []


def test_the_allowlist_covers_a_line_only_with_a_reason():
    entry = {"path": "texzel_tray/store.py", "needle": "DEFAULT_FEED_URL", "reason": "r", "used": False, "line": 1}
    assert violations("py", "texzel_tray/store.py", 'DEFAULT_FEED_URL = "https://x/texzel-tray/releases"\n', [entry]) == []
    assert entry["used"]
    assert violations("py", "texzel_tray/store.py", 'OTHER = "texzel"\n', [dict(entry, used=False)])


def test_every_user_facing_string_reads_the_brand_source():
    allow = [e for e in load_allowlist() if not e["path"].endswith(".md")]
    found = []
    scanned = 0
    for rel in package_files():
        scanned += 1
        found += violations("py", rel, (ROOT / rel).read_text(encoding="utf-8"), allow)
    for rel in TEMPLATES:
        scanned += 1
        found += violations("html" if rel.endswith(".html.in") else "desktop", rel, (ROOT / rel).read_text(encoding="utf-8"), allow)
    assert scanned > 25, "the scan found too few files"
    assert not found, "\n" + explain(found)
    stale = ["%s line %d" % (ALLOWLIST.name, e["line"]) for e in allow if not e["used"]]
    assert not stale, "allowlist entries that match nothing: delete them: " + ", ".join(stale)


# ------------------------------------------------------------------------------------------------ 3. swap

@pytest.fixture
def zorbix(monkeypatch):
    monkeypatch.setenv(brand.TEST_ENV, str(ZORBIX))
    assert brand.get().name == "Zorbix"
    return brand.get()


def shown_in(text: str) -> list[str]:
    return EITHER.findall(text)


class Visible(HTMLParser):
    """The text a person sees on the mock: text nodes and the title, aria-label, alt, placeholder and value attributes. Comments are not shown."""

    def __init__(self):
        super().__init__()
        self.pieces: list[str] = []

    def handle_data(self, data):
        self.pieces.append(data)

    def handle_starttag(self, tag, attrs):
        self.pieces += [v for k, v in attrs if k in ("title", "aria-label", "alt", "placeholder", "value") and v]


def test_the_test_brand_has_no_trace_of_either_name():
    assert shown_in(ZORBIX.read_text(encoding="utf-8")) == []
    assert brand.load(ZORBIX).name == "Zorbix"


def test_the_mock_and_the_desktop_entries_show_the_test_brand_only(tmp_path):
    assert gen_brand.main(["--brand", str(ZORBIX), "--out", str(tmp_path)]) == 0
    page = (tmp_path / "design" / "tray" / "index.html").read_text(encoding="utf-8")
    parser = Visible()
    parser.feed(page)
    shown = "\n".join(parser.pieces)
    assert "Zorbix tray screens" in shown and "Zorbix tray is up to date" in shown and "https://zorbix.example.com" in shown
    assert shown_in(shown) == [], "visible text of the mock"
    main_entry = (tmp_path / "packaging" / "zorbix-tray.desktop").read_text(encoding="utf-8")
    pair_entry = (tmp_path / "packaging" / "zorbix-tray-pair.desktop").read_text(encoding="utf-8")
    assert "Name=Zorbix tray\n" in main_entry and "Zorbix server" in main_entry and "Exec=zorbix-tray run\n" in main_entry
    assert "Name=Zorbix tray pairing link\n" in pair_entry and "Comment=Opens a zorbix://pair link" in pair_entry
    assert "MimeType=x-scheme-handler/zorbix;\n" in pair_entry
    for text in (main_entry, pair_entry):
        assert shown_in(text) == []


def test_the_command_line_shows_the_test_brand_only(zorbix, tmp_path, capsys, monkeypatch):
    from texzel_tray import cli
    out = []
    for argv in (["--help"], ["pair", "--help"], ["--version"], ["update", "--help"]):
        with pytest.raises(SystemExit):
            cli.main(argv)
        out.append(capsys.readouterr().out)
    home = tmp_path / "home"
    assert cli.main(["--home", str(home), "check"]) == 0
    out.append(capsys.readouterr().out)
    assert cli.main(["--home", str(home), "status"]) == 1
    out.append(capsys.readouterr().err)
    text = "\n".join(out)
    assert "Zorbix tray" in text and "zorbix-tray" in text and "zorbix://pair" in text and "ZORBIX_TRAY_HOME" in text
    assert "Start it with `zorbix-tray run`." in text
    assert shown_in(text) == []


def test_the_settings_folder_variable_has_the_name_of_the_brand(zorbix, tmp_path, monkeypatch):
    from texzel_tray.store import default_home
    monkeypatch.setenv("ZORBIX_TRAY_HOME", str(tmp_path / "z"))
    assert default_home() == tmp_path / "z"


def test_the_label_sent_to_the_server_shows_the_test_brand_only(zorbix, store, server):
    import asyncio
    from texzel_tray import pairing
    from texzel_tray.engine import RelayEngine
    from texzel_tray.testing.simble import SimBleLayer
    seen = {}

    class Api:
        async def pair(self, code, **kw):
            seen.update(kw)
            return SimpleNamespace(ok=True, json={"token": "t", "relay_id": "r", "name": "n"})

        async def aclose(self):
            pass

    asyncio.run(pairing.redeem(pairing.PairingOffer("https://x.test", "K7M2QXRT"), api=Api()))
    assert seen["app"].startswith("Zorbix tray ")
    engine = RelayEngine(SimBleLayer(store.relay_id), server.api, store)
    assert engine.app.startswith("Zorbix tray ")
    assert shown_in(seen["app"] + engine.app) == []


def test_the_reasons_of_a_skipped_file_show_the_test_brand_only(zorbix, store, server, tmp_path):
    import asyncio
    from texzel_tray.watch import Watcher
    folder = tmp_path / "Calls"
    folder.mkdir()
    (folder / "notes.txt").write_text("not audio")
    w = Watcher(store, server.api, lambda: 1000.0, stable_s=10, rescan_s=300, part_bytes=16)
    w.add_folder(str(folder))
    asyncio.run(w.scan())
    reasons = [r.reason for r in w.records]
    assert reasons == ["Not an audio format Zorbix reads (.txt)"]
    assert shown_in(" ".join(reasons)) == []


# The windows, the menu of the icon and the tooltip, in Qt's offscreen render.

QT = pytest.importorskip("PySide6")


def pump(app, seconds: float = 0.3) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def everything_shown(widget) -> list[str]:
    """Every text a person can see or hear in a widget tree: labels, buttons, fields, tooltips, titles and menu actions."""
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QAbstractButton, QLabel, QLineEdit, QMenu, QWidget
    found = []
    widgets = [widget] + widget.findChildren(QWidget)
    for w in widgets:
        found += [w.toolTip(), w.statusTip(), w.accessibleName(), w.accessibleDescription(), w.windowTitle()]
        if isinstance(w, QLabel):
            found.append(w.text())
        if isinstance(w, QAbstractButton):
            found.append(w.text())
        if isinstance(w, QLineEdit):
            found += [w.placeholderText(), w.text()]
        if isinstance(w, QMenu):
            found += [a.text() for a in w.actions()]
    found += [a.text() for a in widget.findChildren(QAction)]
    return [t for t in found if t]


@pytest.fixture(scope="module")
def qapp():
    from texzel_tray.gui.app import make_app
    return make_app([])


@pytest.fixture
def window(qapp, tmp_path, server):
    from texzel_tray.gui.app import MainWindow
    from texzel_tray.service import Service, run_in_thread
    from texzel_tray.store import Store
    from texzel_tray.testing.simble import SimBleLayer
    store = Store(tmp_path / "home")
    service = Service(store, SimBleLayer("tr-0001"), api_factory=server.api, stable_s=0.3, rescan_s=1.0)
    service.pair_api = lambda _addr: server.api()
    run_in_thread(service)
    for _ in range(100):
        if service.loop is not None:
            break
        time.sleep(0.02)
    win = MainWindow(service)
    win.resize(760, 500)
    yield win
    service.stop()
    win.timer.stop()
    time.sleep(0.2)


def test_every_window_page_and_the_icon_menu_show_the_test_brand_only(zorbix, qapp, window):
    from texzel_tray.gui.app import Tray, make_app
    from texzel_tray.gui.pages import Flow
    make_app([])  # reads the brand again: the name of the application
    assert qapp.applicationName() == "Zorbix tray"
    service, store = window.service, window.service.store
    tray = Tray(window, qapp)
    collected = {}

    def collect(label: str) -> None:
        pump(qapp, 0.25)
        window.refresh()
        for page in window.pages:
            window.show_page(page.title)
            pump(qapp, 0.1)
            collected[f"{label}/{page.title}"] = everything_shown(page)
        collected[f"{label}/window"] = [window.windowTitle()]
        tray.refresh()
        collected[f"{label}/menu"] = [a.text() for a in tray.menu.actions()] + [tray.icon.toolTip()]

    collect("unpaired")
    store.server, store.token, store.relay_id, store.name = "https://fake.test", "mt_test", "tr-0001", "Desk"
    store.paired["dk2-1"] = "DK2 on desk"
    store.save()
    collect("paired")
    status = window.pages[3]
    base = service.status()
    for label, patch in (("up to date", {}),
                         ("update ready", {"update_available": True, "update_version": "0.2.0"}),
                         ("rolled back", {"update_last": {"status": "rolled_back", "reason": "It stopped.", "version": "0.2.0"}})):
        column = Flow()  # the parts are wanted items; a column makes the widgets of them
        column.sync(status.update_parts({**base, **patch}))
        collected["update/" + label] = everything_shown(column)

    assert collected["unpaired/window"] == ["Zorbix tray"] and collected["paired/window"] == ["Zorbix tray"]
    menu = collected["paired/menu"]
    assert menu[0] == "Zorbix" and "Quit Zorbix tray" in menu and any(t.startswith("Zorbix: ") for t in menu)
    assert any("https://zorbix.example.com" in t for t in collected["unpaired/Pairing"])
    assert "Zorbix tray is up to date" in collected["update/up to date"]
    assert any("Zorbix tray goes back to version" in t for t in collected["update/update ready"])
    leaks = {k: shown_in(" | ".join(v)) for k, v in collected.items() if shown_in(" | ".join(v))}
    assert leaks == {}
    assert len(collected) >= 15
    tray.timer.stop()
