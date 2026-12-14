"""The four pages of the tray window, drawn first in design/tray/index.html: Pairing, Recorders, Watch Folders and Status. A page only reads the service and
calls it; the rules are in engine.py, watch.py and pairing.py.

A refresh never throws a page away. Each page lists the pieces it wants (`(key, make, data)`), and `Flow.sync` keeps the widget of a key that is still wanted,
gives it the new data (only what changed), and adds or removes the rest. So the scroll position, the keyboard focus and a half typed text stay as they are."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QVBoxLayout,
    QWidget,
)

from .. import brand, machine, pins, update
from ..pairing import PairingOffer
from ..service import Service
from ..watch import FolderRefused
from . import theme

NOT_PAIRED = "Pair this computer first."


# ---------------------------------------------------------------- small helpers


def put(lab: QLabel, text: str) -> None:
    """Sets the text of a label only when it is not that text already (a label that is set again flickers and lays out again)."""
    if lab.text() != text:
        lab.setText(text)
        theme.style_text(lab, text)


def prop(w: QWidget, name: str, value) -> None:
    """Sets a style property and applies the style sheet again, only when the value changed."""
    if w.property(name) != value:
        w.setProperty(name, value)
        w.style().unpolish(w)
        w.style().polish(w)
        w.update()


def hairline(w: QWidget) -> None:
    """The line under a label. A style sheet draws a border on one side of a row, but not of a label, so the label paints it."""
    p = QPainter(w)
    p.fillRect(0, w.height() - 1, w.width(), 1, theme.qcolor(theme.BORDER))
    p.end()


def label(text: str = "", name: str = "", muted: bool = False, small: bool = False, wrap: bool = False, select: bool = True) -> QLabel:
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    if muted:
        w.setProperty("muted", True)
    if small:
        w.setProperty("small", True)
    w.setWordWrap(wrap)
    theme.style_text(w, text)
    if select:
        w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return w


def ordinal(n: int) -> str:
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")


def clock(ts: float | None, seconds: bool = False) -> str:
    return "Not yet" if ts is None else dt.datetime.fromtimestamp(ts).strftime("%H:%M:%S" if seconds else "%H:%M")


# ---------------------------------------------------------------- the column that keeps its widgets


class Flow(QWidget):
    """A column (or a line) of widgets that stay between refreshes. `sync` takes the wanted items `(key, make, data)`: a key that is still wanted keeps its
    widget and gets `apply(**data)`, a new key gets `make()`, a key that is gone loses its widget. A widget that the page keeps (property `keep`: the pairing
    form, the memo button) is let go of, not deleted."""

    def __init__(self, vertical: bool = True, spacing: int = 0, stretch: bool | None = None):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QVBoxLayout(self) if vertical else QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(spacing)
        self.tail = vertical if stretch is None else stretch
        if self.tail:
            lay.addStretch(1)
        self.cache: dict[str, QWidget] = {}

    def sync(self, items: list[tuple[str, Callable[[], QWidget], dict]], grow: str = "") -> None:
        lay = self.layout()
        wanted: list[tuple[str, QWidget]] = []
        for key, make, data in items:
            w = self.cache.get(key)
            if w is None:
                w = self.cache[key] = make()
            if hasattr(w, "apply"):
                w.apply(**data)
            wanted.append((key, w))
        keys = {k for k, _ in wanted}
        for key in [k for k in self.cache if k not in keys]:
            w = self.cache.pop(key)
            lay.removeWidget(w)
            if w.property("keep"):
                w.setParent(None)
            else:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        widgets = [w for _, w in wanted]
        current = [lay.itemAt(i).widget() for i in range(lay.count()) if lay.itemAt(i).widget() is not None]
        if current != widgets:
            for w in current:
                lay.removeWidget(w)
            for i, w in enumerate(widgets):
                lay.insertWidget(i, w)
        for key, w in wanted:
            if w.isHidden():
                w.show()  # a widget that was let go of stays hidden when it comes back, unless it is shown here
            if isinstance(lay, QVBoxLayout):
                lay.setStretchFactor(w, 1 if key == grow else 0)
        if self.tail and isinstance(lay, QVBoxLayout):
            lay.setStretch(lay.count() - 1, 0 if grow else 1)


class ScrollList(QScrollArea):
    """A column of rows that scrolls. The rows stay between refreshes, so the scroll position stays."""

    def __init__(self):
        super().__init__()
        self.setObjectName("scroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inner = Flow()
        self.inner.setObjectName("scrollinner")
        self.setWidget(self.inner)

    def apply(self, items: list) -> None:
        self.inner.sync(items)


# ---------------------------------------------------------------- pieces


class Button(QPushButton):
    def __init__(self, text: str = ""):
        super().__init__(text)
        self.cb: Callable[[], None] | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # the keyboard reaches it; a click does not leave a focus frame on it
        self.clicked.connect(lambda _=False: self.cb() if self.cb else None)

    def apply(self, text: str, cb: Callable[[], None] | None = None, primary: bool = False, small: bool = False, enabled: bool = True, tip: str = "") -> None:
        self.cb = cb
        if self.text() != text:
            self.setText(text)
        prop(self, "primary", primary)
        prop(self, "small", small)
        if self.isEnabled() != enabled:
            self.setEnabled(enabled)
        if self.toolTip() != tip:
            self.setToolTip(tip)


def button(text: str, clicked: Callable[[], None] | None = None, primary: bool = False, small: bool = False) -> Button:
    b = Button()
    b.apply(text, clicked, primary, small)
    return b


def btn(key: str, text: str, cb: Callable[[], None] | None = None, primary: bool = False, small: bool = False, enabled: bool = True, tip: str = "") -> tuple:
    """A wanted button for `Flow.sync`."""
    return key, Button, {"text": text, "cb": cb, "primary": primary, "small": small, "enabled": enabled, "tip": tip}


class Bar(QWidget):
    """The top of a page: its title, and the buttons at the right."""

    def __init__(self):
        super().__init__()
        self.setObjectName("bar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(44)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 0)
        lay.setSpacing(8)
        self.title = label("", "h2")
        self.buttons = Flow(vertical=False, spacing=8)
        lay.addWidget(self.title)
        lay.addStretch(1)
        lay.addWidget(self.buttons)

    def apply(self, title: str, buttons: list | tuple = ()) -> None:
        put(self.title, title)
        self.buttons.sync(list(buttons))


class Sec(QWidget):
    """A section header: a small bold title and, when there is one, a count."""

    def __init__(self):
        super().__init__()
        self.setObjectName("secbar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(30)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 0)
        lay.setSpacing(8)
        self.title = label("", "sec")
        self.count = Count()
        lay.addWidget(self.title)
        lay.addWidget(self.count)
        lay.addStretch(1)

    def apply(self, title: str, count: int | None = None) -> None:
        put(self.title, title)
        self.count.set(count)


class Count(QLabel):
    """A count in a small pill. It is as high as the pill of the web app (18 px) and never taller than its line. Hidden when there is no count."""

    def __init__(self):
        super().__init__()
        self.setObjectName("count")
        self.setFixedHeight(18)
        self.setMinimumWidth(20)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hide()

    def set(self, n: int | None) -> None:
        put(self, "" if n is None else str(n))
        self.setVisible(n is not None)


class Note(QLabel):
    def __init__(self):
        super().__init__()
        self.setObjectName("note")
        self.setWordWrap(True)
        self.setIndent(0)  # a label with a padding gets an extra indent from Qt otherwise, and its text sits 3 px right of the rest
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

    def apply(self, text: str, kind: str = "") -> None:
        put(self, text)
        prop(self, "kind", kind)

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        hairline(self)


class Line(QLabel):
    """A small muted line: a line of the log, or the summary under a section header."""

    def __init__(self):
        super().__init__()
        self.setObjectName("line")
        self.setWordWrap(True)
        self.setIndent(0)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

    def apply(self, text: str, summary: bool = False) -> None:
        put(self, text)
        prop(self, "summary", summary)

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self.property("summary"):
            hairline(self)


class Empty(QLabel):
    """An empty state: one plain sentence that says what to do."""

    def __init__(self):
        super().__init__()
        self.setObjectName("empty")
        self.setWordWrap(True)
        self.setIndent(0)

    def apply(self, text: str) -> None:
        put(self, text)


class Dot(QWidget):
    """A state dot, 8 px. It sits in the line of the name (the row puts it there) and is drawn by hand, so it is round at any scale."""

    def __init__(self, colour: str = "idle"):
        super().__init__()
        self.setFixedSize(8, 8)
        self.colour = colour

    def set(self, colour: str) -> None:
        if colour != self.colour:
            self.colour = colour
            self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.DOT.get(self.colour, theme.TEXT_3)))
        p.drawEllipse(QPointF(4, 4), 4, 4)
        p.end()


class FlowLayout(QLayout):
    """Items in a line that wrap to the next line when the width ends (the facts under the name of a row). A fact never breaks in the middle."""

    def __init__(self, parent: QWidget, hspace: int = 12, vspace: int = 0):
        super().__init__(parent)
        self.items: list = []
        self.hspace, self.vspace = hspace, vspace
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:
        self.items.append(item)

    def count(self) -> int:
        return len(self.items)

    def itemAt(self, i: int):
        return self.items[i] if 0 <= i < len(self.items) else None

    def takeAt(self, i: int):
        return self.items.pop(i) if 0 <= i < len(self.items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._lay(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._lay(rect, True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        """No width is asked for: a fact that does not fit is cut short with an ellipsis (`Fact`), so the line never pushes the row wider than its pane."""
        height = max((item.minimumSize().height() for item in self.items if not item.isEmpty()), default=0)
        m = self.contentsMargins()
        return QSize(m.left() + m.right(), height + m.top() + m.bottom())

    def _lay(self, rect: QRect, place: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line = area.x(), area.y(), 0
        for item in self.items:
            if item.isEmpty():
                continue
            size = item.sizeHint()
            size.setWidth(min(size.width(), max(area.width(), 1)))
            if x > area.x() and x + size.width() > area.right() + 1:
                x, y, line = area.x(), y + line + self.vspace, 0
            if place:
                item.setGeometry(QRect(QPoint(x, y), size))
            x += size.width() + self.hspace
            line = max(line, size.height())
        return y + line - rect.y() + m.bottom()


class Fact(QLabel):
    """One fact of a row. When the pane is narrower than the text, the text ends with an ellipsis and the tooltip has all of it."""

    def paintEvent(self, e) -> None:
        text = self.text()
        if self.fontMetrics().horizontalAdvance(text) <= self.width():
            self.setToolTip("")
            super().paintEvent(e)
            return
        self.setToolTip(text)
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(QColor(theme.TEXT_2))
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width()))
        p.end()


class Facts(QWidget):
    """The line of plain facts under the name of a row. Each fact is a label of its own, and the line wraps between facts."""

    def __init__(self):
        super().__init__()
        self.flow = FlowLayout(self)
        self.setContentsMargins(20, 0, 0, 0)  # under the title: the width of the dot and its gap
        self.labels: list[QLabel] = []

    def set(self, facts: list[str] | tuple) -> None:
        while len(self.labels) < len(facts):
            lab = Fact()
            lab.setProperty("small", True)
            lab.setParent(self)
            self.flow.addWidget(lab)
            self.labels.append(lab)
        for lab, text in zip(self.labels, facts):
            put(lab, text)
            lab.setToolTip("")
            lab.show()
        for lab in self.labels[len(facts):]:
            lab.hide()
        self.flow.invalidate()


class Row(QWidget):
    """A row: a dot and a title (and a muted model) on the first line, a line of plain facts under it, and the buttons that act on it at the right."""

    def __init__(self):
        super().__init__()
        self.setObjectName("row")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumHeight(48)
        self.on_click: Callable[[], None] | None = None
        self.dot = Dot()
        self.title = label(select=False)
        self.title.setStyleSheet("font-weight:500;")
        self.model = label(muted=True, select=False)
        self.subs = Facts()
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self.title)
        head.addWidget(self.model)
        head.addStretch(1)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addLayout(head)
        text.addWidget(self.subs)
        self.count = Count()
        self.actions = Flow(vertical=False, spacing=6)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 6, 14, 6)
        lay.setSpacing(12)
        lay.addLayout(text, 1)
        lay.addWidget(self.count, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.actions, 0, Qt.AlignmentFlag.AlignVCenter)

    def apply(self, colour: str, title: str, subs: list[str] | tuple = (), model: str = "", count: int | None = None, selected: bool = False,
              actions: list | tuple = (), on_click: Callable[[], None] | None = None) -> None:
        self.on_click = on_click
        self.setCursor(Qt.CursorShape.PointingHandCursor if on_click else Qt.CursorShape.ArrowCursor)
        self.dot.set(colour)
        put(self.title, title)
        put(self.model, model)
        self.model.setVisible(bool(model))
        self.subs.set(list(subs))
        self.subs.setVisible(bool(subs))
        self.count.set(count)
        self.actions.sync(list(actions))
        self.actions.setVisible(bool(actions))
        prop(self, "selected", selected)

    def mousePressEvent(self, e) -> None:
        if self.on_click and e.button() == Qt.MouseButton.LeftButton:
            self.on_click()
        else:
            super().mousePressEvent(e)


class Kv(QWidget):
    """A key and its value on one line. The value can be a state chip (Connected, Not reachable)."""

    def __init__(self):
        super().__init__()
        self.setObjectName("row")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.key = label(muted=True, select=False)
        self.key.setFixedWidth(150)
        self.value = label()
        self.chip = QLabel()
        self.chip.setObjectName("chip")
        self.chip.setFixedHeight(18)
        self.chip.hide()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 7, 14, 7)
        lay.addWidget(self.key)
        lay.addWidget(self.value)
        lay.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)

    def apply(self, key: str, value: str, chip: str = "") -> None:
        put(self.key, key)
        if chip:
            put(self.chip, value)
            prop(self.chip, "kind", chip)
        else:
            put(self.value, value)
        self.chip.setVisible(bool(chip))
        self.value.setVisible(not chip)


# ---------------------------------------------------------------- the runner and the page


class Runner(QObject):
    """Runs a coroutine on the service's loop and brings its answer back to the window's thread."""

    done = Signal(object, object)

    def __init__(self, service: Service):
        super().__init__()
        self.service = service
        self.done.connect(lambda cb, res: cb(res) if cb else None)

    def run(self, coro, cb: Callable | None = None) -> None:
        if self.service.loop is None:
            coro.close()
            return
        fut = asyncio.run_coroutine_threadsafe(coro, self.service.loop)

        def finished(f) -> None:
            exc = f.exception()
            self.done.emit(cb, exc if exc else f.result())

        fut.add_done_callback(finished)


class Page(Flow):
    """A page: a bar, then what it holds. `refresh` lists what the page wants from the service and syncs it."""

    title = ""

    def __init__(self, service: Service, runner: Runner):
        super().__init__()
        self.setObjectName("page")
        self.service, self.runner = service, runner

    def pair_button(self) -> tuple:
        """The way on for a page that needs a paired computer."""
        return btn("pairing", "Pair Computer", lambda: self.window().show_page("Pairing"), primary=True)

    def refresh(self) -> None:
        raise NotImplementedError


# ---------------------------------------------------------------- Pairing


class PairingPage(Page):
    title = "Pairing"

    def __init__(self, service: Service, runner: Runner):
        super().__init__(service, runner)
        self.address = QLineEdit()
        self.address.setPlaceholderText(f"https://{brand.get().example_host}")
        self.code = QLineEdit()
        self.code.setPlaceholderText("K7M2-QXRT")
        self.name = QLineEdit(machine.hostname())
        self.result = label("", wrap=True)
        self.result.hide()
        self.form = self._form()
        self.refresh()

    def _form(self) -> QWidget:
        form = QWidget()
        form.setProperty("keep", True)
        f = QVBoxLayout(form)
        f.setContentsMargins(14, 14, 14, 14)
        f.setSpacing(10)
        for text, edit in (("Server address, or the pairing link", self.address), ("Pairing code", self.code), ("Name of this computer", self.name)):
            f.addWidget(label(text, muted=True, small=True))
            f.addWidget(edit)
        pair = button("Pair", self.pair, primary=True)
        pair.setFixedWidth(90)
        f.addWidget(pair)
        f.addWidget(self.result)
        f.addWidget(label("The code works one time. It expires after 10 minutes.", muted=True))
        form.setMaximumWidth(500)
        return form

    def refresh(self) -> None:
        s = self.service.store
        e = self.service.engine
        if s.is_paired:
            ok = e.server_reachable and not e.revoked
            self.sync([
                ("bar", Bar, {"title": "Pairing", "buttons": [btn("test", "Test", self.test), btn("unpair", "Unpair", self.unpair)]}),
                ("server", Kv, {"key": "Server", "value": s.server}),
                ("name", Kv, {"key": "This computer", "value": s.name}),
                ("relay", Kv, {"key": "Relay ID", "value": s.relay_id}),
                ("conn", Kv, {"key": "Connection", "value": "Connected" if ok else (e.revoked or "Not reachable"), "chip": "ok" if ok else "err"}),
            ])
            return
        self.sync([
            ("bar", Bar, {"title": "Pairing"}),
            ("intro", Note, {"text": "Pair this computer first. On your server, open Devices, then Relays, then Add a computer. Enter the address and the code it shows, or paste its link."}),
            ("form", lambda: self.form, {}),
        ])

    def say(self, text: str) -> None:
        """The answer under the Pair button. It takes no room until there is one."""
        self.result.setText(text)
        self.result.setVisible(bool(text))

    def pair(self) -> None:
        offer = PairingOffer.parse(self.address.text(), self.code.text())
        if offer is None:
            self.say("Enter the server address and the 8 character code, or paste the link from the QR code.")
            return
        self.say("Pairing...")
        self.runner.run(self.service.pair(offer, self.name.text().strip()), self._paired)

    def _paired(self, res) -> None:
        if isinstance(res, Exception):
            self.say(f"Could not pair: {res}")
        elif not res.ok:
            self.say(res.error)
        else:
            self.code.clear()
            self.refresh()

    def test(self) -> None:
        self.runner.run(self.service.api_factory().test(), lambda r: self.window().statusBar().showMessage(
            {"connected": "Connected", "cannot_reach": "Cannot reach the server", "token_rejected": "The server did not accept the sign in of this computer",
             "certificate_changed": pins.MISMATCH_TEXT}.get(r, str(r)), 6000))

    def unpair(self) -> None:
        self.service.unpair()
        self.refresh()


# ---------------------------------------------------------------- Recorders


class PairRecorderDialog(QDialog):
    def __init__(self, service: Service, runner: Runner, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Pair Recorder")
        self.service, self.runner = service, runner
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        lay.addWidget(label("Recorders in range that are not paired yet. Keep the recorder close and awake.", muted=True, wrap=True))
        self.list = QListWidget()
        lay.addWidget(self.list)
        self.message = label("", muted=True, wrap=True)
        lay.addWidget(self.message)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(button("Cancel", self.reject))
        buttons.addWidget(button("Pair", self.pair, primary=True))
        lay.addLayout(buttons)
        self.fill()

    def fill(self) -> None:
        self.list.clear()
        for addr, s in self.service.engine.nearby.items():
            it = QListWidgetItem(f"{s.name or addr}   {'Stock firmware   ' if s.stock else ''}Signal {s.rssi} dBm")
            it.setData(Qt.ItemDataRole.UserRole, addr)
            self.list.addItem(it)
        if not self.list.count():
            self.message.setText("No recorders in range. Wake the recorder and keep it close.")

    def pair(self) -> None:
        it = self.list.currentItem()
        if it is None:
            return
        self.message.setText("Pairing...")
        self.runner.run(self.service.engine.pair_nearby(it.data(Qt.ItemDataRole.UserRole)), self.done)

    def done(self, res) -> None:
        if isinstance(res, Exception):
            self.message.setText(f"Could not reach the recorder: {res}")
        else:
            self.accept()


class RecordersPage(Page):
    title = "Recorders"

    def __init__(self, service: Service, runner: Runner):
        super().__init__(service, runner)
        self.refresh()

    def state_words(self, r) -> str:
        if r.state == "held":
            return "Held by this computer"
        if r.state == "in_range":
            return "In range"
        if r.state == "held_elsewhere":
            return "Held by another relay"
        if r.state == "stock":
            return "In range"
        return f"Not in range since {clock(r.seen_at)}" if r.seen_at else "Not in range"

    def order_words(self, r) -> str:
        names = self.service.engine.relay_names
        if not r.order:
            return ""
        listed = ", ".join(theme.isolate(names.get(i, i)) for i in r.order)
        return f"Order: {listed} ({ordinal(r.my_rank + 1)})" if r.my_rank is not None else f"Order: {listed} (this computer is not in it)"

    def refresh(self) -> None:
        s = self.service
        if not s.store.is_paired:
            self.sync([("bar", Bar, {"title": "Recorders", "buttons": [self.pair_button()]}), ("unpaired", Note, {"text": NOT_PAIRED})])
            return
        recs = s.engine.recorders()
        items: list = [("bar", Bar, {"title": "Recorders", "buttons": [btn("pair", "Pair Recorder", self.pair_recorder, primary=True, enabled=not s.bluetooth_error)]})]
        if s.bluetooth_error:
            items.append(("bluetooth", Note, {"text": f"Bluetooth is not available on this computer: {s.bluetooth_error.rstrip('.')}. Watch folders keep working.", "kind": "warn"}))
        if not recs:
            items.append(("empty", Empty, {"text": "No recorders yet. Turn Bluetooth on, then choose Pair Recorder."}))
            self.sync(items)
            return
        rows = []
        for r in recs:
            subs = [self.state_words(r)]
            if r.state == "stock":
                subs.append("Stock firmware: basic switching only")
            if r.rssi is not None and r.state != "away":
                subs.append(f"Signal {r.rssi} dBm")
            if r.battery_pct is not None and r.state == "held":
                subs.append(f"Battery {r.battery_pct}%" + (", charging" if r.charging else ""))
            if r.unconfirmed:
                subs.append(f"{r.unconfirmed} {'segment' if r.unconfirmed == 1 else 'segments'} waiting")
            if r.memo_waiting:
                subs.append("Memo waiting")
            if r.firmware_words():
                subs.append(r.firmware_words())
            if self.order_words(r):
                subs.append(self.order_words(r))
            colour = {"held": "ok", "in_range": "proc", "held_elsewhere": "proc", "stock": "proc"}.get(r.state, "idle")
            if r.state == "held":
                act = [btn("sync", "Sync Now", lambda i=r.id: s.engine.sync_now(i), small=True)]
            else:
                act = [btn("connect", "Connect Here", lambda i=r.id: self.runner.run(s.engine.connect_here(i)), small=True, enabled=r.state in ("in_range", "held_elsewhere"))]
            rows.append((f"r:{r.id}", Row, {"colour": colour, "title": r.name, "subs": subs, "model": r.model, "actions": act}))
        items += [("sec", Sec, {"title": "Paired", "count": len(recs)}), ("list", ScrollList, {"items": rows})]
        self.sync(items, grow="list")

    def pair_recorder(self) -> None:
        PairRecorderDialog(self.service, self.runner, self.window()).exec()
        self.refresh()


# ---------------------------------------------------------------- Watch Folders

STATUS_WORDS = {"waiting": ("Waiting", "proc"), "imported": ("Imported", "ok"), "already_imported": ("Already imported", "proc"), "skipped": ("Skipped", "warn"), "failed": ("Failed", "err")}
TIME_FROM = {"metadata": "Date from file info", "name": "Date from file name", "mtime": "Date from last edit"}


class Options(QWidget):
    """The buttons and the one check box of the folder that is open."""

    def __init__(self):
        super().__init__()
        self.setObjectName("secbar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.on_move: Callable[[bool], None] | None = None
        self.buttons = Flow(vertical=False, spacing=8)
        self.move = QCheckBox("Move to imported/ once the server has it")
        self.move.toggled.connect(lambda on: self.on_move(on) if self.on_move else None)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(self.buttons)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(self.move, 0, Qt.AlignmentFlag.AlignLeft)

    def apply(self, buttons: list, move: bool, on_move: Callable[[bool], None]) -> None:
        self.on_move = on_move
        self.buttons.sync(buttons)
        if self.move.isChecked() != move:
            self.move.blockSignals(True)
            self.move.setChecked(move)
            self.move.blockSignals(False)


class WatchSplit(QWidget):
    """The folders at the left, the folder that is open at the right."""

    def __init__(self):
        super().__init__()
        self.left = ScrollList()
        self.left.setFixedWidth(250)
        self.right = Flow()
        line = QFrame()
        line.setObjectName("vline")
        line.setFixedWidth(1)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.left)
        lay.addWidget(line)
        lay.addWidget(self.right, 1)

    def apply(self, folders: list, detail: list) -> None:
        self.left.apply(folders)
        self.right.sync(detail, grow="imports")


class WatchPage(Page):
    title = "Watch Folders"

    def __init__(self, service: Service, runner: Runner):
        super().__init__(service, runner)
        self.selected: str | None = None
        self.error = ""
        self.refresh()

    def add_folder_path(self, path: str, move: bool = False) -> bool:
        try:
            f = self.service.watcher.add_folder(path, move=move)
        except FolderRefused as e:
            self.error = str(e)
            self.refresh()
            return False
        self.error, self.selected = "", f.id
        self.refresh()
        return True

    def add_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self.window(), "Choose a folder to watch")
        if path:
            self.add_folder_path(path)

    def _call(self, fn: Callable[[], None]) -> None:
        fn()
        self.refresh()

    def refresh(self) -> None:
        w = self.service.watcher
        if not self.service.store.is_paired:
            self.sync([("bar", Bar, {"title": "Watch Folders", "buttons": [self.pair_button()]}), ("unpaired", Note, {"text": NOT_PAIRED})])
            return
        folders = w.folders
        if folders and (self.selected is None or not any(f.id == self.selected for f in folders)):
            self.selected = folders[0].id
        items: list = [("bar", Bar, {"title": "Watch Folders", "buttons": [btn("add", "Add Folder", self.add_folder, primary=True)]})]
        if self.error:
            items.append(("error", Note, {"text": self.error, "kind": "err"}))
        if not folders:
            items.append(("empty", Empty, {"text": "No folders yet. Choose Add Folder. The tray imports each audio file that you save in it."}))
            self.sync(items)
            return
        listed = []
        for f in folders:
            subs = [f.problem] if f.problem else ["Paused"] if f.paused else [f"Scanned {clock(f.last_scan)}" if f.last_scan else "Not scanned yet"]
            total = sum(1 for r in w.records if r.folder_id == f.id)
            listed.append((f"f:{f.id}", Row, {"colour": "err" if f.problem else "warn" if f.paused else "ok", "title": f.name, "subs": subs, "count": total,
                                              "selected": f.id == self.selected, "on_click": lambda i=f.id: self._select(i)}))
        sel = next(f for f in folders if f.id == self.selected)
        counts = w.counts(sel.id)
        summary = ", ".join(f"{counts[k]} {STATUS_WORDS[k][0].lower()}" for k in ("imported", "already_imported", "skipped", "failed") if counts[k])
        records = [r for r in w.records if r.folder_id == sel.id]
        rows = [(f"i{n}", Row, self._record(r)) for n, r in enumerate(records[:60])]
        if not rows:
            rows = [("none", Empty, {"text": "Nothing has arrived in this folder yet."})]
        buttons = [btn("scan", "Scan Now", lambda: self.runner.run(w.scan(sel.id)), small=True),
                   btn("pause", "Resume" if sel.paused else "Pause", lambda: self._call(lambda: (w.resume if sel.paused else w.pause)(sel.id)), small=True),
                   btn("remove", "Remove", lambda: self._call(lambda: w.remove_folder(sel.id)), small=True)]
        detail = [("path", Note, {"text": sel.path}),
                  ("opts", Options, {"buttons": buttons, "move": sel.move, "on_move": lambda on, i=sel.id: w.update_folder(i, move=on)}),
                  ("sec", Sec, {"title": "Imports", "count": len(records)}),
                  *([("summary", Line, {"text": summary, "summary": True})] if summary else []),
                  ("imports", ScrollList, {"items": rows})]
        items.append(("split", WatchSplit, {"folders": listed, "detail": detail}))
        self.sync(items, grow="split")

    def _select(self, folder_id: str) -> None:
        self.selected = folder_id
        self.refresh()

    def _record(self, r) -> dict:
        word, colour = STATUS_WORDS[r.status]
        subs = [word]
        if r.status == "imported" and r.time_from:
            subs.append(TIME_FROM.get(r.time_from, ""))
        if r.reason:
            subs.append(r.reason)
        if r.status in ("imported", "already_imported", "failed"):
            subs.append(clock(r.at))
        actions = [btn("open", "Open", lambda u=r.url: QDesktopServices.openUrl(QUrl(self.service.store.server + u)), small=True)] if r.url else []
        return {"colour": colour, "title": r.name, "subs": [s for s in subs if s], "actions": actions}


# ---------------------------------------------------------------- Status


class StatusPage(Page):
    title = "Status"

    def __init__(self, service: Service, runner: Runner):
        super().__init__(service, runner)
        self.memo_button = Button()
        self.memo_button.setProperty("keep", True)
        self.update_note: tuple[str, str] = ("", "")  # (words, kind) of the last answer that is not kept in the update state
        self.refresh()

    def memo(self) -> None:
        self.service.memo.toggle()
        self.refresh()

    # ---- the Update section (drawn first in design/tray/index.html, figures 10 to 12)

    def update_parts(self, s: dict) -> list:
        busy, last = s["update_busy"], s["update_last"]
        version = s["version"]
        checked = f"Checked {clock(s['update_checked_at'])}" if s["update_checked_at"] else "Not checked yet"
        parts: list = [("u:sec", Sec, {"title": "Update"})]
        if last.get("status") == "rolled_back" and last.get("reason"):
            parts.append(("u:rolled", Note, {"text": last["reason"], "kind": "warn"}))
        if self.update_note[0]:
            parts.append(("u:note", Note, {"text": self.update_note[0], "kind": self.update_note[1]}))
        elif s["update_error"]:
            parts.append(("u:error", Note, {"text": s["update_error"], "kind": "warn"}))
        check = btn("check", "Check Now", self.check_update, small=True, enabled=not busy)
        back = [btn("back", "Go Back", self.rollback_update, small=True, enabled=not busy, tip=f"Go back to version {s['update_previous']}")] if s["update_previous"] else []
        if s["update_available"]:
            go = btn("go", "Updating..." if busy else "Update", self.run_update, small=True, enabled=not busy)
            parts.append(("u:row", Row, {"colour": "proc", "title": f"Version {s['update_version']} is ready", "subs": [f"You have version {version}", checked], "actions": [check, go]}))
            parts.append(("u:help", Note, {"text": s["update_progress"] if busy and s["update_progress"] else
                                           f"The update is checked before it installs. If the new version does not start, {brand.get().tray_name} goes back to version {version}."}))
        else:
            restart = last.get("status") in ("updated", "restored") and not update.same_version(last.get("version", ""), version)
            subs = [f"Version {last['version']} is active. Restart the tray to use it." if restart else f"Version {version}", checked]
            if back:
                subs.append(f"Version {s['update_previous']} is kept")
            parts.append(("u:row", Row, {"colour": "ok", "title": f"{brand.get().tray_name} is up to date", "subs": subs, "actions": [check] + back}))
        return parts

    def _answered(self, res) -> None:
        if isinstance(res, Exception):
            self.update_note = (f"The update stopped: {res}", "warn")
        elif res.status in ("refused", "failed"):
            self.update_note = (res.reason, "warn")
        elif res.status in ("error", "off"):
            self.update_note = (res.reason, "warn")
        else:
            self.update_note = ("", "")
        self.refresh()

    def _start(self, coro) -> None:
        self.update_note = ("", "")
        self.runner.run(coro, self._answered)
        self.refresh()

    def check_update(self) -> None:
        self._start(self.service.check_update())

    def run_update(self) -> None:
        self._start(self.service.run_update())

    def rollback_update(self) -> None:
        self._start(self.service.rollback_update())

    @staticmethod
    def duration(seconds: int) -> str:
        h, m = divmod(seconds // 60, 60)
        return f"{h} h {m} min" if h else f"{m} min"

    def refresh(self) -> None:
        s = self.service.status()
        e = self.service.engine
        if not s["paired"]:
            self.sync([("bar", Bar, {"title": "Status", "buttons": [self.pair_button()]}), ("unpaired", Note, {"text": NOT_PAIRED})])
            return
        memo = ("memo", lambda: self.memo_button, {"text": "Stop Memo" if s["memo_recording"] else "Record Memo", "cb": self.memo, "primary": True})
        items: list = self.update_parts(s)
        if s["revoked"]:
            items.append(("n:revoked", Note, {"text": s["revoked"], "kind": "err"}))
        elif s["certificate_changed"]:
            items.append(("n:cert", Note, {"text": pins.MISMATCH_TEXT, "kind": "err"}))
        elif not s["server_reachable"]:
            items.append(("n:offline", Note, {"text": "Cannot reach the server. The tray keeps your recordings and sends them when the server is back.", "kind": "err"}))
        if s["storage_warning"]:
            items.append(("n:storage", Note, {"text": s["storage_warning"], "kind": "warn"}))
        if s["memo_error"]:
            items.append(("n:memo", Note, {"text": f"A memo could not be sent: {s['memo_error']} It stays on this computer.", "kind": "warn"}))
        reachable = s["server_reachable"] and not s["revoked"]
        items += [
            ("k:server", Kv, {"key": "Server", "value": "Reachable" if reachable else "Not reachable", "chip": "ok" if reachable else "err"}),
            ("k:report", Kv, {"key": "Last report", "value": clock(e.last_report_at, seconds=True)}),
            ("k:rules", Kv, {"key": "Recording rules", "value": f"Version {s['rules_version']}" if s["rules_version"] else "Not received yet"}),
            ("k:computer", Kv, {"key": "This computer", "value": f"{s['form'].capitalize()}, {s['system']}"}),
            ("k:running", Kv, {"key": "Running for", "value": self.duration(s["uptime_s"])}),
            ("k:memos", Kv, {"key": "Memos", "value": f"{s['memo_waiting']} waiting to be sent" if s["memo_waiting"] else "None waiting"}),
            ("recent", Sec, {"title": "Recent", "count": len(s["log"])}),
        ]
        for i, line in enumerate(reversed(s["log"])):
            items.append((f"log{i}", Line, {"text": line}))
        self.sync([("bar", Bar, {"title": "Status", "buttons": [memo]}), ("body", ScrollList, {"items": items})], grow="body")
