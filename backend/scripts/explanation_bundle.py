"""Export missing eligible explanations; validate/import one reviewed GPT result file.

No AI requests. Import defaults to read-only; existing explanations are never overwritten.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Question, QuestionExplanation
from app.repositories.exams import ExamRepository
from app.services.explanation_integrity import bind_explanation, strict_summary_keys


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Identity(StrictModel):
    question_id: StrictInt
    question_uid: StrictStr
    fingerprint: StrictStr = Field(pattern=r'^[a-f0-9]{64}$')


class Explanation(StrictModel):
    correct_answer_summary: StrictStr
    core_reason: StrictStr
    keywords_json: list[StrictStr] = Field(min_length=1, max_length=12)
    choice_analysis_json: dict[StrictStr, StrictStr]
    related_concepts: StrictStr
    exam_traps: StrictStr
    memory_summary: StrictStr

    @field_validator('*')
    @classmethod
    def nonempty(cls, value):
        values = value.values() if isinstance(value, dict) else value if isinstance(value, list) else [value]
        if any(not item.strip() for item in values):
            raise ValueError('Explanation fields must not be blank')
        return value


class Result(Identity):
    status: Literal['ready', 'review_required']
    verified_answers: list[StrictStr]
    explanation: Explanation | None
    review_reason: StrictStr | None


class Bundle(StrictModel):
    schema_version: Literal['explanation-bundle-v1']
    certification_code: StrictStr
    language: Literal['ko']
    manifest_sha256: StrictStr = Field(pattern=r'^[a-f0-9]{64}$')
    manifest: list[Identity]
    results: list[Result]


def snapshot(question: Question, code: str) -> dict:
    versions = [v for v in question.answer_versions if v.is_current and v.answer_source == 'admin_final']
    if len(versions) != 1:
        raise ValueError(f'Ambiguous answer versions: {question.question_uid}')
    answers = sorted(versions[0].answers_json)
    choices = sorted(question.choices, key=lambda c: (c.sort_order, c.choice_key))
    keys = [c.choice_key for c in choices]
    if (not keys or len(keys) != len(set(keys)) or len(answers) != len(set(answers))
            or not set(answers) <= set(keys) or len(answers) != question.required_answer_count):
        raise ValueError(f'Invalid choices/answers: {question.question_uid}')
    return {
        'question_id': question.id, 'question_uid': question.question_uid,
        'certification_code': code, 'domain_id': question.domain_id,
        'question_type': question.question_type, 'required_answer_count': question.required_answer_count,
        'question_ko': question.question_ko, 'question_en': question.question_en,
        'choices': [{'key': c.choice_key, 'text_ko': c.text_ko, 'text_en': c.text_en} for c in choices],
        'verified_answers': answers, 'answer_version_id': versions[0].id,
    }


def fingerprint(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def export_bundle(db: Session, code: str) -> dict:
    cert = ExamRepository(db).certification(code)
    if cert is None or not cert.is_active:
        raise ValueError('Certification not active or not found')
    existing = set(db.scalars(select(QuestionExplanation.question_id).where(QuestionExplanation.language == 'ko')))
    questions = []
    manifest = []
    for question in sorted(ExamRepository(db).eligible_questions(cert.id), key=lambda q: q.id):
        if question.id in existing:
            continue
        data = snapshot(question, code)
        identity = {'question_id': question.id, 'question_uid': question.question_uid, 'fingerprint': fingerprint(data)}
        manifest.append(identity)
        questions.append({**data, 'fingerprint': identity['fingerprint']})
    return {'schema_version': 'explanation-bundle-v1', 'certification_code': code, 'language': 'ko', 'manifest_sha256': fingerprint({'manifest': manifest}), 'manifest': manifest, 'questions': questions}


def import_bundle(db: Session, raw: dict, *, apply: bool = False, model: str = '', skip_existing: bool = False) -> dict:
    bundle = Bundle.model_validate(raw)
    if bundle.manifest_sha256 != fingerprint({'manifest': [item.model_dump() for item in bundle.manifest]}):
        raise ValueError('Export manifest checksum mismatch')
    if apply and not model.strip():
        raise ValueError('Actual source model label is required for apply')
    if len(model) > 128:
        raise ValueError('Model label exceeds DB length')
    manifest = {item.question_id: item for item in bundle.manifest}
    results = {item.question_id: item for item in bundle.results}
    if (len(manifest) != len(bundle.manifest) or len(results) != len(bundle.results)
            or set(manifest) != set(results)
            or len({item.question_uid for item in bundle.manifest}) != len(manifest)):
        raise ValueError('Duplicate, missing or unexpected results')
    cert = ExamRepository(db).certification(bundle.certification_code)
    if cert is None or not cert.is_active:
        raise ValueError('Certification not active or not found')
    pending = []
    already = review = skipped = 0
    for identity in bundle.manifest:
        row = results[identity.question_id]
        if Identity.model_validate(row.model_dump(include=set(Identity.model_fields))) != identity:
            raise ValueError('Result identity differs from manifest')
        stmt = select(Question).where(Question.id == identity.question_id).execution_options(populate_existing=True)
        if apply:
            stmt = stmt.with_for_update()
        question = db.scalar(stmt)
        if question is None or question.certification_id != cert.id or question.question_uid != identity.question_uid:
            raise ValueError(f'Question identity mismatch: {identity.question_uid}')
        if skip_existing:
            exists = db.scalar(select(QuestionExplanation.id).where(
                QuestionExplanation.question_id == question.id,
                QuestionExplanation.language == 'ko',
            ))
            if exists is not None:
                skipped += 1
                continue
        if (question is None or question.certification_id != cert.id or not question.is_active
                or question.verification_status not in {'verified', 'provided'}):
            raise ValueError(f'Question is no longer eligible: {identity.question_uid}')
        db.expire(question, ['choices', 'answer_versions'])
        data = snapshot(question, bundle.certification_code)
        if fingerprint(data) != identity.fingerprint or data['question_uid'] != identity.question_uid:
            raise ValueError(f'Source changed: {identity.question_uid}')
        if sorted(row.verified_answers) != data['verified_answers']:
            raise ValueError(f'Answer mismatch: {identity.question_uid}')
        if row.status == 'review_required':
            if row.explanation is not None or not row.review_reason or not row.review_reason.strip():
                raise ValueError('Review requires reason and no explanation')
            review += 1
            continue
        if row.explanation is None or row.review_reason is not None:
            raise ValueError('Ready result requires explanation and no review reason')
        content = row.explanation.model_dump()
        if set(content['choice_analysis_json']) != {c['key'] for c in data['choices']}:
            raise ValueError(f'Choice keys mismatch: {identity.question_uid}')
        summary_keys = strict_summary_keys(content['correct_answer_summary'])
        if summary_keys is not None and summary_keys != data['verified_answers']:
            raise ValueError(f'Answer summary conflicts with reviewed answers: {identity.question_uid}')
        existing = db.scalar(select(QuestionExplanation).where(QuestionExplanation.question_id == question.id, QuestionExplanation.language == 'ko'))
        if existing is not None:
            if existing.generation_status == 'complete' and all(getattr(existing, k) == v for k, v in content.items()):
                already += 1
                continue
            raise ValueError(f'Existing explanation will not be overwritten: {identity.question_uid}')
        item = QuestionExplanation(question_id=question.id, language='ko',
            generation_status='complete', model_name=model, prompt_version='bundle-v1', **content)
        bind_explanation(question, item)
        pending.append(item)
    # Validate the entire file before staging any DB writes.
    if apply:
        for item in pending:
            db.add(item)
        db.flush()
    return {'total': len(results), 'pending': len(pending), 'already_applied': already, 'review_required': review, 'skipped_existing': skipped}


def read_json(path: Path) -> dict:
    def unique_pairs(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f'Duplicate JSON property: {key}')
            value[key] = item
        return value
    return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_pairs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    export = sub.add_parser('export')
    export.add_argument('--certification', required=True)
    export.add_argument('--output', type=Path, required=True)
    export.add_argument('--prompt', type=Path, required=True)
    load = sub.add_parser('import')
    load.add_argument('--file', type=Path, required=True)
    load.add_argument('--apply', action='store_true')
    load.add_argument('--model', default='')
    load.add_argument('--skip-existing', action='store_true', help='Skip any existing Korean explanation without modifying it')
    args = parser.parse_args()
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        if args.command == 'export':
            bundle = export_bundle(db, args.certification)
            prompt = args.prompt.read_text(encoding='utf-8')
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open('x', encoding='utf-8') as handle:
                handle.write(prompt + '\n\n## 실제 입력 데이터\n\n' + json.dumps(bundle, ensure_ascii=False, indent=2) + '\n')
            print(json.dumps({'exported': len(bundle['questions']), 'output': str(args.output)}))
        else:
            raw = read_json(args.file)
            result = import_bundle(db, raw, apply=args.apply, model=args.model, skip_existing=args.skip_existing)
            if args.apply:
                db.commit()
                db.expire_all()
                verified = import_bundle(db, raw, skip_existing=args.skip_existing)
                if verified['pending']:
                    raise RuntimeError('Post-commit verification failed')
            print(json.dumps({'mode': 'apply' if args.apply else 'preflight', **result}))


if __name__ == '__main__':
    main()
