"""The tokens of the Texzel brand kit (brand-kit/tokens.json, version 1.1.0, palette A), the fonts, the icons and the mark.

* Colours: the dark palette comes from the brand source (brand.json), the light palette is below. Flat, hairlines, one accent.
* Fonts: Inter, Noto Sans Tamil and Texzel Sinhala travel with the tray. Every other script uses the platform's own fallback fonts.
  Qt has no size-adjust, so the size of the text is scaled by the language (`font_scale`) and the line is fixed (`line_height`).
* Direction: from the language of the text (`text_direction`). A name that comes from outside is wrapped in U+2068 and U+2069 (`isolate`).
* Icons: the tray icon loads the staged PNG of its state, size and tone (`icon_path`). If the file is missing it draws the old ring.
* Mark: the full colour mark from 32 px, the plain one colour mark below (`mark_path`).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPen, QPixmap, QTextOption
from PySide6.QtSvg import QSvgRenderer

from .. import brand

HERE = Path(__file__).resolve().parent
ICON_DIR = HERE / "icons"
FONT_DIR = HERE / "fonts"

# ------------------------------------------------------------------------------------------------ colours

# The tokens of the web app (texzel_server static css), the same names as design/tray/index.html.in.
# Dark: a near black ground, the side bar a step darker than the page. Light: a neutral white page on a light grey ground (no warm paper tone).
# The brand source (brand.json) keeps the accent and the state colours of the dark tone.
# Coral rule: text and icons on coral are white, and the fill under them is accent_deep (#CC3D20, 4.9 to 1 with white). Never dark text or dark icons on #E5482B.
_C = brand.get().colors
DARK = {
    "app": _C["app"], "main": _C["main"], "raised": _C["raised"], "inset": _C["inset"], "hover": _C["hover"], "selected": _C["selected"],
    "border": _C["border"], "border_strong": _C["border_strong"], "text": _C["text"], "text_2": _C["text_2"], "text_3": _C["text_3"],
    "accent": _C["accent"], "accent_deep": "#CC3D20", "on_accent": "#FFFFFF", "accent_hover": "#B8341A",
    "ok": _C["ok"], "warn": _C["warn"], "err": _C["err"], "proc": _C["proc"], "pill": _C["pill"],
    "chip_ok": "rgba(63,178,127,0.14)", "chip_warn": "rgba(224,168,58,0.14)", "chip_err": "rgba(229,83,75,0.14)", "chip_proc": "rgba(91,155,240,0.15)",
}
LIGHT = {
    "app": "#F5F5F7", "main": "#FFFFFF", "raised": "#FFFFFF", "inset": "#F6F6F7", "hover": "#EFEFF1", "selected": "#E8E9ED",
    "border": "#EBEBEB", "border_strong": "#DBDBDB", "text": "#111318", "text_2": "#4A4F59", "text_3": "#5F646E",
    "accent": "#E5482B", "accent_deep": "#CC3D20", "on_accent": "#FFFFFF", "accent_hover": "#B8341A",
    "ok": "#1F7A55", "warn": "#8A6400", "err": "#B3261E", "proc": "#1F64A8", "pill": "rgba(0,0,0,0.07)",
    "chip_ok": "rgba(47,156,107,0.12)", "chip_warn": "rgba(185,129,26,0.14)", "chip_err": "rgba(214,69,61,0.12)", "chip_proc": "rgba(47,111,208,0.11)",
}
PALETTES = {"dark": DARK, "light": LIGHT}
INK, PAPER, ACCENT_TEXT = "#111318", "#F4F2EC", "#C2381C"
# Language colours (tokens.json color.language): labels and speaker accents.
LANGUAGE_DARK = {"ta": "#F28B6B", "si": "#E8C35A", "en": "#6FB3F2"}
LANGUAGE_LIGHT = {"ta": "#B4401C", "si": "#8A6400", "en": "#1F64A8"}

# The names the rest of the package reads. `apply_tone` sets them again for the other tone.
tone = "dark"
APP = MAIN = RAISED = INSET = HOVER = SELECTED = BORDER = BORDER_STRONG = TEXT = TEXT_2 = TEXT_3 = ACCENT = OK = WARN = ERR = PROC = PILL = ""
DOT: dict[str, str] = {}


def apply_tone(name: str) -> str:
    """Uses the palette of `name` (dark or light) for the names above, and returns the style sheet of the windows."""
    global tone, APP, MAIN, RAISED, INSET, HOVER, SELECTED, BORDER, BORDER_STRONG, TEXT, TEXT_2, TEXT_3, ACCENT, OK, WARN, ERR, PROC, PILL
    tone = name if name in PALETTES else "dark"
    c = PALETTES[tone]
    APP, MAIN, RAISED, INSET, HOVER, SELECTED = c["app"], c["main"], c["raised"], c["inset"], c["hover"], c["selected"]
    BORDER, BORDER_STRONG, TEXT, TEXT_2, TEXT_3 = c["border"], c["border_strong"], c["text"], c["text_2"], c["text_3"]
    ACCENT, OK, WARN, ERR, PROC, PILL = c["accent"], c["ok"], c["warn"], c["err"], c["proc"], c["pill"]
    DOT.clear()
    DOT.update({"ok": OK, "proc": PROC, "warn": WARN, "err": ERR, "idle": TEXT_3})
    return qss(c)


def qcolor(value: str) -> QColor:
    """A QColor from `#rrggbb` or `rgba(r,g,b,a)` with a from 0 to 1 (the form that the style sheet takes)."""
    if value.startswith("rgba("):
        r, g, b, a = (float(x) for x in value[5:-1].split(","))
        return QColor(round(r), round(g), round(b), round(a * 255))
    return QColor(value)


def panel_is_dark() -> bool:
    """True when the palette of the desktop has a dark window colour. Nothing to ask (no application yet) means dark."""
    app = QGuiApplication.instance()
    return app is None or QGuiApplication.palette().window().color().lightness() < 128


# ------------------------------------------------------------------------------------------------ fonts and scripts

# What the font files report. The Inter file reports "Inter Variable"; a system Inter is next in the list.
UI_FAMILIES = ["Inter Variable", "Inter", "Noto Sans Tamil", "Texzel Sinhala"]
FONT_FILES = ["Inter-Regular.ttf", "Inter-Medium.ttf", "Inter-SemiBold.ttf", "NotoSansTamil-Regular.ttf", "NotoSansTamil-SemiBold.ttf",
              "TexzelSinhala-Regular.ttf", "TexzelSinhala-SemiBold.ttf"]
UI_SIZE, UI_LINE = 13, 20  # the UI is 13 on 20 for every script (tokens.json type.scale.body)

# tokens.json script.*: the scale (app_scale: Qt has no size-adjust), the line height at 16 px, the languages. Sinhala is baked into its file.
SCRIPTS: dict[str, dict] = {
    "latin": {"scale": 1.0, "line": 26, "langs": ()},
    "arabic": {"scale": 1.1, "line": 30, "langs": ("ar", "fa", "ps", "sd", "ug", "ckb", "ur", "dv")},
    "hebrew": {"scale": 1.0, "line": 26, "langs": ("he", "yi")},
    "devanagari": {"scale": 1.0, "line": 28, "langs": ("hi", "mr", "ne", "sa")},
    "bengali": {"scale": 1.0, "line": 28, "langs": ("bn", "as")},
    "gurmukhi": {"scale": 1.0, "line": 28, "langs": ("pa",)},
    "gujarati": {"scale": 1.0, "line": 28, "langs": ("gu",)},
    "oriya": {"scale": 1.0, "line": 28, "langs": ("or",)},
    "tamil": {"scale": 1.0, "line": 28, "langs": ("ta",)},
    "telugu": {"scale": 1.0, "line": 28, "langs": ("te",)},
    "kannada": {"scale": 1.0, "line": 28, "langs": ("kn",)},
    "malayalam": {"scale": 1.0, "line": 28, "langs": ("ml",)},
    "sinhala": {"scale": 1.0, "line": 28, "langs": ("si",)},
    "thai": {"scale": 1.0, "line": 28, "langs": ("th",)},
    "lao": {"scale": 1.0, "line": 28, "langs": ("lo",)},
    "khmer": {"scale": 0.95, "line": 30, "langs": ("km",)},
    "myanmar": {"scale": 1.0, "line": 32, "langs": ("my", "shn")},
    "ethiopic": {"scale": 0.95, "line": 26, "langs": ("am", "ti")},
    "georgian": {"scale": 1.0, "line": 26, "langs": ("ka",)},
    "armenian": {"scale": 1.0, "line": 26, "langs": ("hy",)},
    "tibetan": {"scale": 1.0, "line": 34, "langs": ("bo", "dz")},
    "cherokee": {"scale": 0.9, "line": 26, "langs": ("chr",)},
    "cjk": {"scale": 1.0, "line": 28, "langs": ("zh", "ja", "ko")},
}
_SCRIPT_OF_LANG = {lang: key for key, s in SCRIPTS.items() for lang in s["langs"]}
RTL_LANGS = frozenset({"ar", "fa", "ur", "ps", "sd", "ug", "ckb", "he", "yi", "dv", "pa-arab"})
FIRST_STRONG_ISOLATE, POP_ISOLATE = "⁨", "⁩"

# The first letter that decides the language of a name that has no language field: (first code point, last code point, language).
_RANGES = [(0x0590, 0x05FF, "he"), (0x0600, 0x06FF, "ar"), (0x0750, 0x077F, "ar"), (0xFB50, 0xFDFF, "ar"), (0xFE70, 0xFEFF, "ar"),
           (0x0B80, 0x0BFF, "ta"), (0x0D80, 0x0DFF, "si")]


def _norm(lang: str | None) -> str:
    return (lang or "").strip().lower().replace("_", "-")


def script_key(lang: str | None) -> str:
    """The script group of a language code (`ta`, `pa-Arab`, `en-GB`). Unknown or empty is latin."""
    code = _norm(lang)
    if code == "pa-arab":
        return "arabic"
    return _SCRIPT_OF_LANG.get(code.split("-")[0], "latin")


def font_scale(lang: str | None) -> float:
    return SCRIPTS[script_key(lang)]["scale"]


def line_height(lang: str | None, size: int = 16) -> int:
    """The line height in px of text of `size` px in this language (26 at 16 px for Latin, 28 for Tamil, 30 for Arabic)."""
    return round(SCRIPTS[script_key(lang)]["line"] * size / 16)


def text_direction(lang: str | None) -> Qt.LayoutDirection:
    """Right to left for the right to left languages, left to right for a known other language, auto when the language is not known."""
    code = _norm(lang)
    if not code:
        return Qt.LayoutDirection.LayoutDirectionAuto
    if code in RTL_LANGS or code.split("-")[0] in RTL_LANGS:
        return Qt.LayoutDirection.RightToLeft
    return Qt.LayoutDirection.LeftToRight


def guess_lang(text: str) -> str:
    """A language for text that carries none (a recorder name, a file name), from the script of its first Tamil, Sinhala, Arabic or Hebrew letter.
    Empty when the text is Latin or the script is not one of these."""
    for ch in text:
        n = ord(ch)
        for lo, hi, lang in _RANGES:
            if lo <= n <= hi:
                return lang
    return ""


def isolate(text: str) -> str:
    """A value that comes from outside, kept apart from the sentence around it (a name next to a number must not swap places)."""
    return f"{FIRST_STRONG_ISOLATE}{text}{POP_ISOLATE}"


def text_option(lang: str | None) -> QTextOption:
    opt = QTextOption()
    opt.setTextDirection(text_direction(lang))
    return opt


def user_font(lang: str | None = None, px: int = UI_SIZE, weight: int | None = None) -> QFont:
    """The UI font stack, with the size scaled for the script of the language."""
    f = QFont()
    f.setFamilies(UI_FAMILIES)
    f.setPixelSize(round(px * font_scale(lang)))
    if weight is not None:
        f.setWeight(QFont.Weight(weight))
    return f


def style_text(widget, text: str) -> None:
    """Sets the font, the direction and the alignment of a widget that shows `text` from outside. Latin text is left alone."""
    lang = guess_lang(text)
    if not lang:
        return
    widget.setFont(user_font(lang))
    widget.setLayoutDirection(text_direction(lang))
    if hasattr(widget, "setAlignment"):
        widget.setAlignment(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter)
    widget.setMinimumHeight(UI_LINE)


_loaded: list[str] = []


def load_fonts() -> list[str]:
    """Adds the font files of the tray to the application. Returns the families that Qt found (empty when a file is missing)."""
    if _loaded:
        return list(_loaded)
    for name in FONT_FILES:
        path = FONT_DIR / name
        if not path.is_file():
            continue
        i = QFontDatabase.addApplicationFont(str(path))
        if i >= 0:
            for fam in QFontDatabase.applicationFontFamilies(i):
                if fam not in _loaded:
                    _loaded.append(fam)
    return list(_loaded)


def qss(c: dict) -> str:
    families = ", ".join(f'"{f}"' for f in UI_FAMILIES)
    return f"""
