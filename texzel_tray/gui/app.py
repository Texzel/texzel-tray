"""The window (one window, four pages, drawn first in design/tray/index.html) and the tray icon with its menu."""

from __future__ import annotations

import sys

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu, QPushButton, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from .. import brand
from ..service import Service, run_in_thread
from ..store import Store
from . import theme
from .pages import Count, PairingPage, RecordersPage, Runner, StatusPage, WatchPage, prop

NAV_WIDTH = 176


class NavItem(QPushButton):
    """One place in the side bar: a line icon, its name and, when there is one, a count. The one that is open is checked."""

    def __init__(self, text: str):
        super().__init__()
        self.setObjectName("navitem")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(text)  # the button has no text of its own: its name is the label inside it
        self.file = theme.NAV_ICONS.get(text, "")
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(16, 16)
        self.text = QLabel(text)
        self.text.setObjectName("navtext")
        self.count = Count()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 8, 0)
        lay.setSpacing(8)
        lay.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.text, 1, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.count, 0, Qt.AlignmentFlag.AlignVCenter)
        for child in (self.icon_label, self.text, self.count):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.toggled.connect(lambda _on: self.paint_state())
        self.paint_state()

    def paint_state(self) -> None:
        on = self.isChecked()
        prop(self.text, "on", on)
        self.icon_label.setPixmap(theme.nav_pixmap(self.file, theme.TEXT if on else theme.TEXT_2, 16, self.icon_label.devicePixelRatioF()))

    def set_count(self, n: int | None) -> None:
        self.count.set(n or None)


class MainWindow(QMainWindow):
    def __init__(self, service: Service):
        super().__init__()
        self.service = service
        self.runner = Runner(service)
        self.setWindowTitle(brand.get().tray_name)
        self.setWindowIcon(theme.app_icon())
        self.resize(760, 500)
        self.pages = [PairingPage(service, self.runner), RecordersPage(service, self.runner), WatchPage(service, self.runner), StatusPage(service, self.runner)]
        self.items: list[NavItem] = []
        self.group = QButtonGroup(self)  # one place is open: the group unchecks the others
        self.group.setExclusive(True)
        self.stack = QStackedWidget()
        side = QWidget()
        side.setObjectName("nav")
        side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        side.setFixedWidth(NAV_WIDTH)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(6, 8, 6, 8)
        sl.setSpacing(2)
        sl.addLayout(self.header())
        sl.addSpacing(8)
        for i, p in enumerate(self.pages):
            ni = NavItem(p.title)
            ni.clicked.connect(lambda _=False, i=i: self.show_page_index(i))
            self.items.append(ni)
            self.group.addButton(ni)
            sl.addWidget(ni)
            self.stack.addWidget(p)
        sl.addStretch(1)
        line = QFrame()  # the line between the side bar and the page runs from the top to the bottom, so it is a frame of its own
        line.setObjectName("vline")
        line.setFixedWidth(1)
        root = QWidget()
        lay = QHBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(side)
        lay.addWidget(line)
        lay.addWidget(self.stack, 1)
        self.setCentralWidget(root)
        self.statusBar().hide()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.show_page("Status" if service.store.is_paired else "Pairing")
        self.refresh()

    @staticmethod
    def header() -> QHBoxLayout:
        """The mark (full colour, 32 px) and the name, at the top of the navigation."""
        mark = QLabel()
        mark.setObjectName("brandmark")
        mark.setFixedSize(32, 32)
        mark.setPixmap(theme.mark_pixmap(32, dark=theme.tone == "dark", dpr=mark.devicePixelRatioF()))
        name = QLabel(brand.get().name)
        name.setObjectName("brandname")
        lay = QHBoxLayout()
        lay.setContentsMargins(8, 4, 8, 0)
        lay.setSpacing(8)
        lay.addWidget(mark)
        lay.addWidget(name, 1)
        return lay

    def show_page_index(self, i: int) -> None:
        if i >= 0:
            self.items[i].setChecked(True)
            self.stack.setCurrentIndex(i)
            self.pages[i].refresh()

    def show_page(self, title: str) -> None:
        for i, p in enumerate(self.pages):
            if p.title == title:
                self.show_page_index(i)
        self.show()
        self.raise_()
        self.activateWindow()

    def refresh(self) -> None:
        s = self.service
        paired = s.store.is_paired
        self.items[1].set_count(len(s.store.paired) if paired else None)
        self.items[2].set_count(len(s.store.folders) if paired else None)
        self.pages[self.stack.currentIndex()].refresh()


