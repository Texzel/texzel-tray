"""Joining this computer to a server with the code of Add a computer: `texzel://pair?s=<address>&c=<code>` (the QR holds it; a paste works), or the
address and the code typed by hand. The code is the only proof, so the server counts wrong guesses and answers 429 after a few; this never retries."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

from . import brand, machine, pins
from .api import PIN_CHANGED, NetworkFailure, ServerApi, normalize_base
from .pins import clean_pins
from .store import Store

CODE_LENGTH = 8


def normal_code(raw: str) -> str:
    """Upper case, letters and digits only: "k7m2-qxrt" and "K7M2QXRT" are one code."""
    return re.sub(r"[^A-Z0-9]", "", (raw or "").upper())


@dataclass
class PairingOffer:
    server: str
    code: str
    pins: list[str] = field(default_factory=list)  # `k` and `k2` of the link; empty when the link or the typed address holds none

    @staticmethod
    def from_link(text: str) -> PairingOffer | None:
        u = urlsplit((text or "").strip())
        if u.scheme != brand.get().link_scheme or u.netloc != "pair":
            return None
        q = parse_qs(u.query)
        server, code = normalize_base(q.get("s", [""])[0]), normal_code(q.get("c", [""])[0])
        pins = clean_pins([q.get("k", [""])[0], q.get("k2", [""])[0]])
        return PairingOffer(server, code, pins) if server and len(code) == CODE_LENGTH else None

    @staticmethod
    def typed(address: str, code: str) -> PairingOffer | None:
        a = (address or "").strip()
        server = normalize_base(a if not a or "://" in a else f"https://{a}")
        c = normal_code(code)
        return PairingOffer(server, c) if server and len(c) == CODE_LENGTH else None

    @staticmethod
    def parse(address: str, code: str = "") -> PairingOffer | None:
        """What the Pairing window holds: a pasted link in the address box, or an address and a code."""
        return PairingOffer.from_link(address) or PairingOffer.typed(address, code)


@dataclass
class PairingResult:
    server: str = ""
    token: str = ""
    relay_id: str = ""
    name: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and bool(self.token)


async def redeem(offer: PairingOffer, name: str = "", api: ServerApi | None = None) -> PairingResult:
    """Trade the code for a token and a relay id. The answers are in the words the owner reads."""
    api = api or ServerApi(offer.server, pins=offer.pins)
    try:
        res = await api.pair(offer.code, name=name or machine.hostname(), platform=machine.system_name(), app=f"{brand.get().tray_name} {machine.APP_VERSION}", form=machine.form())
        if res.ok:
            return PairingResult(offer.server, res.json.get("token", ""), res.json.get("relay_id", ""), res.json.get("name", ""))
        detail = res.json.get("detail")
        message = detail.get("message", "") if isinstance(detail, dict) else ""
        if res.status == 404:
            return PairingResult(error=message or "That code is not valid. It works one time and expires after 10 minutes.")
        if res.status == 429:
            return PairingResult(error="Too many wrong codes. Wait a minute and try again.")
        return PairingResult(error=f"The server refused the code ({res.status}).")
    except NetworkFailure as e:
        return PairingResult(error={"no server address": "That is not a server address. Use an address that starts with https://.", "timed out": "The server did not answer.",
                                    PIN_CHANGED: pins.MISMATCH_TEXT}.get(
            e.reason, "Cannot reach the server. Check the address and that this computer can reach it."))
    finally:
        await api.aclose()


async def pair(store: Store, offer: PairingOffer, name: str = "", api: ServerApi | None = None) -> PairingResult:
    """Redeem and keep the result in the settings."""
    result = await redeem(offer, name, api)
    if result.ok:
        store.server, store.token, store.relay_id, store.name = result.server, result.token, result.relay_id, result.name
        store.pins = list(offer.pins)
        store.save()
    return result
