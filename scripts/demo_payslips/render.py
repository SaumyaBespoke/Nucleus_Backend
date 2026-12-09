"""Render demo payslip PDFs from the retired Nucleus payslip template.

Standalone: imports nothing from the backend. Needs ``jinja2`` and
``playwright`` (with its Chromium), which this repository's environment does
not install. ``scripts/seed_demo_payslips.py`` runs it with another Python
that has them::

    <python-with-jinja2-and-playwright> scripts/demo_payslips/render.py <jobs.json>

``jobs.json`` is a list of ``{"output": "<pdf path>", "context": {...}}``.
The context keys are the template variables documented at the top of
``templates/payslip.html``. Rendering matches the retired
``payslips/render_payslip.py``: logo embedded as a data URI, CSS added to the
page, print media, A4, backgrounds on, 14 mm margins.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright

TEMPLATES = Path(__file__).resolve().parent / "templates"


def render_html(context: dict) -> str:
    logo = base64.b64encode((TEMPLATES / "logo.jpeg").read_bytes()).decode("ascii")
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html", "xml"]))
    return env.get_template("payslip.html").render(**context, logo_uri=f"data:image/jpeg;base64,{logo}")


async def render_all(jobs: list[dict]) -> None:
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            for job in jobs:
                out = Path(job["output"])
                out.parent.mkdir(parents=True, exist_ok=True)
                tmp = out.with_suffix(".tmp.pdf")
                page = await browser.new_page()
                try:
                    await page.set_content(render_html(job["context"]), wait_until="networkidle")
                    await page.add_style_tag(path=str(TEMPLATES / "payslip.css"))
                    await page.emulate_media(media="print")
                    await page.pdf(
                        path=str(tmp),
                        format="A4",
                        print_background=True,
                        margin={"top": "14mm", "right": "14mm", "bottom": "14mm", "left": "14mm"},
                    )
                finally:
                    await page.close()
                tmp.replace(out)
                print(f"rendered {out}")
        finally:
            await browser.close()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    jobs = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    if os.name == "nt":
        loop = asyncio.ProactorEventLoop()
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(render_all(jobs))
        finally:
            loop.close()
    else:
        asyncio.run(render_all(jobs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
