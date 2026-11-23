import base64
import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright
import asyncio


ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = ROOT / "templates"
LOGO_PATH = TEMPLATES_DIR / "logo.jpeg"


MONEY = Decimal("0.01")


def _as_decimal(value: Any) -> Decimal:
    if value in (None, ""):
        return Decimal("0")
    try:
        return Decimal(str(value)).quantize(MONEY, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Payslip snapshot contains an invalid monetary amount") from exc


def money(amount: Decimal | int | str | None, currency_symbol: str = "₹") -> str:
    return f"{currency_symbol}{_as_decimal(amount):,.2f}"


def net_pay_caption(amount: Decimal | int | str | None) -> str:
    """Return the numeric net-pay caption required by the existing template."""
    return f"{money(amount)} only"


def build_context_from_payslip_snapshot(snapshot: dict) -> dict:
    """Adapt one stored Payslip JSON snapshot to the existing PDF template."""
    employee = snapshot.get("employee", {}) or {}
    period = snapshot.get("period", {}) or {}
    totals = snapshot.get("totals", {}) or {}

    def format_rows(rows: list[dict]) -> list[dict]:
        return [
            {
                "label": row.get("label", "N/A"),
                "amount_formatted": money(row.get("amount")),
            }
            for row in rows
        ]

    gross = _as_decimal(totals.get("gross_earnings"))
    deductions = _as_decimal(totals.get("total_deductions"))
    net_pay = _as_decimal(totals.get("net_pay"))
    return {
        "employer": snapshot.get("employer", {}) or {},
        "employee": employee,
        "period": period,
        "earnings_rows": format_rows(snapshot.get("earnings", []) or []),
        "deductions_rows": format_rows(snapshot.get("deductions", []) or []),
        "employer_contributions_rows": format_rows(snapshot.get("employer_contributions", []) or []),
        "totals": {
            "gross_formatted": money(gross),
            "deductions_formatted": money(deductions),
            "net_formatted": money(net_pay),
            "net_in_words": net_pay_caption(net_pay),
        },
        "meta": snapshot.get("meta", {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}),
    }

def render_template(template_name: str, context: dict) -> str:
    """Render one payroll document template with the shared company logo."""
    logo_uri = ""
    if LOGO_PATH.exists():
        encoded = base64.b64encode(LOGO_PATH.read_bytes()).decode("ascii")
        logo_uri = f"data:image/jpeg;base64,{encoded}"
    render_context = {**context, "logo_uri": logo_uri}
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template(template_name)
    return template.render(**render_context)


def render_html(context: dict) -> str:
    """Render the existing monthly-payslip template."""
    return render_template("payslip.html", context)


def render_pdf(html: str, css_path: Path, out_pdf_path: Path) -> None:
    """Render a PDF using Playwright with a subprocess-capable Windows event loop."""

    async def _render() -> None:
        async with async_playwright() as p:
            chrome_candidates = (
                os.getenv("PAYSLIP_CHROME_EXECUTABLE"),
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            )
            chrome_executable = next(
                (path for path in chrome_candidates if path and Path(path).is_file()),
                None,
            )
            browser = (
                await p.chromium.launch(executable_path=chrome_executable)
                if chrome_executable
                else await p.chromium.launch()
            )
            try:
                page = await browser.new_page()
                await page.set_content(html, wait_until="networkidle")
                await page.add_style_tag(path=str(css_path))
                await page.emulate_media(media="print")
                out_pdf_path.parent.mkdir(parents=True, exist_ok=True)
                await page.pdf(
                    path=str(out_pdf_path),
                    format="A4",
                    print_background=True,
                    margin={
                        "top": "14mm",
                        "right": "14mm",
                        "bottom": "14mm",
                        "left": "14mm",
                    },
                )
            finally:
                await browser.close()

    if os.name == "nt":
        # AnyIO executes synchronous FastAPI endpoints in worker threads.
        # Use Proactor explicitly because Windows Selector loops do not
        # support the subprocess required by Playwright.
        loop = asyncio.ProactorEventLoop()
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(_render())
        finally:
            loop.close()
            asyncio.set_event_loop(None)
    else:
        asyncio.run(_render())
