"""Persistent single-use confirmations for assistant writes.

Tokens are random and only their SHA-256 hashes are stored. Proposal uses
its own committed transaction. Consumption claims the row in the caller's
transaction and does not commit until the registered handler returns.
"""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import hashlib
import hmac
import json
import logging
import math
import secrets
import uuid
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from database import SessionLocal
from schemas.ai.assistant import validate_confirmation_result
from services.ai.leave.mutations import HANDLERS
from services.leave.decision_service import DecisionError
from services.leave.identity import IdentityError
from services.leave.request_service import RequestError


class ConfirmationResponseInvalid(Exception):
    """Handler returned a payload that cannot be returned to the client.

    Raised before commit so the claim and domain write roll back together.
    """


CONFIRMATION_INVALID = "This confirmation is no longer valid."
CONVERSATION_UNAVAILABLE = "This conversation is not available."
CONFIRMATION_TTL = "300 seconds"

logger = logging.getLogger(__name__)

class ConfirmationInvalid(Exception):
    """The presented confirmation cannot be consumed."""


class ConversationUnavailable(Exception):
    """The conversation was not issued to this member."""


class ConfirmationRejected(Exception):
    """This chat turn cannot create another confirmation."""


class ConfirmationDataError(Exception):
    """The arguments cannot be stored in a JSONB-stable form."""


@dataclass(frozen=True)
class ConfirmationGrant:
    """The token handed to the HTTP response, never to the model."""

    token: str
    conversation_id: UUID
    expires_at: datetime
    preview: dict

    def __repr__(self) -> str:
        return "ConfirmationGrant(hidden)"


@dataclass
class _RequestBox:
    """Mutable request state shared with graph nodes.

    A copied context keeps this object. Replacing the context variable inside
    a node would stay in that copy, so the grant is written onto the box.
    """

    conversation_id: UUID | None = None
    grant: ConfirmationGrant | None = None


_box: ContextVar[_RequestBox | None] = ContextVar("ai_confirmation_box", default=None)
_after_commit: ContextVar[list | None] = ContextVar("ai_confirmation_after_commit", default=None)


PROPOSE_SQL = """
INSERT INTO nc_ai_confirmation (
    confirmation_id,
    token_hash,
    member_id,
    conversation_id,
    tool_name,
    argument_hash,
    argument_document,
    created_at,
    expires_at,
    status,
    consumed_at
) VALUES (
    :confirmation_id,
    :token_hash,
    :member_id,
    :conversation_id,
    :tool_name,
    :argument_hash,
    CAST(:argument_document AS jsonb),
    clock_timestamp(),
    clock_timestamp() + interval '300 seconds',
    'pending',
    NULL
)
RETURNING expires_at
"""

INSERT_CONVERSATION_SQL = """
INSERT INTO nc_ai_conversation (conversation_id, member_id, created_at)
VALUES (:conversation_id, :member_id, clock_timestamp())
"""

OWN_CONVERSATION_SQL = """
SELECT conversation_id
FROM nc_ai_conversation
WHERE conversation_id = :conversation_id
  AND member_id = :member_id
"""

CLAIM_SQL = """
WITH target AS (
    SELECT confirmation_id, tool_name, argument_hash, argument_document
    FROM nc_ai_confirmation
    WHERE token_hash = :token_hash
      AND member_id = :member_id
      AND conversation_id = :conversation_id
      AND status = 'pending'
      AND expires_at > clock_timestamp()
    FOR UPDATE
)
UPDATE nc_ai_confirmation AS confirmation
SET status = 'consumed',
    consumed_at = clock_timestamp(),
    argument_document = NULL
FROM target
WHERE confirmation.confirmation_id = target.confirmation_id
RETURNING target.tool_name, target.argument_hash, target.argument_document
"""


