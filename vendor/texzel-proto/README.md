# texzel-proto: the Texzel device protocol

JSON Schemas, byte exact test fixtures, Bluetooth tables, device profiles and Python models for the wire protocol between a Texzel wearable recorder and the phone or computer that relays its audio. It is for people who write firmware, apps or relays that talk to a Texzel device.

A wearable recorder keeps audio in short segments and offers them to a relay over Bluetooth Low Energy (BLE). The two sides must agree on every message, down to the byte. The firmware is written in C and the relays in Dart and Python, so one written definition would drift. This repository is that definition. The Python models are the source, the JSON Schemas and the fixtures are generated from them, and every other repository tests against the generated files.

## Highlights

* Eight device message types (capability, status, segment, policy, command, notification, report, reply) and four capture message types, each with a JSON Schema in `src/texzel_proto/schemas/`.
* 113 fixture files in `src/texzel_proto/fixtures/`. Each is canonical JSON (sorted keys, no spaces, integers and strings only), so a C program with a tiny JSON reader can write the same bytes.
* An `invalid/` folder of messages that every implementation must refuse. The Python models reject any field they do not know.
* The GATT attribute table (`gatt_uuids.tsv`) with the base UUID of the relay, plus the advertising layout, the send order, the transfer plan and the default advertising schedule as plain tables that the firmware tests read without a JSON parser.
* Seven device profiles in `devices/` (Omi DevKit 1 and 2 and CV1, Seeed reSpeaker Clip and XIAO ESP32S3 Sense, two Espressif ESP32-S3 boards). `devices/SHA256SUMS` lists their hashes, because the firmware embeds the SHA-256 of the profile file it was built for.
* A simulated wearable (`texzel_proto.sim`) that follows the firmware rules for segments, the memo gesture and uploads, so a relay can be tested with no hardware.
* The major version of the package equals the wire version. A test checks it.

## Quick start

Python 3.12 or 3.13. Install from the GitHub release tag, because the package is not on PyPI yet:

```
pip install "texzel-proto @ git+https://github.com/Texzel/texzel-proto.git@v1.0.1"
```

Check a message, write it back in its canonical form, and drive the simulated wearable. Save this as `demo.py`:

```python
from texzel_proto import canonical, gatt, validate
from texzel_proto.sim import SimDevice, ptt

text = '{"cmd":"set_time","wall_ms":1700000000000}'
msg = validate("command", text)
print(type(msg).__name__, canonical(msg) == text)

try:
    validate("command", '{"cmd":"set_time","wall_ms":1,"extra":1}')
except ValueError as e:
    print("refused:", type(e).__name__)

print(gatt.COMMAND.uuid, gatt.COMMAND.properties)

dev = SimDevice(segment_s=60)
dev.speak(90)
ptt(dev, 8)
print(dev.feedback[-2:], dev.pending().instruction)
```

Run it with `python demo.py`. It prints:

```
CmdSetTime True
refused: ValidationError
7a1f0002-6d72-4969-9c3e-5b2d8f4a1c07 ('write', 'write_no_response')
['pulse', 'double'] 1
```

The last line says the memo gesture (press, speak 8 seconds, press) made the device pulse and double-blink, and that one memo is now waiting to be sent.

## How it works

Every message is a JSON object. The sender writes it in canonical form, with keys sorted and no spaces, so the same message always has the same bytes. A message the receiver does not know is refused, never guessed at.

A relay talks to a wearable through one GATT service (GATT is the BLE way to expose named data slots, called characteristics). The `command` slot takes messages from the relay, and the `event` slot sends capability, status and notes back. The `data` slot sends the frames of a segment, one frame per notification. A JSON message longer than one BLE packet is cut into chunks with one flag byte each (0 for more, 1 for last).

```mermaid
flowchart LR
    models["models.py (the source)"]
    models -->|make_fixtures.py| fixtures["fixtures/*.json and *.tsv<br/>firmware, app and relay tests read these"]
    models -->|schema.py| schemas["schemas/*.json<br/>any language can validate"]
    profiles["devices/*.json and profile.schema.json<br/>what each board can do, hashed in SHA256SUMS"]
```

Segments have a class (`instruction` for a memo, `context` for the audio before a memo, `normal` for ambient recording). The wire and the code keep the word `instruction`. The Texzel apps show it as "Memo".

## Usage

### Python

| Name | What it does |
|---|---|
| `VERSION` | The wire version, an integer. It is `1`. |
| `validate(kind, data)` | Parses a dict, `str` or `bytes` as one message of `kind` and returns the model. Raises the pydantic `ValidationError` when it does not fit, and `KeyError` for an unknown kind. |
| `canonical(obj)` | The canonical text of a model or dict. |
| `json_schema(kind)` | The JSON Schema of a kind, with `$id` `https://texzel.local/protocol/v1/<kind>.json`. |
| `default_policy(version=1)` | The default policy message. |
| `gatt`, `advert`, `schedule`, `transfer` | The tables as code: `gatt.uuid(slot)`, `gatt.COMMAND`, `gatt.table()` and the like. |
| `devicecaps` | The cluster table behind the device profiles: `check_profile`, `profile_schema`, `fit`, `NAMES`. |
| `texzel_proto.capture` | `validate`, `json_schema` and `KINDS` for the capture messages (`capture_command`, `capture_hint`, `capture_inputs`, `capture_state`). |
| `texzel_proto.sim` | `SimDevice`, `ptt`, `step`, `capability`, `Clock`. `python -m texzel_proto.sim script.jsonl` drives a device from JSON lines. |

