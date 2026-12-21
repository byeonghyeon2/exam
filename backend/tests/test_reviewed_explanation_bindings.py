from copy import deepcopy

import pytest
from sqlalchemy import select
from test_question_review_snapshots import case as snapshot_case

from app.models.entities import QuestionExplanation, QuestionReviewAudit
from app.services.question_review_history import review_snapshot
from app.services.question_review_restore import snapshot_fingerprint
from scripts.apply_reviewed_explanation_bindings import apply_reviewed_bindings, unbound_snapshot
from scripts.explanation_bundle import read_json

case = snapshot_case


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
