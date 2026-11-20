"""Payslip assistant chat and private PDF download."""

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

import security
from database import get_db
from schemas.ai.payslip import PayslipChatRequest, PayslipChatResponse
from services.ai.payslip.access import authorize_payslip_user
from services.ai.payslip.chat import reply_to_payslip_message
from services.ai.payslip.drive import stream_configured_payslip

router = APIRouter()


def active_signed_in_user(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Resolve the Nucleus JWT to an active user. Chat does not use the email allowlist."""
    return security.get_request_user(current_user, db)


def authorized_payslip_user(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Resolve the Nucleus JWT to a user, then apply the payslip email allowlist."""
    user = security.get_request_user(current_user, db)
    authorize_payslip_user(user)
    return user


@router.post("/ai/payslip/chat", response_model=PayslipChatResponse)
def payslip_chat(
    body: PayslipChatRequest,
    payslip_user=Depends(active_signed_in_user),
):
    """Answer one payslip message. Authorization runs before the model is called."""
    del payslip_user
    return reply_to_payslip_message(body.message, body.history)


@router.get("/ai/payslip/download")
def payslip_download(payslip_user=Depends(authorized_payslip_user)):
    """Stream the configured private PDF. Drive is contacted only after authorization."""
    del payslip_user
    filename, chunks = stream_configured_payslip()
    return StreamingResponse(
        chunks,
        media_type="application/pdf",
        headers={
            "Content-Type": "application/pdf",
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store, private, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Content-Type-Options": "nosniff",
        },
    )
