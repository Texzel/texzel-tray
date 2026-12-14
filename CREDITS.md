# Credits

Texzel tray stands on the work of many people. This file thanks them. It lists what this repository uses or ships, and where each thing comes from. If we missed something, email licensing@texzel.com and we will add it.

The legal notices are in `NOTICE` and `THIRD_PARTY_NOTICES.md`. This file is the people and projects list. The licence of Texzel tray is AGPL-3.0-or-later (see `LICENSE`).

## 1. The base Texzel was built on

Texzel was built and rebased on the work of Omi and of an earlier fork of Omi. They were the base. Texzel has since grown in its own direction. The earlier fork is named in the Origins line of the README, and its MIT notice is in `NOTICE`.

| Name | Licence | Link | What it is for |
|---|---|---|---|
| Omi (Based Hardware) | MIT | <https://github.com/BasedHardware/omi> | The wearable, its firmware and its app. Texzel was built and rebased on this work. The MIT notices that the law requires are in `NOTICE`. |

Thank you to the Omi authors (Based Hardware Contributors) and to the people who worked on the earlier fork. Texzel is not made by, and not endorsed by, Based Hardware.

## 2. Platforms, tools and assets that ship with the tray

| Name | Licence | Link | What it is for |
|---|---|---|---|
| Python | PSF-2.0 | <https://www.python.org/> | The language the tray is written in. |
| Qt 6 and PySide6 | LGPL-3.0-only (chosen from LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only) | <https://www.qt.io/> | The windows and the tray icon. See `THIRD_PARTY_NOTICES.md`. |
| texzel-proto | Apache-2.0 | <https://github.com/Texzel/texzel-proto> | The protocol between a recorder, a phone, a tray and the server. A copy is in `vendor/texzel-proto`. |
| texzel-updates | Apache-2.0 | <https://github.com/Texzel/texzel-updates> | Builds the signed test repositories of the update tests. A copy is in `vendor/texzel-updates`. |
| Inter | OFL-1.1 | <https://github.com/rsms/inter> | Copyright 2016 The Inter Project Authors. The UI font. Shipped in `texzel_tray/gui/fonts/` with its OFL file. |
| Noto Sans Tamil and Noto Sans Sinhala | OFL-1.1 | <https://github.com/notofonts> | Copyright 2022 The Noto Project Authors. Fonts for scripts that Inter does not cover. The Sinhala file is renamed Texzel Sinhala and draws at 90 percent. Shipped with its OFL file. |
| Lucide icons | ISC | <https://lucide.dev> | The four line icons of the side bar. |

## 3. Libraries that Texzel tray depends on

Every dependency from the licence audit of 26/11/2026 is here with its licence and a link. The list is made from the lock files and the build files.

### Python packages

From `uv.lock`. PyAV (`av`) is not used, so the memo extra pulls no GPL codec library.

