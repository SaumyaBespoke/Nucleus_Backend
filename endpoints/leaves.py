"""Employee and manager leave routes.

The caller is the authenticated member. Actor kind, submission time, and
cancellation ``as_of`` are chosen by the server. Employment dates are read
from the employee record and are not accepted on these routes.
"""

import uuid
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

import security
from database import get_db
from endpoints.leave_http import actor_id, invoke
from schemas.leave_documents import (
    EmploymentFactsResponse,
    PolicyDocumentResponse,
    PolicyDocumentTextResponse,
)
from schemas.leave_requests import (
    ApplyLeaveBody,
    ApprovalItemResponse,
    BalanceResponse,
    CancelLeaveBody,
    CancellationResponse,
    DecisionBody,
    DecisionResponse,
    HistoryItemResponse,
    RequestDetailResponse,
    SubmittedRequestResponse,
)
from schemas.leave_encashment import EncashmentSummaryResponse
from services.leave.balance_service import list_balances
from services.leave.encashment_service import POLICY_NOTE, own_encashment
from services.leave.employment_service import read_own_employment
from services.leave.policy_document_service import (
    PolicyDocumentError,
    PolicyDocumentBytes,
    download_policy_document,
    list_policy_documents,
    read_policy_document,
)
from services.leave.policy_sync_service import synchronize_master_leave_policy
from services.leave.decision_service import decide, list_approvals
from services.leave.identity import resolve_active_employee
from services import policy_library as library
from endpoints.policies import file_response as policy_file_response
from services.leave.request_service import (
    cancel_request,
    get_own_request,
    list_own_requests,
    submit_request,
)

router = APIRouter()