class Tray:
    """The icon and its menu: the state in the header, Record a memo, the pages, Pause watch folders, Quit."""

    def __init__(self, window: MainWindow, app: QApplication):
        self.window, self.service, self.app = window, window.service, app
        self.icon = QSystemTrayIcon(theme.make_icon("idle"), app)
        self.menu = QMenu()
        self.head = QAction(brand.get().name, self.menu)
        self.head.setEnabled(False)
        self.state = QAction("", self.menu)
        self.state.setEnabled(False)
        self.memo = QAction("Record Memo", self.menu)
        self.memo.triggered.connect(self.toggle_memo)
        self.menu.addActions([self.head, self.state])
        self.update_entry = QAction("", self.menu)  # there only while an update is ready
        self.update_entry.setVisible(False)
        self.update_entry.triggered.connect(lambda: self.window.show_page("Status"))
        self.menu.addAction(self.update_entry)
        self.menu.addSeparator()
        self.menu.addAction(self.memo)
        self.menu.addSeparator()
        for title in ("Recorders", "Watch Folders", "Status"):
            a = QAction(title, self.menu)
            a.triggered.connect(lambda _=False, t=title: self.window.show_page(t))
            self.menu.addAction(a)
        self.menu.addSeparator()
        self.pause = QAction("Pause Watch Folders", self.menu)
        self.pause.triggered.connect(self.toggle_pause)
        quit_ = QAction(f"Quit {brand.get().tray_name}", self.menu)
        quit_.triggered.connect(self.quit)
        self.menu.addActions([self.pause, quit_])
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(lambda reason: self.window.show_page("Status" if self.service.store.is_paired else "Pairing") if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.timer = QTimer()
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    def toggle_memo(self) -> None:
        if not self.service.store.is_paired:
            self.window.show_page("Pairing")
            return
        self.service.memo.toggle()
        self.refresh()

    def toggle_pause(self) -> None:
        self.service.watcher.suspended = not self.service.watcher.suspended
        self.service.watcher.wake()
        self.refresh()

    def quit(self) -> None:
        self.service.stop()
        self.icon.hide()
        self.app.quit()

    def refresh(self) -> None:
        s = self.service.status()
        if not s["paired"]:
            text, icon = "Not paired", "idle"
        elif s["revoked"]:
            text, icon = "Removed from the server", "err"
        elif s["certificate_changed"]:
            text, icon = "The server's certificate changed", "err"
        elif s["memo_recording"]:
            text, icon = "Recording a memo", "rec"
        elif (s.get("capture") or {}).get("recording"):
            text, icon = "Recording a meeting", "rec"
        elif not s["server_reachable"]:
            text, icon = "Cannot reach the server", "err"
        else:
            text, icon = "Connected to " + s["server"].split("://")[-1], "ok"
        notices = self.service.capture.notices if self.service.capture is not None else ()
        while notices:  # the reminder of a meeting that the server asked this computer to record: tell the people in the room
            title, body = notices.popleft()
            self.icon.showMessage(title, body)
        self.state.setText(text)
        self.update_entry.setText(f"Update Available: Version {s['update_version']}" if s["update_available"] else "")
        self.update_entry.setVisible(bool(s["update_available"]))
        self.memo.setText("Stop Memo" if s["memo_recording"] else "Record Memo")
        self.pause.setText("Resume Watch Folders" if self.service.watcher.suspended else "Pause Watch Folders")
        self.icon.setIcon(theme.make_icon(icon))
        self.icon.setToolTip(f"{brand.get().name}: {text}")


def make_app(argv: list[str] | None = None) -> QApplication:
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(brand.get().tray_name)
    theme.load_fonts()
    app.setFont(theme.user_font())
    app.setStyleSheet(theme.apply_tone("dark" if theme.panel_is_dark() else "light"))
    app.setWindowIcon(theme.app_icon())
    app.setQuitOnLastWindowClosed(False)
    return app


def run_gui(store: Store, service: Service) -> int:
    app = make_app()
    run_in_thread(service)
    window = MainWindow(service)
    tray = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = Tray(window, app)
        tray.icon.show()
        if service.store.is_paired:
            window.hide()
    else:
        window.show()  # no tray on this desktop: the window is all there is
    code = app.exec()
    service.stop()
    return code
