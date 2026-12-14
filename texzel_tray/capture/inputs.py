"""What this computer can record, and telling the server (`PUT /api/v1/capture/relays/<id>/inputs`).

The inputs are the default microphone, each real microphone (USB and Bluetooth ones too), and `system`: the sound that plays on the output device in use.
The list is read from `pactl -f json` and sent when the tray connects and again whenever it changes (a device plugged in or removed)."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable

from ..api import NetworkFailure, enc
from .messages import CaptureInput, CaptureInputs

log = logging.getLogger("texzel_tray")

DEFAULT_MIC = "mic:default"
SYSTEM = "system"


def is_monitor(src: dict) -> bool:
    name = str(src.get("name", ""))
    props = src.get("properties") or {}
    of_sink = src.get("monitor_of_sink")
    return name.endswith(".monitor") or props.get("device.class") == "monitor" or of_sink not in (None, "n/a", "")


def _channels(src: dict) -> int:
    cmap = src.get("channel_map")
    n = len(cmap) if isinstance(cmap, list) and cmap else 0
    if not n:
        m = re.search(r"(\d+)ch", str(src.get("sample_specification", "")))
        n = int(m.group(1)) if m else 1
    return max(1, min(2, n))


def mic_id(name: str) -> str:
    """A stable id of a microphone. The system's own name when it is short enough, else a cut of it with a short hash."""
    full = f"mic:{name}"
    return full if len(full) <= 64 else f"mic:{name[:40]}~{hashlib.sha1(name.encode()).hexdigest()[:8]}"


def parse_inputs(sources: list[dict], info: dict) -> tuple[list[CaptureInput], dict[str, str]]:
    """The inputs, and a map from each input id to the name the sound system knows it by. Pure: it only reads what `pactl -f json` gave."""
    mics = sorted((s for s in sources if isinstance(s, dict) and s.get("name") and not is_monitor(s)), key=lambda s: str(s["name"]))
    names: dict[str, str] = {}
    out: list[CaptureInput] = []
    default_name = str(info.get("default_source_name", ""))
    default = next((s for s in mics if s["name"] == default_name), mics[0] if mics else None)
    out.append(CaptureInput(DEFAULT_MIC, "mic", "Default microphone", _channels(default) if default else 1, default is not None,
                            "" if default is not None else "No microphone was found."))
    for s in mics:
        iid = mic_id(str(s["name"]))
        names[iid] = str(s["name"])
        out.append(CaptureInput(iid, "mic", (str(s.get("description") or s["name"]))[:80], _channels(s), True))
    has_sink = bool(info.get("default_sink_name"))
    out.append(CaptureInput(SYSTEM, "system", "Computer sound", 2, has_sink, "" if has_sink else "No sound output was found."))
    return out, names


class InputsReporter:
    """Keeps the server's picture of this computer's inputs right. `sync` reads the list and sends it when it changed (or when `force` is set)."""

    def __init__(self, backend, api_factory: Callable, relay_id: Callable[[], str]):
        self.backend, self.api_factory, self.relay_id = backend, api_factory, relay_id
        self._sent: str | None = None
        self.last: list[CaptureInput] = []
        self.error = ""

    async def sync(self, force: bool = False) -> bool:
        """True when the server now holds the current list."""
        try:
            self.last = await self.backend.inputs()
        except Exception as e:
            self.error = str(e)
            log.warning("Capture: the inputs could not be read: %s", e)
            return False
        rid = self.relay_id()
        text = CaptureInputs(rid, "tray", tuple(self.last)).text()
        if text == self._sent and not force:
            return True
        api = self.api_factory()
        try:
            res = await api.message("PUT", f"/api/v1/capture/relays/{enc(rid)}/inputs", text, relay=rid)
        except NetworkFailure as e:
            self.error = e.reason
            return False
        finally:
            await api.aclose()
        if not res.ok:
            self.error = res.error or f"the server answered {res.status}"
            self._sent = None
            return False
        self._sent, self.error = text, ""
        return True
