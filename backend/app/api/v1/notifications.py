from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.auth import require_authenticated_admin
from app.db.base import utcnow
from app.db.session import get_db
from app.models.entities import AdminNotification

Db = Annotated[Session, Depends(get_db)]
admin_notifications = APIRouter(prefix='/admin/notifications', dependencies=[Depends(require_authenticated_admin)])


@admin_notifications.get('')
def notifications(db: Db, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=50)):
    rows = db.scalars(select(AdminNotification).order_by(AdminNotification.last_seen_at.desc(), AdminNotification.id.desc())
                      .offset((page - 1) * page_size).limit(page_size))
    fields = ('id', 'kind', 'severity', 'title', 'message', 'question_id', 'occurrence_count', 'first_seen_at', 'last_seen_at', 'read_at')
    return {'items': [{field: getattr(row, field) for field in fields} for row in rows],
            'total': db.scalar(select(func.count(AdminNotification.id))) or 0,
            'unread_count': db.scalar(select(func.count(AdminNotification.id)).where(AdminNotification.read_at.is_(None))) or 0,
            'page': page, 'page_size': page_size}


@admin_notifications.post('/{notification_id}/read')
def mark_read(notification_id: int, db: Db):
    item = db.get(AdminNotification, notification_id)
    if item is None:
        raise HTTPException(404, '알림을 찾을 수 없습니다.')
    item.read_at = utcnow()
    db.commit()
    return {'status': 'read'}