def normalize_arguments(value):
    """Return a JSON value whose form survives a JSONB round trip.

    Non-finite numbers and unsupported types are rejected. Integral floats
    become integers because JSONB stores ``1.0`` as ``1``.
    """
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer() or abs(value) > 2**53:
            raise ConfirmationDataError("unsupported number")
        return int(value)
    if isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value():
            raise ConfirmationDataError("unsupported number")
        return int(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        normalized = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ConfirmationDataError("unsupported key")
            normalized[key] = normalize_arguments(item)
        return normalized
    if isinstance(value, (list, tuple)):
        return [normalize_arguments(item) for item in value]
    raise ConfirmationDataError("unsupported value")


def canonical_json(value) -> str:
    """Serialize arguments with stable key order and compact separators."""
    return json.dumps(
        normalize_arguments(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def argument_digest(value) -> bytes:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).digest()


def _request_box() -> _RequestBox:
    box = _box.get()
    if box is None:
        raise ConfirmationRejected()
    return box


def bind_conversation(conversation_id: UUID) -> None:
    """Attach the verified conversation to this request and clear any grant."""
    _box.set(_RequestBox(conversation_id=conversation_id))


def clear_confirmation_context() -> None:
    _box.set(None)


def take_confirmation() -> ConfirmationGrant | None:
    box = _box.get()
    if box is None or not isinstance(box.grant, ConfirmationGrant):
        return None
    grant = box.grant
    box.grant = None
    return grant


def require_conversation_id() -> UUID:
    conversation_id = _request_box().conversation_id
    if conversation_id is None:
        raise ConfirmationRejected()
    return conversation_id


def _session():
    return SessionLocal()


def ensure_conversation(member_id: UUID, conversation_id: UUID | None) -> UUID:
    """Return a conversation issued to this member.

    A missing id is created and committed. A supplied id is accepted only
    when the stored row belongs to the same member. Missing and foreign ids
    raise the same error.
    """
    session = _session()
    try:
        if conversation_id is None:
            issued = uuid.uuid4()
            session.execute(
                text(INSERT_CONVERSATION_SQL),
                {"conversation_id": issued, "member_id": member_id},
            )
            session.commit()
            return issued
        row = session.execute(
            text(OWN_CONVERSATION_SQL),
            {"conversation_id": conversation_id, "member_id": member_id},
        ).mappings().first()
        if row is None:
            raise ConversationUnavailable()
        return conversation_id
    except ConversationUnavailable:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def propose_confirmation(
    *,
    member_id: UUID,
    conversation_id: UUID,
    tool_name: str,
    arguments: dict,
    preview: dict,
) -> None:
    """Commit one pending confirmation. The token stays in request context."""
    box = _request_box()
    if box.grant is not None:
        raise ConfirmationRejected()
    if tool_name not in HANDLERS:
        raise ConfirmationRejected()
    document = normalize_arguments(arguments)
    digest = argument_digest(document)
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).digest()
    session = _session()
    try:
        row = session.execute(
            text(PROPOSE_SQL),
            {
                "confirmation_id": uuid.uuid4(),
                "token_hash": token_hash,
                "member_id": member_id,
                "conversation_id": conversation_id,
                "tool_name": tool_name,
                "argument_hash": digest,
                "argument_document": canonical_json(document),
            },
        ).mappings().first()
        if row is None or row.get("expires_at") is None:
            raise SQLAlchemyError("confirmation expiry was not assigned")
        expires_at = row["expires_at"]
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    box.grant = ConfirmationGrant(
        token=token,
        conversation_id=conversation_id,
        expires_at=expires_at,
        preview=dict(preview),
    )


def schedule_after_commit(callback) -> None:
    """Run work only after the confirmation transaction commits.

    The callback is not a second database transaction and is not exactly-once.
    A crash after commit can leave the callback unrun.
    """
    pending = _after_commit.get()
    if pending is None:
        raise ConfirmationRejected()
    pending.append(callback)


# Leave requests confirmed from chat need a reason, typed on the Confirm card.
LEAVE_REASON_REQUIRED = "Please add a reason for this leave before confirming."
_REASON_ACTIONS = frozenset({"submit_leave_request", "submit_leave_for_report"})


def _with_reason(tool_name: str, document: dict, reason: str | None) -> dict:
    """Put the card's reason into a leave request; refuse a leave request without one."""
    if tool_name not in _REASON_ACTIONS:
        return document
    text_value = " ".join(str(reason if reason is not None else document.get("reason") or "").split())
    if not text_value:
        from fastapi import HTTPException

        raise HTTPException(status_code=422, detail=LEAVE_REASON_REQUIRED)
    return {**document, "reason": text_value}


def execute_confirmation(
    session, *, member_id: UUID, token: str, conversation_id: UUID, reason: str | None = None
) -> dict:
    """Claim one confirmation and run its handler in the same transaction.

    The caller commits only through this function, after the handler returns.
    Any failure rolls the claim and the handler's work back. Scheduled
    post-commit work runs only after that commit succeeds.
    """
    pending_callbacks: list = []
    after_commit_token = _after_commit.set(pending_callbacks)
    committed = False
    try:
        token_hash = hashlib.sha256(token.encode("utf-8")).digest()
        try:
            owned = session.execute(
                text(OWN_CONVERSATION_SQL),
                {"conversation_id": conversation_id, "member_id": member_id},
            ).mappings().first()
        except SQLAlchemyError:
            session.rollback()
            raise
        if owned is None:
            raise ConfirmationInvalid()
        try:
            claimed = session.execute(
                text(CLAIM_SQL),
                {
                    "token_hash": token_hash,
                    "member_id": member_id,
                    "conversation_id": conversation_id,
                },
            ).mappings().first()
        except SQLAlchemyError:
            session.rollback()
            raise
        if claimed is None:
            raise ConfirmationInvalid()
        document = claimed["argument_document"]
        if isinstance(document, str):
            try:
                document = json.loads(document)
            except json.JSONDecodeError:
                session.rollback()
                raise ConfirmationInvalid()
        try:
            digest = argument_digest(document)
            stored_hash = bytes(claimed["argument_hash"])
        except (ConfirmationDataError, TypeError, ValueError):
            session.rollback()
            raise ConfirmationInvalid()
        if len(stored_hash) != len(digest) or not hmac.compare_digest(stored_hash, digest):
            session.rollback()
            raise ConfirmationInvalid()
        handler = HANDLERS.get(claimed["tool_name"])
        if handler is None:
            session.rollback()
            raise ConfirmationInvalid()
        try:
            # Checked after the stored arguments were verified; a missing reason rolls
            # the claim back so the user can add one and press Confirm again.
            document = _with_reason(claimed["tool_name"], document, reason)
        except Exception:
            session.rollback()
            raise
        try:
            raw_result = handler(session, member_id, document)
            # Validate the HTTP response shape before commit so a ResponseValidationError
            # cannot occur after a successful write, and so a bad payload rolls back the claim.
            try:
                result = validate_confirmation_result(raw_result)
            except ValidationError as exc:
                session.rollback()
                raise ConfirmationResponseInvalid(str(exc)) from exc
            session.commit()
            committed = True
        except ConfirmationResponseInvalid:
            raise
        except Exception:
            session.rollback()
            raise
    finally:
        _after_commit.reset(after_commit_token)
    if committed:
        for callback in pending_callbacks:
            try:
                callback()
            except Exception:
                logger.exception("post-commit confirmation work failed")
    return result


def _safe_domain_detail(exc: BaseException, fallback: str) -> str:
    """Return an allowlisted access sentence or a short domain validation sentence."""
    from services.ai.errors import public_error

    status = getattr(exc, "status_code", None)
    if status in {403, 404, 409}:
        return public_error(exc, fallback)
    detail = " ".join(str(exc).split())
    if (
        not detail
        or len(detail) > 200
        or any(marker in detail.casefold() for marker in ("traceback", "select ", "insert ", "password", "token", "secret"))
    ):
        return fallback
    return detail


def confirmation_failure(exc: BaseException):
    """Map a consumed-write failure to a safe HTTP error."""
    from fastapi import HTTPException

    if isinstance(exc, ConfirmationInvalid):
        return HTTPException(status_code=409, detail=CONFIRMATION_INVALID)
    if isinstance(exc, ConfirmationResponseInvalid):
        # Validation failed before commit; the claim and write were rolled back.
        return HTTPException(
            status_code=500,
            detail="Confirmation result could not be returned; no changes were saved.",
        )
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, (RequestError, DecisionError, IdentityError)):
        fallback = "The leave request could not be completed."
        status = getattr(exc, "status_code", 422)
        return HTTPException(status_code=status, detail=_safe_domain_detail(exc, fallback))
    from services.leave.policy_service import PolicyError

    if isinstance(exc, PolicyError):
        fallback = "The employment update could not be completed."
        status = getattr(exc, "status_code", 422)
        return HTTPException(status_code=status, detail=_safe_domain_detail(exc, fallback))
    return HTTPException(status_code=503, detail="AI assistant is unavailable")
