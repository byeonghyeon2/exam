"""Only explanation integrity and idle-session fixes extend the pre-release app."""
from sqlalchemy import select
from test_reviewed_explanation_bindings import case as binding_case

from app.api.v1.router import admin_question_review_detail
from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.models.entities import QuestionReviewAudit

case = binding_case


def test_no_added_restore_or_notification_features():
    paths = set(create_app(Settings(auth_required=False)).openapi()['paths'])
    assert '/api/v1/questions/{question_id}/explanation' in paths
    assert '/api/v1/questions/{question_id}/explanation/generate' in paths
    assert '/api/v1/auth/session/activity' in paths
    assert '/api/v1/admin/notices' in paths
    assert not any(p.startswith(('/api/v1/admin/notifications', '/api/v1/admin/push')) or p.endswith('/restore') for p in paths)
    assert not {'exam_admin_notifications', 'exam_web_push_subscriptions', 'exam_web_push_deliveries'} & set(Base.metadata.tables)
    assert 'before_snapshot_json' not in QuestionReviewAudit.__table__.columns


def test_baseline_review_ui_can_read_previously_appended_audits(case):
    db, q = case
    for batch in ('older', 'latest'):
        db.add(QuestionReviewAudit(question_id=q.id, audit_batch=batch, disposition='corrected', audit_status='confirmed', issue_summary=batch, correction_summary=batch, content_fingerprint=batch))
    db.commit()
    latest = db.scalars(select(QuestionReviewAudit).order_by(QuestionReviewAudit.id.desc())).first()
    detail = admin_question_review_detail(q.id, db, 'TEST')
    assert detail['issue_summary'] == latest.issue_summary
    assert not {'before_snapshot', 'after_snapshot', 'can_restore'} & set(detail)
