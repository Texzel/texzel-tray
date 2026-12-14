# Development

## Run from a clone

```
uv sync --extra gui --extra memo
uv run texzel-tray run
```

The settings live in one file in the settings folder of your system (`~/.config/texzel-tray` on Linux), readable by you only. `TEXZEL_TRAY_HOME` or `--home` moves it. To try the tray against a server on the same computer, `TEXZEL_ALLOW_LOOPBACK_HTTP=1` allows `http://` to `127.0.0.1` and `localhost`. Nothing else may use `http://`.

## Tests

```
uv run pytest                 # unit tests (fake clock, simulated recorder, fake server) and the Qt windows on the offscreen platform
uv run pytest -m e2e          # the tray against a throwaway Texzel server (the capture test needs a server checkout with the capture routes)
uv run pytest -m bluez        # a real or virtual BlueZ controller (see bringup-tray.md)
```

[bringup-tray.md](bringup-tray.md) lists what only a real adapter, a recorder and another operating system can show.

## Layout

| Path | What it is |
| --- | --- |
| `texzel_tray/engine.py` | The relay rules: which computer holds which recorder, and how recordings are carried. |
| `texzel_tray/ble.py`, `ble_bleak.py` | The Bluetooth seam and its radio over bleak. |
| `texzel_tray/watch.py` | Watch folders. |
| `texzel_tray/uploader.py`, `api.py`, `oggopus.py` | The upload to the server, the server's wire format and the Ogg writer. |
| `texzel_tray/memo.py` | The memo recorder. |
| `texzel_tray/capture/` | The tray as a capture source for meetings ([capture-tray.md](capture-tray.md)). The Windows part is not tested on Windows. |
| `texzel_tray/update.py`, `tufclient.py`, `versions.py`, `healthcheck.py` | The update check against the signed list, the verified install and the rollback ([update-tray.md](update-tray.md)). |
| `texzel_tray/firmware_gate.py`, `firmware_target.py`, `firmware.py` | The firmware relay: the checks before an image goes to a recorder, and the upload over Bluetooth with `smpclient`. It has not run on a board yet. |
| `texzel_tray/service.py`, `cli.py` | The whole tray with no window, and its commands. |
| `texzel_tray/gui/` | The tray icon and the four windows. |
| `texzel_tray/testing/` | A fake Bluetooth layer over the simulated recorder. |
| `design/tray/` | The mock of the windows, drawn first, and the script that renders it. |

## The windows

The windows follow the mock in `design/tray/index.html.in`. Edit that file, then run `python3 tools/gen_brand.py` to make `index.html` from it and from `texzel_tray/brand.json`. `uv run python design/tray/shoot.py <folder> [scale]` renders each screen in the dark and the light tone (it needs Playwright, a dev dependency). The tones, the type and the line icons are in `texzel_tray/gui/theme.py`.

A page lists the pieces that it wants, and `Flow.sync` in `texzel_tray/gui/pages.py` keeps the widgets that are still wanted. A refresh changes only the text that changed. It does not build the page again, so the scroll position, the keyboard focus and a half typed text stay.

## The product name

One file holds the name: `texzel_tray/brand.json` (name, short name, slug, domain, a neutral mark and the colour tokens of the windows). `texzel_tray/brand.py` reads it: `brand.get().name`, `.tray_name`, `.command`, `.link_scheme`, `.example_host` and `.env_name("TRAY_HOME")`. The file ships inside the wheel, and the variable `TRAY_BRAND_FILE` selects another file for a test.

The windows, the menu, the command line, the update messages and the error texts take the name from there, so no user facing string writes it by hand. `python3 tools/gen_brand.py` writes `design/tray/index.html` and the two `.desktop` files in `packaging/` from their `.in` templates. Do not edit the made files. A test fails when one is stale.

`tests/test_brand.py` checks that the made files are fresh, that no user facing string writes the name (the exceptions and their reasons are in `tests/brand_allowlist.txt`), and that with the test brand Zorbix every window, the menu, the command line, the `.desktop` files and the mock show Zorbix and not Texzel.

## Vendored packages

`vendor/` holds copies of two packages that are not on PyPI yet. `tools/vendor_check.py` checks that each copy is exact. Do not edit them here.
