"""Checks of a revocation list before it is signed into the `extensions-verified` role.

texzel-ext reads the list (`tufkeys.fetch_revoked`) and refuses a bad one on the client, which would leave every server on the last good list with a
"could not confirm" notice. These checks stop a list like that before it is published. They follow the same rules as texzel-ext:

* `version` is a whole number from 1, and a new list has a higher one than the list that is published.
* `expires` is optional here (the TUF timestamp and snapshot supply the freshness). When it is there it is a UTC date and time in the future, and at most
  90 days after the signing time (`signed`, or now).
* `revoked` is a list of entries, each with an `id` and a 64 character `sha256`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import yaml

MAX_EXPIRY_DAYS = 90
SHA256 = re.compile(r"^[0-9a-f]{64}$")


class RevokedListError(ValueError):
    """The list cannot be published. The message says what to change."""


@dataclass(frozen=True)
class RevokedList:
    version: int
    entries: int
    expires: datetime | None


def _time(value, field: str) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise RevokedListError(f"`{field}` is {value!r}. Write it like 2026-12-30T00:00:00Z.") from None
    if not isinstance(value, datetime):
        raise RevokedListError(f"`{field}` must be a date and time like 2026-12-30T00:00:00Z (a date alone is not enough).")
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def version_of(text: str) -> int:
    """The `version` of a published list (0 when it cannot be read)."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return 0
    value = doc.get("version") if isinstance(doc, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def check(text: str, now: datetime, *, published: int = 0) -> RevokedList:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RevokedListError("the file is not valid YAML") from exc
    if not isinstance(doc, dict) or "version" not in doc:
        raise RevokedListError("the list has no `version`. Make it with texzel-ext `index.new_revoked(entries, version=, now=, days=None)`.")
    version = doc["version"]
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise RevokedListError("`version` must be a whole number from 1.")
    if version <= published:
        raise RevokedListError(f"`version` is {version}, but version {published} is published. A list must never go back: use a higher number.")
    entries = doc.get("revoked") or []
    if not isinstance(entries, list):
        raise RevokedListError("`revoked` must be a list of entries.")
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not SHA256.match(str(entry.get("sha256", ""))):
            raise RevokedListError(f"entry {number} of `revoked` needs an `id` and a `sha256` of 64 lower case hex characters.")
    expires = None
    if "expires" in doc:
        expires = _time(doc["expires"], "expires")
        signed = _time(doc["signed"], "signed") if "signed" in doc else now
        if expires - min(signed, now) > timedelta(days=MAX_EXPIRY_DAYS):
            raise RevokedListError(f"`expires` is more than {MAX_EXPIRY_DAYS} days after the signing time. texzel-ext refuses such a list. Use 90 days at most (30 is the default).")
        if expires <= now:
            raise RevokedListError("`expires` is in the past.")
    return RevokedList(version, len(entries), expires)