* {{ font-family: {families}, "Segoe UI", "SF Pro Text", "Noto Sans", sans-serif; font-size: {UI_SIZE}px; color: {c["text"]}; }}
QMainWindow, QDialog, QWidget#page {{ background: {c["main"]}; }}
QWidget#nav {{ background: {c["app"]}; }}
QFrame#vline {{ background: {c["border"]}; border: 0; }}
QPushButton#navitem {{ height: 30px; padding: 0; border: 0; border-radius: 6px; background: transparent; }}
QPushButton#navitem:hover {{ background: {c["hover"]}; }}
QPushButton#navitem:checked {{ background: {c["selected"]}; }}
QLabel#navtext {{ color: {c["text_2"]}; font-weight: 500; background: transparent; }}
QLabel#navtext[on="true"] {{ color: {c["text"]}; }}
QLabel#brandname {{ font-size: 15px; font-weight: 600; }}
QWidget#bar {{ background: {c["main"]}; border-bottom: 1px solid {c["border"]}; }}
QLabel#h2 {{ font-size: 15px; font-weight: 600; }}
QLabel#sec {{ color: {c["text_2"]}; font-size: 12px; font-weight: 600; }}
QWidget#secbar {{ border-bottom: 1px solid {c["border"]}; }}
QLabel[muted="true"] {{ color: {c["text_2"]}; }}
QLabel[small="true"] {{ color: {c["text_2"]}; font-size: 12px; }}
QLabel#count {{ background: {c["pill"]}; color: {c["text_2"]}; border-radius: 9px; padding: 0 6px; font-size: 11px; font-weight: 500; }}
QLabel#note {{ padding: 10px 14px; color: {c["text_2"]}; }}
QLabel#note[kind="err"] {{ color: {c["err"]}; }}
QLabel#note[kind="warn"] {{ color: {c["warn"]}; }}
QLabel#line {{ padding: 3px 14px; color: {c["text_2"]}; font-size: 12px; }}
QLabel#line[summary="true"] {{ padding: 6px 14px; }}
QLabel#empty {{ padding: 12px 14px; color: {c["text_2"]}; }}
QLabel#chip {{ border-radius: 4px; padding: 0 6px; font-size: 11px; font-weight: 500; }}
QLabel#chip[kind="ok"] {{ color: {c["ok"]}; background: {c["chip_ok"]}; }}
QLabel#chip[kind="warn"] {{ color: {c["warn"]}; background: {c["chip_warn"]}; }}
QLabel#chip[kind="err"] {{ color: {c["err"]}; background: {c["chip_err"]}; }}
QLabel#chip[kind="proc"] {{ color: {c["proc"]}; background: {c["chip_proc"]}; }}
QWidget#row {{ border-bottom: 1px solid {c["border"]}; }}
QWidget#row[selected="true"] {{ background: {c["selected"]}; }}
QPushButton {{ height: 28px; padding: 0 12px; border-radius: 6px; background: {c["raised"]}; border: 1px solid {c["border_strong"]}; font-weight: 500; }}
QPushButton:hover {{ background: {c["hover"]}; }}
QPushButton:pressed {{ background: {c["selected"]}; }}
QPushButton:focus {{ border: 1px solid {c["accent"]}; }}
QPushButton:disabled {{ color: {c["text_3"]}; background: {c["hover"]}; border: 1px solid {c["border"]}; }}
QPushButton[primary="true"] {{ background: {c["accent_deep"]}; color: {c["on_accent"]}; border: 1px solid {c["accent_deep"]}; }}
QPushButton[primary="true"]:hover {{ background: {c["accent_hover"]}; border-color: {c["accent_hover"]}; }}
QPushButton[primary="true"]:disabled {{ color: {c["text_3"]}; background: {c["hover"]}; border: 1px solid {c["border"]}; }}
QPushButton[small="true"] {{ height: 24px; padding: 0 8px; font-size: 12px; }}
QLineEdit {{ height: 30px; border-radius: 6px; background: {c["inset"]}; border: 1px solid {c["border_strong"]}; padding: 0 10px; selection-background-color: {c["accent_deep"]}; selection-color: {c["on_accent"]}; }}
QLineEdit:focus {{ border: 1px solid {c["accent"]}; }}
QCheckBox {{ spacing: 6px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border-radius: 4px; border: 1px solid {c["border_strong"]}; background: {c["inset"]}; }}
QCheckBox::indicator:checked {{ background: {c["accent_deep"]}; border-color: {c["accent_deep"]}; }}
QListWidget {{ background: {c["inset"]}; border: 1px solid {c["border_strong"]}; border-radius: 6px; outline: 0; }}
QListWidget::item {{ padding: 4px 8px; }}
QListWidget::item:selected {{ background: {c["selected"]}; color: {c["text"]}; }}
QScrollArea#scroll, QScrollArea#scroll > QWidget, QWidget#scrollinner {{ border: 0; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c["border_strong"]}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QMenu {{ background: {c["raised"]}; border: 1px solid {c["border_strong"]}; border-radius: 6px; padding: 4px; }}
QMenu::item {{ padding: 6px 10px; border-radius: 4px; }}
QMenu::item:selected {{ background: {c["selected"]}; }}
QMenu::item:disabled {{ color: {c["text_2"]}; }}
QMenu::separator {{ height: 1px; background: {c["border"]}; margin: 4px 0; }}
"""


QSS = apply_tone("dark")

# ------------------------------------------------------------------------------------------------ the tray icon

ICON_SIZES = (16, 22, 24, 32)
TRAY_STATES = ("ok", "idle", "rec", "err")


def pick_size(logical: int, dpr: float = 1.0) -> int:
    """The staged size to load: the smallest one that holds `logical` px at the pixel ratio `dpr`, or the largest one."""
    need = logical * dpr
    return next((s for s in ICON_SIZES if s >= need), ICON_SIZES[-1])


def tone_name(dark: bool | None = None) -> str:
    """`white` for a dark panel, `black` for a light panel."""
    return "white" if (panel_is_dark() if dark is None else dark) else "black"


def icon_path(state: str, size: int, tone_: str) -> Path:
    """tray-<size>-<tone>.png for ok, tray-<state>-<size>-<tone>.png for the others. An unknown state is ok."""
    name = f"tray-{size}-{tone_}.png" if state not in TRAY_STATES or state == "ok" else f"tray-{state}-{size}-{tone_}.png"
    return ICON_DIR / name


def _drawn_icon(state: str) -> QIcon:
    """The ring and the dot drawn in code: what the tray shows when a staged file is missing."""
    colour = {"ok": ACCENT, "idle": TEXT_3, "err": ERR, "rec": "#ff4b3a"}.get(state, ACCENT)
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(colour))
    pen.setWidthF(8)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QRectF(8, 8, 48, 48))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(colour))
    p.drawEllipse(QRectF(24, 24, 16, 16))
    p.end()
    return QIcon(pm)


def make_icon(state: str = "ok", logical: int = 22, dpr: float | None = None, dark: bool | None = None) -> QIcon:
    """The icon of the tray for a state (ok, idle, rec, err). It loads the staged file of the size for the pixel ratio and the tone for the
    panel, and adds the other sizes of that tone so Qt can choose when the panel is not the size we asked for. A missing file means the drawn icon."""
    if dpr is None:
        screen = QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio() if screen else 1.0
    t = tone_name(dark)
    want = icon_path(state, pick_size(logical, dpr), t)
    if not want.is_file():
        return _drawn_icon(state)
    icon = QIcon()
    icon.addFile(str(want))
    for s in ICON_SIZES:
        other = icon_path(state, s, t)
        if other != want and other.is_file():
            icon.addFile(str(other), QSize(s, s))
    return icon


# ------------------------------------------------------------------------------------------------ the mark

FULL_MARK_FROM = 32  # px. Below this the mark is the plain one colour TZ.


def mark_path(size: int, dark: bool | None = None) -> Path:
    """The mark file for a size in px: the full colour mark from 32 px, the plain one colour mark below, in paper or ink for the tone."""
    on_dark = panel_is_dark() if dark is None else dark
    if size >= FULL_MARK_FROM:
        return ICON_DIR / ("texzel-mark-primary-on-dark.svg" if on_dark else "texzel-mark-primary.svg")
    return ICON_DIR / ("texzel-mark-small-white.svg" if on_dark else "texzel-mark-small-ink.svg")


def mark_pixmap(size: int, dark: bool | None = None, dpr: float = 1.0) -> QPixmap:
    """The mark drawn `size` px wide (and `size * dpr` device pixels). An empty pixmap when the file is missing."""
    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    path = mark_path(size, dark)
    if path.is_file():
        r = QSvgRenderer(str(path))
        p = QPainter(pm)
        r.render(p, QRectF(0, 0, pm.width(), pm.height()))
        p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


NAV_ICONS = {"Pairing": "nav-key.svg", "Recorders": "nav-mic.svg", "Watch Folders": "nav-folder.svg", "Status": "nav-activity.svg"}


def nav_pixmap(file: str, colour: str, size: int = 16, dpr: float = 1.0) -> QPixmap:
    """A line icon of the side bar (the web app's icons, Lucide, 24 px with a 1.5 px stroke) drawn `size` px wide in `colour`. Empty when the file is missing."""
    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    path = ICON_DIR / file
    if path.is_file():
        r = QSvgRenderer(path.read_text(encoding="utf-8").replace("currentColor", colour).encode())
        p = QPainter(pm)
        r.render(p, QRectF(0, 0, pm.width(), pm.height()))
        p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def app_icon() -> QIcon:
    """The icon of the windows: the mark at its usual sizes."""
    icon = QIcon()
    for s in (16, 24, 32, 48, 64, 128):
        icon.addPixmap(mark_pixmap(s, dark=None))
    return icon
