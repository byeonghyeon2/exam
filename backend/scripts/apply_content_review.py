"""Apply explicit administrator-reviewed content; read-only unless --apply is set.

Never infers answers, calls AI, or changes learner/grade records. Use a dedicated
session and retain the exclusive before.json backup for content-only restoration.
"""
from __future__ import annotations

import argparse
import json
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.models.entities import (
    Question,
    QuestionAnswerVersion,
    QuestionChoice,
    QuestionExplanation,
    QuestionReviewAudit,
)
from app.services.explanation_integrity import bind_explanation, binding_review_reason
from app.services.question_review_history import review_snapshot
from app.services.question_review_restore import EXPLANATION_FIELDS, snapshot_fingerprint
from scripts.explanation_bundle import read_json

BINDING_FIELDS = ('answer_version_id', 'answer_keys_json', 'source_fingerprint')


class Change(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    question_id: StrictInt = Field(gt=0)
    question_uid: StrictStr = Field(min_length=1)
    before_snapshot: dict
    after_snapshot: dict
    reason: StrictStr = Field(min_length=1)
    sources: list[StrictStr] = Field(min_length=1)


class Manifest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    batch: StrictStr = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')
    changes: list[Change] = Field(min_length=1)


def normalized(snapshot: dict) -> dict:
    result = deepcopy(snapshot)
    if isinstance(result.get('explanation'), dict):
        for field in BINDING_FIELDS:
            result['explanation'][field] = None
    return result


def _validate(change: Change, live: dict) -> None:
    before, after = change.before_snapshot, change.after_snapshot
    if set(before) != set(live) or set(after) != set(live):
        raise ValueError('Canonical snapshot fields required; extra edits forbidden')
    if before['question_id'] != change.question_id or before['question_uid'] != change.question_uid:
        raise ValueError('Snapshot identity mismatch')
    mutable = {'question_en', 'question_ko', 'choices', 'final_answers', 'explanation'}
    if any(type(after[k]) is not type(before[k]) or after[k] != before[k] for k in before if k not in mutable):
        raise ValueError('Identity, status, count, activation or classification edit forbidden')
    if any(not isinstance(after[k], str) or not after[k].strip() for k in ('question_en', 'question_ko')):
        raise ValueError('Nonempty question text required')
    choices = after['choices']
    if not isinstance(choices, list) or len(choices) != len(before['choices']):
        raise ValueError('Choice count change forbidden')
    for old, new in zip(before['choices'], choices):
        if (not isinstance(new, dict) or set(new) != {'choice_key', 'text_en', 'text_ko', 'sort_order'}
                or new['choice_key'] != old['choice_key'] or new['sort_order'] != old['sort_order']
                or type(new['sort_order']) is not int
                or any(not isinstance(new[k], str) or not new[k].strip() for k in ('text_en', 'text_ko'))):
            raise ValueError('Choice keys/order must be unchanged and text complete')
    keys = [c['choice_key'] for c in choices]
    answers = after['final_answers']
    if (not isinstance(answers, list) or any(not isinstance(a, str) for a in answers)
            or len(answers) != before['required_answer_count'] or len(set(answers)) != len(answers)
            or len(keys) != len(set(keys)) or not set(answers) <= set(keys)):
        raise ValueError('Invalid explicit answer keys/count')
    explanation = after['explanation']
    if (not isinstance(explanation, dict) or set(explanation) != set(EXPLANATION_FIELDS) | set(BINDING_FIELDS)
            or explanation['language'] != 'ko' or explanation['generation_status'] != 'complete'):
        raise ValueError('Complete canonical Korean explanation required')
    for field in ('correct_answer_summary', 'core_reason', 'related_concepts', 'exam_traps', 'memory_summary'):
        if not isinstance(explanation[field], str) or not explanation[field].strip():
            raise ValueError('All seven explanation fields must be complete')
    keywords = explanation['keywords_json']
    analysis = explanation['choice_analysis_json']
    if (not isinstance(keywords, list) or not keywords or any(not isinstance(k, str) or not k.strip() for k in keywords)
            or not isinstance(analysis, dict) or set(analysis) != set(keys)
            or any(not isinstance(v, str) or not v.strip() for v in analysis.values())):
        raise ValueError('Complete keywords and choice coverage required')
    if not change.reason.strip() or any(urlparse(s).scheme not in ('http', 'https') or not urlparse(s).netloc for s in change.sources):
        raise ValueError('Review reason and reference URLs required')


def _plan(db: Session, manifest: Manifest) -> list[dict]:
    plans = []
    for change in sorted(manifest.changes, key=lambda c: c.question_id):
        q = db.scalar(select(Question).where(Question.id == change.question_id).with_for_update().execution_options(populate_existing=True))
        if q is None or q.question_uid != change.question_uid:
            raise ValueError('Question identity mismatch')
        children = {}
        for model in (QuestionChoice, QuestionAnswerVersion, QuestionExplanation):
            children[model] = list(db.scalars(select(model).where(model.question_id == q.id).with_for_update().execution_options(populate_existing=True)))
        set_committed_value(q, 'choices', children[QuestionChoice])
        set_committed_value(q, 'answer_versions', children[QuestionAnswerVersion])
        if len([v for v in q.answer_versions if v.answer_source == 'admin_final' and v.is_current]) != 1:
            raise ValueError('Exactly one authoritative current answer required')
        live = review_snapshot(db, q, lock=True)
        _validate(change, live)
        audit = db.scalar(select(QuestionReviewAudit).where(QuestionReviewAudit.question_id == q.id, QuestionReviewAudit.audit_batch == manifest.batch).with_for_update().execution_options(populate_existing=True))
        if audit:
            if (audit.before_snapshot_json != change.before_snapshot or audit.correction_summary != change.reason
                    or audit.sources_json != change.sources or audit.disposition != 'corrected'
                    or audit.after_snapshot_json != live or audit.content_fingerprint != snapshot_fingerprint(live)
                    or normalized(live) != normalized(change.after_snapshot)):
                raise ValueError('Replay conflicts with audit or current snapshot')
        elif live != change.before_snapshot or snapshot_fingerprint(live) != snapshot_fingerprint(change.before_snapshot):
            raise ValueError('Reviewed source snapshot changed')
        plans.append({'question': q, 'change': change, 'live': live, 'children': children, 'already': audit is not None})
    return plans


def _write(path: Path, value: object) -> None:
    with path.open('x', encoding='utf-8') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, default=str)


