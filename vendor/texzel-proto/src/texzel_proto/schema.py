"""Write the JSON schemas next to the models: `python -m texzel_proto.schema` (add `--check` to only compare)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .models import KINDS, json_schema

DIR = Path(__file__).parent / "schemas"


def render(kind: str) -> str:
    return json.dumps(json_schema(kind), indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    check = "--check" in argv
    bad = []
    DIR.mkdir(exist_ok=True)
    for kind in KINDS:
        path = DIR / f"{kind}.json"
        text = render(kind)
        if check:
            if not path.exists() or path.read_text() != text:
                bad.append(kind)
        else:
            path.write_text(text)
    if bad:
        print("out of date:", ", ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
