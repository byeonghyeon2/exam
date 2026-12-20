from copy import deepcopy

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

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
from scripts.apply_ai_key_corrections import apply_corrections
from scripts.explanation_bundle import fingerprint, snapshot


@pytest.fixture
def case():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Certification(id=1, certification_code='DEA-C01', name_en='Test', default_question_count=65, default_duration_minutes=130, passing_score=720))
        db.add(Domain(id=1, certification_id=1, domain_code='D1', name_en='Test', exam_weight=100))
        payload = {'corrections': []}
        for qid, number, answer in [(448, 16, 'B'), (682, 252, 'D')]:
            q = Question(id=qid, certification_id=1, domain_id=1, question_uid=f'AWS-DEA-C01-{number:06}', content_hash=str(qid), question_ko='문제', question_en='Question', verification_status='verified', required_answer_count=1, question_type='multiple_choice', choices=[QuestionChoice(choice_key=k, text_ko=k, text_en=k, sort_order=i) for i, k in enumerate('ABCD')], answer_versions=[QuestionAnswerVersion(answer_source='admin_final', answers_json=['A'], is_current=True)])
            db.add(q)
            db.flush()
            original = snapshot(q, 'DEA-C01')
            text = {'correct_answer_summary': f'정답 {answer}', 'core_reason': '이유', 'keywords_json': ['개념'], 'choice_analysis_json': {k: '이유' for k in 'ABCD'}, 'exam_traps': '함정', 'related_concepts': '개념', 'memory_summary': '요약'}
            payload['corrections'].append({'original': original, 'fingerprint': fingerprint(original), 'explanation': text})
        db.add(QuestionExplanation(question_id=448, language='ko', correct_answer_summary='A', core_reason='old explanation', generation_status='complete'))
        db.add(QuestionExplanation(question_id=448, language='en', correct_answer_summary='A', core_reason='preserve English', generation_status='complete'))
        db.commit()
        yield db, payload
    engine.dispose()


def test_preflight_apply_backup_history_and_replay(case, tmp_path):
    db, payload = case
    assert apply_corrections(db, payload)['pending'] == 2
    assert db.get(Question, 448).answer_versions[0].is_current
    result = apply_corrections(db, payload, apply=True, backup_dir=tmp_path)
    assert result['pending'] == 2
    assert list(tmp_path.glob('*.json'))
    db.commit()
    assert apply_corrections(db, payload) == {'pending': 0, 'already_applied': 2, 'backup': None}
    assert len(list(db.scalars(select(QuestionReviewAudit)))) == 2
    audit = db.scalar(select(QuestionReviewAudit).where(QuestionReviewAudit.question_id == 448))
    assert audit.before_snapshot_json['final_answers'] == ['A']
    assert audit.after_snapshot_json['final_answers'] == ['B']
    assert audit.before_snapshot_json['explanation']['core_reason'] == 'old explanation'
    assert audit.after_snapshot_json['explanation']['core_reason'] == '이유'
    for qid, expected in [(448, ['B']), (682, ['D'])]:
        db.expire_all()
        q = db.get(Question, qid)
        assert [v.answers_json for v in q.answer_versions if v.is_current] == [expected]
        assert any(v.answers_json == ['A'] and not v.is_current for v in q.answer_versions)
        assert q.verification_status == 'verified'
    assert db.scalar(select(QuestionExplanation).where(QuestionExplanation.language == 'en')).core_reason == 'preserve English'


@pytest.mark.parametrize('failure', ['fingerprint', 'content', 'identity', 'explanation', 'missing', 'duplicate', 'excluded'])
def test_rejects_changed_or_invalid_sources_before_any_writes(case, tmp_path, failure):
    db, payload = case
    payload = deepcopy(payload)
    if failure == 'fingerprint': payload['corrections'][1]['fingerprint'] = '0' * 64
    elif failure == 'content': db.get(Question, 682).question_ko = 'changed'; db.commit()
    elif failure == 'identity': payload['corrections'][1]['original']['question_id'] = 123
    elif failure == 'explanation': payload['corrections'][1]['explanation']['choice_analysis_json'].pop('D')
    elif failure == 'missing': payload['corrections'].pop()
    elif failure == 'duplicate': payload['corrections'][1] = payload['corrections'][0]
    elif failure == 'excluded': db.get(Question, 682).verification_status = 'needs_review'; db.commit()
    with pytest.raises(ValueError):
        apply_corrections(db, payload, apply=True, backup_dir=tmp_path)
    assert not list(db.scalars(select(QuestionReviewAudit)))
    assert db.scalar(select(QuestionAnswerVersion).where(QuestionAnswerVersion.question_id == 448)).is_current
    assert not list(tmp_path.iterdir())


def test_apply_requires_backup_directory(case):
    db, payload = case
    with pytest.raises(ValueError, match='Backup'):
        apply_corrections(db, payload, apply=True)


@pytest.mark.parametrize('field', ['answer', 'explanation', 'audit'])
def test_modified_applied_correction_is_not_silently_accepted(case, tmp_path, field):
    db, payload = case
    apply_corrections(db, payload, apply=True, backup_dir=tmp_path)
    db.commit()
    if field == 'answer':
        db.scalar(select(QuestionAnswerVersion).where(QuestionAnswerVersion.question_id == 448, QuestionAnswerVersion.is_current.is_(True))).answers_json = ['C']
    elif field == 'explanation':
        db.scalar(select(QuestionExplanation).where(QuestionExplanation.question_id == 448, QuestionExplanation.language == 'ko')).core_reason = 'changed'
    else:
        db.scalar(select(QuestionReviewAudit).where(QuestionReviewAudit.question_id == 448)).content_fingerprint = '0' * 64
    db.commit()
    with pytest.raises(ValueError):
        apply_corrections(db, payload, apply=True, backup_dir=tmp_path)


def test_backup_failure_prevents_any_mutation(case, tmp_path):
    db, payload = case
    target = tmp_path / 'not-a-directory'
    target.write_text('occupied', encoding='utf-8')
    with pytest.raises(FileExistsError):
        apply_corrections(db, payload, apply=True, backup_dir=target)
    assert not list(db.scalars(select(QuestionReviewAudit)))
    assert db.scalar(select(QuestionAnswerVersion).where(QuestionAnswerVersion.question_id == 448)).is_current
