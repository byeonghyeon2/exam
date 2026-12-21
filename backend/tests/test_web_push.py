from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db.base import Base, utcnow
from app.models.entities import AdminNotification, User, WebPushDelivery, WebPushSubscription
from app.services import web_push


@pytest.mark.parametrize("endpoint", ["http://fcm.googleapis.com/a", "https://localhost/a",
    "https://fcm.googleapis.com.evil.test/a", "https://fcm.googleapis.com:443/a",
    "https://user@fcm.googleapis.com/a", "https://fcm.googleapis.com/a#secret",
    "https://127.0.0.1/a", "https://evil.push.services.mozilla.com.evil.test/a"])
def test_endpoint_rejects_ssrf(endpoint):
    with pytest.raises(ValueError):
        web_push.validate_endpoint(endpoint)


@pytest.mark.parametrize("endpoint", ["https://fcm.googleapis.com/fcm/send/a",
    "https://updates.push.services.mozilla.com/wpush/v2/a", "https://web.push.apple.com/a"])
def test_endpoint_allows_platforms(endpoint):
    assert web_push.validate_endpoint(endpoint) == endpoint


@pytest.fixture
def outbox(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(web_push, "push_ready", lambda settings=None: True)
    with factory() as db:
        user = User(username="push_admin", password_hash="unused", role="admin", is_active=True)
        db.add(user)
        db.flush()
        notification = AdminNotification(kind="ai_error", title="test", message="test", dedup_key="test")
        db.add_all([notification, WebPushSubscription(user_id=user.id, endpoint_hash="hash",
            endpoint="https://fcm.googleapis.com/test", p256dh="key", auth="auth")])
        db.commit()
        web_push.enqueue_push(db, notification)
        web_push.enqueue_push(db, notification)
        db.commit()
    yield factory
    engine.dispose()


def test_dedup_and_database_before_network(outbox):
    calls = []
    def sender(*args):
        with outbox() as db:
            rows = list(db.scalars(select(WebPushDelivery)))
            assert len(rows) == 1
            assert rows[0].state == "leased"
        calls.append(args)
    assert web_push.deliver_push_batch(outbox, sender=sender) == 1
    assert web_push.deliver_push_batch(outbox, sender=sender) == 0
    assert len(calls) == 1


def test_transient_failure_retries_and_expired_subscription(outbox):
    def sender(*args):
        error = RuntimeError("provider body must never be logged")
        error.response = SimpleNamespace(status_code=503)
        raise error
    now = utcnow()
    web_push.deliver_push_batch(outbox, sender=sender, now=now + timedelta(seconds=1))
    with outbox() as db:
        delivery = db.scalar(select(WebPushDelivery))
        assert delivery.state == "pending"
        assert delivery.attempts == 1
    def expired(*args):
        error = RuntimeError()
        error.response = SimpleNamespace(status_code=410)
        raise error
    web_push.deliver_push_batch(outbox, sender=expired, now=now + timedelta(minutes=5))
    with outbox() as db:
        assert db.scalar(select(WebPushSubscription)).active is False
        assert db.scalar(select(WebPushDelivery)).state == "failed"


def test_demoted_admin_not_sent(outbox):
    with outbox() as db:
        db.scalar(select(User)).role = "user"
        db.commit()
    def sender(*args):
        pytest.fail("Must not deliver to demoted admin")
    web_push.deliver_push_batch(outbox, sender=sender)
    with outbox() as db:
        assert db.scalar(select(WebPushDelivery)).state == "failed"


def test_worker_crash_lease_recovery(outbox):
    with outbox() as db:
        delivery = db.scalar(select(WebPushDelivery))
        delivery.state = "leased"
        delivery.available_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert web_push.deliver_push_batch(outbox, sender=lambda *args: None) == 1


def test_subscription_insert_race_is_safe_conflict(monkeypatch):
    from app.api.v1 import web_push as api
    monkeypatch.setattr(api, "push_ready", lambda: True)
    rolled_back = []
    def fail_commit():
        raise IntegrityError("SQL", {"auth": "secret"}, RuntimeError("duplicate"))
    db = SimpleNamespace(scalar=lambda query: None, add=lambda item: None,
        commit=fail_commit, rollback=lambda: rolled_back.append(True))
    data = api.SubscriptionInput.model_construct(endpoint="https://fcm.googleapis.com/test",
        keys=api.PushKeys.model_construct(p256dh="key", auth="secret"))
    with pytest.raises(HTTPException) as exc:
        api.subscribe(data, db, SimpleNamespace(id=1))
    assert exc.value.status_code == 409
    assert "secret" not in str(exc.value)
    assert rolled_back == [True]


def test_requires_real_active_admin():
    from app.api.v1.web_push import active_admin
    for user in (None, SimpleNamespace(is_active=False, role="admin"),
                 SimpleNamespace(is_active=True, role="user")):
        with pytest.raises(HTTPException) as exc:
            active_admin(user)
        assert exc.value.status_code == 403


def test_outbox_failure_does_not_rollback_inbox(outbox):
    WebPushDelivery.__table__.drop(outbox.kw["bind"])
    with outbox() as db:
        notification = db.scalar(select(AdminNotification))
        notification.title = "Inbox update survives unavailable push table"
        web_push.enqueue_push(db, notification)
        db.commit()
    with outbox() as db:
        assert db.scalar(select(AdminNotification)).title == "Inbox update survives unavailable push table"


def test_bounded_retries(outbox):
    with outbox() as db:
        db.scalar(select(WebPushDelivery)).attempts = 4
        db.commit()
    def failing(*args):
        raise OSError("offline")
    web_push.deliver_push_batch(outbox, sender=failing)
    with outbox() as db:
        assert db.scalar(select(WebPushDelivery)).state == "failed"
    assert web_push.deliver_push_batch(outbox, sender=failing, now=utcnow() + timedelta(days=1)) == 0
