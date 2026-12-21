from types import SimpleNamespace as NS

import pytest

from app.services.explanation_integrity import (
    bind_explanation,
    binding_review_reason,
    source_fingerprint,
    strict_summary_keys,
)


def question():
    return NS(id=1, question_ko='문제', question_en='Question', question_type='single',
              required_answer_count=1, choices=[NS(choice_key='A', text_ko='가', text_en='A')],
              answer_versions=[NS(id=10, is_current=True, answer_source='admin_final', answers_json=['A'])])


def test_bound_explanation_tracks_current_official_answer_and_source():
    q = question()
    item = NS()
    bind_explanation(q, item)
    assert binding_review_reason(q, item) is None
    q.answer_versions[0].answers_json = ['B']
    assert binding_review_reason(q, item) == 'answer_keys_changed'


def test_version_and_content_changes_require_review():
    q, item = question(), NS()
    bind_explanation(q, item)
    q.answer_versions[0].id = 11
    assert binding_review_reason(q, item) == 'answer_version_changed'
    q.answer_versions[0].id = 10
    q.choices[0].text_ko += ' 수정'
    assert binding_review_reason(q, item) == 'source_changed'


def test_legacy_unknown_is_not_claimed_as_conflict():
    assert binding_review_reason(question(), NS()) == 'legacy_unbound'


def test_hash_excludes_answer_versions_but_keeps_exact_source():
    q = question()
    fingerprint = source_fingerprint(q)
    q.answer_versions[0].id = 11
    assert source_fingerprint(q) == fingerprint
    q.question_ko += ' '
    assert source_fingerprint(q) != fingerprint


def test_only_official_admin_final_version_is_authoritative():
    q, item = question(), NS()
    q.answer_versions.append(NS(id=90, is_current=True, answer_source='ai', answers_json=['B']))
    bind_explanation(q, item)
    assert item.answer_version_id == 10
    assert binding_review_reason(q, item) is None


@pytest.mark.parametrize('text, expected', [('정답: A', ['A']), ('정답 A, C', ['A', 'C']),
    ('Answer: B', ['B']), ('A is best because...', None), ('정답: A (설명)', None),
    ('정답: A, A', None), ('정답: AB', None)])
def test_legacy_summary_requires_anchored_unambiguous_labels(text, expected):
    assert strict_summary_keys(text) == expected


@pytest.mark.parametrize('text, expected', [
    ('정답은 B입니다. 근거는 원문에 있습니다.', ['B']),
    ('정답: A, C. 두 조건을 충족합니다.', ['A', 'C']),
    ('정답은 A와 C입니다.', ['A', 'C']),
    ('정답은 A 및 C입니다.', ['A', 'C']),
    ('Correct answer: B. This meets the requirement.', ['B']),
    ('Correct answers are A and C. Both are needed.', ['A', 'C']),
    ('정답 A가 아니라 B', None), ('정답은 A라면 B입니다.', None),
    ('정답은 A일 수 있습니다.', None), ('정답은 A입니다만 조건이 다릅니다.', None),
    ('If the correct answer is B.', None), ('Answer: B is not correct.', None),
    ('정답은 AB입니다.', None), ('정답은 A, A입니다.', None),
])
def test_explicit_affirmative_summary_prefix_only(text, expected):
    assert strict_summary_keys(text) == expected


def test_bound_metadata_does_not_override_explicit_summary_conflict():
    q, item = question(), NS(correct_answer_summary='정답은 B입니다. 설명')
    bind_explanation(q, item)
    assert binding_review_reason(q, item) == 'summary_answer_conflict'
    item.correct_answer_summary = '정답은 A입니다. 설명'
    assert binding_review_reason(q, item) is None


def test_repeated_cached_conflict_reports_once_and_never_mutates_explanation(monkeypatch):
    import sys
    from unittest.mock import Mock

    from fastapi import HTTPException
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from app.db.base import Base
    from app.models.entities import (
        Question,
        QuestionAnswerVersion,
        QuestionChoice,
        QuestionExplanation,
        QuestionReport,
    )
    from app.services.explanation_integrity import require_current_explanation

    notify = Mock()
    monkeypatch.setitem(sys.modules, 'app.services.notifications', NS(notify_admin=notify))
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        q = Question(question_uid='integrity-1', certification_id=1, domain_id=1,
                     question_type='single', question_en='Question', question_ko='문제',
                     required_answer_count=1, content_hash='integrity-source')
        q.choices = [QuestionChoice(choice_key='A', text_en='A', text_ko='가', sort_order=1)]
        q.answer_versions = [QuestionAnswerVersion(answer_source='admin_final', answers_json=['A'], is_current=True)]
        db.add(q)
        db.flush()
        item = QuestionExplanation(question_id=q.id, language='ko', correct_answer_summary='정답: A', core_reason='보존')
        bind_explanation(q, item)
        db.add(item)
        db.commit()
        q.answer_versions[0].answers_json = ['B']
        db.commit()
        for _ in range(2):
            with pytest.raises(HTTPException) as error:
                require_current_explanation(db, q, item)
            assert error.value.status_code == 409
            assert error.value.detail['reason'] == 'answer_keys_changed'
        assert len(db.scalars(select(QuestionReport)).all()) == 1
        assert q.is_reported is True
        assert item.answer_keys_json == ['A']
        assert item.core_reason == '보존'


