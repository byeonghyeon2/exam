from copy import deepcopy

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from test_question_review_snapshots import case as snapshot_case

from app.models.entities import QuestionAnswerVersion, QuestionExplanation, QuestionReviewAudit
from app.services.question_review_history import review_snapshot

case = snapshot_case


def audited(case):
    db, question = case
    before = review_snapshot(db, question)
    question.question_ko = 'changed'
    db.flush()
    after = review_snapshot(db, question)
    audit = QuestionReviewAudit(question_id=question.id, audit_batch='original', disposition='corrected', audit_status='confirmed', issue_summary='issue', correction_summary='fixed', content_fingerprint='old', before_snapshot_json=before, after_snapshot_json=after)
    db.add(audit)
    db.commit()
    return db, question, audit, after


def test_restore_appends_audit_and_preserves_answer_history(case):
    from app.services.question_review_restore import restore_review, snapshot_fingerprint
    db, question, audit, after = audited(case)
    old_id = question.answer_versions[0].id
    result = restore_review(db, audit.id, snapshot_fingerprint(after))
    db.commit()
    assert question.question_ko == '문제'
    assert result['audit_id'] != audit.id
    assert db.get(QuestionAnswerVersion, old_id) is not None
    assert db.get(QuestionReviewAudit, audit.id).after_snapshot_json == after
    new = db.get(QuestionReviewAudit, result['audit_id'])
    assert new.before_snapshot_json == after
    assert new.after_snapshot_json == result['snapshot']


def test_pre_binding_history_can_restore_only_while_live_is_still_unbound(case):
    from app.services.question_review_restore import restore_review, snapshot_fingerprint
    db, question, audit, _after = audited(case)
    for name in ('before_snapshot_json', 'after_snapshot_json'):
        historical = deepcopy(getattr(audit, name))
        for key in ('answer_version_id', 'answer_keys_json', 'source_fingerprint'):
            historical['explanation'].pop(key, None)
        setattr(audit, name, historical)
    db.commit()
    live = review_snapshot(db, question)
    result = restore_review(db, audit.id, snapshot_fingerprint(live))
    db.commit()
    assert result['snapshot']['question_ko'] == '문제'
    assert 'answer_keys_json' not in db.get(QuestionReviewAudit, audit.id).after_snapshot_json['explanation']


def test_legacy_history_never_ignores_newly_bound_live_metadata(case):
    from app.services.explanation_integrity import bind_explanation
    from app.services.question_review_restore import restore_review, snapshot_fingerprint
    db, question, audit, _after = audited(case)
    historical = deepcopy(audit.after_snapshot_json)
    for key in ('answer_version_id', 'answer_keys_json', 'source_fingerprint'):
        historical['explanation'].pop(key, None)
    audit.after_snapshot_json = historical
    bind_explanation(question, db.scalar(select(QuestionExplanation).where(QuestionExplanation.language == 'ko')))
    db.commit()
    with pytest.raises(HTTPException) as error:
        restore_review(db, audit.id, snapshot_fingerprint(review_snapshot(db, question)))
    assert error.value.status_code == 409


@pytest.mark.parametrize('change', ['forged', 'live', 'missing', 'identity', 'answer', 'domain'])
def test_restore_rejects_unsafe_history_without_mutating(case, change):
    from app.services.question_review_restore import restore_review, snapshot_fingerprint
    db, question, audit, after = audited(case)
    fingerprint = snapshot_fingerprint(after)
    if change == 'forged':
        fingerprint = '0' * 64
    elif change == 'live':
        question.question_ko = 'newer edit'
    elif change == 'missing':
        audit.before_snapshot_json = None
    else:
        snapshot = deepcopy(audit.before_snapshot_json)
        if change == 'identity': snapshot['question_uid'] = 'OTHER'
        if change == 'answer': snapshot['final_answers'] = ['Z']
        if change == 'domain': snapshot['domain_id'] = 999
        audit.before_snapshot_json = snapshot
    db.commit()
    before = review_snapshot(db, question)
    with pytest.raises(HTTPException):
        restore_review(db, audit.id, fingerprint)
    assert review_snapshot(db, question) == before
    assert len(db.scalars(select(QuestionReviewAudit)).all()) == 1


