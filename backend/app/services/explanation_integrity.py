"""Bind cached explanations to server-owned answers and exact source content."""
import hashlib
import json
import re

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.entities import Question, QuestionExplanation, QuestionReport


def source_fingerprint(question: Question) -> str:
    content = {
        'ko': question.question_ko, 'en': question.question_en,
        'type': question.question_type, 'required_count': question.required_answer_count,
        'choices': sorted(
            [(c.choice_key, c.text_ko, c.text_en) for c in question.choices],
            key=lambda c: c[0],
        ),
    }
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def current_version(question: Question):
    versions = [v for v in question.answer_versions if v.is_current and v.answer_source == 'admin_final']
    return versions[0] if len(versions) == 1 else None


def bind_explanation(question: Question, item: QuestionExplanation) -> None:
    version = current_version(question)
    if version is None:
        raise ValueError('Exactly one current official answer version is required')
    item.answer_version_id = version.id
    item.answer_keys_json = sorted(version.answers_json)
    item.source_fingerprint = source_fingerprint(question)


def binding_review_reason(question: Question, item: QuestionExplanation) -> str | None:
    if any(getattr(item, field, None) is None for field in (
        'answer_version_id', 'answer_keys_json', 'source_fingerprint',
    )):
        return 'legacy_unbound'
    version = current_version(question)
    if version is None:
        return 'official_answer_unavailable'
    if sorted(item.answer_keys_json) != sorted(version.answers_json):
        return 'answer_keys_changed'
    if item.answer_version_id != version.id:
        return 'answer_version_changed'
    if item.source_fingerprint != source_fingerprint(question):
        return 'source_changed'
    summary_keys = strict_summary_keys(getattr(item, 'correct_answer_summary', ''))
    if summary_keys is not None and summary_keys != sorted(version.answers_json):
        return 'summary_answer_conflict'
    return None


def strict_summary_keys(summary: str) -> list[str] | None:
    """Read only an affirmative leading label, never keys from free-form prose.

    The label must end the field or a sentence. Negative, conditional and
    hypothetical continuations therefore do not establish an answer claim.
    """
    separator = r'(?:[,/+]|와|과|및|그리고|\band\b)'
    match = re.match(
        r'\A\s*(?:정답(?:은|는)?|Correct answers?(?:\s+(?:is|are))?|Answers?(?:\s+(?:is|are))?)'
        r'\s*:?\s*([A-Z](?:\s*' + separator + r'\s*[A-Z])*)'
        r'\s*(?:입니다)?\s*(?:[.。](?=\s|$)|$)', summary, re.IGNORECASE,
    )
    if not match:
        return None
    keys = re.split(r'\s*' + separator + r'\s*', match.group(1).upper(), flags=re.IGNORECASE)
    return sorted(keys) if len(keys) == len(set(keys)) else None


def require_current_explanation(db: Session, question: Question, item: QuestionExplanation) -> None:
    reason = binding_review_reason(question, item)
    if reason is None:
        return
    report_review_required(db, question, item, reason)


def generation_snapshot(question: Question) -> tuple:
    version = current_version(question)
    return (getattr(version, 'id', None), tuple(sorted(version.answers_json)) if version else (),
            source_fingerprint(question))


def report_review_required(db: Session, question: Question,
                           item: QuestionExplanation | None, reason: str) -> None:
    version = current_version(question)
    identity = json.dumps([question.id, getattr(item, 'id', None), getattr(version, 'id', None),
                           source_fingerprint(question), reason], separators=(',', ':'))
    dedup_key = 'explanation:' + hashlib.sha256(identity.encode()).hexdigest()
    report = db.scalar(select(QuestionReport).where(QuestionReport.dedup_key == dedup_key))
    if report is None:
        try:
            with db.begin_nested():
                db.add(QuestionReport(question_id=question.id, report_type='explanation_error',
                    description=f'Cached explanation requires administrator review: {reason}',
                    dedup_key=dedup_key))
                db.flush()
        except IntegrityError:
            # Another request inserted the same report; retain the outer transaction.
            pass
    question.is_reported = True
    from app.services.notifications import notify_admin
    notify_admin(db, kind='explanation_review', title='해설 관리자 검토 필요',
                 message=f'Question {question.id}: {reason}', dedup_key=dedup_key,
                 question_id=question.id)
    db.commit()
    raise HTTPException(409, {
        'code': 'EXPLANATION_REVIEW_REQUIRED', 'reason': reason,
        'message': '해설의 정답 또는 원문 확인이 필요하여 관리자에게 신고했습니다. 다음 문제로 이동해 주세요.',
    })
