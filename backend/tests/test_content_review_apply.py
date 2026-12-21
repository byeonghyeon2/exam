from copy import deepcopy

import pytest
from sqlalchemy import select
from test_question_review_snapshots import case as snapshot_case

from app.models.entities import Question, QuestionAnswerVersion, QuestionChoice, QuestionReviewAudit
from app.services.question_review_history import review_snapshot
from app.services.question_review_restore import restore_review, snapshot_fingerprint
from scripts.apply_content_review import apply_content_review

case = snapshot_case


def prepared(case):
    db, q = case
    q.choices.append(QuestionChoice(choice_key='B', text_en='Other', text_ko='다른 보기', sort_order=2))
    other = Question(certification_id=1, domain_id=1, question_uid='TEST-2', content_hash='two', question_en='Second', question_ko='둘', question_type='multiple_choice', choices=[QuestionChoice(choice_key=k, text_en=k, text_ko=k, sort_order=i) for i, k in enumerate(('A', 'B'))], answer_versions=[QuestionAnswerVersion(answer_source='admin_final', answers_json=['A'], is_current=True)])
    db.add(other)
    db.commit()
    changes = []
    for question in (q, other):
        before = review_snapshot(db, question)
        after = deepcopy(before)
        after['final_answers'] = ['B']
        after['question_ko'] += ' 수정'
        after['explanation'] = {'language': 'ko', 'correct_answer_summary': '정답: B.', 'core_reason': '검토 이유', 'keywords_json': ['키워드'], 'choice_analysis_json': {'A': '오답 이유', 'B': '정답 이유'}, 'related_concepts': '관련', 'exam_traps': '함정', 'memory_summary': '기억', 'generation_status': 'complete', 'answer_version_id': None, 'answer_keys_json': None, 'source_fingerprint': None}
        changes.append({'question_id': question.id, 'question_uid': question.question_uid, 'before_snapshot': before, 'after_snapshot': after, 'reason': 'Explicit administrator review', 'sources': ['https://example.org/reference']})
    return db, q, other, {'batch': 'review-test', 'changes': changes}


def test_apply_two_preserves_history_replay_and_restore(case, tmp_path):
    db, q, _other, raw = prepared(case)
    old_versions = [(v.id, deepcopy(v.answers_json), v.reason) for v in db.scalars(select(QuestionAnswerVersion))]
    assert apply_content_review(db, raw)['pending'] == 2
    assert apply_content_review(db, raw, tmp_path, apply=True)['pending'] == 2
    audits = list(db.scalars(select(QuestionReviewAudit).order_by(QuestionReviewAudit.question_id)))
    assert len(audits) == 2
    for audit in audits:
        live = review_snapshot(db, db.get(Question, audit.question_id))
        assert live == audit.after_snapshot_json
        assert live['final_answers'] == ['B']
        assert live['explanation']['answer_version_id'] is not None
    for id_, answers, reason in old_versions:
        row = db.get(QuestionAnswerVersion, id_)
        assert (row.answers_json, row.reason, row.is_current) == (answers, reason, False)
    assert apply_content_review(db, raw, tmp_path, apply=True)['already'] == 2
    assert len(list(db.scalars(select(QuestionReviewAudit)))) == 2
    restore_review(db, audits[0].id, snapshot_fingerprint(audits[0].after_snapshot_json))
    db.commit()
    assert review_snapshot(db, q)['final_answers'] == ['A']


@pytest.mark.parametrize('damage', ['source', 'key', 'extra', 'identity', 'count', 'incomplete'])
def test_rejects_entire_batch_before_writes(case, tmp_path, damage):
    db, q, other, raw = prepared(case)
    if damage == 'source':
        other.question_en += ' changed'
        db.commit()
    elif damage == 'key': raw['changes'][1]['after_snapshot']['final_answers'] = ['Z']
    elif damage == 'extra': raw['changes'][1]['after_snapshot']['difficulty'] = 'hard'
    elif damage == 'identity': raw['changes'][1]['after_snapshot']['is_active'] = False
    elif damage == 'count': raw['changes'][1]['after_snapshot']['choices'].pop()
    else: raw['changes'][1]['after_snapshot']['explanation']['memory_summary'] = ''
    with pytest.raises(ValueError):
        apply_content_review(db, raw, tmp_path, apply=True)
    assert review_snapshot(db, q)['final_answers'] == ['A']
    assert not list(db.scalars(select(QuestionReviewAudit)))


def test_backup_failure_no_mutation(case, tmp_path):
    db, q, _other, raw = prepared(case)
    (tmp_path / raw['batch']).mkdir()
    with pytest.raises(FileExistsError):
        apply_content_review(db, raw, tmp_path, apply=True)
    assert review_snapshot(db, q) == raw['changes'][0]['before_snapshot']


def test_replay_rejects_modified_reason_or_source(case, tmp_path):
    db, q, _other, raw = prepared(case)
    apply_content_review(db, raw, tmp_path, apply=True)
    raw['changes'][0]['reason'] += ' different'
    with pytest.raises(ValueError): apply_content_review(db, raw)
    raw['changes'][0]['reason'] = 'Explicit administrator review'
    q.question_ko += ' later'
    db.commit()
    with pytest.raises(ValueError): apply_content_review(db, raw)


def test_backup_time_second_source_drift_aborts_first(case, tmp_path, monkeypatch):
    from scripts import apply_content_review as importer
    db, q, other, raw = prepared(case)
    original = importer._write

    def changed(path, value):
        original(path, value)
        if path.name == 'receipt.json':
            other.question_en += ' concurrent'
            db.flush()

    monkeypatch.setattr(importer, '_write', changed)
    with pytest.raises(ValueError, match='source snapshot'):
        apply_content_review(db, raw, tmp_path, apply=True)
    assert review_snapshot(db, q) == raw['changes'][0]['before_snapshot']
    assert not list(db.scalars(select(QuestionReviewAudit)))


def test_text_only_does_not_append_answer_version(case, tmp_path):
    db, _q, _other, raw = prepared(case)
    for change in raw['changes']:
        change['after_snapshot']['final_answers'] = ['A']
        change['after_snapshot']['explanation']['correct_answer_summary'] = '정답: A.'
    apply_content_review(db, raw, tmp_path, apply=True)
    assert len(list(db.scalars(select(QuestionAnswerVersion)))) == 2
