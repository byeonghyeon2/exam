"""Bind legacy explanations only from an explicit administrator-reviewed manifest.

Defaults to read-only. No answer inference, AI requests, or review-history writes.
"""
from __future__ import annotations

import argparse
import json
from copy import deepcopy
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.models.entities import Question, QuestionAnswerVersion, QuestionChoice, QuestionExplanation
from app.services.explanation_binding_review import binding_snapshot as review_snapshot
from app.services.explanation_binding_review import snapshot_fingerprint
from app.services.explanation_integrity import bind_explanation, binding_review_reason
from scripts.explanation_bundle import read_json

BINDING_FIELDS = ('answer_version_id', 'answer_keys_json', 'source_fingerprint')


class Entry(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    question_id: StrictInt = Field(gt=0)
    question_uid: StrictStr = Field(min_length=1)
    answer_version_id: StrictInt = Field(gt=0)
    reviewed_answer_keys: list[StrictStr] = Field(min_length=1)
    expected_snapshot_fingerprint: StrictStr = Field(pattern=r'^[a-f0-9]{64}$')
    review_reason: StrictStr = Field(min_length=1)


class Manifest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    batch: StrictStr = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$')
    entries: list[Entry] = Field(min_length=1)


def unbound_snapshot(snapshot: dict) -> dict:
    result = deepcopy(snapshot)
    if result['explanation']:
        for field in BINDING_FIELDS:
            result['explanation'][field] = None
    return result


def _plan(db: Session, manifest: Manifest) -> list[dict]:
    plans = []
    for entry in sorted(manifest.entries, key=lambda e: e.question_id):
        q = db.scalar(select(Question).where(Question.id == entry.question_id)
                      .with_for_update().execution_options(populate_existing=True))
        if q is None or q.question_uid != entry.question_uid:
            raise ValueError('Question identity mismatch')
        if not q.is_active or q.verification_status not in ('verified', 'provided'):
            raise ValueError('Question is not eligible')
        # Lock and refresh all children, not only a limited latest-answer query.
        children = {}
        for model in (QuestionAnswerVersion, QuestionChoice, QuestionExplanation):
            children[model] = list(db.scalars(select(model).where(model.question_id == q.id)
                                  .with_for_update().execution_options(populate_existing=True)))
        set_committed_value(q, 'answer_versions', children[QuestionAnswerVersion])
        set_committed_value(q, 'choices', children[QuestionChoice])
        versions = [v for v in q.answer_versions if v.is_current and v.answer_source == 'admin_final']
        keys = entry.reviewed_answer_keys
        choices = [c.choice_key for c in q.choices]
        if (len(versions) != 1 or versions[0].id != entry.answer_version_id
                or sorted(versions[0].answers_json) != sorted(keys)
                or len(keys) != len(set(keys)) or len(keys) != q.required_answer_count
                or len(choices) != len(set(choices)) or not set(keys) <= set(choices)):
            raise ValueError('Reviewed answers/version mismatch')
        if not entry.review_reason.strip():
            raise ValueError('Review reason must not be blank')
        item = next((row for row in children[QuestionExplanation] if row.language == 'ko'), None)
        if (item is None or item.generation_status != 'complete'
                or not item.correct_answer_summary.strip() or not item.core_reason.strip()
                or not isinstance(item.choice_analysis_json, dict)
                or set(item.choice_analysis_json) != set(choices)
                or any(not isinstance(v, str) or not v.strip() for v in item.choice_analysis_json.values())):
            raise ValueError('Complete Korean explanation and full choice analysis required')
        snapshot = review_snapshot(db, q, lock=True)
        already = all(getattr(item, field) is not None for field in BINDING_FIELDS)
        if already and binding_review_reason(q, item) is not None:
            raise ValueError('Existing binding is stale or conflicts')
        if not already and any(getattr(item, field) is not None for field in BINDING_FIELDS):
            raise ValueError('Partial binding requires separate review')
        expected = entry.expected_snapshot_fingerprint
        if snapshot_fingerprint(snapshot) != expected and not (
                already and snapshot_fingerprint(unbound_snapshot(snapshot)) == expected):
            raise ValueError('Reviewed source snapshot changed')
        # Validate summary consistency as an additional veto, never infer reviewed keys.
        from types import SimpleNamespace
        proposed = SimpleNamespace(correct_answer_summary=item.correct_answer_summary)
        bind_explanation(q, proposed)
        if binding_review_reason(q, proposed) is not None:
            raise ValueError('Explanation conflicts with reviewed answers')
        plans.append({'question': q, 'item': item, 'snapshot': snapshot, 'already': already,
                      'binding': {field: getattr(proposed, field) for field in BINDING_FIELDS},
                      'before': {c.name: deepcopy(getattr(item, c.name)) for c in item.__table__.columns}})
    return plans


def _write(path: Path, value: object) -> None:
    with path.open('x', encoding='utf-8') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, default=str)


def apply_reviewed_bindings(db: Session, raw: dict, backup_dir: Path | None = None, *, apply: bool = False) -> dict:
    manifest = Manifest.model_validate(raw)
    if len({e.question_id for e in manifest.entries}) != len(manifest.entries) or len({e.question_uid for e in manifest.entries}) != len(manifest.entries):
        raise ValueError('Duplicate manifest identity')
    if db.new or db.dirty or db.deleted:
        raise ValueError('A clean dedicated session is required')
    try:
        plans = _plan(db, manifest)
        receipt = {'batch': manifest.batch, 'mode': 'apply' if apply else 'preflight',
                   'pending': sum(not p['already'] for p in plans),
                   'already': sum(p['already'] for p in plans)}
        if not apply:
            db.rollback()
            return receipt
        if backup_dir is None:
            raise ValueError('--apply requires --backup-dir')
        # Caller chooses a protected location; exclusive creation prevents overwrite/replay loss.
        directory = backup_dir / manifest.batch
        directory.mkdir(parents=True, exist_ok=False)
        _write(directory / 'before.json', {'manifest': raw, 'rows': [p['before'] for p in plans],
                                         'snapshots': [p['snapshot'] for p in plans]})
        _write(directory / 'receipt.json', receipt)
        # Re-read after backup I/O before writing anything.
        refreshed = _plan(db, manifest)
        if [p['before'] for p in plans] != [p['before'] for p in refreshed]:
            raise ValueError('Explanation changed during backup')
        for plan in plans:
            if not plan['already']:
                db.execute(update(QuestionExplanation).where(QuestionExplanation.id == plan['item'].id)
                           .values(**plan['binding'], updated_at=plan['before']['updated_at']))
        db.flush()
        db.expire_all()
        for plan in plans:
            current = db.get(QuestionExplanation, plan['before']['id'])
            expected = {**plan['before'], **plan['binding']}
            if any(getattr(current, field) != value for field, value in expected.items()):
                raise RuntimeError('Explanation preservation check failed')
            if unbound_snapshot(review_snapshot(db, plan['question'], lock=True)) != unbound_snapshot(plan['snapshot']):
                raise RuntimeError('Source changed during binding')
        db.commit()
        db.expire_all()
        verified = _plan(db, manifest)
        if not all(p['already'] for p in verified):
            raise RuntimeError('Post-commit binding verification failed')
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
        print(json.dumps(apply_reviewed_bindings(db, read_json(args.file), args.backup_dir, apply=args.apply)))


if __name__ == '__main__':
    main()
