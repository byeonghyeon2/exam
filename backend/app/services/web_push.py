"""Transactional outbox for best-effort admin push; the inbox remains authoritative."""
import json
import logging
import secrets
from datetime import UTC, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select, update

from app.core.config import get_settings
from app.db.base import utcnow
from app.models.entities import AdminNotification, User, WebPushDelivery, WebPushSubscription

logger = logging.getLogger(__name__)


def validate_endpoint(endpoint: str) -> str:
    try:
        url = urlsplit(endpoint)
        host = url.hostname or ""
        allowed = host in {"fcm.googleapis.com", "web.push.apple.com"} or (
            host.endswith(".push.services.mozilla.com")
            and host != ".push.services.mozilla.com"
        )
        if (url.scheme != "https" or not allowed or url.username or url.password
                or url.port is not None or url.fragment or not url.path
                or any(c.isspace() or ord(c) < 32 for c in endpoint)
                or "\\" in endpoint or len(endpoint) > 4096):
            raise ValueError("Unsupported push endpoint")
    except (ValueError, TypeError) as exc:
        raise ValueError("Unsupported push endpoint") from exc
    return endpoint


def push_ready(settings=None) -> bool:
    settings = settings or get_settings()
    if not (settings.web_push_vapid_public_key and settings.web_push_vapid_subject
            and settings.web_push_vapid_private_key_file):
        return False
    try:
        import pywebpush  # noqa: F401 -- optional until deployment installs/configures it
        return Path(settings.web_push_vapid_private_key_file).is_file()
    except (ImportError, OSError):
        return False


def enqueue_push(db, notification) -> None:
    """Never commit the caller's transaction or make inbox availability depend on push."""
    if not push_ready():
        return
    try:
        # Flush notification before the savepoint; notify_admin already owns that write.
        with db.begin_nested():
            subscriptions = db.scalars(select(WebPushSubscription).join(
                User, User.id == WebPushSubscription.user_id
            ).where(WebPushSubscription.active.is_(True), User.is_active.is_(True), User.role == "admin"))
            window = int(utcnow().timestamp()) // 900
            for subscription in subscriptions:
                existing = db.scalar(select(WebPushDelivery).where(
                    WebPushDelivery.subscription_id == subscription.id,
                    WebPushDelivery.notification_id == notification.id,
                ).order_by(WebPushDelivery.created_at.desc()).limit(1))
                last_at = existing.created_at if existing else None
                if last_at is not None and last_at.tzinfo is None:
                    last_at = last_at.replace(tzinfo=UTC)
                if last_at is None or utcnow() - last_at >= timedelta(minutes=15):
                    db.add(WebPushDelivery(subscription_id=subscription.id,
                        notification_id=notification.id, window=window))
            db.flush()
    except Exception:  # noqa: BLE001 -- push must not break the authoritative inbox
        # Intentionally do not log endpoints, keys, payloads, or provider response bodies.
        logger.warning("Push enqueue unavailable; administrator inbox remains authoritative")


def _send(subscription, payload, settings):
    import requests
    from pywebpush import webpush

    class NoRedirectSession(requests.Session):
        def request(self, *args, **kwargs):
            kwargs["allow_redirects"] = False
            return super().request(*args, **kwargs)

    with NoRedirectSession() as session:
        session.trust_env = False
        response = webpush(subscription_info=subscription, data=json.dumps(payload),
            vapid_private_key=settings.web_push_vapid_private_key_file,
            vapid_claims={"sub": settings.web_push_vapid_subject},
            requests_session=session, timeout=10, ttl=3600)
        if not 200 <= response.status_code < 300:
            error = RuntimeError("Push provider rejected delivery")
            error.response = response
            raise error


def deliver_push_batch(session_factory, settings=None, sender=None, now=None) -> int:
    """Claim before I/O; expiring leases recover crashes (at-least-once delivery)."""
    settings = settings or get_settings()
    if not push_ready(settings):
        return 0
    sender = sender or _send
    now = now or utcnow()
    processed = 0
    with session_factory() as db:
        ids = list(db.scalars(select(WebPushDelivery.id).where(
            WebPushDelivery.state.in_(["pending", "leased"]),
            WebPushDelivery.available_at <= now).order_by(WebPushDelivery.id).limit(5)))
    for delivery_id in ids:
        token = secrets.token_hex(16)
        with session_factory() as db:
            result = db.execute(update(WebPushDelivery).where(
                WebPushDelivery.id == delivery_id,
                WebPushDelivery.state.in_(["pending", "leased"]),
                WebPushDelivery.available_at <= now,
            ).values(state="leased", lease_token=token, attempts=WebPushDelivery.attempts + 1,
                     available_at=now + timedelta(seconds=120)))
            db.commit()
            if result.rowcount != 1:
                continue
            delivery = db.get(WebPushDelivery, delivery_id)
            subscription = db.get(WebPushSubscription, delivery.subscription_id)
            user = db.get(User, subscription.user_id) if subscription else None
            notification = db.get(AdminNotification, delivery.notification_id)
            if (delivery.attempts > 5 or not subscription or not subscription.active
                    or not user or not user.is_active or user.role != "admin" or not notification):
                delivery.state = "failed"
                db.commit()
                continue
            info = {"endpoint": subscription.endpoint,
                    "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth}}
            payload = {"title": "합격비서 관리자 알림", "body": "새 관리자 알림이 있습니다.",
                       "url": "/admin/notifications", "tag": f"admin-notification-{notification.id}"}
            subscription_id = subscription.id
        status = None
        try:
            validate_endpoint(info["endpoint"])
            sender(info, payload, settings)
        except Exception as exc:  # noqa: BLE001 -- provider failure is handled by durable retry
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", 0)
        with session_factory() as db:
            delivery = db.get(WebPushDelivery, delivery_id)
            if delivery.lease_token != token:
                continue
            if status is None:
                delivery.state = "sent"
            elif status in (404, 410):
                db.get(WebPushSubscription, subscription_id).active = False
                delivery.state = "failed"
            elif delivery.attempts >= 5 or (400 <= status < 500 and status != 429):
                delivery.state = "failed"
            else:
                delivery.state = "pending"
                delivery.available_at = now + timedelta(seconds=min(3600, 30 * 2 ** delivery.attempts))
            db.commit()
        processed += 1
    return processed
