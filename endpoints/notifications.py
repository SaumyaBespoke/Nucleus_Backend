"""Centralized in-app notification routes for the authenticated login."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

import security
from database import get_db
from endpoints.leave_http import actor_id, invoke
from schemas.notifications import (
    ClearNotificationsResponse,
    MarkAllReadResponse,
    NotificationListResponse,
    NotificationResponse,
    NotificationUnreadCountResponse,
)
from services.notifications import (
    clear_all_notifications,
    clear_notification,
    list_notifications,
    mark_all_notifications_read,
    mark_notification_read,
    unread_notification_count,
)

router = APIRouter()


@router.get("/notifications", response_model=NotificationListResponse)
def get_notifications(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    module: str | None = Query(
        default=None,
        pattern=r"^(lms|payroll|employee_details)$",
    ),
    unread_only: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
):
    member_id = actor_id(current_user)
    page = invoke(
        db,
        lambda: list_notifications(
            db,
            user_id=member_id,
            module=module,
            unread_only=unread_only,
            offset=offset,
            limit=limit,
        ),
    )
    return NotificationListResponse(
        total=page.total,
        unread_count=page.unread_count,
        offset=page.offset,
        limit=page.limit,
        notifications=[NotificationResponse.model_validate(item) for item in page.notifications],
    )


@router.get("/notifications/unread-count", response_model=NotificationUnreadCountResponse)
def get_unread_notification_count(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    count = invoke(db, lambda: unread_notification_count(db, user_id=member_id))
    return NotificationUnreadCountResponse(unread_count=count)


@router.post(
    "/notifications/{notification_id}/read",
    response_model=NotificationResponse,
)
def read_notification(
    notification_id: uuid.UUID,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    record = invoke(
        db,
        lambda: mark_notification_read(
            db, user_id=member_id, notification_id=notification_id
        ),
    )
    return NotificationResponse.model_validate(record)


@router.post("/notifications/read-all", response_model=MarkAllReadResponse)
def read_all_notifications(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    updated = invoke(db, lambda: mark_all_notifications_read(db, user_id=member_id))
    return MarkAllReadResponse(updated_count=updated)


@router.post("/notifications/clear-all", response_model=ClearNotificationsResponse)
def clear_all(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    module: str | None = Query(default=None, pattern=r"^(lms|payroll|employee_details)$"),
):
    """Clear every notification from the signed-in user's own inbox (optionally one module)."""
    member_id = actor_id(current_user)
    cleared = invoke(db, lambda: clear_all_notifications(db, user_id=member_id, module=module))
    return ClearNotificationsResponse(cleared_count=cleared)


@router.post("/notifications/{notification_id}/clear", response_model=ClearNotificationsResponse)
def clear_one(
    notification_id: uuid.UUID,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Clear one notification from the signed-in user's own inbox."""
    member_id = actor_id(current_user)
    cleared = invoke(
        db, lambda: clear_notification(db, user_id=member_id, notification_id=notification_id)
    )
    return ClearNotificationsResponse(cleared_count=cleared)