def apply_content_review(db: Session, raw: dict, backup_dir: Path | None = None, *, apply: bool = False) -> dict:
    manifest = Manifest.model_validate(raw)
    if len({c.question_id for c in manifest.changes}) != len(manifest.changes) or len({c.question_uid for c in manifest.changes}) != len(manifest.changes):
        raise ValueError('Duplicate identity')
    if db.new or db.dirty or db.deleted:
        raise ValueError('Clean dedicated session required')
    try:
        plans = _plan(db, manifest)
        receipt = {'batch': manifest.batch, 'mode': 'apply' if apply else 'preflight', 'pending': sum(not p['already'] for p in plans), 'already': sum(p['already'] for p in plans)}
        if not apply:
            db.rollback()
            return receipt
        if backup_dir is None:
            raise ValueError('--apply requires --backup-dir')
        if receipt['pending'] == 0:
            db.rollback()
            return receipt
        directory = backup_dir / manifest.batch
        directory.mkdir(parents=True, exist_ok=False)
        _write(directory / 'before.json', {'manifest': raw, 'snapshots': [p['live'] for p in plans], 'rows': [{'Question': {col.name: deepcopy(getattr(p['question'], col.name)) for col in Question.__table__.columns}, **{model.__name__: [{col.name: deepcopy(getattr(row, col.name)) for col in row.__table__.columns} for row in rows] for model, rows in p['children'].items()}} for p in plans]})
        _write(directory / 'receipt.json', receipt)
        plans = _plan(db, manifest)  # validate the entire batch again before any write
        for plan in plans:
            if plan['already']:
                continue
            q, change = plan['question'], plan['change']
            after = change.after_snapshot
            for field in ('question_en', 'question_ko'):
                setattr(q, field, after[field])
            choices = {c.choice_key: c for c in q.choices}
            for data in after['choices']:
                for field in ('text_en', 'text_ko'):
                    setattr(choices[data['choice_key']], field, data[field])
            if after['final_answers'] != plan['live']['final_answers']:
                for version in q.answer_versions:
                    if version.answer_source == 'admin_final': version.is_current = False
                version = QuestionAnswerVersion(question_id=q.id, answer_source='admin_final', answers_json=list(after['final_answers']), is_current=True, reason=change.reason)
                q.answer_versions.append(version)
            db.flush()
            item = next((e for e in plan['children'][QuestionExplanation] if e.language == 'ko'), None)
            if item is None:
                item = QuestionExplanation(question_id=q.id, language='ko')
                db.add(item)
            for field in EXPLANATION_FIELDS:
                setattr(item, field, deepcopy(after['explanation'][field]))
            bind_explanation(q, item)
            if binding_review_reason(q, item) is not None:
                raise ValueError('Explanation conflicts with reviewed answer')
            db.flush()
            actual = review_snapshot(db, q, lock=True)
            if normalized(actual) != normalized(after):
                raise RuntimeError('After snapshot verification failed')
            db.add(QuestionReviewAudit(question_id=q.id, audit_batch=manifest.batch, disposition='corrected', audit_status='confirmed', issue_summary=change.reason, correction_summary=change.reason, sources_json=change.sources, proposed_answers=list(after['final_answers']), content_fingerprint=snapshot_fingerprint(actual), before_snapshot_json=change.before_snapshot, after_snapshot_json=actual))
        db.flush()
        if not all(p['already'] for p in _plan(db, manifest)):
            raise RuntimeError('Transaction verification failed')
        db.commit()
        db.expire_all()
        if not all(p['already'] for p in _plan(db, manifest)):
            raise RuntimeError('Post-commit verification failed')
        _write(directory / 'verified.json', receipt)
        db.rollback()
        return receipt
    except Exception:
        db.rollback()
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', type=Path, required=True)
    parser.add_argument('--backup-dir', type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        print(json.dumps(apply_content_review(db, read_json(args.file), args.backup_dir, apply=args.apply)))


if __name__ == '__main__':
    main()
