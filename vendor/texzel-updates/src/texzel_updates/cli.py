"""Command line: `texzel-release <command>`. Run `texzel-release <command> --help` for the options of each one."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from tuf.api.exceptions import RepositoryError

from texzel_updates import __version__
from texzel_updates.config import Settings
from texzel_updates.custom import InvalidTarget, TargetSpec, parse_requires
from texzel_updates.minisign import MinisignKey, MinisignKeyError, load_secret
from texzel_updates.repo import EXTENSIONS_EXPIRY_DAYS, ReleaseError, Repository, RootState, utc_now
from texzel_updates.vault import AgeVault, KEY_SUFFIX, KeyVault, VaultError, passphrase_from, read_public
from texzel_updates.verify import verify_repo


def _common() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="TOML settings file (or set TEXZEL_UPDATES_CONFIG)")
    common.add_argument("--repo", help="the output folder of the repository (default: ./repo)")
    common.add_argument("--passphrase-file", help="read the key passphrase from this file (a systemd credential)")
    common.add_argument("--now", help="sign as if it were this UTC time, like 2026-12-01T00:00:00 (tests and time travel only)")
    return common


def _spec_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("file", type=Path, help="the release file")
    parser.add_argument("--part", required=True, choices=["fw", "app", "tray", "server", "ms", "lib"])
    parser.add_argument("--version", required=True)
    parser.add_argument("--channel", required=True, choices=["stable", "beta", "dev"])
    parser.add_argument("--commit", required=True, help="git commit of the release tag")
    parser.add_argument("--board", help="board for a fw target, for example cv1")
    parser.add_argument("--name", help="library name for a lib target, for example proto")
    parser.add_argument("--released", default=date.today().isoformat(), help="release date, default today")
    parser.add_argument("--security", action="store_true", help="the release fixes a security fault (needs --floor)")
    parser.add_argument("--floor", help="lowest version a recorder may keep after a security release")
    parser.add_argument("--requires", action="append", default=[], metavar="KEY=VALUE", help="proto=1, server_api=>=1.2, relay_app=>=0.3.0 (repeat)")
    parser.add_argument("--notes", help="address of the release notes")


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    parser = argparse.ArgumentParser(prog="texzel-release", description="Build and sign the Texzel update repository (TUF).")
    parser.add_argument("--version", action="version", version=f"texzel-release {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("keygen", parents=[common], help="make an Ed25519 key, stored as an age encrypted file plus a .pub.json")
    p.add_argument("names", nargs="+", type=Path, help=f"key file paths, ending in {KEY_SUFFIX}")

    p = sub.add_parser("init", parents=[common], help="create a new repository: root (threshold), targets, snapshot, timestamp")
    p.add_argument("--root-pub", action="append", required=True, type=Path, help="public key of a root key (repeat, 3 expected)")
    p.add_argument("--root-threshold", type=int, default=2)
    p.add_argument("--targets-pub", action="append", required=True, type=Path, help="public key of a targets key (repeat for a spare)")
    p.add_argument("--online-pub", required=True, type=Path, help="public key of the online snapshot and timestamp key")
    p.add_argument("--key", action="append", default=[], type=Path, help="private key file to sign with (repeat)")

    p = sub.add_parser("stage", parents=[common], help="copy a release file into targets/ under its hash name, ready to upload")
    _spec_options(p)

    p = sub.add_parser("add", parents=[common], help="list a release in targets.json, after checking that its file downloads")
    _spec_options(p)
    p.add_argument("--target-base-url", help="where targets/ is served; the file is fetched from here")
    p.add_argument("--check-url", help="check this exact address instead")
    p.add_argument("--key", action="append", default=[], type=Path, help="targets key file")

    p = sub.add_parser("delegate-extensions", parents=[common], help="set the Texzel extension keys of the extensions-verified role in targets.json")
    p.add_argument("--add", action="append", default=[], type=Path, metavar="PUB", help="minisign public key file to list (repeat; 2 keys at most in all)")
    p.add_argument("--remove", action="append", default=[], metavar="KEYID", help="minisign key id (16 hex characters) to take out (repeat)")
    p.add_argument("--replace", action="store_true", help="list only the --add keys and drop the others")
    p.add_argument("--key", action="append", required=True, type=Path, help="targets key file")

    p = sub.add_parser("revoke-list", parents=[common], help="publish the revocation list as ext/revoked.yaml, signed into the extensions-verified role")
    p.add_argument("--file", required=True, type=Path, help="revoked.yaml (made with texzel-ext index.new_revoked, days=None, or by hand)")
    p.add_argument("--key", required=True, type=Path, help="the Texzel extension key: the minisign secret key file, or an age encrypted TUF key (ends in .key.age)")
    p.add_argument("--role-days", type=int, default=EXTENSIONS_EXPIRY_DAYS, help=f"how long the role metadata is valid (default {EXTENSIONS_EXPIRY_DAYS}); snapshot and timestamp give the freshness")

    p = sub.add_parser("sign", parents=[common], help="add signatures to a root that waits in pending/")
    p.add_argument("--key", action="append", required=True, type=Path)

    p = sub.add_parser("renew", parents=[common], help="sign root or targets again with a new version and expiry")
    p.add_argument("--role", required=True, choices=["root", "targets"])
    p.add_argument("--key", action="append", required=True, type=Path)

    p = sub.add_parser("rotate", parents=[common], help="change a key of a role in a new root")
    p.add_argument("--role", required=True, choices=["root", "targets", "snapshot", "timestamp"])
    p.add_argument("--add", type=Path, help="public key to add")
    p.add_argument("--remove", help="key id to remove")
    p.add_argument("--key", action="append", required=True, type=Path)

    p = sub.add_parser("refresh", parents=[common], help="sign snapshot and timestamp again with the online key")
    p.add_argument("--key", required=True, type=Path, help="online key file")

    p = sub.add_parser("bundle", parents=[common], help="pack the repository into one tar for a machine with no network")
    p.add_argument("out", type=Path)

    p = sub.add_parser("verify", parents=[common], help="check the repository like a client does")
    p.add_argument("--url", help="check this web address instead of the folder")
    p.add_argument("--root", type=Path, help="trusted root file (default: metadata/1.root.json of the folder)")

    p = sub.add_parser("status", parents=[common], help="show versions, expiry and the listed releases")
    p.add_argument("--json", action="store_true")
    return parser


def _now(text: str | None) -> datetime:
    if not text:
        return utc_now()
    parsed = datetime.fromisoformat(text)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _spec(args: argparse.Namespace) -> TargetSpec:
    spec = TargetSpec(
        part=args.part,
        version=args.version,
        channel=args.channel,
        commit=args.commit,
        released=args.released,
        board=args.board,
        name=args.name,
        security=args.security,
        floor=args.floor,
        requires=parse_requires(args.requires),
        notes=args.notes,
    )
    spec.validate()
    return spec


def _root_report(state: RootState) -> str:
    if state.published:
        return f"root version {state.version} is signed by enough keys and is live."
    return f"root version {state.version} has {state.have} of {state.need} signatures and waits in pending/root.json. Run sign with another root key."


def run(args: argparse.Namespace, settings: Settings, vault: KeyVault, now: datetime, env: Mapping[str, str] | None = None) -> int:
    repo = Repository(settings.repo, settings.expiry)
    cmd = args.command

    if cmd == "keygen":
        for name in args.names:
            path = name if name.name.endswith(KEY_SUFFIX) else name.with_name(name.name + KEY_SUFFIX)
            key = vault.create(path)
            print(f"{path}  key id {key.keyid}")
        return 0

    if cmd == "init":
        signers = [vault.load_signer(p) for p in args.key]
        state = repo.init(
            root_keys=[read_public(p) for p in args.root_pub],
            root_threshold=args.root_threshold,
            targets_keys=[read_public(p) for p in args.targets_pub],
            online_key=read_public(args.online_pub),
            signers=signers,
            now=now,
        )
        print(f"created {settings.repo}: targets, snapshot and timestamp are signed.")
        print(_root_report(state))
        return 0

    if cmd == "stage":
        print(repo.stage(_spec(args), args.file))
        return 0

    if cmd == "add":
        base = args.target_base_url or settings.target_base_url
        spec = _spec(args)
        url = repo.add_target(spec, args.file, target_base_url=base, signers=[vault.load_signer(p) for p in args.key], now=now, check_url=args.check_url)
        print(f"checked {url}: it downloads and matches. Release added to targets.json. Run refresh next.")
        return 0

    if cmd == "delegate-extensions":
        before = repo.load("targets").signed.version
        version = repo.delegate_extensions(
            add=[MinisignKey.read(p) for p in args.add],
            remove=args.remove,
            replace=args.replace,
            signers=[vault.load_signer(p) for p in args.key],
            now=now,
        )
        if version == before:
            print(f"the extension keys are already as asked. targets.json stays at version {version}.")
        else:
            print(f"targets.json is now version {version}. Run refresh next.")
        return 0

    if cmd == "revoke-list":
        if args.key.name.endswith(KEY_SUFFIX):
            signer = vault.load_signer(args.key)
        else:
            ask = passphrase_from(settings.passphrase_file, dict(os.environ if env is None else env), getpass.getpass)
            signer = load_secret(args.key, ask(args.key))[1]
        text = args.file.read_text(encoding="utf-8")
        list_version, role_version = repo.publish_revoked(text, signers=[signer], now=now, expires_days=args.role_days)
        print(f"ext/revoked.yaml (list version {list_version}) is signed into extensions-verified version {role_version}. Run refresh next.")
        return 0

    if cmd == "sign":
        print(_root_report(repo.sign([vault.load_signer(p) for p in args.key])))
        return 0

    if cmd == "renew":
        signers = [vault.load_signer(p) for p in args.key]
        if args.role == "root":
            print(_root_report(repo.renew_root(signers, now)))
        else:
            print(f"targets.json is now version {repo.renew_targets(signers, now)}. Run refresh next.")
        return 0

    if cmd == "rotate":
        added = read_public(args.add) if args.add else None
        print(_root_report(repo.rotate(args.role, [vault.load_signer(p) for p in args.key], now, add=added, remove=args.remove)))
        if args.role != "root":
            print(f"Sign {args.role} again with the new key (renew --role targets, or refresh for snapshot and timestamp).")
        return 0

    if cmd == "refresh":
        snap, stamp = repo.refresh([vault.load_signer(args.key)], now)
        print(f"snapshot version {snap} and timestamp version {stamp} signed.")
        for warning in repo.warnings:
            print(f"warning: {warning}", file=sys.stderr)
        return 0

    if cmd == "bundle":
        names = repo.bundle(args.out)
        print(f"wrote {args.out} with {len(names)} files.")
        return 0

    if cmd == "verify":
        root = args.root or (repo.metadata_dir / "1.root.json")
        checked = verify_repo(args.url or settings.repo, root=root)
        print(f"verified: root version {checked.root_version}, {len(checked.targets)} targets download and match.")
        return 0

    if cmd == "status":
        info = repo.status(now)
        if args.json:
            print(json.dumps(info, indent=2))
            return 0
        for role, row in info["roles"].items():
            flag = "EXPIRED" if row["expired"] else f"{row['days_left']} days left"
            print(f"{role:10} version {row['version']:<4} expires {row['expires']}  {flag}")
        if "pending_root" in info:
            row = info["pending_root"]
            print(f"pending root version {row['version']}: {row['signatures']} of {row['needed']} signatures")
        for path, body in info["targets"].items():
            print(f"  {path}  {body.get('version')} ({body.get('channel')})")
        if "revoked_list" in info:
            print(f"revocation list: version {info['revoked_list']['version']}")
        if "extension_keys" in info:
            print(f"extension keys: {', '.join(info['extension_keys'])}")
        return 0

    raise AssertionError(cmd)


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    vault: KeyVault | None = None,
) -> int:
    env = os.environ if env is None else env
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.load(
            args.config,
            env,
            repo=args.repo,
            passphrase_file=args.passphrase_file,
            target_base_url=getattr(args, "target_base_url", None),
        )
        if vault is None:
            vault = AgeVault(passphrase_from(settings.passphrase_file, dict(env), getpass.getpass))
        return run(args, settings, vault, _now(args.now), env)
    except (ReleaseError, InvalidTarget, VaultError, MinisignKeyError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except RepositoryError as exc:
        print(f"error: the repository does not verify: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
