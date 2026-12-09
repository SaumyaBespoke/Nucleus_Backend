"""Unified Nucleus assistant. The Payslip routes stay on their own module."""

import os
import threading
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import security
from database import get_db
from schemas.ai.assistant import (
    AssistantChatRequest,
    AssistantChatResponse,
    ConfirmationResponse,
    ConfirmationResultUnion,
    ConsumeConfirmationRequest,
    HrLeaveRequestsResponse,
    ManagerLeaveApprovalsResponse,
    TeamBalancesResponse,
    TeamMembersResponse,
    ConversationHistoryResponse,
    CreateConversationResponse,
    RecentConversationsResponse,
    PayslipActionResponse,
    NameChangeRequestsResponse,
)
from services.ai.confirmation import (
    CONVERSATION_UNAVAILABLE,
    ConversationUnavailable,
    bind_conversation,
    clear_confirmation_context,
    confirmation_failure,
    ensure_conversation,
    execute_confirmation,
    take_confirmation,
)
from services.ai.errors import rollback_session
from services.ai.graph import run_assistant
from services.rate_limit import limiter
from services.ai.leave.policy_qa import bind_policy_cache, clear_policy_cache
from services.ai.memory import (
    HISTORY_PAGE_LIMIT,
    append_messages,
    bind_memory_context,
    clear_memory_context,
    harvest_context,
    list_messages,
    list_recent_conversations,
    load_context,
    load_model_history,
    merge_context,
    save_context,
    take_context_updates,
)
from services.ai.leave.team_actions import (
    clear_team_balances,
    clear_team_members,
    take_team_balances,
    take_team_members,
)
from services.ai.leave.approval_actions import (
    clear_manager_leave_approvals,
    take_manager_leave_approvals,
)
from services.ai.leave.hr_report_actions import (
    clear_hr_leave_requests,
    take_hr_leave_requests,
)
from services.ai.employee.name_change_actions import (
    clear_name_change_requests,
    take_name_change_requests,
)
from services.ai.payslip.actions import clear_payslip_action, take_payslip_action
from services.ai.employee.photo_action import clear_photo_action, take_photo_action, wants_photo_upload


router = APIRouter()


@router.post("/ai/conversations", response_model=CreateConversationResponse)
def create_conversation(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Issue a new conversation for the signed-in member."""
    user = security.get_request_user(current_user, db)
    member_id = UUID(str(user.user_id))
    try:
        conversation_id = ensure_conversation(member_id, None)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="AI assistant is unavailable") from exc
    return CreateConversationResponse(conversation_id=conversation_id)


@router.get("/ai/conversations", response_model=RecentConversationsResponse)
def recent_conversations(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    limit: int = Query(default=3, ge=1, le=10),
):
    """Return the signed-in member's most recent chats (three by default)."""
    user = security.get_request_user(current_user, db)
    member_id = UUID(str(user.user_id))
    try:
        conversations = list_recent_conversations(member_id, limit=limit)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="AI assistant is unavailable") from exc
    return RecentConversationsResponse(conversations=conversations)


@router.get(
    "/ai/conversations/{conversation_id}/messages",
    response_model=ConversationHistoryResponse,
)
def conversation_history(
    conversation_id: UUID,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=HISTORY_PAGE_LIMIT),
):
    """Return a page of persisted turns for an owned conversation."""
    user = security.get_request_user(current_user, db)
    member_id = UUID(str(user.user_id))
    try:
        page = list_messages(
            member_id,
            conversation_id,
            offset=offset,
            limit=limit,
        )
    except ConversationUnavailable as exc:
        raise HTTPException(status_code=404, detail=CONVERSATION_UNAVAILABLE) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="AI assistant is unavailable") from exc
    return ConversationHistoryResponse(**page)


def _env_slots() -> int:
    try:
        return max(1, int(os.getenv("AI_MAX_CONCURRENT_TURNS", "").strip() or 8))
    except ValueError:
        return 8


# H-03: at most this many chat turns run at once in this process, so slow AI calls can
# never take every worker thread or database connection. Extra turns get 429 at once.
_TURN_SLOTS = threading.BoundedSemaphore(_env_slots())
_CHAT_TOO_FAST = "You're sending messages faster than the assistant can answer. Please wait a moment and try again."
_CHAT_BUSY = "The assistant is busy right now. Please try again in a moment."


