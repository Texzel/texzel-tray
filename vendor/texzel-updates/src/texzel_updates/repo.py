"""The release repository: a folder of static files in TUF format that any web server or file mirror can serve.

Layout of the folder (the "output folder"):

    metadata/N.root.json, N.targets.json, N.snapshot.json, timestamp.json   (consistent snapshots)
    targets/<dir>/<sha256>.<file name>                                       (released files, named by hash)
    pending/root.json                                                        (a root waiting for more signatures)

Every method takes the time as `now`, so tests move the clock instead of waiting.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import shutil
import tarfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable

from securesystemslib.signer import Key, Signer
from tuf.api.exceptions import DownloadError, ExpiredMetadataError, RepositoryError
from tuf.api.metadata import DelegatedRole, Delegations, MetaFile, Metadata, Role, Root, Snapshot, TargetFile, Targets, Timestamp

from texzel_updates.config import Expiry
from texzel_updates.custom import TargetSpec
from texzel_updates import revoked as revokedlist
from texzel_updates.minisign import MinisignKey

KEEP_SNAPSHOTS = 8
ONLINE_ROLES = ("snapshot", "timestamp")
EXTENSIONS_ROLE = "extensions-verified"  # the delegated role that holds the Texzel extension keys
EXTENSIONS_PATHS = ["ext/*"]
REVOKED_TARGET = "ext/revoked.yaml"  # the official revocation list, a target of the extensions-verified role
EXTENSIONS_EXPIRY_DAYS = 730  # the role metadata is signed by an offline key, so it lives long: freshness comes from snapshot and timestamp
WARN_DAYS = 60
MAX_EXTENSION_KEYS = 2  # one key, or two while a key is rotated


class ReleaseError(Exception):
    """The command cannot be done. The message says why and what to do."""


class NotLive(ReleaseError):
    """A target file does not download from the place it will be served from."""


@dataclass
class RootState:
    published: bool
    version: int
    have: int
    need: int

    @property
    def missing(self) -> int:
        return max(0, self.need - self.have)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _sign_with(md: Metadata, signers: Iterable[Signer], keyids: Iterable[str], *, append: bool = False) -> int:
    """Sign `md` with every signer whose key belongs to `keyids`. Returns how many signed."""
    allowed = set(keyids)
    if not append:
        md.signatures.clear()
    done = 0
    for signer in signers:
        if signer.public_key.keyid in allowed:
            md.sign(signer, append=True)
            done += 1
    return done


class Repository:
    def __init__(self, path: str | Path, expiry: Expiry | None = None):
        self.path = Path(path)
        self.expiry = expiry or Expiry()
        self.metadata_dir = self.path / "metadata"
        self.targets_dir = self.path / "targets"
        self.pending_dir = self.path / "pending"
        self.warnings: list[str] = []

    # ---- files -------------------------------------------------------------------------------------------------

    def versions(self, role: str) -> list[int]:
        found = []
        for item in self.metadata_dir.glob(f"*.{role}.json") if self.metadata_dir.is_dir() else []:
            head = item.name.split(".", 1)[0]
            if head.isdigit():
                found.append(int(head))
        return sorted(found)

    def load(self, role: str, version: int | None = None) -> Metadata:
        if role == "timestamp":
            path = self.metadata_dir / "timestamp.json"
        else:
            if version is None:
                known = self.versions(role)
                if not known:
                    raise ReleaseError(f"no {role}.json in {self.metadata_dir}. Run init first.")
                version = known[-1]
            path = self.metadata_dir / f"{version}.{role}.json"
        try:
            return Metadata.from_file(str(path))
        except OSError as exc:
            raise ReleaseError(f"cannot read {path}: {exc}") from exc

    def _write(self, role: str, md: Metadata) -> None:
        self.metadata_dir.mkdir(parents=True, exist_ok=True)
        name = "timestamp.json" if role == "timestamp" else f"{md.signed.version}.{role}.json"
        md.to_file(str(self.metadata_dir / name))

    def _need_root(self) -> Metadata:
        return self.load("root")

    # ---- root --------------------------------------------------------------------------------------------------

    def _root_state(self, md: Metadata, previous: Metadata | None) -> RootState:
        result = md.signed.get_root_verification_result(previous.signed if previous else None, md.signed_bytes, md.signatures)
        weakest = min((result.first, result.second), key=lambda r: len(r.signed))
        return RootState(result.verified, md.signed.version, len(weakest.signed), weakest.threshold)

    def _publish_root(self, md: Metadata, previous: Metadata | None) -> RootState:
        """Root goes live only with enough signatures from its own keys and the keys of the root before it."""
        state = self._root_state(md, previous)
        pending = self.pending_dir / "root.json"
        if state.published:
            self._write("root", md)
            pending.unlink(missing_ok=True)
            if self.pending_dir.is_dir() and not any(self.pending_dir.iterdir()):
                self.pending_dir.rmdir()
        else:
            self.pending_dir.mkdir(parents=True, exist_ok=True)
            md.to_file(str(pending))
        return state

    def init(
        self,
        *,
        root_keys: list[Key],
        root_threshold: int,
        targets_keys: list[Key],
        online_key: Key,
        signers: list[Signer],
        now: datetime,
    ) -> RootState:
        if self.versions("root") or (self.pending_dir / "root.json").exists():
            raise ReleaseError(f"{self.path} already holds a repository. Use renew or rotate to change it.")
        if not 1 <= root_threshold <= len(root_keys):
            raise ReleaseError(f"root threshold {root_threshold} does not fit {len(root_keys)} root keys")
        if len({k.keyid for k in root_keys}) != len(root_keys):
            raise ReleaseError("the same root key is listed twice")
        if not targets_keys:
            raise ReleaseError("at least one targets key is needed")

        root = Root(expires=now + timedelta(days=self.expiry.root))
        root.roles["root"] = Role([k.keyid for k in root_keys], root_threshold)
        root.roles["targets"] = Role([k.keyid for k in targets_keys], 1)
        for name in ONLINE_ROLES:
            root.roles[name] = Role([online_key.keyid], 1)
        for key in [*root_keys, *targets_keys, online_key]:
            root.keys[key.keyid] = key
        root_md = Metadata(root)
        _sign_with(root_md, signers, root.roles["root"].keyids)

        targets_md = Metadata(Targets(expires=now + timedelta(days=self.expiry.targets)))
        snapshot_md = Metadata(Snapshot(expires=now + timedelta(days=self.expiry.snapshot), meta={"targets.json": MetaFile(version=1)}))
        timestamp_md = Metadata(Timestamp(expires=now + timedelta(days=self.expiry.timestamp), snapshot_meta=MetaFile(version=1)))
        for role, md in (("targets", targets_md), ("snapshot", snapshot_md), ("timestamp", timestamp_md)):
            if not _sign_with(md, signers, root.roles[role].keyids):
                raise ReleaseError(f"no signer was given for the {role} key. Pass its key file.")
            self._write(role, md)
        state = self._publish_root(root_md, None)
        return state

    def sign(self, signers: list[Signer]) -> RootState:
        """Add signatures to the root that waits in pending/. It goes live once both thresholds are met."""
        pending = self.pending_dir / "root.json"
        if not pending.exists():
            raise ReleaseError("no root is waiting for signatures")
        md = Metadata.from_file(str(pending))
        previous = self._previous_root(md.signed.version)
        trusted = set(md.signed.roles["root"].keyids)
        if previous:
            trusted |= set(previous.signed.roles["root"].keyids)
        stranger = [s.public_key.keyid for s in signers if s.public_key.keyid not in trusted]
        if stranger:
            raise ReleaseError(f"key {stranger[0][:12]} is not a root key of this repository")
        _sign_with(md, signers, trusted, append=True)
        return self._publish_root(md, previous)

    def _previous_root(self, version: int) -> Metadata | None:
        return self.load("root", version - 1) if version > 1 else None

    def _next_root(self, mutate: Callable[[Root], None], signers: list[Signer], now: datetime) -> RootState:
        if (self.pending_dir / "root.json").exists():
            raise ReleaseError("a root is already waiting for signatures. Run sign, or delete pending/root.json.")
        previous = self._need_root()
        md = Metadata[Root].from_dict(copy.deepcopy(previous.to_dict()))
        md.signatures.clear()
        md.signed.version = previous.signed.version + 1
        md.signed.expires = now + timedelta(days=self.expiry.root)
        mutate(md.signed)
        for name, role in md.signed.roles.items():
            if len(role.keyids) < role.threshold:
                raise ReleaseError(f"role {name} would have {len(role.keyids)} keys for a threshold of {role.threshold}")
        trusted = set(md.signed.roles["root"].keyids) | set(previous.signed.roles["root"].keyids)
        _sign_with(md, signers, trusted)
        return self._publish_root(md, previous)

    def renew_root(self, signers: list[Signer], now: datetime) -> RootState:
        return self._next_root(lambda root: None, signers, now)

    def rotate(self, role: str, signers: list[Signer], now: datetime, *, add: Key | None = None, remove: str | None = None) -> RootState:
        """Change a key of `role` in a new root. The old key stops being trusted once clients take the new root."""
        if not add and not remove:
            raise ReleaseError("give a key to add, a key id to remove, or both")

        def mutate(root: Root) -> None:
            if role not in root.roles:
                raise ReleaseError(f"{role} is not a role")
            if add:
                root.add_key(add, role)
            if remove:
                try:
                    root.revoke_key(remove, role)
                except ValueError as exc:
                    raise ReleaseError(str(exc)) from exc
                if not any(remove in r.keyids for r in root.roles.values()):
                    root.keys.pop(remove, None)

        return self._next_root(mutate, signers, now)

    # ---- targets -----------------------------------------------------------------------------------------------

    @staticmethod
    def target_path(spec: TargetSpec, local_file: Path) -> str:
        spec.validate()
        path = f"{spec.directory}/{Path(local_file).name}"
        spec.check_path(path)
        return path

    @staticmethod
    def hashed_path(info: TargetFile) -> str:
        folder, _, name = info.path.rpartition("/")
        return f"{folder}/{info.hashes['sha256']}.{name}"

    def stage(self, spec: TargetSpec, local_file: Path) -> Path:
        """Copy a release file into targets/ under its hash name. Upload that folder, then run add."""
        path = self.target_path(spec, local_file)
        info = TargetFile.from_file(path, str(local_file))
        destination = self.targets_dir / self.hashed_path(info)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local_file, destination)
        return destination

    def add_target(
        self,
        spec: TargetSpec,
        local_file: Path,
        *,
        target_base_url: str | None,
        signers: list[Signer],
        now: datetime,
        check_url: str | None = None,
    ) -> str:
        """Add a release to targets.json. Refused unless the file already downloads from its public address."""
        path = self.target_path(spec, local_file)
        info = TargetFile.from_file(path, str(local_file))
        info.unrecognized_fields["custom"] = spec.to_custom()
        if not check_url:
            if not target_base_url:
                raise ReleaseError("set target_base_url (or pass --check-url): the file must be live before it is listed")
            check_url = f"{target_base_url.rstrip('/')}/{self.hashed_path(info)}"
        self._check_live(check_url, info)

        def mutate(targets: Targets) -> bool:
            for other_path, other in targets.targets.items():
                same_release = _release_key(other.custom) == _release_key(info.custom)
                if other_path == path and other == info:
                    return False  # the same release again: nothing to do
                if other_path == path or same_release:
                    raise ReleaseError(f"{other_path} is already released with other content or fields. Releases never change: publish a new version.")
            targets.targets[path] = info
            return True

        self._update_targets(mutate, signers, now)
        return check_url

    def renew_targets(self, signers: list[Signer], now: datetime) -> int:
        return self._update_targets(lambda targets: True, signers, now)

    def delegate_extensions(
        self,
        *,
        add: list[MinisignKey],
        remove: list[str],
        replace: bool,
        signers: list[Signer],
        now: datetime,
    ) -> int:
        """Change the keys of the `extensions-verified` delegation and sign targets.json again. Returns the targets version.

        The role keeps the keys it has, plus `add`, minus the minisign ids in `remove`. With `replace` it keeps only `add`.
        The result must be 1 or 2 keys: two while a key is rotated. A change that leaves the role as it is writes nothing."""
        if not add and not remove:
            raise ReleaseError("give a key to add (--add), a minisign key id to remove (--remove), or both")
        if replace and (remove or not add):
            raise ReleaseError("--replace takes the keys to keep from --add, and no --remove")

        def mutate(targets: Targets) -> bool:
            delegations = targets.delegations
            if delegations is not None and delegations.succinct_roles is not None:
                raise ReleaseError("targets.json uses succinct delegation, which this command does not edit")
            old_role = delegations.roles.get(EXTENSIONS_ROLE) if delegations and delegations.roles else None
            old_keys = dict(delegations.keys or {}) if delegations else {}
            current: dict[str, Key] = {}
            for keyid in (old_role.keyids if old_role else []):
                minisign_id = old_keys[keyid].unrecognized_fields.get("minisign_id") if keyid in old_keys else None
                if not minisign_id:
                    if replace:
                        continue
                    raise ReleaseError(f"key {keyid[:12]} of {EXTENSIONS_ROLE} has no minisign_id. Use --replace to set the keys again.")
                current[minisign_id] = old_keys[keyid]

            wanted = {} if replace else dict(current)
            for item in add:
                key = item.tuf_key()
                if item.key_id in wanted and wanted[item.key_id].keyid != key.keyid:
                    raise ReleaseError(f"minisign id {item.key_id} is already listed with another key. Remove it first, or use --replace.")
                if any(other.keyid == key.keyid and other_id != item.key_id for other_id, other in wanted.items()):
                    raise ReleaseError("that key is already listed under another minisign id. Remove it first, or use --replace.")
                wanted[item.key_id] = key
            for minisign_id in remove:
                if wanted.pop(minisign_id.upper(), None) is None:
                    raise ReleaseError(f"minisign id {minisign_id} is not in {EXTENSIONS_ROLE}. Listed: {', '.join(sorted(current)) or 'none'}")
            if not wanted:
                raise ReleaseError(f"{EXTENSIONS_ROLE} would have no key, so no extension could be verified. Add the new key in the same run.")
            if len(wanted) > MAX_EXTENSION_KEYS:
                raise ReleaseError(f"{EXTENSIONS_ROLE} would have {len(wanted)} keys. At most {MAX_EXTENSION_KEYS} are allowed (one, or two while a key is rotated): remove one.")

            role = DelegatedRole(EXTENSIONS_ROLE, [key.keyid for key in wanted.values()], 1, True, paths=list(EXTENSIONS_PATHS))
            others = {name: other for name, other in (delegations.roles or {}).items() if name != EXTENSIONS_ROLE} if delegations else {}
            kept = {keyid: key for keyid, key in old_keys.items() if any(keyid in other.keyids for other in others.values())}
            keys = {**kept, **{key.keyid: key for key in wanted.values()}}
            if old_role is not None and old_role.to_dict() == role.to_dict() and {k: v.to_dict() for k, v in keys.items()} == {k: v.to_dict() for k, v in old_keys.items()}:
                return False  # the same keys again: nothing to do
            if delegations is None:
                targets.delegations = Delegations(keys, {EXTENSIONS_ROLE: role})
            else:
                delegations.keys = keys
                delegations.roles = {**others, EXTENSIONS_ROLE: role}
            return True

        return self._update_targets(mutate, signers, now)

    def _update_targets(self, mutate: Callable[[Targets], bool], signers: list[Signer], now: datetime) -> int:
        root = self._need_root()
        current = self.load("targets")
        md = Metadata[Targets].from_dict(copy.deepcopy(current.to_dict()))
        if not mutate(md.signed):
            return current.signed.version
        md.signed.version = current.signed.version + 1
        md.signed.expires = now + timedelta(days=self.expiry.targets)
        _sign_with(md, signers, root.signed.roles["targets"].keyids)
        try:
            root.signed.verify_delegate("targets", md.signed_bytes, md.signatures)
        except RepositoryError as exc:
            raise ReleaseError(f"targets are not signed by a key that root trusts: {exc}. Pass the targets key file.") from exc
        self._write("targets", md)
        return md.signed.version

    @staticmethod
    def _check_live(url: str, info: TargetFile) -> None:
        digest = hashlib.sha256()
        size = 0
        try:
            with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 (http, https and file urls)
                while chunk := response.read(1 << 16):
                    size += len(chunk)
                    if size > info.length:
                        break
                    digest.update(chunk)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise NotLive(f"{url} does not download yet ({exc}). Upload the file first, then run add again.") from exc
        if size != info.length or digest.hexdigest() != info.hashes["sha256"]:
            raise NotLive(f"{url} downloads, but its content is not the file you are adding (size {size}, expected {info.length}).")

    # ---- snapshot and timestamp --------------------------------------------------------------------------------

    def refresh(self, signers: list[Signer], now: datetime) -> tuple[int, int]:
        """Re-sign snapshot and timestamp with the online key. Returns the new snapshot and timestamp versions."""
        root = self._need_root()
        targets = self.load("targets")
        if targets.signed.is_expired(now):
            raise ReleaseError(
                f"targets.json expired on {targets.signed.expires:%Y-%m-%d}. Renew it with the targets key (renew --role targets) before refresh."
            )
        try:
            root.signed.verify_delegate("targets", targets.signed_bytes, targets.signatures)
        except RepositoryError as exc:
            raise ReleaseError(f"targets.json is not signed by a key that root trusts: {exc}") from exc

        old_snapshot = self.load("snapshot")
        snapshot = Metadata[Snapshot].from_dict(copy.deepcopy(old_snapshot.to_dict()))
        snapshot.signed.version = old_snapshot.signed.version + 1
        snapshot.signed.expires = now + timedelta(days=self.expiry.snapshot)
        snapshot.signed.meta = {"targets.json": MetaFile(version=targets.signed.version)}
        extensions = self._extensions_meta(targets, now)
        if extensions is not None:
            snapshot.signed.meta[f"{EXTENSIONS_ROLE}.json"] = extensions
        timestamp = Metadata(
            Timestamp(
                version=self.load("timestamp").signed.version + 1,
                expires=now + timedelta(days=self.expiry.timestamp),
                snapshot_meta=MetaFile(version=snapshot.signed.version),
            )
        )
        for role, md in (("snapshot", snapshot), ("timestamp", timestamp)):
            _sign_with(md, signers, root.signed.roles[role].keyids)
            try:
                root.signed.verify_delegate(role, md.signed_bytes, md.signatures)
            except RepositoryError as exc:
                raise ReleaseError(f"{role} is not signed by the online key that root lists. Pass the online key file.") from exc
        self._write("snapshot", snapshot)
        self._write("timestamp", timestamp)
        for old in self.versions("snapshot"):
            if old <= snapshot.signed.version - KEEP_SNAPSHOTS:
                (self.metadata_dir / f"{old}.snapshot.json").unlink(missing_ok=True)
        return snapshot.signed.version, timestamp.signed.version

    def _extensions_meta(self, targets: Metadata, now: datetime) -> MetaFile | None:
        """The snapshot entry of the delegated role, or None when no revocation list was ever published. Once the role is in a snapshot it must stay in every
        later one (a client refuses a snapshot that drops a role), so a role that is expired or no longer signed by the current extension keys is still listed. A warning says so."""
        if not self.versions(EXTENSIONS_ROLE):
            return None
        md = self.load(EXTENSIONS_ROLE)
        try:
            targets.signed.verify_delegate(EXTENSIONS_ROLE, md.signed_bytes, md.signatures)
        except (RepositoryError, ValueError):
            self.warnings.append(f"{EXTENSIONS_ROLE} is not signed by the current extension keys, so clients cannot read the revocation list (they keep the last one and show a notice). "
                                 "Run revoke-list again with a key of the role.")
        else:
            left = (md.signed.expires - now).days
            if left < WARN_DAYS:
                self.warnings.append(f"{EXTENSIONS_ROLE} metadata {'expired' if left < 0 else f'expires in {left} days'}. Run revoke-list again with the extension key to renew it.")
        return MetaFile(version=md.signed.version)

    def publish_revoked(self, text: str, *, signers: list[Signer], now: datetime, expires_days: int = EXTENSIONS_EXPIRY_DAYS) -> tuple[int, int]:
        """Make `text` the target `ext/revoked.yaml` of the `extensions-verified` role, signed with a key of that role. Returns the list version and the role
        metadata version. The file goes to targets/ext/ under its hash name. Run refresh next: the snapshot must list the new role version.

        The key must be one that targets.json delegates the role to (see delegate-extensions). The same text again changes nothing."""
        targets = self.load("targets")
        delegations = targets.signed.delegations
        role = delegations.roles.get(EXTENSIONS_ROLE) if delegations and delegations.roles else None
        if role is None:
            raise ReleaseError(f"targets.json has no {EXTENSIONS_ROLE} role. Run delegate-extensions with the Texzel extension public key first.")
        usable = [s for s in signers if s.public_key.keyid in role.keyids]
        if not usable:
            listed = ", ".join(sorted(str(delegations.keys[k].unrecognized_fields.get("minisign_id", k[:12])) for k in role.keyids))
            raise ReleaseError(f"the key does not belong to {EXTENSIONS_ROLE}. Its keys are: {listed}.")
        data = text.encode("utf-8")
        info = TargetFile.from_data(REVOKED_TARGET, data)
        known = self.versions(EXTENSIONS_ROLE)
        previous = self.load(EXTENSIONS_ROLE) if known else None
        old = previous.signed.targets.get(REVOKED_TARGET) if previous else None
        if old is not None and old.hashes["sha256"] == info.hashes["sha256"]:
            return revokedlist.version_of(text), previous.signed.version
        published = 0
        if old is not None:
            stored = self.targets_dir / self.hashed_path(old)
            published = revokedlist.version_of(stored.read_text(encoding="utf-8")) if stored.is_file() else 0
        try:
            checked = revokedlist.check(text, now, published=published)
        except revokedlist.RevokedListError as exc:
            raise ReleaseError(f"the revocation list is not published: {exc}") from exc

        md = Metadata(Targets(version=(previous.signed.version if previous else 0) + 1, expires=now + timedelta(days=expires_days), targets={REVOKED_TARGET: info}))
        _sign_with(md, usable, role.keyids)
        try:
            targets.signed.verify_delegate(EXTENSIONS_ROLE, md.signed_bytes, md.signatures)
        except RepositoryError as exc:  # pragma: no cover (the key was checked above)
            raise ReleaseError(f"{EXTENSIONS_ROLE} is not signed by its key: {exc}") from exc
        destination = self.targets_dir / self.hashed_path(info)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        self._write(EXTENSIONS_ROLE, md)
        return checked.version, md.signed.version

    # ---- bundle and status -------------------------------------------------------------------------------------

    def bundle(self, out_file: Path) -> list[str]:
        """Pack the metadata and every listed file into one tar for a machine with no network."""
        from texzel_updates.verify import verify_repo  # imported here: verify needs the tuf client

        first_root = self.metadata_dir / "1.root.json"
        if not first_root.exists():
            raise ReleaseError("no 1.root.json: the repository has no root yet (is the root still waiting for signatures?)")
        try:
            checked = verify_repo(self.path, root=first_root)
        except ExpiredMetadataError as exc:
            raise ReleaseError(f"the metadata has expired ({exc}). Run refresh first, then bundle.") from exc
        except (RepositoryError, DownloadError) as exc:
            raise ReleaseError(f"the repository does not verify, so no bundle was made: {exc}. Run stage for any file that is missing from targets/.") from exc
        names = [str(p.relative_to(self.path)) for p in sorted(self.metadata_dir.iterdir())]
        files = []
        for info in checked.targets.values():
            hashed = Path("targets") / self.hashed_path(info)
            if not (self.path / hashed).is_file():
                raise ReleaseError(f"{hashed} is not in the output folder. Run stage for {info.path}.")
            files.append(str(hashed))
        manifest = {"format": 1, "root_version": checked.root_version, "targets": sorted(checked.targets)}
        out_file = Path(out_file)
        tmp = out_file.with_name(out_file.name + ".part")
        with tarfile.open(tmp, "w") as tar:
            for rel in [*names, *files]:
                tar.add(self.path / rel, arcname=rel, recursive=False)
            blob = json.dumps(manifest, indent=2).encode()
            member = tarfile.TarInfo("bundle.json")
            member.size = len(blob)
            member.mtime = 0
            tar.addfile(member, io.BytesIO(blob))
        tmp.replace(out_file)
        return [*names, *files]

    def status(self, now: datetime) -> dict:
        out: dict = {"roles": {}, "targets": {}}
        for role in ("root", "targets", "snapshot", "timestamp", EXTENSIONS_ROLE):
            if role != "timestamp" and not self.versions(role):
                continue
            md = self.load(role)
            left = md.signed.expires - now
            out["roles"][role] = {
                "version": md.signed.version,
                "expires": md.signed.expires.isoformat(),
                "days_left": round(left.total_seconds() / 86400, 1),
                "expired": md.signed.is_expired(now),
            }
        if self.versions("targets"):
            signed = self.load("targets").signed
            for path, info in signed.targets.items():
                out["targets"][path] = (info.custom or {}).get("texzel", {})
            role = signed.delegations.roles.get(EXTENSIONS_ROLE) if signed.delegations and signed.delegations.roles else None
            if self.versions(EXTENSIONS_ROLE):
                listed = self.load(EXTENSIONS_ROLE).signed.targets.get(REVOKED_TARGET)
                stored = self.targets_dir / self.hashed_path(listed) if listed else None
                if stored and stored.is_file():
                    out["revoked_list"] = {"version": revokedlist.version_of(stored.read_text(encoding="utf-8")), "sha256": listed.hashes["sha256"]}
            if role:
                out["extension_keys"] = [signed.delegations.keys[k].unrecognized_fields.get("minisign_id", k[:12]) for k in role.keyids]
        pending = self.pending_dir / "root.json"
        if pending.exists():
            md = Metadata.from_file(str(pending))
            state = self._root_state(md, self._previous_root(md.signed.version))
            out["pending_root"] = {"version": state.version, "signatures": state.have, "needed": state.need}
        return out


def _release_key(custom: dict | None) -> tuple:
    body = (custom or {}).get("texzel", {})
    return tuple(body.get(k) for k in ("part", "board", "name", "channel", "version"))
