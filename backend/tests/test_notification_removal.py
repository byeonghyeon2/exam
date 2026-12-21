"""Retired incident inbox/push must not affect reports, notices, or reviews."""
import tomllib
from pathlib import Path

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app


def test_retired_notification_routes_are_not_registered():
    paths = set(create_app(Settings(auth_required=False)).openapi()['paths'])
    assert not any(path.startswith(('/api/v1/admin/notifications', '/api/v1/admin/push')) for path in paths)
    assert '/api/v1/admin/question-reviews/{audit_id}/restore' in paths
    assert '/api/v1/questions/{question_id}/reports' in paths
    assert '/api/v1/admin/notices' in paths


def test_retired_notification_runtime_models_and_configuration_are_removed():
    assert not {'exam_admin_notifications', 'exam_web_push_subscriptions', 'exam_web_push_deliveries'} & set(Base.metadata.tables)
    assert not any(name.startswith('web_push_') for name in Settings.model_fields)


def test_backend_no_longer_depends_on_web_push():
    project = tomllib.loads((Path(__file__).parents[1] / 'pyproject.toml').read_text(encoding='utf-8'))
    assert not any(dependency.lower().startswith('pywebpush') for dependency in project['project']['dependencies'])
