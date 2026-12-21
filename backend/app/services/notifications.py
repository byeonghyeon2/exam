"""Administrator-only application incident inbox; no external delivery or secrets."""
import hashlib
import logging
from collections.abc import Callable

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.models.entities import AdminNotification

logger = logging.getLogger(__name__)


def notify_admin(db: Session, *, kind: str, title: str, message: str, dedup_key: str,
                 question_id: int | None = None) -> AdminNotification | None:
    """Isolate inbox/queue failures from the core question report transaction."""
    try:
        with db.begin_nested():
            item = _notify_admin(db, kind=kind, title=title, message=message,
                                 dedup_key=dedup_key, question_id=question_id)
            from app.services.web_push import enqueue_push
            enqueue_push(db, item)
            return item
    except Exception:  # noqa: BLE001 - isolated best-effort incident side effect.
        logger.warning('Administrator notification could not be persisted')
        return None


def _notify_admin(db: Session, *, kind: str, title: str, message: str, dedup_key: str,
                  question_id: int | None = None) -> AdminNotification:
    """Join the caller's transaction. Repeated events reopen one shared thread."""
    key = hashlib.sha256(dedup_key.encode('utf-8')).hexdigest()
    item = db.scalar(select(AdminNotification).where(AdminNotification.dedup_key == key).with_for_update())
    now = utcnow()
    if item is None:
        try:
            with db.begin_nested():
                item = AdminNotification(kind=kind, severity='error' if kind == 'server_error' else 'warning',
                                         title=title[:255], message=message[:2000], dedup_key=key,
                                         question_id=question_id, occurrence_count=1,
                                         first_seen_at=now, last_seen_at=now)
                db.add(item)
                db.flush()
            return item
        except IntegrityError:
            item = db.scalar(select(AdminNotification).where(AdminNotification.dedup_key == key).with_for_update())
            if item is None:
                raise
    db.execute(update(AdminNotification).where(AdminNotification.id == item.id).values(
        occurrence_count=AdminNotification.occurrence_count + 1, last_seen_at=now,
        read_at=None, message=message[:2000],
    ))
    db.refresh(item)
    return item


def record_server_failure(method: str, route: str, status_code: int, request_id: str,
                          *, factory: Callable[[], Session] | None = None) -> None:
    """Best effort: incident persistence must never break the failed request again."""
    try:
        if factory is None:
            from app.db.session import SessionLocal
            factory = SessionLocal
        with factory() as db:
            notify_admin(db, kind='server_error', title='합격비서 요청 처리 오류',
                         message=f'{method} {route} · HTTP {status_code} · 요청 추적 ID: {request_id}',
                         dedup_key=f'server:{method}:{route}:{status_code}')
            db.commit()
    except Exception:  # noqa: BLE001 - notification failure must not cascade into the original request.
        # Do not copy exception strings/SQL/credentials into notification payloads.
        logger.warning('Application incident could not be persisted')
