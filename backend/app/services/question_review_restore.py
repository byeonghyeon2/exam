"""Conservative content-only undo using immutable, server-owned review snapshots."""

import hashlib
import json
from copy import deepcopy
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.models.entities import (
    Domain,
    Question,
    QuestionAnswerVersion,
    QuestionChoice,
    QuestionExplanation,
    QuestionReviewAudit,
)
from app.services.question_review_history import review_snapshot

QUESTION_FIELDS = ('question_type', 'question_en', 'question_ko', 'required_answer_count', 'domain_id', 'verification_status', 'is_active')
EXPLANATION_FIELDS = ('language', 'correct_answer_summary', 'core_reason', 'keywords_json', 'choice_analysis_json', 'related_concepts', 'exam_traps', 'memory_summary', 'generation_status')
CHOICE_FIELDS = ('choice_key', 'text_en', 'text_ko', 'sort_order')


def snapshot_fingerprint(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def snapshot_matches_history(live: dict, historical: dict | None) -> bool:
    if not isinstance(historical, dict):
        return False
    expected = deepcopy(historical)
    if isinstance(expected.get('explanation'), dict):
        for field in ('answer_version_id', 'answer_keys_json', 'source_fingerprint'):
            expected['explanation'].setdefault(field, None)
    return live == expected


def _validate_snapshot(db: Session, snapshot: Any, question: Question) -> None:
    def invalid() -> None:
        raise HTTPException(409, 'Incomplete or incompatible historical snapshot; restore unavailable')

    if not isinstance(snapshot, dict) or not {*QUESTION_FIELDS, 'question_id', 'question_uid', 'choices', 'final_answers', 'explanation'} <= snapshot.keys():
        invalid()
    if snapshot['question_id'] != question.id or snapshot['question_uid'] != question.question_uid:
        invalid()
    domain = db.get(Domain, snapshot['domain_id']) if type(snapshot['domain_id']) is int else None
    if domain is None or domain.certification_id != question.certification_id:
        invalid()
    if any(not isinstance(snapshot[field], str) for field in ('question_type', 'question_en', 'question_ko', 'verification_status')) or type(snapshot['is_active']) is not bool:
        invalid()
    choices = snapshot['choices']
    if not isinstance(choices, list) or not choices:
        invalid()
    keys = []
    for choice in choices:
        if not isinstance(choice, dict) or not set(CHOICE_FIELDS) <= choice.keys(): invalid()
        if any(not isinstance(choice[field], str) for field in ('choice_key', 'text_en', 'text_ko')) or not 1 <= len(choice['choice_key']) <= 8 or type(choice['sort_order']) is not int: invalid()
        keys.append(choice['choice_key'])
    answers = snapshot['final_answers']
    if len(keys) != len(set(keys)) or not isinstance(answers, list) or any(not isinstance(key, str) for key in answers): invalid()
    count = snapshot['required_answer_count']
    if type(count) is not int or not 1 <= count <= len(keys) or len(answers) != count or len(set(answers)) != count or not set(answers) <= set(keys): invalid()
    explanation = snapshot['explanation']
    if explanation is not None:
        if not isinstance(explanation, dict) or not set(EXPLANATION_FIELDS) <= explanation.keys() or explanation['language'] != 'ko': invalid()
        if any(not isinstance(explanation[field], str) for field in EXPLANATION_FIELDS if field not in ('keywords_json', 'choice_analysis_json')): invalid()
        if not isinstance(explanation['keywords_json'], list) or not isinstance(explanation['choice_analysis_json'], dict): invalid()
        bound_keys = explanation.get('answer_keys_json')
        if bound_keys is not None and (not isinstance(bound_keys, list) or any(not isinstance(key, str) for key in bound_keys)):
            invalid()


def restore_review(db: Session, audit_id: int, expected_current_fingerprint: str) -> dict[str, Any]:
    """Caller owns transaction. No learner/grade/session tables are touched."""
    audit = db.scalar(select(QuestionReviewAudit).where(QuestionReviewAudit.id == audit_id).with_for_update())
    if audit is None:
        raise HTTPException(404, 'Question review not found')
    question = db.scalar(select(Question).where(Question.id == audit.question_id).with_for_update().execution_options(populate_existing=True))
    if question is None:
        raise HTTPException(404, 'Question not found')
    # Lock children as well, including the records used by the snapshot helper.
    choices = db.scalars(select(QuestionChoice).where(QuestionChoice.question_id == question.id).with_for_update().execution_options(populate_existing=True)).all()
    versions = db.scalars(select(QuestionAnswerVersion).where(QuestionAnswerVersion.question_id == question.id).with_for_update().execution_options(populate_existing=True)).all()
    explanations = db.scalars(select(QuestionExplanation).where(QuestionExplanation.question_id == question.id).with_for_update().execution_options(populate_existing=True)).all()
    set_committed_value(question, 'choices', choices)
    before, after = audit.before_snapshot_json, audit.after_snapshot_json
    _validate_snapshot(db, before, question)
    _validate_snapshot(db, after, question)
    live = review_snapshot(db, question, lock=True)
    if snapshot_fingerprint(live) != expected_current_fingerprint or not snapshot_matches_history(live, after):
        raise HTTPException(409, 'Question content changed; refresh the review before restoring')

    for field in QUESTION_FIELDS:
        setattr(question, field, before[field])
    existing = {choice.choice_key: choice for choice in question.choices}
    restored_keys = {choice['choice_key'] for choice in before['choices']}
    for key, choice in existing.items():
        if key not in restored_keys:
            question.choices.remove(choice)
    for data in before['choices']:
        choice = existing.get(data['choice_key'])
        if choice is None:
            choice = QuestionChoice(**{field: data[field] for field in CHOICE_FIELDS})
            question.choices.append(choice)
        else:
            for field in CHOICE_FIELDS:
                setattr(choice, field, data[field])
    for version in versions:
        if version.answer_source == 'admin_final': version.is_current = False
    restored_version = QuestionAnswerVersion(question_id=question.id, answer_source='admin_final', answers_json=list(before['final_answers']), is_current=True, reason=f'Restore audit {audit.id} ({audit.audit_batch})')
    db.add(restored_version)
    db.flush()
    explanation = next((item for item in explanations if item.language == 'ko'), None)
    data = before['explanation']
    if data is None:
        if explanation is not None: db.delete(explanation)
    else:
        if explanation is None:
            explanation = QuestionExplanation(question_id=question.id, language='ko')
            db.add(explanation)
        for field in EXPLANATION_FIELDS:
            setattr(explanation, field, data[field])
        # Old snapshots contain prose, not proof of consistency. Never bless it.
        for field in ('answer_version_id', 'answer_keys_json', 'source_fingerprint'):
            if hasattr(explanation, field): setattr(explanation, field, None)
        from app.services.explanation_integrity import source_fingerprint
        if (data.get('answer_version_id') is not None
                and isinstance(data.get('answer_keys_json'), list)
                and sorted(data['answer_keys_json']) == sorted(before['final_answers'])
                and data.get('source_fingerprint') == source_fingerprint(question)):
            explanation.answer_version_id = restored_version.id
            explanation.answer_keys_json = sorted(before['final_answers'])
            explanation.source_fingerprint = source_fingerprint(question)
    db.flush()
    restored = review_snapshot(db, question, lock=True)
    record = QuestionReviewAudit(question_id=question.id, audit_batch=f'rollback-{uuid4()}', disposition='restored', audit_status='confirmed', issue_summary=f'Restore audit {audit.id} ({audit.audit_batch})', correction_summary='Restored historical question content only; learner records unchanged.', proposed_answers=list(before['final_answers']), content_fingerprint=snapshot_fingerprint(restored), before_snapshot_json=live, after_snapshot_json=restored)
    db.add(record)
    db.flush()
    return {'audit_id': record.id, 'snapshot': restored, 'current_fingerprint': snapshot_fingerprint(restored)}
