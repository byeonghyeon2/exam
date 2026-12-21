"""Content-only, detached snapshots for immutable administrator review records."""

from copy import deepcopy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Question, QuestionAnswerVersion, QuestionChoice, QuestionExplanation


def review_snapshot(db: Session, question: Question, *, lock: bool = False) -> dict[str, Any]:
    """Capture current content; never substitute live content for missing history."""
    def fresh(statement):
        return statement.with_for_update().execution_options(populate_existing=True) if lock else statement

    if lock:
        question = db.scalar(fresh(select(Question).where(Question.id == question.id)))
    answer = db.scalar(fresh(
        select(QuestionAnswerVersion)
        .where(QuestionAnswerVersion.question_id == question.id,
               QuestionAnswerVersion.answer_source == 'admin_final',
               QuestionAnswerVersion.is_current.is_(True))
        .order_by(QuestionAnswerVersion.created_at.desc(), QuestionAnswerVersion.id.desc())
        .limit(1)
    ))
    explanation = db.scalar(fresh(select(QuestionExplanation).where(
        QuestionExplanation.question_id == question.id,
        QuestionExplanation.language == 'ko',
    )))
    choices = list(db.scalars(fresh(select(QuestionChoice).where(QuestionChoice.question_id == question.id)))) if lock else question.choices
    result = {field: getattr(question, field) for field in (
        'question_uid', 'question_type', 'question_en', 'question_ko',
        'required_answer_count', 'domain_id', 'verification_status', 'is_active',
    )}
    result['question_id'] = question.id
    result['choices'] = [{field: getattr(choice, field) for field in (
        'choice_key', 'text_en', 'text_ko', 'sort_order',
    )} for choice in sorted(choices, key=lambda choice: (choice.sort_order, choice.choice_key))]
    result['final_answers'] = answer.answers_json if answer else []
    result['explanation'] = {field: getattr(explanation, field) for field in (
        'language', 'correct_answer_summary', 'core_reason', 'keywords_json',
        'choice_analysis_json', 'related_concepts', 'exam_traps', 'memory_summary',
        'generation_status',
        'answer_version_id', 'answer_keys_json', 'source_fingerprint',
    )} if explanation else None
    return deepcopy(result)