| Package | Version | Licence | Scope | Link |
|---|---|---|---|---|
| annotated-types | 0.8.0 | MIT | runtime | <https://pypi.org/project/annotated-types/> |
| anyio | 4.16.0 | MIT | runtime | <https://pypi.org/project/anyio/> |
| bleak | 3.1.0 | MIT | runtime | <https://pypi.org/project/bleak/> |
| cbor2 | 6.3.0 | MIT | runtime | <https://pypi.org/project/cbor2/> |
| certifi | 2026.11.20 | MPL-2.0 | runtime | <https://pypi.org/project/certifi/> |
| cffi | 2.1.1 | MIT-0 | runtime | <https://pypi.org/project/cffi/> |
| colorama | 0.4.6 | BSD-3-Clause | dev | <https://pypi.org/project/colorama/> |
| crcmod | 1.7 | MIT | runtime | <https://pypi.org/project/crcmod/> |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | runtime | <https://pypi.org/project/cryptography/> |
| dbus-fast | 5.2.0 | MIT | runtime | <https://pypi.org/project/dbus-fast/> |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | dev | <https://pypi.org/project/greenlet/> |
| h11 | 0.16.0 | MIT | runtime | <https://pypi.org/project/h11/> |
| httpcore | 1.0.9 | BSD-3-Clause | runtime | <https://pypi.org/project/httpcore/> |
| httpx | 0.28.1 | BSD-3-Clause | runtime | <https://pypi.org/project/httpx/> |
| idna | 3.20 | BSD-3-Clause | runtime | <https://pypi.org/project/idna/> |
| iniconfig | 2.3.1 | MIT | dev | <https://pypi.org/project/iniconfig/> |
| intelhex | 2.3.0 | BSD-3-Clause | runtime | <https://pypi.org/project/intelhex/> |
| jaraco-classes | 3.4.0 | MIT | runtime | <https://pypi.org/project/jaraco-classes/> |
| jaraco-context | 6.1.2 | MIT | runtime | <https://pypi.org/project/jaraco-context/> |
| jaraco-functools | 4.6.0 | MIT | runtime | <https://pypi.org/project/jaraco-functools/> |
| jeepney | 0.9.0 | MIT | runtime | <https://pypi.org/project/jeepney/> |
| keyring | 25.7.0 | MIT | runtime | <https://pypi.org/project/keyring/> |
| more-itertools | 11.2.1 | MIT | runtime | <https://pypi.org/project/more-itertools/> |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | optional | <https://pypi.org/project/numpy/> |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | dev | <https://pypi.org/project/packaging/> |
| playwright | 1.64.0 | Apache-2.0 | dev | <https://pypi.org/project/playwright/> |
| pluggy | 1.7.0 | MIT | dev | <https://pypi.org/project/pluggy/> |
| pycparser | 3.12 | BSD-3-Clause | runtime | <https://pypi.org/project/pycparser/> |
| pydantic | 2.14.4 | MIT | runtime | <https://pypi.org/project/pydantic/> |
| pydantic-core | 2.50.5 | MIT | runtime | <https://pypi.org/project/pydantic-core/> |
| pyee | 14.0.0 | MIT | dev | <https://pypi.org/project/pyee/> |
| pygments | 2.21.0 | BSD-2-Clause | dev | <https://pypi.org/project/pygments/> |
| pyobjc-core | 13.1 | MIT | runtime | <https://pypi.org/project/pyobjc-core/> |
| pyobjc-framework-cocoa | 13.1 | MIT | runtime | <https://pypi.org/project/pyobjc-framework-cocoa/> |
| pyobjc-framework-corebluetooth | 13.1 | MIT | runtime | <https://pypi.org/project/pyobjc-framework-corebluetooth/> |
| pyobjc-framework-libdispatch | 13.1 | MIT | runtime | <https://pypi.org/project/pyobjc-framework-libdispatch/> |
| pyrage | 1.4.0 | MIT | dev | <https://pypi.org/project/pyrage/> |
| pyside6-essentials | 6.12.0 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | optional | <https://pypi.org/project/pyside6-essentials/> |
| pytest | 9.2.0 | MIT | dev | <https://pypi.org/project/pytest/> |
| pywin32-ctypes | 0.2.3 | BSD-3-Clause | runtime | <https://pypi.org/project/pywin32-ctypes/> |
| pyyaml | 6.0.4 | MIT | runtime | <https://pypi.org/project/pyyaml/> |
| Qt 6 (inside the PySide6 wheel) | 6.12.0 | LGPL-3.0-only (chosen from LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only) | optional | <https://www.qt.io/> |
| secretstorage | 3.5.0 | BSD-3-Clause | runtime | <https://pypi.org/project/secretstorage/> |
| securesystemslib | 1.6.0 | MIT | runtime | <https://pypi.org/project/securesystemslib/> |
| shiboken6 | 6.12.0 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | optional | <https://pypi.org/project/shiboken6/> |
| smp | 4.3.0 | Apache-2.0 | runtime | <https://pypi.org/project/smp/> |
| smpclient | 7.5.0 | Apache-2.0 | runtime (the firmware relay over Bluetooth) | <https://pypi.org/project/smpclient/> |
| sounddevice | 0.5.6 | MIT | optional | <https://pypi.org/project/sounddevice/> |
| soundfile | 0.14.0 | BSD-3-Clause (the wheel carries libsndfile LGPL-2.1-or-later, libopus, libvorbis, FLAC and libmpg123) | optional | <https://pypi.org/project/soundfile/> |
| texzel-proto | 1.0.1 | Apache-2.0 | runtime (a vendored copy, `vendor/texzel-proto`) | `vendor/texzel-proto` |
| texzel-updates | 0.2.0 | Apache-2.0 | dev (a vendored copy, `vendor/texzel-updates`, builds the signed test repositories) | `vendor/texzel-updates` |
| tuf (python-tuf) | 7.0.1 | Apache-2.0 OR MIT | runtime | <https://pypi.org/project/tuf/> |
| typing-extensions | 4.16.0 | PSF-2.0 | runtime | <https://pypi.org/project/typing-extensions/> |
| typing-inspection | 0.4.5 | MIT | runtime | <https://pypi.org/project/typing-inspection/> |
| urllib3 | 2.8.0 | MIT | runtime | <https://pypi.org/project/urllib3/> |
| watchdog | 7.1.1 | Apache-2.0 | runtime | <https://pypi.org/project/watchdog/> |
| winrt-runtime | 4.2.1 | MIT | runtime | <https://pypi.org/project/winrt-runtime/> |
| winrt-windows-devices-bluetooth | 4!10.0.28000.2957 | MIT | runtime | <https://pypi.org/project/winrt-windows-devices-bluetooth/> |
| winrt-windows-devices-bluetooth-advertisement | 4!10.0.28000.2957 | MIT | runtime | <https://pypi.org/project/winrt-windows-devices-bluetooth-advertisement/> |
| winrt-windows-devices-bluetooth-genericattributeprofile | 4!10.0.28000.2957 | MIT | runtime | <https://pypi.org/project/winrt-windows-devices-bluetooth-genericattributeprofile/> |
| winrt-windows-devices-enumeration | 4!10.0.28000.2957 | MIT | runtime | <https://pypi.org/project/winrt-windows-devices-enumeration/> |
| winrt-windows-devices-radios | 4!10.0.28000.2957 | MIT | runtime | <https://pypi.org/project/winrt-windows-devices-radios/> |
| winrt-windows-foundation | 4!10.0.28000.2957 | MIT | runtime | <https://pypi.org/project/winrt-windows-foundation/> |
| winrt-windows-foundation-collections | 4!10.0.28000.2957 | MIT | runtime | <https://pypi.org/project/winrt-windows-foundation-collections/> |
| winrt-windows-storage-streams | 4!10.0.28000.2957 | MIT | runtime | <https://pypi.org/project/winrt-windows-storage-streams/> |

## 4. People

* Sajid Ahamed, the owner and the author of Texzel.
* The contributors who signed the CLA (see `CONTRIBUTING.md`).
* Everyone named in `NOTICE`.
