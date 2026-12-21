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
)
from scripts.apply_reviewed_explanations import apply_reviewed
from scripts.explanation_bundle import export_bundle, import_bundle, read_json


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        cert = Certification(certification_code='TEST', name_en='Test', name_ko='시험', default_question_count=1, default_duration_minutes=1, passing_score=1)
        session.add(cert)
        session.flush()
        domain = Domain(certification_id=cert.id, domain_code='D1', name_en='Domain', exam_weight=100)
        session.add(domain)
        session.flush()
        for index in range(3):
            q = Question(question_uid=f'Q{index}', certification_id=cert.id, domain_id=domain.id, question_type='multiple_choice', question_en='Question', question_ko='문제', content_hash=str(index), verification_status='verified' if index < 2 else 'needs_review')
            session.add(q)
            session.flush()
            session.add_all([QuestionChoice(question_id=q.id, choice_key=key, text_en=key, text_ko=key, sort_order=order) for order, key in enumerate(['A', 'B'])])
            session.add(QuestionAnswerVersion(question_id=q.id, answer_source='admin_final', answers_json=['A'], is_current=True))
        session.add(QuestionExplanation(question_id=2, language='ko', core_reason='기존', correct_answer_summary='정답 A', choice_analysis_json={'A': '기존', 'B': '기존'}))
        session.commit()
        yield session
    engine.dispose()


def result(db):
    bundle = export_bundle(db, 'TEST')
    bundle.pop('questions')
    bundle['results'] = [{**item, 'status': 'ready', 'verified_answers': ['A'], 'explanation': {
        'correct_answer_summary': '정답은 A입니다.', 'core_reason': '요구사항을 충족합니다.',
        'keywords_json': ['개념'], 'choice_analysis_json': {'A': '적합합니다.', 'B': '부적합합니다.'},
        'related_concepts': '관련 개념입니다.', 'exam_traps': '구분해야 합니다.', 'memory_summary': '조건에 맞는 기술을 선택합니다.',
    }, 'review_reason': None} for item in bundle['manifest']]
    return bundle


def test_export_only_missing_eligible_with_full_choices_and_answers(db):
    bundle = export_bundle(db, 'TEST')
    assert [item['question_uid'] for item in bundle['questions']] == ['Q0']
    assert bundle['questions'][0]['verified_answers'] == ['A']
    assert [item['key'] for item in bundle['questions'][0]['choices']] == ['A', 'B']
    assert db.scalar(select(QuestionExplanation)).core_reason == '기존'


def test_preflight_and_apply_and_idempotency(db):
    bundle = result(db)
    assert import_bundle(db, bundle)['pending'] == 1
    assert len(list(db.scalars(select(QuestionExplanation)))) == 1
    assert import_bundle(db, bundle, apply=True, model='external-reviewed')['pending'] == 1
    db.commit()
    assert import_bundle(db, bundle)['already_applied'] == 1
    assert db.get(QuestionExplanation, 1).core_reason == '기존'


def test_new_reviewed_import_has_current_answer_and_source_binding(db):
    from app.services.explanation_integrity import binding_review_reason, source_fingerprint
    bundle = result(db)
    import_bundle(db, bundle, apply=True, model='external-reviewed')
    item = db.scalar(select(QuestionExplanation).where(QuestionExplanation.question_id == 1))
    question = db.get(Question, 1)
    assert item.answer_version_id == question.answer_versions[0].id
    assert item.answer_keys_json == ['A']
    assert item.source_fingerprint == source_fingerprint(question)
    assert binding_review_reason(question, item) is None


@pytest.mark.parametrize('apply', [False, True])
def test_reviewed_import_rejects_explicit_summary_conflict_without_writes(db, apply):
    bundle = result(db)
    bundle['results'][0]['explanation']['correct_answer_summary'] = '정답은 B입니다. 설명'
    with pytest.raises(ValueError, match='summary'):
        import_bundle(db, bundle, apply=apply, model='external-reviewed')
    assert len(list(db.scalars(select(QuestionExplanation)))) == 1


@pytest.mark.parametrize('kind', ['fingerprint', 'answers', 'choices', 'duplicate', 'omitted', 'empty', 'extra'])
def test_invalid_file_never_writes(db, kind):
    bundle = result(db)
    row = bundle['results'][0]
    if kind == 'fingerprint':
        db.get(Question, 1).question_ko = '수정된 문제'
        db.flush()
    elif kind == 'answers': row['verified_answers'] = ['B']
    elif kind == 'choices': row['explanation']['choice_analysis_json'].pop('B')
    elif kind == 'duplicate': bundle['results'].append(deepcopy(row))
    elif kind == 'omitted': bundle['results'] = []
    elif kind == 'empty': row['explanation']['core_reason'] = ' '
    elif kind == 'extra': row['explanation']['question_ko'] = '변조'
    with pytest.raises(ValueError):
        import_bundle(db, bundle, apply=True, model='external-reviewed')
    assert len(list(db.scalars(select(QuestionExplanation)))) == 1


