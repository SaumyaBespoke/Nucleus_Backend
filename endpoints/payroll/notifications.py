from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import security
from database import get_db
from models.payroll.notifications import nc_payroll_notification
from schemas.payroll.notifications import (
    MarkNotificationReadRequest,
    MarkNotificationReadResponse,
    NotificationItem,
    NotificationListResponse,
)


router = APIRouter()


@router.get("/getNotifications", response_model=NotificationListResponse)
def getNotifications(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    offset: int = Query(default=0, ge=0, description="Number of notifications to skip"),
    limit: int = Query(default=20, ge=1, le=100, description="Maximum notifications to return"),
):
    """Return only the authenticated user's own notifications."""
    security.get_request_user(current_user, db)

    query = db.query(nc_payroll_notification).filter(nc_payroll_notification.user_id == current_user["member_id"])
    total = query.count()
    notifications = (
        query.order_by(nc_payroll_notification.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return NotificationListResponse(
        status="success",
        message="Notifications fetched successfully",
        total=total,
        offset=offset,
        limit=limit,
        notifications=[
            NotificationItem(
                notification_code=str(notification.notification_code),
                notification_type=notification.notification_type,
                title=notification.title,
                body=notification.body,
                resource_code=str(notification.resource_code),
                delivery_status=notification.delivery_status,
                email_delivery_status=notification.email_delivery_status,
                email_sent_at=notification.email_sent_at,
                created_at=notification.created_at,
                read_at=notification.read_at,
            )
            for notification in notifications
        ],
    )


@router.post("/markNotificationRead", response_model=MarkNotificationReadResponse)
def markNotificationRead(
    notification_request: MarkNotificationReadRequest,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Mark only the signed-in employee's own in-app notification as read."""
    security.get_request_user(current_user, db)
    notification = (
        db.query(nc_payroll_notification)
        .filter(
            nc_payroll_notification.notification_code == notification_request.notification_code,
            nc_payroll_notification.user_id == current_user["member_id"],
        )
        .first()
    )
    if not notification:
        raise HTTPException(status_code=404, detail="Notification not found")
    if notification.read_at is None:
        notification.read_at = datetime.now(timezone.utc)
        try:
            db.commit()
            db.refresh(notification)
        except SQLAlchemyError:
            db.rollback()
            raise
    return MarkNotificationReadResponse(
        status="success",
        message="Notification marked as read",
        notification_code=str(notification.notification_code),
        read_at=notification.read_at,
    )
