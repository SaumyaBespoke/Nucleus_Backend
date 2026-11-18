"""In-app notification routes for the authenticated login."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

import security
from database import get_db
from endpoints.leave_http import actor_id, invoke
from schemas.notifications import NotificationResponse
from services.leave.notification_service import list_notifications, mark_notification_read

router = APIRouter()


@router.get("/notifications", response_model=list[NotificationResponse])
def get_notifications(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return list(invoke(db, lambda: list_notifications(db, user_id=member_id)))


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
    return invoke(
        db,
        lambda: mark_notification_read(
            db, user_id=member_id, notification_id=notification_id
        ),
    )
