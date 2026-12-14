"""The device capability model (plan-platform 3.2): the clusters, their features, how an extension names them, and the matcher.

The server (`texzel_server.devprofiles`), `texzel ext validate` and the profile files in `devices/` all use this one file, so a reference such as
`camera.still` means the same thing everywhere and a "not supported on this device" reason is worded once.

A cluster is a named group of hardware facts with a revision. A device profile lists, for every cluster, one of three states: present (with its features and
values), unconfirmed (the hardware has not been checked, so nobody guesses) or absent. An extension asks for clusters and features, never for a model name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# name -> (revision, features, values). A feature is a bit that an extension may require. A value is a number or a text that the profile states.
# Texzel adds a feature or a value with a new revision of the cluster. It never removes one.
CLUSTERS: dict[str, dict] = {
    "audio.in": {"rev": 1, "features": ["hw_wake"], "values": ["mic"]},
    "audio.out": {"rev": 1, "features": ["tone", "speaker", "i2s"], "values": []},
    "buttons": {"rev": 1, "features": ["single", "double", "triple", "hold"], "values": ["count"]},
    "wheel": {"rev": 1, "features": ["press"], "values": ["detents"]},
    "touch": {"rev": 1, "features": ["single", "gesture"], "values": []},
    "display": {"rev": 1, "features": ["round", "rect"], "values": ["w", "h", "depth", "dpi", "safe_inset"]},
    "camera": {"rev": 1, "features": ["still", "stream", "indicator"], "values": ["max_w", "max_h"]},
    "haptic": {"rev": 1, "features": ["patterns", "real"], "values": ["simulated", "via"]},
    "led": {"rev": 1, "features": [], "values": ["colours"]},
    "motion": {"rev": 1, "features": ["wake"], "values": ["imu"]},
    "storage": {"rev": 1, "features": ["removable", "card_detect"], "values": ["type", "bytes"]},
    "power": {"rev": 1, "features": ["battery_sensing", "charge_state"], "values": []},
    "radio": {"rev": 1, "features": ["ble", "ble_2m", "wifi"], "values": []},
    "security": {"rev": 1, "features": ["seal", "signed_cmd"], "values": ["key_store"]},
    "runtime": {"rev": 1, "features": ["declarative", "script", "rtc"], "values": ["declarative_rev", "script_engine", "script_rev", "script_ram", "host_api", "free_app_bytes", "free_data_bytes"]},
    "npu": {"rev": 1, "features": [], "values": ["models"]},
    "cards": {"rev": 1, "features": [], "values": ["rev"]},
}
NAMES = tuple(CLUSTERS)
KEY_STORES = ("kmu", "huk", "flash_encryption", "none")
HOST_API = 1  # the Wearable App host API major revision this Texzel knows (plan-platform 4.2)

NOUN = {
    "audio.in": "a microphone", "audio.out": "a speaker", "buttons": "a button", "wheel": "a wheel", "touch": "a touch screen", "display": "a screen", "camera": "a camera",
    "haptic": "a vibration motor", "led": "an LED", "motion": "a motion sensor", "storage": "storage", "power": "a battery", "radio": "a radio",
    "security": "sealed audio and signed commands", "runtime": "support for Wearable Apps", "npu": "a chip for models on the device", "cards": "a card screen",
}
PHRASE = {
    ("display", "round"): "a round screen", ("display", "rect"): "a rectangular screen", ("camera", "still"): "a camera that takes still pictures",
    ("camera", "stream"): "a camera that streams", ("camera", "indicator"): "a camera with a capture light", ("audio.out", "tone"): "a speaker that plays tones",
    ("audio.out", "speaker"): "a speaker that plays sound", ("audio.in", "hw_wake"): "a microphone that wakes on sound", ("touch", "gesture"): "a touch screen that reads gestures",
    ("buttons", "hold"): "a button that reads a long press", ("buttons", "double"): "a button that reads a double press", ("buttons", "triple"): "a button that reads a triple press",
    ("haptic", "real"): "a real vibration motor", ("runtime", "script"): "apps that run scripts", ("runtime", "declarative"): "support for Wearable Apps",
    ("security", "seal"): "sealed audio", ("security", "signed_cmd"): "signed commands", ("radio", "wifi"): "Wi-Fi", ("radio", "ble"): "Bluetooth",
}
_REF = re.compile(r"^[a-z][a-z0-9_.]*(\|[a-z][a-z0-9_.]*)*$")
MAX_REF = 64


def split_ref(alt: str) -> tuple[str, str | None] | None:
    """One alternative such as `audio.out.tone` as (cluster, feature or None). None when the cluster name is not one that exists. The longest cluster name wins."""
    for name in sorted(NAMES, key=len, reverse=True):
        if alt == name:
            return name, None
        if alt.startswith(name + "."):
            return name, alt[len(name) + 1:]
    return None


def check_ref(ref: str) -> str | None:
    """A plain sentence that says what is wrong with a reference, or None when it is good. `buttons|touch` is two alternatives: one of them is enough."""
    if not isinstance(ref, str) or len(ref) > MAX_REF or not _REF.match(ref):
        return f"{ref!r} is not a cluster name. Write it like display, camera.still or buttons|touch."
    for alt in ref.split("|"):
        got = split_ref(alt)
        if got is None:
            return f"{alt} is not a device cluster. The clusters are {', '.join(NAMES)}."
        cluster, feature = got
        if feature is not None and feature not in CLUSTERS[cluster]["features"]:
            have = ", ".join(CLUSTERS[cluster]["features"]) or "none"
            return f"{cluster} has no feature {feature}. Its features are {have}."
    return None


def phrase(ref: str) -> str:
    """"a screen", or "a button or a touch screen" for an alternative."""
    out = []
    for alt in ref.split("|"):
        got = split_ref(alt)
        if got is None:
            out.append(alt)
        elif got[1] is None:
            out.append(NOUN[got[0]])
        else:
            out.append(PHRASE.get(got, f"{NOUN[got[0]]} with {got[1].replace('_', ' ')}"))
    return " or ".join(out)


@dataclass
class Fit:
    """The answer to "does this device run this extension or part". `reasons` is why not, one plain line for each missing required cluster. `optional_missing` and `notes` are lines for the Device page."""

    ok: bool = True
    reasons: list[str] = field(default_factory=list)
    optional_missing: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "reasons": self.reasons, "optional_missing": self.optional_missing, "notes": self.notes}


def _state(clusters: dict, alt: str) -> str:
    """present, simulated, unconfirmed or missing, for one alternative, against `{name: {"state", "features", "values"}}`."""
    got = split_ref(alt)
    if got is None:
        return "missing"
    cl = clusters.get(got[0])
    if cl is None:
        return "missing"
    if cl.get("state") == "unconfirmed":
        return "unconfirmed"
    if cl.get("state") == "off":
        return "off"
    if got[1] is not None and got[1] not in cl.get("features", ()):
        return "missing"
    if got[0] == "haptic" and (cl.get("values") or {}).get("simulated"):
        return "simulated"
    return "present"


def has(clusters: dict, ref: str) -> str:
    """present, simulated, unconfirmed or missing for a reference. The best state of its alternatives wins."""
    order = ("present", "simulated", "unconfirmed", "off", "missing")
    return min((_state(clusters, alt) for alt in ref.split("|")), key=order.index)


def fit(required: list[str] | tuple = (), optional: list[str] | tuple = (), clusters: dict | None = None, *, unknown: str = "") -> Fit:
    """Check what an extension or a part needs against the clusters of one device. `clusters` is `{name: {"state": "present" | "unconfirmed", "features": [...], "values": {...}}}`.
    `unknown` is a reason for a device that Texzel cannot describe ("Unknown device type. Update Texzel."): then nothing fits, and the reason is that line."""
    out = Fit()
    if unknown:
        out.ok = False
        out.reasons = [unknown]
        return out
    clusters = clusters or {}
    for ref in required:
        state = has(clusters, ref)
        if state == "missing":
            out.reasons.append(f"Needs {phrase(ref)}")
        elif state == "unconfirmed":
            out.reasons.append(f"Needs {phrase(ref)} (not confirmed on this device)")
        elif state == "off":
            out.reasons.append(f"Needs {phrase(ref)} (turned off in this build)")
        elif state == "simulated":
            out.notes.append(f"{phrase(ref).capitalize()} is played as tones on this device")
    for ref in optional:
        state = has(clusters, ref)
        if state in ("missing", "unconfirmed", "off"):
            out.optional_missing.append(f"Works better with {phrase(ref)}")
        elif state == "simulated":
            out.notes.append(f"{phrase(ref).capitalize()} is played as tones on this device")
    out.ok = not out.reasons
    return out


def refs_of(manifest: dict) -> tuple[list[str], list[str]]:
    """The device references that the extension as a whole asks for: (required, optional)."""
    dev = ((manifest.get("requires") or {}).get("device")) or {}
    return list(dev.get("required") or []), list(dev.get("optional") or [])


def part_refs(part: dict) -> tuple[list[str], list[str]]:
    """The references of one wearable part. An app with a script also needs the script runtime (plan-platform 4.5)."""
    req = list(part.get("requires") or [])
    if part.get("script") and "runtime.script" not in req:
        req.append("runtime.script")
    elif part.get("type") and "runtime.declarative" not in req and "runtime.script" not in req:
        req.append("runtime.declarative")
    return req, list(part.get("uses") or [])


def fit_manifest(manifest: dict, clusters: dict | None, *, unknown: str = "") -> dict:
    """The fit of an extension and of each of its device parts against one device: `{"extension": Fit, "wearable": {id: Fit}, "device_actions": {id: Fit}}`."""
    req, opt = refs_of(manifest)
    parts = manifest.get("parts") or {}
    return {
        "extension": fit(req, opt, clusters, unknown=unknown),
        "wearable": {p["id"]: fit(*part_refs(p), clusters, unknown=unknown) for p in parts.get("wearable") or []},
        "device_actions": {a["id"]: fit(a.get("requires") or [], (), clusters, unknown=unknown) for a in parts.get("device_actions") or []},
    }


# ---------------------------------------------------------------- the profile file (devices/profile.schema.json)
def _cluster_def(name: str) -> dict:
    spec = CLUSTERS[name]
    feat = {"type": "array", "uniqueItems": True, "items": {"enum": spec["features"]} if spec["features"] else {"not": {}}}
    return {
        "description": f"The {name} cluster, revision {spec['rev']}.",
        "type": "object",
        "additionalProperties": False,
        "required": ["rev"],
        "properties": {
            "rev": {"description": "The revision of the cluster that this profile follows.", "type": "integer", "minimum": 1, "maximum": spec["rev"]},
            "features": {**feat, "description": "The feature bits that this device has and has confirmed."},
            "unconfirmed_features": {**feat, "description": "Feature bits that the hardware may have and nobody has checked. An extension that needs one does not get this device."},
            "values": {
                "description": "Facts with a value: a number, a text, a yes or no, or a list of texts.",
                "type": "object",
                "additionalProperties": False,
                "properties": {v: {"type": ["string", "number", "boolean", "array"], "items": {"type": "string"}} for v in spec["values"]},
            },
            "note": {"description": "A plain sentence for the Device page.", "type": "string", "maxLength": 200},
        },
    }


def profile_schema() -> dict:
    """The JSON Schema of a device profile. `devices/profile.schema.json` is this, byte for byte (tests/test_devprofiles.py checks it)."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://texzel.com/schemas/device-profile/1.json",
        "title": "Texzel device profile",
        "description": ("What one device model is. Written by the person who adds the board support, next to the firmware code, and hashed (SHA-256 of the file) into the firmware. "
                        "Every cluster of plan-platform 3.2 is in exactly one of clusters (present), unconfirmed (the hardware was not checked) or absent (confirmed not there). "
                        "Nobody guesses: a fact that is not known goes in unconfirmed."),
        "type": "object",
        "additionalProperties": False,
        "required": ["schema", "id", "revision", "name", "capability_model", "boards", "clusters", "unconfirmed", "absent"],
        "properties": {
            "$schema": {"type": "string"},
            "schema": {"description": "The version of this profile format. Always 1.", "const": 1},
            "id": {"description": "vendor/model. The firmware embeds it and sends it in the capability record as `profile`.", "type": "string", "pattern": "^[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*$", "maxLength": 48},
            "revision": {"description": "Goes up by one with each change of the file.", "type": "integer", "minimum": 1},
            "name": {"description": "What the owner sees.", "type": "string", "minLength": 1, "maxLength": 60},
            "capability_model": {"description": "The `model` text of the capability record that older firmware sends. The server uses it for a device that sends no profile id.", "type": "string", "minLength": 1, "maxLength": 32},
            "boards": {"description": "The firmware board directories that this model runs.", "type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string", "maxLength": 32}},
            "clusters": {
                "description": "The clusters that this device has.",
                "type": "object",
                "additionalProperties": False,
                "properties": {n: {"$ref": f"#/$defs/{n}"} for n in NAMES},
            },
            "unconfirmed": {
                "description": "The clusters that the device may have and nobody has checked. A cluster here never satisfies a requirement.",
                "type": "object",
                "additionalProperties": False,
                "properties": {n: {"type": "object", "additionalProperties": False, "required": ["note"], "properties": {"note": {"type": "string", "minLength": 1, "maxLength": 200}}} for n in NAMES},
            },
            "absent": {"description": "The clusters that the device does not have.", "type": "array", "uniqueItems": True, "items": {"enum": list(NAMES)}},
            "notes": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 240}},
        },
        "$defs": {n: _cluster_def(n) for n in NAMES},
    }