@router.post("/ai/chat", response_model=AssistantChatResponse)
def nucleus_chat(
    body: AssistantChatRequest,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Answer one HRMS request. Rate limited per user (H-02) and capped per process (H-03)."""
    user = security.get_request_user(current_user, db)
    decision = limiter.check_chat(user.user_id)
    if not decision.allowed:
        raise HTTPException(status_code=429, detail=_CHAT_TOO_FAST,
                            headers={"Retry-After": str(decision.retry_after)})
    if not _TURN_SLOTS.acquire(blocking=False):
        raise HTTPException(status_code=429, detail=_CHAT_BUSY, headers={"Retry-After": "5"})
    try:
        return _chat_turn(body, current_user, db)
    finally:
        _TURN_SLOTS.release()


def _chat_turn(body: AssistantChatRequest, current_user: dict, db: Session):
    """Answer one HRMS request. A proposal does not perform a write."""
    user = security.get_request_user(current_user, db)
    member_id = UUID(str(user.user_id))
    try:
        conversation_id = ensure_conversation(member_id, body.conversation_id)
        stored_history = load_model_history(member_id, conversation_id)
        context = load_context(member_id, conversation_id)
    except ConversationUnavailable as exc:
        raise HTTPException(status_code=404, detail=CONVERSATION_UNAVAILABLE) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="AI assistant is unavailable") from exc
    bind_conversation(conversation_id)
    bind_memory_context()
    bind_policy_cache(context)
    clear_payslip_action()
    clear_hr_leave_requests()
    clear_name_change_requests()
    clear_manager_leave_approvals()
    clear_team_members()
    clear_team_balances()
    clear_photo_action()
    try:
        message = run_assistant(
            body.message,
            stored_history,
            current_user,
            db,
            context=context,
        )
        grant = take_confirmation()
        confirmation = None
        if grant is not None and grant.conversation_id == conversation_id:
            harvest_context(grant.preview)
            confirmation = ConfirmationResponse(
                token=grant.token,
                conversation_id=grant.conversation_id,
                expires_at=grant.expires_at,
                preview=grant.preview,
            )
        hr_leave_data = take_hr_leave_requests()
        hr_leave_requests = (
            HrLeaveRequestsResponse(**hr_leave_data)
            if hr_leave_data is not None
            else None
        )
        balances_data = take_team_balances()
        team_leave_balances = TeamBalancesResponse(**balances_data) if balances_data is not None else None
        team_data = take_team_members()
        team_members = TeamMembersResponse(**team_data) if team_data is not None else None
        approvals_data = take_manager_leave_approvals()
        manager_leave_approvals = (
            ManagerLeaveApprovalsResponse(**approvals_data)
            if approvals_data is not None
            else None
        )
        name_change_data = take_name_change_requests()
        name_change_requests = (
            NameChangeRequestsResponse(**name_change_data)
            if name_change_data is not None
            else None
        )
        payslip_grant = take_payslip_action()
        payslip_action = None
        if payslip_grant is not None:
            harvest_context(
                {
                    "pay_period": payslip_grant.pay_period,
                }
            )
            payslip_action = PayslipActionResponse(
                intent=payslip_grant.intent,
                payslip_code=payslip_grant.payslip_code,
                pay_period=payslip_grant.pay_period,
                has_document=payslip_grant.has_document,
                view_url=payslip_grant.view_url,
            )
        updates = take_context_updates()
        if updates:
            try:
                save_context(
                    member_id,
                    conversation_id,
                    merge_context(context, updates),
                )
            except ConversationUnavailable as exc:
                raise HTTPException(status_code=404, detail=CONVERSATION_UNAVAILABLE) from exc
            except SQLAlchemyError as exc:
                raise HTTPException(status_code=503, detail="AI assistant is unavailable") from exc
        try:
            append_messages(
                member_id,
                conversation_id,
                [
                    {"role": "user", "text": body.message},
                    {"role": "assistant", "text": message},
                ],
            )
        except ConversationUnavailable as exc:
            raise HTTPException(status_code=404, detail=CONVERSATION_UNAVAILABLE) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(status_code=503, detail="AI assistant is unavailable") from exc
        return AssistantChatResponse(
            message=message,
            conversation_id=conversation_id,
            confirmation=confirmation,
            payslip_action=payslip_action,
            hr_leave_requests=hr_leave_requests,
            name_change_requests=name_change_requests,
            manager_leave_approvals=manager_leave_approvals,
            team_members=team_members,
            team_leave_balances=team_leave_balances,
            profile_photo_upload=take_photo_action() or wants_photo_upload(body.message),
        )
    finally:
        clear_confirmation_context()
        clear_payslip_action()
        clear_hr_leave_requests()
        clear_manager_leave_approvals()
        clear_team_members()
        clear_team_balances()
        clear_memory_context()
        clear_policy_cache()
        clear_name_change_requests()
        clear_photo_action()


@router.post(
    "/ai/confirmations/consume",
    response_model=ConfirmationResultUnion,
)
def consume_confirmation(
    body: ConsumeConfirmationRequest,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Consume one confirmation and run its stored mutation."""
    user = security.get_request_user(current_user, db)
    member_id = UUID(str(user.user_id))
    try:
        result = execute_confirmation(
            db,
            member_id=member_id,
            token=body.token,
            conversation_id=body.conversation_id,
            reason=body.reason,
        )
    except Exception as exc:
        rollback_session(db)
        raise confirmation_failure(exc) from exc
    return result
