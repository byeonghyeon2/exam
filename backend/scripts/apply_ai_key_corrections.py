"""Preflight/apply only the two independently reviewed AI-conflict answer keys."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.models.entities import (
    Certification,
    Question,
    QuestionAnswerVersion,
    QuestionChoice,
    QuestionExplanation,
    QuestionReviewAudit,
)
from app.services.question_review_history import review_snapshot
from scripts.apply_report_corrections import columns, fields
from scripts.explanation_bundle import Explanation, fingerprint, read_json, snapshot

BATCH = 'ai-key-review-20261220'
REVIEWS = {
    448: ('AWS-DEA-C01-000016', 'B',
          '기존 A는 RA3 클러스터가 아닌 Serverless 작업 그룹을 대상으로 합니다.',
          '정답을 A에서 B로 교정했습니다. 프로비저닝된 Redshift 클러스터의 WLM 대기열에서 concurrency_scaling을 auto로 설정합니다. 일일 사용량 제한은 활성화 설정이 아닙니다.',
          ['https://docs.aws.amazon.com/redshift/latest/dg/concurrency-scaling.html',
           'https://docs.aws.amazon.com/redshift/latest/mgmt/workload-mgmt-config.html']),
    682: ('AWS-DEA-C01-000252', 'D',
          '기존 A의 s3:GetObjectAcl 권한은 처리 완료 북마크 저장을 대신하지 않습니다.',
          '정답을 A에서 D로 교정했습니다. 작업 끝의 job.commit()이 없으면 북마크 상태가 저장되지 않아 다음 실행에서 기존 파일을 다시 처리할 수 있습니다.',
          ['https://docs.aws.amazon.com/glue/latest/dg/programming-etl-connect-bookmarks.html']),
}


def apply_corrections(db: Session, payload: dict, *, apply: bool = False, backup_dir: Path | None = None) -> dict:
    if not isinstance(payload, dict) or set(payload) != {'corrections'}:
        raise ValueError('Invalid correction payload')
    items = payload['corrections']
    ids = [item['original']['question_id'] for item in items]
    if len(ids) != len(REVIEWS) or set(ids) != set(REVIEWS):
        raise ValueError('Expected exactly the two reviewed questions')
    staged, replayed = [], 0
    for item in sorted(items, key=lambda item: item['original']['question_id']):
        original = item['original']
        qid = original['question_id']
        uid, answer, issue, reason, sources = REVIEWS[qid]
        if (fingerprint(original) != item['fingerprint'] or original['question_uid'] != uid
                or original['certification_code'] != 'DEA-C01'
                or original['verified_answers'] != ['A'] or original['required_answer_count'] != 1):
            raise ValueError(f'Invalid original snapshot: {qid}')
        patch = Explanation.model_validate(item['explanation']).model_dump()
        if patch['choice_analysis_json'].keys() != {c['key'] for c in original['choices']}:
            raise ValueError(f'Incomplete choice explanation: {qid}')
        patch.update(generation_status='complete', model_name='reviewed-aws-docs-20261220', prompt_version='ai-key-review-v1')

        def rows(model, *conditions):
            query = select(model).where(*conditions).order_by(model.id).execution_options(populate_existing=True)
            return list(db.scalars(query.with_for_update() if apply else query))

        questions = rows(Question, Question.id == qid)
        if not questions or questions[0].question_uid != uid:
            raise ValueError(f'Missing question identity: {qid}')
        q = questions[0]
        cert = db.get(Certification, q.certification_id)
        if not q.is_active or q.verification_status not in {'verified', 'provided'} or cert is None or cert.certification_code != 'DEA-C01':
            raise ValueError(f'Question eligibility changed: {qid}')
        rows(QuestionChoice, QuestionChoice.question_id == qid)
        versions = rows(QuestionAnswerVersion, QuestionAnswerVersion.question_id == qid)
        explanations = rows(QuestionExplanation, QuestionExplanation.question_id == qid)
        audits = rows(QuestionReviewAudit, QuestionReviewAudit.question_id == qid, QuestionReviewAudit.audit_batch == BATCH)
        current = [v for v in versions if v.is_current]
        old = next((v for v in versions if v.id == original['answer_version_id']), None)
        if len(current) != 1 or old is None or old.answers_json != ['A'] or old.answer_source != 'admin_final':
            raise ValueError(f'Answer source changed: {qid}')
        expected = dict(original)
        if audits:
            expected.update(verified_answers=[answer], answer_version_id=current[0].id)
        db.expire(q, ['choices', 'answer_versions'])
        if snapshot(q, 'DEA-C01') != expected:
            raise ValueError(f'Question content changed: {qid}')
        explanation = next((e for e in explanations if e.language == 'ko'), None)
        if audits:
            audit = audits[0]
            if (old.is_current or current[0].reason != reason or explanation is None
                    or fields(explanation, tuple(patch)) != patch
                    or audit.content_fingerprint != item['fingerprint']
                    or audit.proposed_answers != [answer] or audit.correction_summary != reason):
                raise ValueError(f'Partial or altered correction: {qid}')
            replayed += 1
            continue
        if not old.is_current:
            raise ValueError(f'Original answer no longer current: {qid}')
        audit = {'question_id': qid, 'audit_batch': BATCH, 'disposition': 'corrected', 'audit_status': 'confirmed',
                 'issue_summary': issue, 'correction_summary': reason, 'source_pdf_page': q.source_page,
                 'sources_json': sources, 'proposed_answers': [answer], 'content_fingerprint': item['fingerprint']}
        backup = {'question': columns(q), 'answer_versions': [columns(v) for v in versions],
                  'explanations': [columns(e) for e in explanations]}
        staged.append((q, old, explanation, patch, audit, reason, answer, backup))
    backup_path = None
    if apply and staged:
        if backup_dir is None:
            raise ValueError('Backup directory required')
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / f'{BATCH}-{utcnow():%Y%m%dT%H%M%S%fZ}.json'
        with backup_path.open('x', encoding='utf-8') as handle:
            json.dump([entry[-1] for entry in staged], handle, ensure_ascii=False, indent=2, default=str)
        for q, old, explanation, patch, audit, reason, answer, _backup in staged:
            before_snapshot = review_snapshot(db, q)
            old.is_current = False
            db.add(QuestionAnswerVersion(question_id=q.id, answer_source='admin_final', answers_json=[answer], is_current=True, reason=reason))
            if explanation is None:
                explanation = QuestionExplanation(question_id=q.id, language='ko')
            for key, value in patch.items():
                setattr(explanation, key, value)
            db.add(explanation)
            db.flush()
            db.add(QuestionReviewAudit(**audit, before_snapshot_json=before_snapshot,
                                       after_snapshot_json=review_snapshot(db, q)))
        db.flush()
    return {'pending': len(staged), 'already_applied': replayed, 'backup': str(backup_path) if backup_path else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', required=True, type=Path)
    parser.add_argument('--backup-dir', required=True, type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        payload = read_json(args.file)
        result = apply_corrections(db, payload, apply=args.apply, backup_dir=args.backup_dir)
        if args.apply:
            db.commit()
            if apply_corrections(db, payload)['already_applied'] != len(REVIEWS):
                raise RuntimeError('Post-commit verification failed')
        print(json.dumps({'mode': 'apply' if args.apply else 'preflight', **result}))


if __name__ == '__main__':
    main()
