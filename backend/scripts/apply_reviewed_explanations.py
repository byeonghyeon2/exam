"""Insert reviewed explanations only, with a before-image and preservation check.

Read-only unless --apply. Existing rows of any status are skipped, never updated.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import QuestionExplanation

try:
    from scripts.explanation_bundle import import_bundle, read_json
except ModuleNotFoundError:  # Standalone root-owned operational staging directory.
    from explanation_bundle import import_bundle, read_json


def before_images(db: Session) -> dict[int, dict]:
    return {
        row.id: {column.name: str(getattr(row, column.name)) for column in row.__table__.columns}
        for row in db.scalars(select(QuestionExplanation).order_by(QuestionExplanation.id))
    }


def apply_reviewed(db: Session, raw: dict, output_dir: Path, *, apply: bool = False) -> dict:
    # Source model was not reported by the supplied file. Do not invent one.
    model = 'external-gpt-reviewed-model-unreported'
    if any(row['status'] != 'ready' for row in raw['results']):
        raise ValueError('Production candidate must contain approved ready results only')
    before = before_images(db)
    preflight = import_bundle(db, raw, skip_existing=True)
    if not apply:
        return {'mode': 'preflight', **preflight, 'existing_rows': len(before)}
    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / 'explanations-before.json').open('x', encoding='utf-8') as handle:
        json.dump(before, handle, ensure_ascii=False, indent=2)
    result = import_bundle(db, raw, apply=True, model=model, skip_existing=True)
    db.flush()
    # Validate old row values before committing any insertion.
    db.expire_all()
    after = before_images(db)
    if any(after.get(key) != value for key, value in before.items()):
        raise RuntimeError('Existing explanation changed before commit; refuse transaction')
    inserted = sorted(set(after) - set(before))
    receipt = {'mode': 'apply', **result, 'preserved_existing_rows': len(before), 'inserted_ids': inserted}
    with (output_dir / 'planned-insertions.json').open('x', encoding='utf-8') as handle:
        json.dump(receipt, handle, ensure_ascii=False, indent=2)
    db.commit()
    db.expire_all()
    actual = before_images(db)
    if any(actual.get(key) != value for key, value in before.items()):
        raise RuntimeError('Post-commit existing-row comparison differs; inspect receipt and concurrent writes')
    verified = import_bundle(db, raw, skip_existing=True)
    if verified['pending'] != 0:
        raise RuntimeError('Post-commit insertion verification failed')
    with (output_dir / 'verified.json').open('x', encoding='utf-8') as handle:
        json.dump(receipt, handle, ensure_ascii=False, indent=2)
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        result = apply_reviewed(db, read_json(args.file), args.output_dir, apply=args.apply)
        print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
