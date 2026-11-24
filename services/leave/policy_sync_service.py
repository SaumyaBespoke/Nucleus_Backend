
"""Manual HR Admin synchronization of the master leave-policy document."""

import hashlib
import json
from datetime import datetime, timezone

import security
from models.leave_policy_document import (
    nc_leave_policy_document,
    nc_leave_policy_sync_history,
)
from services.leave.policy_document_service import (
    PolicyDocumentError,
    PolicyDocumentForbidden,
    drive_from_environment,
    list_policy_documents,
    read_policy_document_detail,
)


def _parse_drive_timestamp(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _passage_data(passages):
    return [
        {
            "text": passage.text,
            "page": passage.page,
            "section": passage.section,
        }
        for passage in passages
    ]


def _record_failure(
    session,
    actor_user_id,
    started_at,
    error,
    drive_file_id=None,
    document_name=None,
    previous_hash=None,
    new_hash=None,
):
    """Persist a failed attempt without changing the active policy."""
    session.rollback()

    history = nc_leave_policy_sync_history(
        status="failed",
        drive_file_id=drive_file_id,
        document_name=document_name,
        previous_content_hash=previous_hash,
        new_content_hash=new_hash,
        triggered_by=actor_user_id,
        started_at=started_at,
        completed_at=datetime.now(timezone.utc),
        error_message=str(error)[:2000],
    )
    session.add(history)
    session.commit()

def synchronize_master_leave_policy(session, actor_user_id):
    """Fetch, validate and transactionally replace the synchronized master."""

    started_at = datetime.now(timezone.utc)
    drive_file_id = None
    document_name = None
    previous_hash = None
    new_hash = None

    try:
        if not security.is_hr_admin(session, actor_user_id):
            raise PolicyDocumentForbidden("HR Admin access is required")

        gateway = drive_from_environment()

        documents = list_policy_documents(
            session,
            actor_user_id,
            gateway=gateway,
        )

        # The configured folder must contain exactly one document.
        if len(documents) != 1:
            raise PolicyDocumentError(
                "The policy folder must contain exactly one master document. "
                f"Found {len(documents)} documents."
            )

        master = documents[0]
        drive_file_id = master.file_id
        document_name = master.name

        detail = read_policy_document_detail(
            session,
            actor_user_id,
            drive_file_id,
            gateway=gateway,
        )

        if not detail.text or not detail.text.strip():
            raise PolicyDocumentError(
                "The master policy document contains no extractable text."
            )

        passages = _passage_data(detail.passages)

        # Hash the extracted content and its passage structure.
        canonical_content = json.dumps(
            {
                "text": detail.text,
                "passages": passages,
                "structure_uncertain": detail.structure_uncertain,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        new_hash = hashlib.sha256(
            canonical_content.encode("utf-8")
        ).hexdigest()

        existing = (
            session.query(nc_leave_policy_document)
            .filter(
                nc_leave_policy_document.singleton_key == 1
            )
            .with_for_update()
            .one_or_none()
        )

        previous_hash = existing.content_hash if existing else None

        if existing and existing.content_hash == new_hash:
            now = datetime.now(timezone.utc)

            # Content is unchanged, but refresh the source metadata.
            existing.drive_file_id = drive_file_id
            existing.document_name = document_name
            existing.mime_type = detail.mime_type
            existing.drive_modified_at = _parse_drive_timestamp(
                detail.modified_at
            )
            existing.synced_at = now
            existing.synced_by = actor_user_id
            existing.updated_at = now

            session.add(
                nc_leave_policy_sync_history(
                    status="unchanged",
                    drive_file_id=drive_file_id,
                    document_name=document_name,
                    previous_content_hash=previous_hash,
                    new_content_hash=new_hash,
                    triggered_by=actor_user_id,
                    started_at=started_at,
                    completed_at=now,
                )
            )
            session.commit()

            return {
                "status": "unchanged",
                "document_name": document_name,
                "message": (
                    "The master leave policy content is unchanged. "
                    "Its source metadata has been refreshed."
                ),
            }

        now = datetime.now(timezone.utc)

        if existing is None:
            existing = nc_leave_policy_document(
                singleton_key=1,
                drive_file_id=drive_file_id,
                document_name=document_name,
                mime_type=detail.mime_type,
                content_hash=new_hash,
                drive_modified_at=_parse_drive_timestamp(
                    detail.modified_at
                ),
                extracted_text=detail.text,
                passages=passages,
                structure_uncertain=detail.structure_uncertain,
                synced_at=now,
                synced_by=actor_user_id,
                created_at=now,
                updated_at=now,
            )
            session.add(existing)
        else:
            existing.drive_file_id = drive_file_id
            existing.document_name = document_name
            existing.mime_type = detail.mime_type
            existing.content_hash = new_hash
            existing.drive_modified_at = _parse_drive_timestamp(
                detail.modified_at
            )
            existing.extracted_text = detail.text
            existing.passages = passages
            existing.structure_uncertain = detail.structure_uncertain
            existing.synced_at = now
            existing.synced_by = actor_user_id
            existing.updated_at = now

        session.add(
            nc_leave_policy_sync_history(
                status="success",
                drive_file_id=drive_file_id,
                document_name=document_name,
                previous_content_hash=previous_hash,
                new_content_hash=new_hash,
                triggered_by=actor_user_id,
                started_at=started_at,
                completed_at=now,
            )
        )

        session.commit()

        return {
            "status": "success",
            "document_name": document_name,
            "message": "The master leave policy was synchronized successfully.",
        }

    except Exception as exc:
        try:
            _record_failure(
                session,
                actor_user_id,
                started_at,
                exc,
                drive_file_id=drive_file_id,
                document_name=document_name,
                previous_hash=previous_hash,
                new_hash=new_hash,
            )
        except Exception:
            session.rollback()
        raise
