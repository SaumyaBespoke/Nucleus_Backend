"""Notification responses for the authenticated recipient."""

import uuid
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    notification_id: uuid.UUID
    outbox_id: Optional[uuid.UUID] = None
    recipient_user_id: uuid.UUID
    module: str = "lms"
    notification_type: str
    title: str
    body: str
    destination: Optional[str] = None
    resource_key: Optional[str] = None
    leave_request_code: Optional[uuid.UUID] = None
    leave_cancellation_id: Optional[uuid.UUID] = None
    read_at: Optional[datetime] = None
    created_at: datetime


class NotificationListResponse(BaseModel):
    status: str = "success"
    total: int
    unread_count: int
    offset: int
    limit: int
    notifications: List[NotificationResponse]


class NotificationUnreadCountResponse(BaseModel):
    status: str = "success"
    unread_count: int


class MarkAllReadResponse(BaseModel):
    status: str = "success"
    updated_count: int = Field(ge=0)


class ClearNotificationsResponse(BaseModel):
    status: str = "success"
    cleared_count: int = Field(ge=0)
