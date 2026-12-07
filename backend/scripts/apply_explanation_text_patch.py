"""Apply reviewed explanation-only text patches after exact old-value validation.

Default is read-only. All rows are validated before any update; conflicts roll
back the entire transaction. No questions, answers, sessions or AI calls change.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.entities import Question, QuestionExplanation

ALLOWED_FIELDS = frozenset({
    'correct_answer_summary', 'core_reason', 'choice_analysis_json',
    'related_concepts', 'exam_traps', 'memory_summary', 'keywords_json',
})


def apply_patch(db: Session, records: list[dict[str, Any]], *, apply: bool = False) -> dict[str, int]:
    pending = []
    already_applied = 0
    seen = set()
    for record in records:
        identity = (record['question_uid'], record['language'], record['field'])
        if identity in seen or record['field'] not in ALLOWED_FIELDS:
            raise ValueError('Duplicate target or non-explanation field')
        seen.add(identity)
        statement = select(QuestionExplanation).join(Question, Question.id == QuestionExplanation.question_id).where(
            Question.question_uid == record['question_uid'], QuestionExplanation.language == record['language'],
        )
        if apply:
            statement = statement.with_for_update()
        row = db.execute(statement).scalar_one_or_none()
        if row is None:
            raise ValueError(f"Explanation missing: {record['question_uid']}")
        value = getattr(row, record['field'])
        if value == record['after']:
            already_applied += 1
        elif value != record['before']:
            raise ValueError(f"Original text changed: {record['question_uid']} / {record['field']}")
        else:
            pending.append((row, record))
    if apply:
        for row, record in pending:
            setattr(row, record['field'], record['after'])
        db.flush()
    return {'fields': len(records), 'pending': len(pending), 'already_applied': already_applied}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--patch', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    records = json.loads(args.patch.read_text(encoding='utf-8'))['changes']
    with SessionLocal() as db:
        result = apply_patch(db, records, apply=args.apply)
        if args.apply:
            db.commit()
            db.expire_all()
            verification = apply_patch(db, records)
            assert verification['already_applied'] == len(records)
        print(json.dumps({'mode': 'apply' if args.apply else 'preflight', **result}))


if __name__ == '__main__':
    main()
