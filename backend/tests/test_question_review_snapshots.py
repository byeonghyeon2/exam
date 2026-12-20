from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.v1.router import admin_question_review_detail, admin_question_reviews
from app.db.base import Base
from app.models.entities import (
    Certification,
    Domain,
    Question,
    QuestionAnswerVersion,
    QuestionChoice,
    QuestionExplanation,
    QuestionReviewAudit,
)


@pytest.fixture
def case():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Certification(id=1, certification_code='TEST', name_en='Test', default_question_count=1, default_duration_minutes=1, passing_score=70))
        db.add(Domain(id=1, certification_id=1, domain_code='D1', name_en='Test', exam_weight=100))
        q = Question(id=1, certification_id=1, domain_id=1, question_uid='TEST-1', content_hash='one', question_en='Question', question_ko='문제', question_type='multiple_choice', choices=[QuestionChoice(choice_key='A', text_en='Answer', text_ko='보기', sort_order=1)], answer_versions=[QuestionAnswerVersion(answer_source='admin_final', answers_json=['A'], is_current=True)])
        db.add(q)
        db.add(QuestionExplanation(question_id=1, language='ko', correct_answer_summary='정답', core_reason='이유'))
        db.commit()
        yield db, q
    engine.dispose()


def test_snapshot_is_detached_and_contains_answers_and_explanation(case):
    from app.services.question_review_history import review_snapshot

    db, q = case
    before = review_snapshot(db, q)
    assert before['final_answers'] == ['A']
    assert before['explanation']['core_reason'] == '이유'
    assert before['choices'][0]['text_ko'] == '보기'
    q.question_ko = '수정'
    q.answer_versions[0].answers_json.append('B')
    assert before['question_ko'] == '문제'
    assert before['final_answers'] == ['A']


def test_persisted_snapshots_do_not_follow_live_content(case):
    from app.services.question_review_history import review_snapshot

    db, q = case
    before = review_snapshot(db, q)
    q.question_ko = '수정'
    db.flush()
    after = review_snapshot(db, q)
    audit = QuestionReviewAudit(question_id=q.id, audit_batch='snapshot', disposition='corrected', audit_status='complete', issue_summary='issue', correction_summary='reason', content_fingerprint='snapshot', before_snapshot_json=before, after_snapshot_json=after)
    db.add(audit)
    db.commit()
    q.question_ko = 'later live edit'
    db.commit()
    detail = admin_question_review_detail(q.id, db, certification_code='TEST', audit_id=audit.id)
    assert detail['before_snapshot']['question_ko'] == '문제'
    assert detail['after_snapshot']['question_ko'] == '수정'


def test_multiple_batches_latest_selector_and_legacy_null(case):
    db, q = case
    for batch in ('old', 'new'):
        db.add(QuestionReviewAudit(question_id=q.id, audit_batch=batch, disposition='corrected', audit_status='complete', issue_summary='issue', correction_summary='reason', content_fingerprint=batch, created_at=datetime(2026, 1, 1, tzinfo=UTC)))
    db.commit()
    listing = admin_question_reviews(db, certification_code='TEST', domain_code=None, page=1, page_size=3)
    newest, oldest = listing['items']
    assert newest['audit_batch'] == 'new'
    assert newest['audit_id'] > oldest['audit_id']
    detail = admin_question_review_detail(q.id, db, certification_code='TEST')
    assert detail['audit_id'] == newest['audit_id']
    assert detail['before_snapshot'] is None
    assert detail['after_snapshot'] is None
    selected = admin_question_review_detail(q.id, db, certification_code='TEST', audit_id=oldest['audit_id'])
    assert selected['audit_batch'] == 'old'
    with pytest.raises(HTTPException) as error:
        admin_question_review_detail(q.id, db, certification_code='TEST', audit_id=999)
    assert error.value.status_code == 404