def check_profile(doc: dict) -> list[str]:
    """Rules that JSON Schema cannot say: every cluster is in exactly one place, and a simulated haptic motor has no `real` feature. A list of plain sentences, empty when good."""
    out: list[str] = []
    where: dict[str, list[str]] = {n: [] for n in NAMES}
    for key in ("clusters", "unconfirmed"):
        for n in doc.get(key) or {}:
            if n in where:
                where[n].append(key)
    for n in doc.get("absent") or []:
        if n in where:
            where[n].append("absent")
    for n, places in where.items():
        if not places:
            out.append(f"The cluster {n} is not declared. Put it in clusters, unconfirmed or absent.")
        elif len(places) > 1:
            out.append(f"The cluster {n} is in more than one place: {', '.join(places)}.")
    for n, cl in (doc.get("clusters") or {}).items():
        both = set(cl.get("features") or []) & set(cl.get("unconfirmed_features") or [])
        if both:
            out.append(f"{n} lists {', '.join(sorted(both))} as confirmed and as unconfirmed.")
    haptic = (doc.get("clusters") or {}).get("haptic")
    if haptic is not None:
        sim = (haptic.get("values") or {}).get("simulated")
        if sim is None:
            out.append("The haptic cluster must say values.simulated: true or false.")
        elif sim and "real" in (haptic.get("features") or []):
            out.append("A simulated haptic cluster cannot have the feature real.")
        elif sim is False and "real" not in (haptic.get("features") or []):
            out.append("A real haptic cluster needs the feature real.")
    sec = ((doc.get("clusters") or {}).get("security") or {}).get("values", {}).get("key_store")
    if sec is not None and sec not in KEY_STORES:
        out.append(f"security.values.key_store must be one of {', '.join(KEY_STORES)}.")
    return out
