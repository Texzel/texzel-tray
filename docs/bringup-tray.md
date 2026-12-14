# Hardware checks

The unit tests, the Qt window tests and the end to end run use a simulated recorder and a fake radio. This list is what only a real Bluetooth adapter, a real recorder and the other operating systems can show. Use it if you have the hardware and want to help.

## Checked on a real adapter (Linux, BlueZ, no recorder)

`uv run pytest -m bluez` starts the Bluetooth layer on the computer's own adapter, scans for four seconds and stops. It needs no recorder.

## Needs a recorder (Linux)

1. `uv sync --extra gui --extra memo`, then `texzel-tray pair` with the code from Add a computer, then `texzel-tray run`.
2. Wake an Omi DK2 near the computer. In Recorders, choose Pair Recorder. The recorder must appear in the list with its signal, and the Pair button must give a paired row.
3. Read the rank byte from the air. Keep the recorder paired to this computer and a phone. Watch `texzel-tray status` and the Recorders page: "Order" and "(2nd)" must match the order the server shows, and the rank byte in the advertisement (manufacturer data, company 0xFFFF) must change when the server changes the order.
4. Move away until the signal is weaker than -75 dBm for 10 seconds with the phone close. The recorder must go to the phone, this window must say "Held by another relay", and the phone's report must name the new holder. Come back: after 30 seconds the tray may take it back.
5. Record 2 minutes on the recorder. The server must show one recording with its segments in order and no gaps (compare the segment numbers in the recording's log).
6. Stock firmware: a recorder that runs the stock Omi firmware must show "Stock firmware: basic switching only" and be held only while it is the nearest relay. The stock service UUID (`STOCK_SERVICE` in `texzel_tray/protocol.py`) is unverified. Confirm it against a real unit, and change it in one place if it differs.

## Firmware update from the tray (needs a CV1 or a Clip)

The tray relays firmware updates with `smpclient` and the same gate as the phone app (see "Firmware" in [update-tray.md](update-tray.md)). It has only run against a simulated recorder. Check it with a real recorder on a charger at 50 percent or more, after the board checks in `texzel-fw/docs/ota-ble.md`:

1. Make the release key on the server, sign a newer image, and ask for the update while the tray holds the recorder. The Recorders window must show the progress and "Updated to X" after the recorder restarts.
2. The upload must reach the second slot, `image test` with the right hash must start the copy, and a changed hash must give rc 261 with the old image still running. The tray refuses an image that changed after it was signed, so to see rc 261 use the update tool of texzel-fw with the same signed command.
3. The tray must find the recorder's update service after it closes its own connection. If the scan does not find it, the tray stops with "The link to the recorder kept breaking".
4. Walk away during the upload and come back within ten minutes. The upload must go on from the part the recorder already holds (see `texzel-tray firmware status` and the server's log).
5. Repeat on Windows and macOS. WinRT sometimes reports a wrong MTU of 20 bytes, and smpclient waits 2 seconds and reads it again.

## Windows 11 (not tested)

The code is portable (bleak uses WinRT, watchdog uses ReadDirectoryChangesW, Qt gives the notification area icon), but nobody has built or run it on Windows. To check:

1. Install Python 3.12 and run `pip install ".[gui,memo]"` from a checkout.
2. Run the unit tests (`pytest`) and the end to end test (`pytest -m e2e`).
3. Pair, run, and repeat the Linux checks above with a recorder. Also check that watch folder events arrive for a folder on a network share (a rescan finds the file within the interval if events do not).
4. Packaging (an installer, start at login) is not done.

## macOS (not supported)

Same list as Windows. macOS asks for Bluetooth permission the first time (the app that starts the tray, for example Terminal, needs it in System Settings, Privacy and Security, Bluetooth). CoreBluetooth gives a random UUID for a recorder instead of an address, which is what the `addresses` map in the settings file is for. The menu bar icon replaces the tray icon. Packaging and start at login are not done.

## Linux desktop details

* `packaging/texzel-tray.desktop` starts the tray at login (copy it to `~/.config/autostart/`).
* `packaging/texzel-tray-pair.desktop` makes `texzel://pair` links open the pairing (copy it to `~/.local/share/applications/`, then run `xdg-mime default texzel-tray-pair.desktop x-scheme-handler/texzel`).
* KDE Plasma on Wayland shows the icon through StatusNotifierItem. GNOME needs the AppIndicator extension. Without a tray the window opens instead.
* Bind `texzel-tray memo` to a key in the desktop's shortcut settings for the Instruction hotkey (Wayland gives an app no global shortcut).