def test_restore_null_explanation_preserves_other_language(case):
    from app.services.question_review_restore import restore_review, snapshot_fingerprint
    db, question, audit, after = audited(case)
    before = deepcopy(audit.before_snapshot_json)
    before['explanation'] = None
    audit.before_snapshot_json = before
    english = QuestionExplanation(question_id=question.id, language='en', correct_answer_summary='A', core_reason='English')
    db.add(english)
    db.commit()
    english_id = english.id
    restore_review(db, audit.id, snapshot_fingerprint(after))
    db.commit()
    assert db.get(QuestionExplanation, english_id).core_reason == 'English'
    assert db.scalar(select(QuestionExplanation).where(QuestionExplanation.language == 'ko')) is None
    assert db.get(QuestionReviewAudit, audit.id).after_snapshot_json['explanation'] is not None


def test_legacy_explanation_is_not_falsely_bound(case):
    from app.services.question_review_restore import restore_review, snapshot_fingerprint
    db, _question, audit, after = audited(case)
    restore_review(db, audit.id, snapshot_fingerprint(after))
    item = db.scalar(select(QuestionExplanation).where(QuestionExplanation.language == 'ko'))
    assert item.generation_status == 'complete'
    assert getattr(item, 'answer_version_id', None) is None


def test_confirm_required_and_client_patch_forbidden():
    from pydantic import ValidationError

    from app.api.v1.question_reviews import RestoreReviewRequest
    with pytest.raises(ValidationError):
        RestoreReviewRequest(expected_current_fingerprint='0' * 64, confirmation=False)
    with pytest.raises(ValidationError):
        RestoreReviewRequest(expected_current_fingerprint='0' * 64, confirmation=True, question_en='forged')


def test_repeat_restore_is_conflict_without_another_audit(case):
    from app.services.question_review_restore import restore_review, snapshot_fingerprint
    db, _question, audit, after = audited(case)
    restore_review(db, audit.id, snapshot_fingerprint(after))
    db.commit()
    with pytest.raises(HTTPException) as caught:
        restore_review(db, audit.id, snapshot_fingerprint(after))
    assert caught.value.status_code == 409
    assert len(db.scalars(select(QuestionReviewAudit)).all()) == 2


def test_proven_explanation_rebinds_to_fresh_answer_version(case):
    from app.services.explanation_integrity import binding_review_reason, source_fingerprint
    from app.services.question_review_restore import restore_review, snapshot_fingerprint
    db, question = case
    item = db.scalar(select(QuestionExplanation).where(QuestionExplanation.language == 'ko'))
    item.answer_version_id = question.answer_versions[0].id
    item.answer_keys_json = ['A']
    item.source_fingerprint = source_fingerprint(question)
    db.commit()
    db, question, audit, after = audited(case)
    old_version_id = item.answer_version_id
    restore_review(db, audit.id, snapshot_fingerprint(after))
    db.commit()
    db.refresh(question, ['answer_versions'])
    assert item.answer_version_id != old_version_id
    assert binding_review_reason(question, item) is None


def test_restore_never_regrades_or_changes_learner_records(case):
    from datetime import UTC, datetime

    from app.models.entities import (
        MockExam,
        MockExamQuestion,
        StudyAttempt,
        StudySessionRecord,
        WrongNote,
    )
    from app.services.question_review_restore import restore_review, snapshot_fingerprint
    db, question, audit, after = audited(case)
    db.add(StudyAttempt(question_id=question.id, session_id='study', selected_answers_json=['A'], is_correct=False))
    db.add(StudySessionRecord(session_id='study', user_id=0, certification_id=1, question_ids_json=[question.id], status='completed'))
    db.add(WrongNote(question_id=question.id, wrong_count=4, correct_after_wrong_count=2))
    exam = MockExam(certification_id=1, status='submitted', question_count=1, duration_minutes=1, expires_at=datetime(2026, 1, 1, tzinfo=UTC), raw_score=0, scaled_score=100, passing_score=70, result='fail')
    db.add(exam)
    db.flush()
    db.add(MockExamQuestion(mock_exam_id=exam.id, question_id=question.id, question_order=1, selected_answers_json=['A'], is_correct=False))
    db.commit()
    tables = [model.__table__ for model in (StudyAttempt, StudySessionRecord, WrongNote, MockExam, MockExamQuestion)]
    original = [db.execute(select(table)).all() for table in tables]
    restore_review(db, audit.id, snapshot_fingerprint(after))
    db.commit()
    assert [db.execute(select(table)).all() for table in tables] == original
