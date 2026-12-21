from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.entities import AdminNotification
from app.services.notifications import notify_admin, record_server_failure


def test_duplicate_application_incidents_share_one_unread_thread():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        first = notify_admin(db, kind='server_error', title='서버 오류', message='안전한 오류 안내', dedup_key='same-error')
        db.commit()
        first.read_at = first.last_seen_at
        db.commit()
        again = notify_admin(db, kind='server_error', title='서버 오류', message='안전한 오류 안내', dedup_key='same-error')
        db.commit()
        assert again.id == first.id
        assert again.occurrence_count == 2
        assert again.read_at is None
        assert len(list(db.scalars(select(AdminNotification)))) == 1
    engine.dispose()


def test_error_collection_uses_safe_route_and_status_not_exception_text():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        record_server_failure('POST', '/questions/{question_id}/explanation/generate', 503, 'req-1', factory=lambda: db)
        item = db.scalar(select(AdminNotification))
        assert item is not None
        assert item.kind == 'server_error'
        assert '503' in item.message
        assert 'req-1' in item.message
        assert 'OPENAI_API_KEY' not in item.message
    engine.dispose()


def test_failed_error_recording_never_raises_a_second_application_error():
    def broken_factory():
        raise RuntimeError('secret connection details')
    assert record_server_failure('GET', '/test', 500, 'req-1', factory=broken_factory) is None


def test_inbox_failure_rolls_back_only_the_notification_savepoint(monkeypatch):
    import app.services.notifications as service
    from app.models.entities import AppSetting

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(AppSetting(key='core-write', value_json={'preserved': True}))
        def broken(*args, **kwargs):
            db.add(AppSetting(key='notification-side-effect', value_json={}))
            db.flush()
            raise RuntimeError('do not expose secret')
        monkeypatch.setattr(service, '_notify_admin', broken)
        assert notify_admin(db, kind='server_error', title='title', message='safe', dedup_key='test') is None
        db.commit()
        assert db.get(AppSetting, 'core-write').value_json == {'preserved': True}
        assert db.get(AppSetting, 'notification-side-effect') is None
    engine.dispose()


def test_incident_routes_require_a_real_administrator_and_server_ids_are_trusted(monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.core.config import Settings, get_settings
    from app.db import session as session_module
    from app.db.session import get_db
    from app.main import create_app
    from app.models.entities import User
    from app.services.auth import create_session

    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    settings = Settings(auth_required=True)
    with factory() as db:
        admin, learner = User(username='admin-fixture', password_hash='fixture', role='admin'), User(username='learner-fixture', password_hash='fixture', role='user')
        db.add_all([admin, learner])
        db.flush()
        _, admin_token = create_session(db, admin, settings)
        _, learner_token = create_session(db, learner, settings)
        db.commit()
    def override_db():
        with factory() as db:
            yield db
    monkeypatch.setattr(session_module, 'SessionLocal', factory)
    application = create_app(settings)
    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_settings] = lambda: settings
    @application.get('/api/v1/failure-fixture')
    def fail():
        raise RuntimeError('fixture error')
    with TestClient(application) as client:
        assert client.get('/api/v1/admin/notifications').status_code in (401, 403)
        client.cookies.set('certexam_session', learner_token)
        assert client.get('/api/v1/admin/notifications').status_code == 403
        assert client.post('/api/v1/admin/question-reviews/1/restore', json={'expected_current_fingerprint': '0'*64, 'confirmation': True}).status_code == 403
        client.cookies.set('certexam_session', admin_token)
        assert client.get('/api/v1/failure-fixture', headers={'x-request-id': 'PRIVATE_CLIENT_TOKEN'}).status_code == 500
        page = client.get('/api/v1/admin/notifications').json()
        assert page['unread_count'] == 1
        assert 'PRIVATE_CLIENT_TOKEN' not in page['items'][0]['message']
        assert client.post(f"/api/v1/admin/notifications/{page['items'][0]['id']}/read").status_code == 200
        assert client.get('/api/v1/admin/notifications').json()['unread_count'] == 0
    disabled = create_app(Settings(auth_required=False))
    disabled.dependency_overrides[get_db] = override_db
    disabled.dependency_overrides[get_settings] = lambda: Settings(auth_required=False)
    with TestClient(disabled) as client:
        assert client.get('/api/v1/admin/notifications').status_code == 403
    engine.dispose()
