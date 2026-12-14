# Third party notices

This file holds the licence notices that the licences of other software require us to show. It is not legal advice. Where a component's own licence file says something different, the component's own text governs.

The full list of packages, fonts and tools, each with its licence and a link, is in [CREDITS.md](CREDITS.md). The notices of the upstream projects that Texzel was built on are in [NOTICE](NOTICE).

## LGPL libraries

These libraries are under the GNU Lesser General Public License. The tray uses each one as a separate, replaceable library. Nothing in the Texzel licences stops you from replacing them or from reverse engineering the tray to debug such a change. LGPL texts: https://www.gnu.org/licenses/lgpl-3.0.txt and https://www.gnu.org/licenses/lgpl-2.1.txt.

| Library | Licence | Where it is | Source | How to replace it |
|---|---|---|---|---|
| Qt 6 and PySide6 (`pyside6-essentials`, `shiboken6`, the `gui` extra) | LGPL-3.0-only (we use this option of LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only) | shared libraries in the PySide6 wheel. Python loads them at run time. | <https://code.qt.io/cgit/pyside/pyside-setup.git/>, <https://download.qt.io/official_releases/qt/> | Install another PySide6 build in the same environment. |
| libsndfile (inside the `soundfile` wheel, the `memo` extra) | LGPL-2.1-or-later | a shared library in the wheel folder `_soundfile_data` | <https://github.com/libsndfile/libsndfile> | Put your own build of libsndfile in `_soundfile_data`, or remove that folder. Then Python loads the libsndfile of your system. |
| libmpg123 and libmp3lame (inside the `soundfile` wheel) | LGPL-2.1-or-later, LGPL-2.0-or-later | shared libraries in the same wheel | <https://www.mpg123.de/>, <https://lame.sourceforge.io/> | Same as above. |

If a frozen bundle of the tray is ever built, it must keep Qt as separate shared libraries, carry the LGPL-3.0 and GPL-3.0 texts, and offer the source of the exact Qt and PySide6 versions.

PyAV and its bundled GPL libraries (libx264 and libx265) are not used. No GPL codec library is part of the tray.

## MPL-2.0

* `certifi` (Mozilla Public License 2.0, <https://github.com/certifi/python-certifi>). The tray does not change it. Its files stay under the MPL-2.0.

## ISC

* Lucide icons (ISC licence, <https://lucide.dev>). The four line icons of the side bar (`texzel_tray/gui/icons/nav-*.svg`) are Lucide paths, the same icons as the web app. The licence text is at <https://github.com/lucide-icons/lucide/blob/main/LICENSE>.
