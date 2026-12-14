"""`texzel-tray`: run the tray (with its windows, or headless), pair it, and reach the running tray (`memo`, `scan`, `status`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys

from . import brand, pairing
from .api import NetworkFailure, ServerApi
from .ble_bleak import BleakLayer
from .machine import APP_VERSION
from .service import Service, send_control
from .store import Store


def _service(store: Store, capture: bool | None = None) -> Service:
    return Service(store, BleakLayer(), auto_check_updates=True, capture=capture)


def run_headless(store: Store, capture: bool | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    service = _service(store, capture)

    async def main() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, service.stop)
            except NotImplementedError:  # Windows
                pass
        await service.run()

    asyncio.run(main())
    return 0


def trust_release_key(store: Store, yes: bool, ask=input) -> int:
    """Pin the server's release key (the key that signs firmware for this owner). Shows the fingerprint first, so the owner can compare it with the server's page."""
    from . import firmware, firmware_gate

    if not store.is_paired:
        print("This computer is not paired.", file=sys.stderr)
        return 1

    async def fetch() -> dict[str, str]:
        api = ServerApi(store.server, store.token, pins=store.pins)
        try:
            return await firmware.fetch_release_keys(api)
        finally:
            await api.aclose()

    try:
        found = asyncio.run(fetch())
    except NetworkFailure as e:
        print(f"The server did not answer ({e.reason}).", file=sys.stderr)
        return 1
    if not found:
        print("The server has no release key yet. Make one on the server first.", file=sys.stderr)
        return 1
    for pem in found.values():
        print(f"Release key {firmware_gate.fingerprint(pem)}")
    if store.release_pins == found:
        print("This computer trusts this key already.")
        return 0
    if not yes and ask("Trust this key for firmware updates? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing changed.")
        return 1
    store.release_pins = found
    store.save()
    print("This computer now trusts this release key.")
    return 0


def main(argv: list[str] | None = None) -> int:
    b = brand.get()
    ap = argparse.ArgumentParser(prog=b.command, description=f"{b.tray_name}. It carries recordings from your wearables to your server and imports audio from watched folders.")
    ap.add_argument("--home", help=f"the folder for settings (the default is the settings folder of your system, or {b.env_name('TRAY_HOME')})")
    ap.add_argument("--version", action="version", version=f"{b.command} {APP_VERSION}")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="run the tray (the default)")
    r.add_argument("--headless", action="store_true", help="no windows and no icon")
    r.add_argument("--capture", action="store_true", help="let the server ask this computer to record meetings, for this run (see `capture on` to keep it)")
    cp = sub.add_parser("capture", help="let the server ask this computer to record meetings (the microphone and the computer sound)")
    cp.add_argument("mode", nargs="?", choices=("on", "off", "status"), default="status")
    p = sub.add_parser("pair", help=f"pair with a server. Give a {b.link_scheme}://pair link, or an address and a code")
    p.add_argument("address")
    p.add_argument("code", nargs="?", default="")
    p.add_argument("--name", default="")
    sub.add_parser("unpair", help="forget the server and the sign in of this computer")
    sub.add_parser("memo", help="start or stop a memo on the running tray (you can bind this to a key)")
    sub.add_parser("scan", help="scan the watch folders now, on the running tray")
    sub.add_parser("status", help="show what the running tray is doing")
    u = sub.add_parser("update", help="look for a new version, install it after checks, or go back to the last one",
                       description="Exit codes: 0 done or nothing to do, 1 refused or failed (the old version is kept), 2 not confirmed, "
                                   "3 the new version did not start and the old one is back, 4 no check was made, 10 an update is ready (with --check).")
    u.add_argument("--check", action="store_true", help="only look for a new version. Install nothing.")
    u.add_argument("--yes", action="store_true", help="install without asking")
    u.add_argument("--rollback", action="store_true", help="go back to the previous version")
    u.add_argument("--mirror", action="append", metavar="URL", help="use this update server for this run (repeat it for more, in order). An empty value turns the check off. Default: the settings")
    u.add_argument("--channel", choices=("stable", "beta"), help="the channel for this run (default: the setting)")
    u.add_argument("--json", action="store_true", help="print the result as JSON")
    fw = sub.add_parser("firmware", help="firmware updates of your recorders over Bluetooth (the server decides what to install, this computer carries it out)")
    fws = fw.add_subparsers(dest="firmware_cmd", required=True)
    fws.add_parser("status", help="show the updates that run or ended on the running tray")
    ft = fws.add_parser("trust", help="trust the release key that the server shows now. A tray that trusts one key refuses firmware signed with another until you do this.")
    ft.add_argument("--yes", action="store_true", help="trust it without asking")
    c = sub.add_parser("check", help="test that the tray starts, without running it. Exit code 0 means all is well.")
    c.add_argument("--expect-version", default="", help="fail if this install is not this version")
    f = sub.add_parser("folder", help="watch folders")
    fs = f.add_subparsers(dest="folder_cmd", required=True)
    fa = fs.add_parser("add", help="watch a folder")
    fa.add_argument("path")
    fa.add_argument("--move", action="store_true", help="move each file to imported/ after the server confirms it")
    fs.add_parser("list", help="list the watched folders")
    fr = fs.add_parser("remove", help="stop watching a folder")
    fr.add_argument("id")
    args = ap.parse_args(argv)
    store = Store(args.home)

    if args.cmd in (None, "run"):
        capture = True if getattr(args, "capture", False) else None
        if getattr(args, "headless", False):
            return run_headless(store, capture)
        try:
            from .gui.app import run_gui
        except ImportError:
            print(f"The windows need the gui extra. Install it with: pip install '{b.command}[gui]'. The tray runs without windows.", file=sys.stderr)
            return run_headless(store, capture)
        return run_gui(store, _service(store, capture))
    if args.cmd == "capture":
        if args.mode in ("on", "off"):
            store.capture = args.mode == "on"
            store.save()
            print(f"Meeting capture is {args.mode}. A running tray reads this when it starts again." + (" The server can now ask this computer to record." if store.capture else ""))
        else:
            print(f"Meeting capture is {'on' if store.capture else 'off'}.")
            try:
                print(json.dumps(send_control(store.home, "status").get("capture"), indent=1))
            except (OSError, ValueError):
                print("The tray is not running.")
        return 0
    if args.cmd == "pair":
        offer = pairing.PairingOffer.parse(args.address, args.code)
        if offer is None:
            print("That is not a pairing link. Give a pairing link, or the server address and the 8 character code.", file=sys.stderr)
            return 2
        result = asyncio.run(pairing.pair(store, offer, args.name))
        print(f"Paired with {result.server} as {result.name} ({result.relay_id})." if result.ok else result.error)
        return 0 if result.ok else 1
    if args.cmd == "unpair":
        store.unpair()
        print("This computer is no longer paired.")
        return 0
    if args.cmd == "update":
        from . import update

        mirrors = store.update_mirror_order() if args.mirror is None else [m for m in args.mirror if m]
        return update.cli_update(store.home, mirrors, args.check, args.yes, args.rollback, args.json, channel=args.channel or store.update_channel)
    if args.cmd == "firmware":
        if args.firmware_cmd == "status":
            try:
                print(json.dumps(send_control(store.home, "status").get("firmware", {}), indent=1))
            except (OSError, ValueError):
                print(f"The tray is not running. Start it with `{b.command} run`.", file=sys.stderr)
                return 1
            return 0
        return trust_release_key(store, args.yes)
    if args.cmd == "check":
        from . import healthcheck

        found = healthcheck.problems(store.home, args.expect_version)
        for line in found:
            print(line, file=sys.stderr)
        if not found:
            print(f"{b.command} {APP_VERSION} starts.")
        return 1 if found else 0
    if args.cmd in ("memo", "scan", "status"):
        try:
            print(json.dumps(send_control(store.home, args.cmd), indent=1))
        except (OSError, ValueError):
            print(f"The tray is not running. Start it with `{b.command} run`.", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "folder":
        from .watch import FolderRefused, Watcher

        w = Watcher(store, lambda: None)
        if args.folder_cmd == "add":
            try:
                folder = w.add_folder(args.path, move=args.move)
            except FolderRefused as e:
                print(e, file=sys.stderr)
                return 1
            print(f"Watching {folder.path} ({folder.id}). A running tray finds it at its next scan. You can also restart the tray, or add the folder in the Watch Folders window.")
        elif args.folder_cmd == "list":
            for folder in w.folders:
                print(f"{folder.id}  {folder.path}  {'paused' if folder.paused else 'watching'}{'  moves originals' if folder.move else ''}")
        else:
            w.remove_folder(args.id)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
