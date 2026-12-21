"""Read-only legacy binding plan. Never calls AI or modifies explanation records.

Run from backend: python -m scripts.backfill_explanation_bindings
Even strict candidates require an audited administrator backfill; this command
does not assert that a summary proves the explanation's full technical content.
"""
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import engine
from app.models.entities import Question, QuestionExplanation
from app.services.explanation_integrity import (
    current_version,
    source_fingerprint,
    strict_summary_keys,
)


def plan_binding(question: Question, item: QuestionExplanation) -> dict:
    version = current_version(question)
    keys = strict_summary_keys(item.correct_answer_summary)
    status = 'review_required'
    if version and keys is not None:
        status = ('audited_binding_candidate' if keys == sorted(version.answers_json)
                  else 'answer_conflict')
    return {'question_id': question.id, 'explanation_id': item.id, 'status': status,
            'summary_keys': keys, 'current_answer_version_id': version.id if version else None,
            'official_keys': sorted(version.answers_json) if version else None,
            'source_fingerprint': source_fingerprint(question)}


def main() -> None:
    with Session(engine) as db:
        rows = db.execute(select(Question, QuestionExplanation).join(
            QuestionExplanation, QuestionExplanation.question_id == Question.id
        ).where(QuestionExplanation.generation_status == 'complete')).all()
        for question, item in rows:
            if any(getattr(item, field) is None for field in (
                'answer_version_id', 'answer_keys_json', 'source_fingerprint',
            )):
                print(json.dumps(plan_binding(question, item), ensure_ascii=False))
        db.rollback()


if __name__ == '__main__':
    main()
