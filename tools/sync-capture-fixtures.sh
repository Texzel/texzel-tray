#!/bin/sh
# Refresh tests/fixtures/capture from the vendored texzel-proto (vendor/texzel-proto, the tag in its VENDOR.toml).
# texzel-proto writes the files with `python -m texzel_proto.capture_fixtures`; the tray only copies them.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
src=$here/vendor/texzel-proto/src/texzel_proto/fixtures/capture
test -d "$src" || { echo "No fixtures at $src" >&2; exit 1; }
rm -rf "$here/tests/fixtures/capture"
mkdir -p "$here/tests/fixtures/capture"
cp -r "$src/." "$here/tests/fixtures/capture/"
echo "Copied $src"
