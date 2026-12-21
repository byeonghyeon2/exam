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
from app.services.explanation_binding_review import binding_snapshot as review_snapshot
from app.services.explanation_binding_review import snapshot_fingerprint
from scripts.apply_reviewed_explanation_bindings import apply_reviewed_bindings, unbound_snapshot
from scripts.explanation_bundle import read_json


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


def prepared(case):
    db, q = case
    q.verification_status = 'verified'
    item = db.scalar(select(QuestionExplanation))
    item.choice_analysis_json = {'A': 'Reviewed choice explanation'}
    db.commit()
    raw = {'batch': 'reviewed-test', 'entries': [{'question_id': q.id, 'question_uid': q.question_uid,
        'answer_version_id': q.answer_versions[0].id, 'reviewed_answer_keys': ['A'],
        'expected_snapshot_fingerprint': snapshot_fingerprint(review_snapshot(db, q)),
        'review_reason': 'Administrator reviewed full source and explanation'}]}
    return db, q, item, raw


def test_preflight_is_readonly(case):
    db, q, _item, raw = prepared(case)
    before = review_snapshot(db, q)
    assert apply_reviewed_bindings(db, raw)['pending'] == 1
    assert review_snapshot(db, q) == before


def test_apply_preserves_content_history_and_replays(case, tmp_path):
    db, q, item, raw = prepared(case)
    before = review_snapshot(db, q)
    fields = {c.name: deepcopy(getattr(item, c.name)) for c in item.__table__.columns}
    assert apply_reviewed_bindings(db, raw, tmp_path, apply=True)['pending'] == 1
    assert unbound_snapshot(review_snapshot(db, q)) == before
    for field, value in fields.items():
        if field not in ('answer_version_id', 'answer_keys_json', 'source_fingerprint'):
            assert getattr(item, field) == value
    assert len(q.answer_versions) == 1
    assert not list(db.scalars(select(QuestionReviewAudit)))
    assert apply_reviewed_bindings(db, raw)['already'] == 1
    q.question_ko += ' changed'
    db.commit()
    with pytest.raises(ValueError, match='snapshot|stale'):
        apply_reviewed_bindings(db, raw)


@pytest.mark.parametrize('change', ['keys', 'version', 'source', 'duplicate', 'type', 'analysis'])
def test_invalid_manifest_never_writes(case, tmp_path, change):
    db, q, item, raw = prepared(case)
    if change == 'keys':
        raw['entries'][0]['reviewed_answer_keys'] = ['B']
    elif change == 'version':
        raw['entries'][0]['answer_version_id'] += 1
    elif change == 'source':
        q.question_en += ' changed'
        db.commit()
    elif change == 'duplicate':
        raw['entries'].append(deepcopy(raw['entries'][0]))
    elif change == 'type':
        raw['entries'][0]['question_id'] = True
    else:
        item.choice_analysis_json = {}
        db.commit()
    with pytest.raises(ValueError):
        apply_reviewed_bindings(db, raw, tmp_path, apply=True)
    assert db.get(QuestionExplanation, item.id).answer_version_id is None


def test_failed_backup_prevents_writes(case, tmp_path):
    db, _q, item, raw = prepared(case)
    (tmp_path / raw['batch']).mkdir()
    with pytest.raises(FileExistsError):
        apply_reviewed_bindings(db, raw, tmp_path, apply=True)
    assert db.get(QuestionExplanation, item.id).answer_version_id is None


def test_duplicate_json_keys_rejected(tmp_path):
    path = tmp_path / 'bad.json'
    path.write_text('{"batch":"one","batch":"two"}', encoding='utf-8')
    with pytest.raises(ValueError):
        read_json(path)


def test_source_changed_during_backup_aborts_before_binding(case, tmp_path, monkeypatch):
    from scripts import apply_reviewed_explanation_bindings as importer
    db, q, item, raw = prepared(case)
    original = importer._write

    def changed(path, value):
        original(path, value)
        if path.name == 'receipt.json':
            q.question_ko += ' concurrent change'
            db.flush()

    monkeypatch.setattr(importer, '_write', changed)
    with pytest.raises(ValueError, match='snapshot'):
        apply_reviewed_bindings(db, raw, tmp_path, apply=True)
    assert db.get(QuestionExplanation, item.id).answer_version_id is None