def test_authorized_get_and_post_reject_cached_legacy_without_ai(monkeypatch):
    from unittest.mock import Mock

    from fastapi import HTTPException

    import app.services.explanation_integrity as integrity
    from app.api.v1 import router
    from app.core.config import Settings
    from app.schemas.api import ExplanationGenerate

    q = question()
    item = NS(id=1, generation_status='complete')
    db = Mock()
    db.scalar.return_value = item
    monkeypatch.setattr(router, 'require_answer_before_explanation', lambda *args: None)
    monkeypatch.setattr(router, 'get_question', lambda *args: q)
    adapter = Mock(side_effect=AssertionError('Cached explanation must not call AI'))
    monkeypatch.setattr(router, 'build_ai_adapter', adapter)
    def reject(db, question, item):
        assert integrity.binding_review_reason(question, item) == 'legacy_unbound'
        raise HTTPException(409, {'code': 'EXPLANATION_REVIEW_REQUIRED'})
    monkeypatch.setattr(integrity, 'require_current_explanation', reject)
    for call in (
        lambda: router.explanation(1, db, None, Settings(), 'ko'),
        lambda: router.generate_explanation(1, ExplanationGenerate(language='ko'), db, None, Settings()),
    ):
        with pytest.raises(HTTPException) as error:
            call()
        assert error.value.status_code == 409
    adapter.assert_not_called()


@pytest.mark.parametrize('change', ['source', 'version', 'keys'])
def test_generation_race_is_rejected_before_binding(monkeypatch, change):
    from unittest.mock import Mock

    from fastapi import HTTPException

    import app.services.explanation_integrity as integrity
    from app.api.v1 import router
    from app.core.config import Settings
    from app.schemas.api import ExplanationGenerate

    q = question()
    db = Mock()
    db.scalar.return_value = None
    monkeypatch.setattr(router, 'require_answer_before_explanation', lambda *args: None)
    monkeypatch.setattr(router, 'get_question', lambda *args: q)
    monkeypatch.setattr(router, 'current_answers', lambda *args: ['A'])
    adapter = Mock()
    adapter.explain.return_value = {}
    monkeypatch.setattr(router, 'build_ai_adapter', lambda *args: adapter)
    def refresh(*args, **kwargs):
        if change == 'source':
            q.question_ko = 'changed'
        elif change == 'version':
            q.answer_versions[0].id = 11
        else:
            q.answer_versions[0].answers_json = ['B']
    def locked_question(*args, **kwargs):
        refresh()
        return q
    monkeypatch.setattr(router, 'get_question_for_update', locked_question)
    def reject(db, question, item, reason):
        assert reason == 'generation_source_changed'
        raise HTTPException(409, {'code': 'EXPLANATION_REVIEW_REQUIRED'})
    monkeypatch.setattr(integrity, 'report_review_required', reject)
    with pytest.raises(HTTPException) as error:
        router.generate_explanation(1, ExplanationGenerate(language='ko'), db, None, Settings())
    assert error.value.status_code == 409
    db.add.assert_not_called()


@pytest.mark.parametrize('verdict, reason', [('conflict', 'generated_conflict'), ('uncertain', 'generated_uncertain')])
def test_generated_conflict_reports_review_without_saving_ai_content(monkeypatch, verdict, reason):
    from unittest.mock import Mock

    from fastapi import HTTPException

    import app.services.explanation_integrity as integrity
    from app.api.v1 import router
    from app.core.config import Settings
    from app.schemas.api import ExplanationGenerate
    from app.services.ai import AIAnswerConflictError

    q, db, adapter = question(), Mock(), Mock()
    db.scalar.return_value = None
    monkeypatch.setattr(router, 'require_answer_before_explanation', lambda *args: None)
    monkeypatch.setattr(router, 'get_question', lambda *args: q)
    monkeypatch.setattr(router, 'current_answers', lambda *args: ['A'])
    adapter.explain.side_effect = AIAnswerConflictError('untrusted provider content', verdict=verdict)
    monkeypatch.setattr(router, 'build_ai_adapter', lambda *args: adapter)
    report = Mock(side_effect=HTTPException(409, {'code': 'EXPLANATION_REVIEW_REQUIRED'}))
    monkeypatch.setattr(integrity, 'report_review_required', report)
    with pytest.raises(HTTPException):
        router.generate_explanation(1, ExplanationGenerate(language='ko'), db, None, Settings())
    report.assert_called_once_with(db, q, None, reason)
    db.add.assert_not_called()


def test_wrong_note_detail_never_bypasses_explanation_integrity(monkeypatch):
    from unittest.mock import Mock

    from fastapi import HTTPException

    import app.services.explanation_integrity as integrity
    from app.api.v1 import router

    q = question()
    db = Mock()
    db.get.return_value = NS(user_id=0, wrong_note_hidden_at=None)
    db.scalar.side_effect = [NS(selected_answers_json=['B']), NS(related_concepts='stale')]
    monkeypatch.setattr(router, 'get_question', lambda *args: q)
    monkeypatch.setattr(router, 'current_answers', lambda *args: ['A'])
    monkeypatch.setattr(router.QuestionOut, 'model_validate', lambda *args: q)
    detail = {'code': 'EXPLANATION_REVIEW_REQUIRED', 'message': '관리자 확인이 필요합니다.'}
    guard = Mock(side_effect=HTTPException(409, detail))
    monkeypatch.setattr(integrity, 'require_current_explanation', guard)

    result = router.study_history_question_detail('session', 1, db, None)

    guard.assert_called_once()
    assert result['question'] is q
    assert result['selected_answers'] == ['B']
    assert result['correct_answers'] == ['A']
    assert result['explanation'] is None
    assert result['related_concepts'] == ''
    assert result['explanation_error'] == detail
