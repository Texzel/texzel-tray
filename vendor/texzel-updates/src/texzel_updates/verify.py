"""Check a repository the way a client does, with the reference client `tuf.ngclient`.

A folder is read through a small file fetcher. A web address is read through the stock fetcher of python-tuf.
The trusted root is a file you give. It is the one thing a client must get outside the repository.
"""

from __future__ import annotations

import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from tuf.api.exceptions import DownloadHTTPError, RepositoryError
from tuf.api.metadata import Metadata, TargetFile
from tuf.ngclient import FetcherInterface, Updater

EXTENSIONS_ROLE = "extensions-verified"
REVOKED_TARGET = "ext/revoked.yaml"


class FileFetcher(FetcherInterface):
    """Reads `file://` addresses, so a folder or an unpacked bundle can be checked with no web server."""

    def _fetch(self, url: str) -> Iterator[bytes]:
        path = Path(urllib.request.url2pathname(urllib.parse.urlparse(url).path))
        try:
            handle = open(path, "rb")
        except FileNotFoundError as exc:
            raise DownloadHTTPError(f"{url} not found", 404) from exc
        with handle:
            while chunk := handle.read(1 << 16):
                yield chunk


@dataclass
class Verified:
    root_version: int
    targets: dict[str, TargetFile]


def make_updater(location: str | Path, *, root: Path, cache: Path) -> Updater:
    """An ngclient Updater for a folder or a base URL. `cache` holds its metadata and downloads."""
    fetcher = None
    if isinstance(location, Path) or "://" not in str(location):
        base = Path(location).resolve().as_uri()
        fetcher = FileFetcher()
    else:
        base = str(location).rstrip("/")
    metadata_dir = cache / "metadata"
    metadata_dir.mkdir(parents=True, exist_ok=True)
    return Updater(
        metadata_dir=str(metadata_dir),
        metadata_base_url=f"{base}/metadata/",
        target_dir=str(cache / "targets"),
        target_base_url=f"{base}/targets/",
        fetcher=fetcher,
        bootstrap=Path(root).read_bytes(),
    )


def verify_repo(location: str | Path, *, root: Path, cache: Path | None = None, download: bool = True) -> Verified:
    """Refresh the top level metadata, then download and check every listed target. Raises a tuf error on any fault."""
    with tempfile.TemporaryDirectory() as scratch:
        work = cache or Path(scratch)
        updater = make_updater(location, root=root, cache=work)
        updater.refresh()
        listed = Metadata.from_file(str(work / "metadata" / "targets.json")).signed.targets
        found: dict[str, TargetFile] = {}
        for path in listed:
            info = updater.get_targetinfo(path)
            if info is None:
                continue
            if download:
                updater.download_target(info)
            found[path] = info
        # the revocation list, a target of the delegated role, once a snapshot lists that role
        if f"{EXTENSIONS_ROLE}.json" in Metadata.from_file(str(work / "metadata" / "snapshot.json")).signed.meta:
            info = updater.get_targetinfo(REVOKED_TARGET)
            if info is None:
                raise RepositoryError(f"{EXTENSIONS_ROLE} is in the snapshot but has no {REVOKED_TARGET}")
            if download:
                updater.download_target(info)
            found[REVOKED_TARGET] = info
        root_version = Metadata.from_file(str(work / "metadata" / "root.json")).signed.version
        return Verified(root_version, found)
