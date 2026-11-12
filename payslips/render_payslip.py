import argparse
import base64
import json
import os
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = ROOT / "templates"
OUTPUT_DIR = ROOT / "output"
LOGO_PATH = TEMPLATES_DIR / "logo.jpeg"


def money(amount: float, currency_symbol: str = "₹") -> str:
    # Simple, locale-agnostic formatting for demo purposes.
    return f"{currency_symbol}{amount:,.2f}"


def to_words_demo(amount: float) -> str:
    # Stub for demo. Real implementation should convert numbers to words properly.
    return f"{money(amount)} only"


def _safe_float(value: Any) -> float:
    if value in (None, ""):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _mask_account_number(account_number: Optional[str]) -> str:
    if not account_number:
        return "N/A"
    digits = str(account_number).strip()
    if len(digits) <= 4:
        return f"XXXX-{digits}"
    return f"XXXX-XXXX-XXXX-{digits[-4:]}"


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
            {"label": "Income tax", "amount_formatted": money(4500.00)},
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


def fetch_payslip_payload(api_url: str, token: str, timeout_seconds: int = 30) -> dict:
    request = urllib.request.Request(
        api_url,
        method="GET",
        headers={
            "accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        return json.loads(response.read().decode("utf-8"))


def _pick_payslip_record(api_payload: dict, employee_code: Optional[int]) -> dict:
    records = api_payload.get("response", [])
    if not records:
        raise ValueError("No payslip records found in API response.")
    if employee_code is None:
        return records[0]
    for item in records:
        comp = item.get("compensation", {}) or {}
        if comp.get("employee_code") == employee_code:
            return item
    raise ValueError(f"No payslip record found for employee_code={employee_code}.")


def build_context_from_api(api_payload: dict, period_label: str, employee_code: Optional[int]) -> dict:
    selected = _pick_payslip_record(api_payload, employee_code)
    employee = selected.get("employeeDetails", {}) or {}
    compensation = selected.get("compensation", {}) or {}
    bank = selected.get("bank", {}) or {}

    basic_salary = _safe_float(compensation.get("basic_salary"))
    hra = _safe_float(compensation.get("hra"))
    special_allowance = _safe_float(compensation.get("special_allowance"))
    bonus = _safe_float(compensation.get("bonus"))
    pf = _safe_float(compensation.get("pf"))
    professional_tax = _safe_float(compensation.get("professional_tax"))
    tds = _safe_float(compensation.get("tds"))
    net_pay = _safe_float(compensation.get("net_pay"))

    gross = basic_salary + hra + special_allowance + bonus
    deductions = pf + professional_tax + tds

    month_start = f"{period_label}-01"
    month_end = f"{period_label}-30"
    payment_date = compensation.get("crdate_time", month_end)
    if isinstance(payment_date, str) and "T" in payment_date:
        payment_date = payment_date.split("T")[0]

    full_name = employee.get("full_name")
    if not full_name:
        first = employee.get("first_name") or ""
        middle = employee.get("middle_name") or ""
        last = employee.get("last_name") or ""
        full_name = " ".join(part for part in [first, middle, last] if part).strip() or "N/A"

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
            "full_name": full_name,
            "employee_code": str(compensation.get("employee_code") or "N/A"),
            "department": employee.get("department") or "N/A",
            "designation": employee.get("designation") or "N/A",
            "location": employee.get("location") or "N/A",
            "pan": (selected.get("identification") or {}).get("pan") or bank.get("pan") or bank.get("pan_number") or "N/A",
            "uan": (selected.get("identification") or {}).get("uan") or bank.get("uan") or bank.get("uan_number") or "N/A",
            "bank_name": bank.get("bankName") or "N/A",
            "bank_account_masked": _mask_account_number(bank.get("accountNumber")),
        },
        "period": {
            "label": period_label,
            "start_date": month_start,
            "end_date": month_end,
            "paid_days": "30.0",
            "lop_days": "0.0",
            "payment_date": payment_date,
        },
        "earnings_rows": [
            {"label": "Basic", "amount_formatted": money(basic_salary)},
            {"label": "HRA", "amount_formatted": money(hra)},
            {"label": "Special Allowance", "amount_formatted": money(special_allowance)},
            {"label": "Bonus", "amount_formatted": money(bonus)},
        ],
        "deductions_rows": [
            {"label": "PF (Employee)", "amount_formatted": money(pf)},
            {"label": "Professional Tax", "amount_formatted": money(professional_tax)},
            {"label": "TDS", "amount_formatted": money(tds)},
        ],
        "totals": {
            "gross_formatted": money(gross),
            "deductions_formatted": money(deductions),
            "net_formatted": money(net_pay),
            "net_in_words": to_words_demo(net_pay),
        },
        "meta": {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        },
    }


def render_html(context: dict) -> str:
    logo_uri = ""
    if LOGO_PATH.exists():
        encoded = base64.b64encode(LOGO_PATH.read_bytes()).decode("ascii")
        logo_uri = f"data:image/jpeg;base64,{encoded}"
    render_context = {**context, "logo_uri": logo_uri}
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("payslip.html")
    return template.render(**render_context)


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
    parser = argparse.ArgumentParser(description="Render payslip HTML/CSS to PDF.")
    parser.add_argument("--period", default="2026-03", help="Pay period label in YYYY-MM format.")
    parser.add_argument("--html", action="store_true", help="Also write an HTML preview into testing/output/.")
    parser.add_argument(
        "--source",
        choices=["dummy", "api"],
        default="api",
        help="Payslip data source. Use 'api' for live endpoint integration.",
    )
    parser.add_argument(
        "--api-url",
        default="http://127.0.0.1:8000/api/1.0/getAllPayslips",
        help="Payslip API URL used when --source=api.",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("PAYSLIP_BEARER_TOKEN", ""),
        help="Bearer token used when --source=api. Can also be set via PAYSLIP_BEARER_TOKEN env var.",
    )
    parser.add_argument(
        "--employee-code",
        type=int,
        default=None,
        help="Optional employee_code filter when API returns multiple records.",
    )
    args = parser.parse_args()

    ensure_dirs()

    if args.source == "api":
        if not args.token:
            raise ValueError("Missing token. Pass --token or set PAYSLIP_BEARER_TOKEN.")
        payload = fetch_payslip_payload(api_url=args.api_url, token=args.token)
        context = build_context_from_api(payload, args.period, args.employee_code)
    else:
        context = build_dummy_context(args.period)
    html = render_html(context)

    css_path = TEMPLATES_DIR / "payslip.css"
    filename_prefix = "payslip_api" if args.source == "api" else "payslip_dummy"
    out_pdf_path = OUTPUT_DIR / f"{filename_prefix}_{args.period}.pdf"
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
    

