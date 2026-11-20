"""Generate one immutable PDF from an already-calculated payslip snapshot."""

from pathlib import Path

from payslips.render_payslip import ROOT as PAYSLIP_ROOT
from payslips.render_payslip import build_context_from_payslip_snapshot, render_html, render_pdf
from services.payroll.storage.config import PROJECT_ROOT, local_storage_root

PAYSLIP_STORAGE_ROOT = local_storage_root()


def generate_payslip_pdf(snapshot: dict, pay_period: str, payslip_code: str) -> str:
    """Render one payslip directly below its monthly private-storage folder."""
    output_path = PAYSLIP_STORAGE_ROOT / pay_period / f"{payslip_code}.pdf"
    html = render_html(build_context_from_payslip_snapshot(snapshot))
    temporary_path = output_path.with_suffix(".tmp.pdf")
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        render_pdf(html, PAYSLIP_ROOT / "templates" / "payslip.css", temporary_path)
        temporary_path.replace(output_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise
    try:
        return output_path.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(output_path)


def delete_generated_payslip(relative_or_absolute_path: str | None) -> None:
    """Best-effort cleanup when the database transaction cannot be saved."""
    if not relative_or_absolute_path:
        return
    path = Path(relative_or_absolute_path)
    resolved = path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()
    try:
        resolved.relative_to(PAYSLIP_STORAGE_ROOT)
        resolved.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
