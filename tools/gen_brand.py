"""Makes the files that carry the name from the brand source (texzel_tray/brand.json), or checks that they are up to date.

    python3 tools/gen_brand.py                     write design/tray/index.html and the two .desktop files in packaging/
    python3 tools/gen_brand.py --check             fail if one of them is stale
    python3 tools/gen_brand.py --brand F --out D   the same for another brand file F, under the folder D (the swap test)

The templates are design/tray/index.html.in, packaging/tray.desktop.in and packaging/tray-pair.desktop.in.
"""

from __future__ import annotations

import argparse
import html
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from texzel_tray import brand  # noqa: E402


def fill(template: str, b: brand.Brand, escape=lambda s: s) -> str:
    values = {"name": b.name, "tray_name": b.tray_name, "slug": b.slug, "command": b.command, "link_scheme": b.link_scheme, "example_host": b.example_host,
              "mime_types": "".join(f"x-scheme-handler/{s};" for s in (b.link_scheme,))}
    for key, value in values.items():
        template = template.replace("{{%s}}" % key, escape(value))
    return template


def outputs(b: brand.Brand) -> dict[str, str]:
    def read(rel: str) -> str:
        return (ROOT / rel).read_text(encoding="utf-8")

    return {
        "design/tray/index.html": fill(read("design/tray/index.html.in"), b, html.escape),
        f"packaging/{b.command}.desktop": fill(read("packaging/tray.desktop.in"), b),
        f"packaging/{b.command}-pair.desktop": fill(read("packaging/tray-pair.desktop.in"), b),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--brand")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    # The committed files always come from the real brand source, never from TRAY_BRAND_FILE.
    b = brand.load(args.brand) if args.brand else brand.load()
    base = Path(args.out) if args.out else ROOT
    stale = []
    for rel, text in outputs(b).items():
        path = base / rel
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                stale.append(rel)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
    if stale:
        print("stale, run python3 tools/gen_brand.py: " + ", ".join(stale), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
