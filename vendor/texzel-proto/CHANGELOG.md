# Changelog

This project follows semantic versioning. The major version equals the wire `VERSION` in `texzel_proto.models`.

A new optional field, a new fixture or a new device profile is a minor change. A changed UUID, a removed field, a field that becomes required, or a changed byte in an existing fixture or device profile is a major change. The firmware embeds the SHA-256 of each device profile, so a profile file never changes by accident: `devices/SHA256SUMS` lists them and a test checks the list.

## 1.0.1

* `texzel_proto.sim.nativesim` no longer has a default firmware path. It needs the `TEXZEL_FIRMWARE` environment variable or `NativeRecorder(..., firmware=path)`, and raises `FileNotFoundError` with a message that names both when neither is set. A test checks the message.
* The README diagrams are Mermaid blocks. Both were rendered with mermaid-cli.
* No schema, fixture, table or device profile changed. `devices/SHA256SUMS` still matches.

## 1.0.0

First release as its own repository. The code, the schemas, the fixtures, the device profiles and the tests come from the Texzel server repository (`texzel_server/protocol/`, `devices/`, `tools/simdevice/` and `tests/`), with these changes:

* The import name is `texzel_proto`. The device simulator is `texzel_proto.sim`.
* The `$id` of each schema uses the fixed word `texzel`. It no longer reads the product brand, because a wire id must not change when the screen brand changes. The schema files are byte for byte the same as before.
* `texzel_proto.devicecaps` is a copy of `texzel_ext.devicecaps` from the Texzel Extension SDK. The SDK will import it from here in a later release.
* Fixtures, tables, schemas and device profiles keep their exact bytes. A test and `devices/SHA256SUMS` check this.
* The whole repository is Apache-2.0, including the Python models and the generators.
* The tests that need the Texzel server (the HTTP routes for capture and the command signing) stay in the server repository.
