"""Renders the tray mock to one PNG per screen and per tone (<screen>-dark.png and <screen>-light.png).

    uv run python design/tray/shoot.py <out folder> [scale]

`scale` is the device scale factor (1 by default, 1.5 for a screen at 150%). Uses Playwright (a dev dependency).
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent


def main() -> None:
    out = Path(sys.argv[1])
    scale = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1700, "height": 900}, device_scale_factor=scale)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto((HERE / "index.html").resolve().as_uri())
        for tone in ("dark", "light"):
            page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", tone)
            for fig in page.query_selector_all("figure[data-shot]"):
                fig.query_selector(".win, .menu").screenshot(path=str(out / f"{fig.get_attribute('data-shot')}-{tone}.png"))
        browser.close()
    if errors:
        raise SystemExit("page errors: " + "; ".join(errors))


if __name__ == "__main__":
    main()
