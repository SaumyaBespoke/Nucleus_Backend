import argparse
import os
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = ROOT / "templates"
OUTPUT_DIR = ROOT / "output"


def money(amount: float, currency_symbol: str = "₹") -> str:
    # Simple, locale-agnostic formatting for demo purposes.
    return f"{currency_symbol}{amount:,.2f}"


def to_words_demo(amount: float) -> str:
    # Stub for demo. Real implementation should convert numbers to words properly.
    return f"{money(amount)} only"


def build_dummy_context(period_label: str) -> dict:
    gross = 85000.00
    deductions = 9500.00
    net = gross - deductions

    return {
        "employer": {
            "name": "Bespoke Technology co",
            "address_lines": [
                "4th Floor, Testing Park",
                "Test nagar Phase 1, Bangalore, KA 560062",
                "India",
            ],
        },
        "employee": {
            "full_name": "Varun H",
            "employee_code": "EMP-000123",
            "department": "Engineering",
            "designation": "Software Engineer",
            "location": "Bangalore",
            "pan": "ABCDE1234F",
            "uan": "123456789012",
            "bank_name": "HDFC Bank",
            "bank_account_masked": "XXXX-XXXX-XXXX-0420",
        },
        "period": {
            "label": period_label,
            "start_date": f"{period_label}-01",
            "end_date": f"{period_label}-30",
            "paid_days": "30.0",
            "lop_days": "0.0",
            "payment_date": f"{period_label}-31",
        },
        "earnings_rows": [
            {"label": "Basic", "amount_formatted": money(40000.00)},
            {"label": "HRA", "amount_formatted": money(20000.00)},
            {"label": "Special Allowance", "amount_formatted": money(20000.00)},
            {"label": "Bonus", "amount_formatted": money(5000.00)},
        ],
        "deductions_rows": [
            {"label": "PF (Employee)", "amount_formatted": money(4800.00)},
            {"label": "Professional Tax", "amount_formatted": money(200.00)},
            {"label": "TDS", "amount_formatted": money(4500.00)},
        ],
        "totals": {
            "gross_formatted": money(gross),
            "deductions_formatted": money(deductions),
            "net_formatted": money(net),
            "net_in_words": to_words_demo(net),
        },
        "meta": {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        },
    }


def render_html(context: dict) -> str:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("payslip.html")
    return template.render(**context)


def ensure_dirs() -> None:
    (ROOT / "templates").mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def write_preview_html(html: str, out_path: Path) -> None:
    out_path.write_text(html, encoding="utf-8")


def render_pdf(html: str, css_path: Path, out_pdf_path: Path) -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(html, wait_until="networkidle")
        page.add_style_tag(path=str(css_path))
        page.emulate_media(media="print")
        out_pdf_path.parent.mkdir(parents=True, exist_ok=True)
        page.pdf(
            path=str(out_pdf_path),
            format="A4",
            print_background=True,
            margin={"top": "14mm", "right": "14mm", "bottom": "14mm", "left": "14mm"},
        )
        browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Render a dummy payslip HTML/CSS to PDF.")
    parser.add_argument("--period", default="2026-03", help="Pay period label in YYYY-MM format.")
    parser.add_argument("--html", action="store_true", help="Also write an HTML preview into testing/output/.")
    args = parser.parse_args()

    ensure_dirs()

    context = build_dummy_context(args.period)
    html = render_html(context)

    css_path = TEMPLATES_DIR / "payslip.css"
    out_pdf_path = OUTPUT_DIR / f"payslip_dummy_{args.period}.pdf"
    out_html_path = OUTPUT_DIR / f"payslip_preview_{args.period}.html"

    if args.html:
        write_preview_html(html, out_html_path)

    render_pdf(html, css_path, out_pdf_path)
    print(f"Wrote PDF: {out_pdf_path}")
    if args.html:
        print(f"Wrote HTML preview: {out_html_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

