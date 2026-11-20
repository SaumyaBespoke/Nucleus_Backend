from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, UUID4


class NotificationItem(BaseModel):
    notification_code: str
    notification_type: str
    title: str
    body: str
    resource_code: str
    delivery_status: str
    email_delivery_status: str
    email_sent_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    read_at: Optional[datetime] = None


class NotificationListResponse(BaseModel):
    status: str
    message: str
    total: int
    offset: int
    limit: int
    notifications: List[NotificationItem]


class MarkNotificationReadRequest(BaseModel):
    notification_code: UUID4


class MarkNotificationReadResponse(BaseModel):
    status: str
    message: str
    notification_code: str
    read_at: datetime