`texzel_proto.models.KINDS` lists the eight device kinds.

### Files for other languages

| Path | Content |
|---|---|
| `src/texzel_proto/schemas/*.json` | JSON Schema of each message kind, made by pydantic and valid under draft 2020-12. |
| `src/texzel_proto/fixtures/*.json` | One valid message each. `fixtures/capture/` and `fixtures/voice_ask/` hold the capture and voice messages. |
| `src/texzel_proto/fixtures/invalid/*.json` | Messages that must be refused. The first word of the name is the kind. |
| `src/texzel_proto/fixtures/*.tsv` | `gatt_uuids`, `advert_layout`, `send_order`, `schedule_default` and `transfer_default`, one row per line. |
| `devices/<maker>/<model>.json` | A device profile. `devices/profile.schema.json` is its schema. |
| `devices/SHA256SUMS` | The hashes of every profile file. Run `sha256sum -c devices/SHA256SUMS` from the repository root. |

The wheel carries the profiles inside the package, in `texzel_proto/_devices`.

## Configuration

There are no settings for the models or the files. Two environment variables matter only to `texzel_proto.sim.nativesim`, which runs real firmware images and is skipped when they are missing.

| Variable | Default | Meaning |
|---|---|---|
| `TEXZEL_FIRMWARE` | none | A checkout of the Texzel firmware, with the update images built. Required: without it (or `NativeRecorder(..., firmware=path)`) `NativeRecorder` raises `FileNotFoundError` with a message that names the variable. |
| `MF_OUT` | `.cache/mf-build` under your home folder | The folder that holds the firmware build output. |

## Behaviour on failure and limits

* A message with an unknown field, a wrong type or a missing required field raises `ValidationError`. Nothing is repaired.
* The protocol has no floats. Times are milliseconds, levels are whole dB and ratios are percentages.
* A note sent to a device is at most 1536 bytes. The models and fixtures keep every message inside that limit, and the tests check it.
* The simulator models the rules of the firmware plan (segments, classes, the memo gesture, uploads and updates). It does not model audio or radio loss.
* `gatt_uuids.tsv` has a header comment that still names the old path `texzel_server/protocol/gatt.py`. The file keeps its bytes, because changing a fixture byte is a major change, so the comment stays until the next major version.

## Where it fits in Texzel

Texzel is a self-hosted system that turns recordings from wearables, phones and computers into notes, tasks and answers. The wearable, the phone app, the tray app and the server all have to read the same messages, and this repository is where those messages are defined.

```mermaid
flowchart LR
    fw["firmware (C)"] <-->|BLE| relay["relay: phone app, tray app<br/>(Dart, Python)"]
    relay <-->|HTTP| server["Texzel server"]
    proto(["texzel-proto<br/>fixtures and schemas"])
    proto -.-> fw
    proto -.-> relay
    proto -.-> server
    style proto fill:#fde68a,stroke:#b45309,stroke-width:2px
```

| Repository | Role | Status |
|---|---|---|
| texzel | The server | coming soon |
| texzel-fw | Firmware for the wearable | coming soon |
| texzel-app | The phone app | coming soon |
| texzel-tray | The tray app for computers | coming soon |
| texzel-ext | The extension SDK | coming soon |

texzel-proto works alone. It needs only pydantic. You can use the schemas and fixtures to build a compatible device or relay with no other Texzel part.

## Development

In a checkout of the repository (needs uv):

```
uv run pytest -q
uv run python -m texzel_proto.make_fixtures
uv run python -m texzel_proto.capture_fixtures
git diff --exit-code
sha256sum -c devices/SHA256SUMS
bash tools/ci.sh
```

The two generator commands rewrite the fixtures and schemas from the models. `git diff --exit-code` then fails if any file changed, so a model change that was not matched by new fixtures cannot pass. `tools/ci.sh` runs the tests, the scrub check (no addresses, home paths or secrets in tracked files), the vendor check, and a build that is installed in a clean virtual environment and imported. It reads `PYTHON` for that environment (for example `PYTHON=python3.12 bash tools/ci.sh`).

## Versioning, licence, credits, contributing

The major version equals the wire `VERSION`. A new optional field, a new fixture or a new device profile is a minor change. A changed UUID, a removed field, a field that becomes required, or a changed byte in an existing fixture or profile is a major change. See [CHANGELOG.md](CHANGELOG.md).

All of it is Apache-2.0: the schemas, the fixtures, the profiles and the Python code. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [CREDITS.md](CREDITS.md). The name Texzel and the logo follow [TRADEMARKS.md](TRADEMARKS.md).

Contributions are welcome under the CLA. Read [CONTRIBUTING.md](CONTRIBUTING.md) and [CLA.md](CLA.md) first.
