"""Notification responses for the authenticated recipient."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    notification_id: uuid.UUID
    outbox_id: uuid.UUID
    recipient_user_id: uuid.UUID
    notification_type: str
    title: str
    body: str
    leave_request_code: uuid.UUID | None
    leave_cancellation_id: uuid.UUID | None
    read_at: datetime | None
    created_at: datetime
