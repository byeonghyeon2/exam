import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.entities import Certification, Domain, Question, QuestionExplanation
from scripts.apply_explanation_text_patch import apply_patch


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        cert = Certification(certification_code='TEST', name_en='Test', name_ko='테스트', exam_version='1', default_question_count=1, default_duration_minutes=1, passing_score=1)
        session.add(cert)
        session.flush()
        domain = Domain(certification_id=cert.id, domain_code='D1', name_en='Domain', name_ko='단원', exam_weight=100)
        session.add(domain)
        session.flush()
        q = Question(question_uid='Q1', certification_id=cert.id, domain_id=domain.id, question_type='multiple_choice', question_en='Q', question_ko='문제', content_hash='unique')
        session.add(q)
        session.flush()
        session.add(QuestionExplanation(question_id=q.id, language='ko', core_reason='원문', correct_answer_summary='정답 A', choice_analysis_json={'A': '원문', 'B': '유지'}))
        session.commit()
        yield session
    engine.dispose()


def patch(field='core_reason', before='원문', after='교정'):
    return {'question_uid': 'Q1', 'language': 'ko', 'field': field, 'before': before, 'after': after}


def test_preflight_never_changes_content(db):
    assert apply_patch(db, [patch()])['pending'] == 1
    assert db.scalar(select(QuestionExplanation)).core_reason == '원문'


def test_apply_is_idempotent_and_preserves_unrelated_fields(db):
    assert apply_patch(db, [patch()], apply=True)['pending'] == 1
    db.commit()
    assert apply_patch(db, [patch()], apply=True)['already_applied'] == 1
    row = db.scalar(select(QuestionExplanation))
    assert row.correct_answer_summary == '정답 A'
    assert row.choice_analysis_json == {'A': '원문', 'B': '유지'}


def test_conflict_prevents_all_updates(db):
    with pytest.raises(ValueError, match='Original text changed'):
        apply_patch(db, [patch(), patch('correct_answer_summary', '틀린 기존값', '변경')], apply=True)
    assert db.scalar(select(QuestionExplanation)).core_reason == '원문'


@pytest.mark.parametrize('field', ['model_name', 'question_id', 'language'])
def test_only_explanation_content_fields_allowed(db, field):
    with pytest.raises(ValueError, match='non-explanation'):
        apply_patch(db, [patch(field)], apply=True)


def test_duplicate_targets_are_rejected(db):
    with pytest.raises(ValueError, match='Duplicate'):
        apply_patch(db, [patch(), patch()], apply=True)


def test_json_patch_preserves_other_choices(db):
    apply_patch(db, [patch('choice_analysis_json', {'A': '원문', 'B': '유지'}, {'A': '교정', 'B': '유지'})], apply=True)
    assert db.scalar(select(QuestionExplanation)).choice_analysis_json == {'A': '교정', 'B': '유지'}
