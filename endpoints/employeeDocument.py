from pathlib import Path
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

import security
from database import get_db
from models.employeeDetails import nc_EmployeeDetails
from models.employeeDocument import nc_EmployeeDocument
from schemas.employeeDocument import DocumentListResponse, DocumentWriteResponse, parse_document_type
from services.personal_info import (
    actor_id,
    assert_can_access_employee,
    finalize_update,
    not_deleted,
    owned_row,
    resolve_employee,
    track,
)
from services.uploads import DOCUMENT_MAX_BYTES, read_upload, resolve_stored_file, save_bytes

router = APIRouter()


def _data(row: nc_EmployeeDocument) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "document_type": row.document_type,
        "original_name": row.original_name,
        "content_type": row.content_type,
    }


@router.post("/employeeDocuments", response_model=DocumentWriteResponse)
def uploadEmployeeDocument(
    document_type: str = Form(...),
    file: UploadFile = File(...),
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        try:
            parsed_type = parse_document_type(document_type)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        employee = resolve_employee(current_user, db, employee_code)
        data, kind, content_type = read_upload(file, DOCUMENT_MAX_BYTES, {"jpg", "png", "webp", "pdf"})
        relative = save_bytes(employee.employee_code, "documents", kind, data)
        original = Path(file.filename).name if file.filename else None
        created = nc_EmployeeDocument(
            employee_code=employee.employee_code,
            job_code=employee.job_code,
            document_type=parsed_type,
            file_path=relative,
            original_name=original,
            content_type=content_type,
            created_by=actor_id(current_user),
            deleted=False,
        )
        db.add(created)
        db.commit()
        db.refresh(created)
        return {
            "status": "success",
            "message": "Document uploaded successfully",
            "tid": str(created.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error uploading document: {exc}")


@router.get("/employeeDocuments", response_model=DocumentListResponse)
def listEmployeeDocuments(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        rows = (
            db.query(nc_EmployeeDocument)
            .filter(
                nc_EmployeeDocument.job_code == employee.job_code,
                not_deleted(nc_EmployeeDocument.deleted),
            )
            .all()
        )
        return {
            "status": "success",
            "message": "Documents fetched successfully",
            "documents": [_data(row) for row in rows],
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching documents: {exc}")


@router.get("/employeeDocuments/{document_id}")
def downloadEmployeeDocument(
    document_id: UUID,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        document = (
            db.query(nc_EmployeeDocument)
            .filter(nc_EmployeeDocument.tid == document_id, not_deleted(nc_EmployeeDocument.deleted))
            .first()
        )
        if document is None:
            raise HTTPException(status_code=404, detail="Document not found")
        employee = (
            db.query(nc_EmployeeDetails)
            .filter(
                nc_EmployeeDetails.employee_code == document.employee_code,
                not_deleted(nc_EmployeeDetails.deleted),
            )
            .first()
        )
        if employee is None:
            raise HTTPException(status_code=404, detail="Employee profile not found")
        assert_can_access_employee(current_user, db, employee)
        path = resolve_stored_file(employee.employee_code, document.file_path)
        return FileResponse(
            path=str(path),
            media_type=document.content_type or "application/octet-stream",
            filename=document.original_name or path.name,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error downloading document: {exc}")


@router.delete("/employeeDocuments", response_model=DocumentWriteResponse)
def deleteEmployeeDocument(
    tid: UUID = Query(...),
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_EmployeeDocument, tid, employee, "Document")
        changed = []
        track(current, "deleted", True, changed)
        finalize_update(current, changed, actor_id(current_user), "document", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Document deleted successfully",
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error deleting document: {exc}")