@router.get("/leaves/balances", response_model=list[BalanceResponse])
def list_leave_balances(
    leave_year: int | None = Query(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    year = datetime.now(timezone.utc).year if leave_year is None else leave_year

    def _load():
        employee = resolve_active_employee(db, member_id)
        return list_balances(db, job_code=employee.job_code, leave_year=year)

    return list(invoke(db, _load))


@router.get("/leaves/encashment", response_model=EncashmentSummaryResponse)
def my_leave_encashment(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """The signed-in employee's EL position, the 60-day maximum and pending encashment."""
    member_id = actor_id(current_user)

    def _load():
        employee = resolve_active_employee(db, member_id)
        return own_encashment(db, employee.job_code)

    summary = invoke(db, _load)
    return EncashmentSummaryResponse.model_validate(summary).model_copy(update={"policy_note": POLICY_NOTE})


@router.post("/leaves/requests", response_model=SubmittedRequestResponse)
def apply_for_leave(
    body: ApplyLeaveBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: submit_request(
            db,
            member_id=member_id,
            type_code=body.type_code,
            start_date=body.start_date,
            end_date=body.end_date,
            portion=body.portion,
            reason=body.reason,
        ),
    )


@router.get("/leaves/requests", response_model=list[HistoryItemResponse])
def list_leave_requests(
    leave_year: int | None = Query(default=None),
    status: str | None = Query(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return list(
        invoke(
            db,
            lambda: list_own_requests(
                db,
                member_id=member_id,
                leave_year=leave_year,
                status=status,
            ),
        )
    )


@router.get(
    "/leaves/requests/{leave_request_code}",
    response_model=RequestDetailResponse,
)
def read_leave_request(
    leave_request_code: uuid.UUID,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: get_own_request(
            db,
            member_id=member_id,
            leave_request_code=leave_request_code,
        ),
    )


@router.post(
    "/leaves/requests/{leave_request_code}/cancellations",
    response_model=CancellationResponse,
)
def cancel_leave_request(
    leave_request_code: uuid.UUID,
    body: CancelLeaveBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: cancel_request(
            db,
            leave_request_code=leave_request_code,
            actor_user_id=member_id,
            session_ids=body.session_ids,
            reason=body.reason,
        ),
    )


@router.get("/leaves/approvals", response_model=list[ApprovalItemResponse])
def list_leave_approvals(
    status: str | None = Query(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return list(
        invoke(
            db,
            lambda: list_approvals(db, actor_user_id=member_id, status=status),
        )
    )


@router.post(
    "/leaves/requests/{leave_request_code}/decision",
    response_model=DecisionResponse,
)
def decide_leave_request(
    leave_request_code: uuid.UUID,
    body: DecisionBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: decide(
            db,
            leave_request_code=leave_request_code,
            actor_user_id=member_id,
            actor_kind="manager",
            decision=body.decision,
            comment=body.comment,
            reason=body.reason,
        ),
    )


@router.get("/leaves/employment", response_model=EmploymentFactsResponse)
def read_employment(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Return the caller's employee master data.

    The values come from ``nc_employee_details``. This route does not
    change them.
    """

    member_id = actor_id(current_user)
    return invoke(db, lambda: read_own_employment(db, member_id))


@router.get("/leaves/policy-documents", response_model=list[PolicyDocumentResponse])
def list_hr_policy_documents(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """List policy documents: the policy published in Nucleus first, then Drive files.

    When a policy has been published in Nucleus, a missing or unreachable
    Drive folder no longer hides it.
    """

    member_id = actor_id(current_user)
    library.require_reader(current_user, db)
    version = library.current_version(db)
    if version is None:
        return list(invoke(db, lambda: list_policy_documents(db, member_id)))
    nucleus = [{
        "file_id": f"{library.FILE_ID_PREFIX}{version.version_id}",
        "name": version.title,
        "mime_type": version.mime_type,
        "modified_at": version.created_at.isoformat() if version.created_at else None,
    }]
    try:
        with db.begin_nested():
            drive = list_policy_documents(db, member_id)
    except Exception:
        drive = []
    return nucleus + [item for item in drive]

@router.post("/leaves/policy-documents/sync")
def sync_hr_policy_document(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Manually synchronize the master leave policy. HR Admin only."""

    member_id = actor_id(current_user)

    # Enforce the role using the authenticated database user.
    security.require_roles(current_user, db, (security.HR_ADMIN,))

    try:
        return synchronize_master_leave_policy(
            db,
            actor_user_id=member_id,
        )
    except PolicyDocumentError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc),
        ) from exc

@router.get(
    "/leaves/policy-documents/{file_id}",
    response_model=PolicyDocumentTextResponse,
)
def read_hr_policy_document(
    file_id: str,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Download one policy file and return its extracted text.

    The text explains the policy. Leave balances and approvals continue to
    use the leave policy tables.
    """

    member_id = actor_id(current_user)
    version = _nucleus_version(current_user, db, file_id)
    if version is not None:
        return {
            "file_id": file_id,
            "name": version.title,
            "mime_type": version.mime_type,
            "modified_at": version.created_at.isoformat() if version.created_at else None,
            "text": version.extracted_text,
        }
    return invoke(db, lambda: read_policy_document(db, member_id, file_id))


def _nucleus_version(current_user: dict, db, file_id: str):
    """A Nucleus policy version for ``nucleus-<id>`` file ids.

    Everyone may open the current version; only Super Admin and HR Admin may
    open earlier versions. Other ids return None (Google Drive files).

    A bare ``nucleus-`` (no id) means the current policy: chat replies saved before the reply
    clean-up stopped removing the id from policy links still carry that form, and a chat answer
    only ever links to the current policy.
    """
    if not str(file_id).startswith(library.FILE_ID_PREFIX):
        return None
    viewer = library.require_reader(current_user, db)
    if str(file_id) == library.FILE_ID_PREFIX:
        version = library.current_version(db)
        if version is None:
            raise HTTPException(status_code=404, detail="No policy file has been published in Nucleus yet.")
        return version
    version = library.version_for_file_id(db, file_id)
    if version is None:
        raise HTTPException(
            status_code=404,
            detail="This policy link is not valid. Open the current policy from the HR Policies page.",
        )
    if not version.is_current and not library.can_manage(viewer):
        raise HTTPException(
            status_code=404,
            detail="This policy version has been replaced. Open the current policy from the HR Policies page.",
        )
    return version


def _policy_file_response(document: PolicyDocumentBytes, *, as_attachment: bool) -> Response:
    disposition = "attachment" if as_attachment else "inline"
    filename = document.download_filename
    ascii_name = filename.encode("ascii", "ignore").decode("ascii").strip() or "policy-document"
    headers = {
        "Content-Disposition": (
            f"{disposition}; filename=\"{ascii_name}\"; "
            f"filename*=UTF-8''{quote(filename)}"
        ),
        "Cache-Control": "no-store, private, max-age=0",
        "Pragma": "no-cache",
        "Expires": "0",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(content=document.content, media_type=document.mime_type, headers=headers)


@router.get("/leaves/policy-documents/{file_id}/file")
def view_hr_policy_document_file(
    file_id: str,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Serve the original policy document for authenticated inline viewing."""

    version = _nucleus_version(current_user, db, file_id)
    if version is not None:
        return policy_file_response(version, download=False)
    member_id = actor_id(current_user)
    document = invoke(db, lambda: download_policy_document(db, member_id, file_id))
    return _policy_file_response(document, as_attachment=False)


@router.get("/leaves/policy-documents/{file_id}/download")
def download_hr_policy_document_file(
    file_id: str,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Serve the original policy document as an authenticated download."""

    version = _nucleus_version(current_user, db, file_id)
    if version is not None:
        return policy_file_response(version, download=True)
    member_id = actor_id(current_user)
    document = invoke(db, lambda: download_policy_document(db, member_id, file_id))
    return _policy_file_response(document, as_attachment=True)
