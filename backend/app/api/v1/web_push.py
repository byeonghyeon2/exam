import base64
import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.auth import require_admin
from app.core.config import get_settings
from app.db.session import get_db
from app.models.entities import User, WebPushSubscription
from app.services.web_push import push_ready, validate_endpoint

router = APIRouter(prefix="/admin/push")
Db = Annotated[Session, Depends(get_db)]


def active_admin(user: Annotated[User | None, Depends(require_admin)]) -> User:
    if user is None or not user.is_active or user.role != "admin":
        raise HTTPException(403, "활성 관리자 계정이 필요합니다")
    return user


Admin = Annotated[User, Depends(active_admin)]


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=128)
    auth: str = Field(min_length=1, max_length=64)

    @field_validator("p256dh", "auth")
    @classmethod
    def valid_key(cls, value, info):
        try:
            raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
            if len(raw) != (65 if info.field_name == "p256dh" else 16):
                raise ValueError()
        except Exception as exc:
            raise ValueError("Invalid push key") from exc
        return value


class SubscriptionInput(BaseModel):
    endpoint: str = Field(max_length=4096)
    keys: PushKeys

    @field_validator("endpoint")
    @classmethod
    def endpoint_allowed(cls, value):
        return validate_endpoint(value)


class SubscriptionDelete(BaseModel):
    endpoint: str | None = Field(default=None, max_length=4096)
    id: int | None = None


@router.get("/status")
def status(user: Admin):
    settings = get_settings()
    ready = push_ready(settings)
    return {"ready": ready, "public_key": settings.web_push_vapid_public_key if ready else None}


@router.post("/subscriptions")
def subscribe(data: SubscriptionInput, db: Db, user: Admin):
    if not push_ready():
        raise HTTPException(503, "푸시 알림이 설정되지 않았습니다")
    digest = hashlib.sha256(data.endpoint.encode()).hexdigest()
    item = db.scalar(select(WebPushSubscription).where(WebPushSubscription.endpoint_hash == digest))
    if item and item.user_id != user.id:
        raise HTTPException(409, "다른 계정에 등록된 구독입니다")
    if item is None:
        item = WebPushSubscription(user_id=user.id, endpoint_hash=digest, endpoint=data.endpoint)
        db.add(item)
    item.p256dh, item.auth, item.active = data.keys.p256dh, data.keys.auth, True
    try:
        db.commit()
    except IntegrityError:
        # Concurrent registration may win the unique endpoint race. Do not let a
        # SQL exception containing subscription credentials reach request logs.
        db.rollback()
        raise HTTPException(409, "구독이 변경되었습니다. 다시 시도해 주세요.") from None
    return {"id": item.id, "active": item.active}


@router.delete("/subscriptions")
def unsubscribe(data: SubscriptionDelete, db: Db, user: Admin):
    if data.id is None and data.endpoint is None:
        raise HTTPException(422, "구독 ID 또는 endpoint가 필요합니다")
    query = select(WebPushSubscription).where(WebPushSubscription.user_id == user.id)
    if data.id is not None:
        query = query.where(WebPushSubscription.id == data.id)
    if data.endpoint is not None:
        query = query.where(WebPushSubscription.endpoint_hash == hashlib.sha256(data.endpoint.encode()).hexdigest())
    item = db.scalar(query)
    if item:
        item.active = False
        db.commit()
    return {"status": "deleted"}