def test_existing_explanation_is_not_overwritten(db):
    bundle = result(db)
    db.add(QuestionExplanation(question_id=1, language='ko', core_reason='새 기존 해설', correct_answer_summary='정답 A'))
    db.commit()
    with pytest.raises(ValueError, match='Existing explanation'):
        import_bundle(db, bundle, apply=True, model='external-reviewed')


def test_skip_existing_preserves_every_field_even_when_different(db):
    bundle = result(db)
    existing = QuestionExplanation(question_id=1, language='ko', core_reason='운영 기존 해설', correct_answer_summary='기존 정답', generation_status='stale')
    db.add(existing)
    db.commit()
    before = {c.name: getattr(existing, c.name) for c in existing.__table__.columns}
    summary = import_bundle(db, bundle, apply=True, model='external-reviewed', skip_existing=True)
    db.commit()
    db.refresh(existing)
    assert summary['skipped_existing'] == 1
    assert summary['pending'] == 0
    assert before == {c.name: getattr(existing, c.name) for c in existing.__table__.columns}


def test_skip_existing_still_validates_source_for_new_insertions(db):
    bundle = result(db)
    db.get(Question, 1).question_ko = '변경된 원본'
    db.flush()
    with pytest.raises(ValueError, match='Source changed'):
        import_bundle(db, bundle, apply=True, model='external-reviewed', skip_existing=True)


def test_review_required_is_not_inserted(db):
    bundle = result(db)
    bundle['results'][0].update(status='review_required', explanation=None, review_reason='정답 검증 필요')
    assert import_bundle(db, bundle, apply=True, model='external-reviewed')['review_required'] == 1
    assert len(list(db.scalars(select(QuestionExplanation)))) == 1


def test_disabled_question_and_unknown_certification_rejected(db):
    bundle = result(db)
    db.get(Question, 1).verification_status = 'needs_review'
    db.flush()
    with pytest.raises(ValueError, match='eligible'):
        import_bundle(db, bundle)
    with pytest.raises(ValueError, match='Certification'):
        export_bundle(db, 'UNKNOWN')


def test_entire_file_validated_before_any_insert(db):
    db.delete(db.scalar(select(QuestionExplanation)))
    db.commit()
    bundle = result(db)
    assert len(bundle['results']) == 2
    bundle['results'][1]['fingerprint'] = '0' * 64
    with pytest.raises(ValueError):
        import_bundle(db, bundle, apply=True, model='external-reviewed')
    assert list(db.scalars(select(QuestionExplanation))) == []


def test_apply_requires_actual_model_label(db):
    with pytest.raises(ValueError, match='model label'):
        import_bundle(db, result(db), apply=True)


def test_removing_both_manifest_and_result_is_detected(db):
    bundle = result(db)
    bundle['manifest'] = []
    bundle['results'] = []
    with pytest.raises(ValueError, match='checksum'):
        import_bundle(db, bundle)


def test_duplicate_json_properties_are_rejected(tmp_path):
    path = tmp_path / 'duplicate.json'
    path.write_text('{"results": [], "results": []}', encoding='utf-8')
    with pytest.raises(ValueError, match='Duplicate JSON'):
        read_json(path)


def test_review_reason_is_required_and_no_result_identity_can_change(db):
    bundle = result(db)
    row = bundle['results'][0]
    row.update(status='review_required', explanation=None)
    with pytest.raises(ValueError, match='reason'):
        import_bundle(db, bundle)
    row['review_reason'] = '검토 필요'
    row['question_uid'] = '다른 문제'
    with pytest.raises(ValueError, match='identity'):
        import_bundle(db, bundle)


def test_reviewed_apply_backs_up_and_preserves_old_rows(db, tmp_path):
    raw = result(db)
    assert apply_reviewed(db, raw, tmp_path)['pending'] == 1
    assert not list(tmp_path.iterdir())
    receipt = apply_reviewed(db, raw, tmp_path, apply=True)
    assert receipt['preserved_existing_rows'] == 1
    assert len(receipt['inserted_ids']) == 1
    assert (tmp_path / 'verified.json').is_file()
    assert len(read_json(tmp_path / 'explanations-before.json')) == 1
    assert db.get(QuestionExplanation, 1).core_reason == '기존'


def test_reviewed_apply_rejects_holds_and_existing_output(db, tmp_path):
    raw = result(db)
    raw['results'][0]['status'] = 'review_required'
    with pytest.raises(ValueError, match='approved'):
        apply_reviewed(db, raw, tmp_path, apply=True)
    raw = result(db)
    (tmp_path / 'explanations-before.json').write_text('{}', encoding='utf-8')
    with pytest.raises(FileExistsError):
        apply_reviewed(db, raw, tmp_path, apply=True)
    assert len(list(db.scalars(select(QuestionExplanation)))) == 1
