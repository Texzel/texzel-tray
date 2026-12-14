"""The tray icon loader, the mark, the fonts and the direction and scale helpers of texzel_tray/gui/theme.py."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402

from texzel_tray.gui import theme  # noqa: E402
from texzel_tray.gui.app import make_app  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return make_app([])


# ------------------------------------------------------------------------------------------------ icons

def test_every_state_has_a_staged_file_for_every_size_and_tone():
    for state in theme.TRAY_STATES:
        for size in theme.ICON_SIZES:
            for tone in ("black", "white"):
                assert theme.icon_path(state, size, tone).is_file(), (state, size, tone)


def test_the_file_name_follows_the_state_size_and_tone():
    assert theme.icon_path("ok", 22, "white").name == "tray-22-white.png"  # ok has no state in its name
    assert theme.icon_path("idle", 16, "black").name == "tray-idle-16-black.png"
    assert theme.icon_path("rec", 32, "white").name == "tray-rec-32-white.png"
    assert theme.icon_path("err", 24, "black").name == "tray-err-24-black.png"
    assert theme.icon_path("nonsense", 22, "black").name == "tray-22-black.png"  # an unknown state is ok


def test_the_size_follows_the_pixel_ratio():
    assert theme.pick_size(16, 1.0) == 16
    assert theme.pick_size(22, 1.0) == 22
    assert theme.pick_size(22, 1.5) == 32
    assert theme.pick_size(16, 2.0) == 32
    assert theme.pick_size(24, 3.0) == 32  # the largest one when none is big enough
    assert theme.pick_size(17, 1.0) == 22


def test_the_tone_follows_the_panel():
    assert theme.tone_name(True) == "white"  # white mark on a dark panel
    assert theme.tone_name(False) == "black"


def test_make_icon_loads_the_chosen_file(app, monkeypatch):
    asked = []
    real = theme.icon_path
    monkeypatch.setattr(theme, "icon_path", lambda *a: asked.append(a) or real(*a))
    icon = theme.make_icon("err", logical=22, dpr=2.0, dark=False)
    assert not icon.isNull()
    assert asked[0] == ("err", 32, "black")


def test_make_icon_falls_back_to_the_drawing_when_a_file_is_missing(app, monkeypatch, tmp_path):
    monkeypatch.setattr(theme, "ICON_DIR", tmp_path)
    called = []
    real = theme._drawn_icon
    monkeypatch.setattr(theme, "_drawn_icon", lambda state: called.append(state) or real(state))
    icon = theme.make_icon("rec", dark=True)
    assert called == ["rec"] and not icon.isNull()


def test_make_icon_uses_the_staged_file_when_it_is_there(app, monkeypatch):
    called = []
    monkeypatch.setattr(theme, "_drawn_icon", lambda state: called.append(state))
    assert not theme.make_icon("idle", dark=True).isNull()
    assert called == []


# ------------------------------------------------------------------------------------------------ the mark

def test_the_mark_is_responsive():
    assert theme.mark_path(32, True).name == "texzel-mark-primary-on-dark.svg"
    assert theme.mark_path(48, False).name == "texzel-mark-primary.svg"
    assert theme.mark_path(31, True).name == "texzel-mark-small-white.svg"
    assert theme.mark_path(16, False).name == "texzel-mark-small-ink.svg"
    for size in (16, 31, 32, 64):
        for dark in (True, False):
            assert theme.mark_path(size, dark).is_file()


def test_the_mark_draws_at_the_size_asked(app):
    pm = theme.mark_pixmap(32, dark=True, dpr=2.0)
    assert (pm.width(), pm.height()) == (64, 64) and not pm.toImage().isNull()
    assert any(pm.toImage().pixelColor(x, y).alpha() for x in range(0, 64, 4) for y in range(0, 64, 4))


# ------------------------------------------------------------------------------------------------ fonts, scale, direction

def test_the_fonts_load(app):
    families = theme.load_fonts()
    assert {"Noto Sans Tamil", "Texzel Sinhala"} <= set(families)
    assert any(f.startswith("Inter") for f in families)


def test_the_scale_and_the_line_follow_the_language():
    assert theme.font_scale("ar") == 1.1 and theme.font_scale("fa") == 1.1 and theme.font_scale("ur") == 1.1
    assert theme.font_scale("km") == 0.95 and theme.font_scale("am") == 0.95 and theme.font_scale("ti") == 0.95
    assert theme.font_scale("chr") == 0.9
    assert theme.font_scale("si") == 1.0  # baked into the font file
    assert theme.font_scale("en") == 1.0 and theme.font_scale(None) == 1.0 and theme.font_scale("xx") == 1.0
    assert theme.line_height("en") == 26 and theme.line_height("ta") == 28 and theme.line_height("ar") == 30
    assert theme.line_height("my") == 32 and theme.line_height("bo") == 34
    assert theme.line_height("en", 13) == 21  # 26 at 16 px, scaled to 13 px


def test_the_script_of_a_language():
    assert theme.script_key("ta") == "tamil" and theme.script_key("si-LK") == "sinhala" and theme.script_key("ar_EG") == "arabic"
    assert theme.script_key("pa") == "gurmukhi" and theme.script_key("pa-Arab") == "arabic"
    assert theme.script_key("") == "latin" and theme.script_key("en") == "latin"


def test_the_direction_follows_the_language():
    rtl, ltr, auto = Qt.LayoutDirection.RightToLeft, Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.LayoutDirectionAuto
    for lang in ("ar", "fa", "ur", "ps", "sd", "ug", "ckb", "he", "yi", "dv", "pa-Arab", "ar-EG", "he_IL"):
        assert theme.text_direction(lang) == rtl, lang
    for lang in ("en", "ta", "si", "pa", "hi", "zh-Hans"):
        assert theme.text_direction(lang) == ltr, lang
    assert theme.text_direction(None) == auto and theme.text_direction("") == auto  # unknown: the first strong letter decides


def test_the_text_option_carries_the_direction():
    assert theme.text_option("ar").textDirection() == Qt.LayoutDirection.RightToLeft
    assert theme.text_option("en").textDirection() == Qt.LayoutDirection.LeftToRight


def test_a_value_from_outside_is_isolated():
    assert theme.isolate("عمر") == "⁨عمر⁩"
    assert theme.isolate("Priya").startswith("⁨") and theme.isolate("Priya").endswith("⁩")


def test_the_language_of_a_name_is_guessed_from_its_script():
    assert theme.guess_lang("பதிவு") == "ta" and theme.guess_lang("හඬ පටය") == "si" and theme.guess_lang("عمر") == "ar" and theme.guess_lang("דוד") == "he"
    assert theme.guess_lang("Desk 2") == "" and theme.guess_lang("") == ""
    assert theme.guess_lang("Memo عمر") == "ar"  # the first letter of a known script


def test_the_font_of_a_language_is_scaled(app):
    assert theme.user_font("ar").pixelSize() == round(13 * 1.1)
    assert theme.user_font("en").pixelSize() == 13
    assert theme.user_font("km", px=16).pixelSize() == round(16 * 0.95)
    assert theme.user_font("ta").families()[:1] == ["Inter Variable"]


def test_a_sinhala_name_gets_the_sinhala_font_and_an_arabic_name_runs_right_to_left(app):
    from PySide6.QtWidgets import QLabel

    si = QLabel("හඬ පටය")
    theme.style_text(si, si.text())
    assert "Texzel Sinhala" in si.font().families()
    ar = QLabel("عمر")
    theme.style_text(ar, ar.text())
    assert ar.layoutDirection() == Qt.LayoutDirection.RightToLeft and ar.font().pixelSize() == round(13 * 1.1)
    en = QLabel("Desk")
    theme.style_text(en, en.text())
    assert en.layoutDirection() == Qt.LayoutDirection.LeftToRight


def test_borders_are_opaque_colours():
    # A see-through border colour on a rounded box is drawn with uneven, dotted looking corners (seen on the light tone at scale 2).
    for tone in ("dark", "light"):
        for key in ("border", "border_strong"):
            value = theme.PALETTES[tone][key]
            assert value.startswith("#") and len(value) == 7, f"{tone} {key} is {value}"
        sheet = theme.apply_tone(tone)
        for part in sheet.split("border")[1:]:
            head = part.split(";")[0]
            if head.startswith(("-", ":")) and "-radius" not in head and "rgba" in head:
                raise AssertionError(head)
    theme.apply_tone("dark")


def test_the_tones_are_palette_a():
    assert theme.DARK["text"] == "#F4F2EC" and theme.DARK["app"] == "#111318" and theme.DARK["accent"] == "#E5482B"
    # light is neutral white (page #FFFFFF on a #F5F5F7 ground), never the old warm paper tone; dark has the main surface a step above the side bar
    assert theme.LIGHT["main"] == "#FFFFFF" and theme.LIGHT["app"] == "#F5F5F7" and theme.LIGHT["selected"] == "#E8E9ED" and theme.LIGHT["hover"] == "#EFEFF1"
    assert theme.LIGHT["text"] == "#111318" and theme.LIGHT["text_2"] == "#4A4F59" and theme.LIGHT["text_3"] == "#5F646E"
    assert theme.DARK["main"] == "#14171C" and theme.DARK["raised"] == "#1A1D23" and theme.DARK["border"] == "#23262D" and theme.DARK["border_strong"] == "#2C3038"
    assert not any("F4F2EC" in v.upper() for v in theme.LIGHT.values())
    assert theme.DARK["text_2"] == "#B4B8C0" and theme.DARK["text_3"] == "#8A909B"
    assert theme.apply_tone("light") and theme.TEXT == "#111318" and theme.DOT["idle"] == theme.LIGHT["text_3"]
    assert theme.apply_tone("dark") and theme.TEXT == "#F4F2EC"
