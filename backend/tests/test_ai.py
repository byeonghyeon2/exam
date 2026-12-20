from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.config import Settings
from app.services.ai import AIUnavailableError, DisabledAIAdapter, build_ai_adapter


def adapter_case(verdict='supported', answers=None, choice_keys=None):
    from app.services.ai import OpenAIAdapter
    adapter = OpenAIAdapter.__new__(OpenAIAdapter)
    adapter.model = 'fake-no-api'
    adapter.client = Mock()
    def parse(**kwargs):
        output = kwargs['text_format'](
            answer_validation=verdict, assessed_answers=answers if answers is not None else ['A'], validation_reason='요구사항과 공식 기능 대조',
            correct_answer_summary='정답 A', core_reason='요구사항 충족', keywords=['S3'],
            choice_analysis=[{'choice_key': k, 'explanation': '선택지 설명'} for k in (choice_keys or ['A', 'B'])],
            related_concepts='개념', exam_traps='구분', memory_summary='기억',
        )
        return SimpleNamespace(output_parsed=output)
    adapter.client.responses.parse.side_effect = parse
    payload = {'question': {'ko': '문제', 'en': 'Question'}, 'choices': {'A': {}, 'B': {}}, 'verified_answers': ['A'], 'required_answer_count': 1}
    return adapter, payload


@pytest.mark.parametrize('verdict,answers', [('conflict', ['B']), ('uncertain', ['A']), ('supported', ['B']), ('supported', ['A', 'A'])])
def test_answer_conflict_or_uncertainty_never_becomes_explanation(verdict, answers):
    from app.services.ai import AIAnswerConflictError
    adapter, payload = adapter_case(verdict, answers)
    with pytest.raises(AIAnswerConflictError):
        adapter.explain(payload, 'ko')


def test_supported_explanation_keeps_existing_layout_fields():
    adapter, payload = adapter_case()
    output = adapter.explain(payload, 'ko')
    assert output['choice_analysis'] == {'A': '선택지 설명', 'B': '선택지 설명'}
    assert 'answer_validation' not in output
    prompt = adapter.client.responses.parse.call_args.kwargs['input'][0]['content']
    assert 'immutable ground truth' not in prompt
    assert 'Never rationalize' in prompt


@pytest.mark.parametrize('keys', [['A'], ['A', 'B', 'C'], ['A', 'A', 'B']])
def test_missing_extra_or_duplicate_choice_analysis_rejected(keys):
    from app.services.ai import AIOutputError
    adapter, payload = adapter_case(choice_keys=keys)
    with pytest.raises(AIOutputError):
        adapter.explain(payload, 'ko')


def test_conflict_api_does_not_write_explanation(monkeypatch):
    from fastapi import HTTPException

    from app.api.v1 import router
    from app.schemas.api import ExplanationGenerate
    from app.services.ai import AIAnswerConflictError
    db = Mock()
    db.scalar.return_value = None
    monkeypatch.setattr(router, 'require_answer_before_explanation', lambda *args: None)
    monkeypatch.setattr(router, 'get_question', lambda *args: SimpleNamespace(question_ko='문제', question_en='Q', required_answer_count=1, choices=[]))
    monkeypatch.setattr(router, 'current_answers', lambda *args: ['B'])
    fake = Mock()
    fake.explain.side_effect = AIAnswerConflictError('conflict')
    monkeypatch.setattr(router, 'build_ai_adapter', lambda *args: fake)
    with pytest.raises(HTTPException) as error:
        router.generate_explanation(1, ExplanationGenerate(language='ko'), db, None, Settings())
    assert error.value.status_code == 409
    assert error.value.detail['code'] == 'EXPLANATION_REVIEW_REQUIRED'
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_missing_key_uses_safe_disabled_adapter() -> None:
    adapter = build_ai_adapter(Settings(database_url="sqlite://", openai_api_key="", openai_model=""))
    assert isinstance(adapter, DisabledAIAdapter)
    with pytest.raises(AIUnavailableError): adapter.explain({}, "ko")


def test_generation_endpoint_returns_existing_database_explanation_without_building_ai(monkeypatch):
    from app.api.v1 import router
    from app.schemas.api import ExplanationGenerate

    stored = SimpleNamespace(generation_status='complete')
    db = Mock()
    db.scalar.return_value = stored
    monkeypatch.setattr(router, 'require_answer_before_explanation', lambda *args: None)
    adapter = Mock(side_effect=AssertionError('Existing DB explanation must never call AI'))
    monkeypatch.setattr(router, 'build_ai_adapter', adapter)
    assert router.generate_explanation(10, ExplanationGenerate(language='ko'), db, None, Settings()) is stored
    adapter.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()

