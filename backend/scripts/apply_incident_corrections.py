"""Preflight or apply the reviewed incident corrections after the UI fix is deployed."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.models.entities import (
    Certification,
    Question,
    QuestionAnswerVersion,
    QuestionChoice,
    QuestionExplanation,
    QuestionReport,
    QuestionReviewAudit,
)
from app.services.question_review_history import review_snapshot
from scripts.apply_report_corrections import (
    EXPLANATION_FIELDS,
    QUESTION_FIELDS,
    REPORT_FIELDS,
    answer_snapshot,
    columns,
    fields,
)
from scripts.explanation_bundle import Explanation, fingerprint, read_json

AUDIT_BATCH = "ai-incident-20261220"
TARGETS = {
    5: (600, "AWS-DEA-C01-000169", ["B", "E"], "other"),
    6: (543, "AWS-DEA-C01-000111", ["B"], "missing_content"),
}
KEY_ID = 437
KEY_UID = "AWS-DEA-C01-000005"
OLD_VERSION_ID = 1311
CERT_CODE = "DEA-C01"
KEY_ISSUE = "The supplied key C relies on an unsupported direct Firehose destination."
KEY_REASON = (
    "A processes the stream with Managed Service for Apache Flink, writes to Timestream "
    "via a Flink connector and uses Grafana for live visualization. Amazon Data Firehose "
    "does not support Timestream as a native destination."
)
KEY_SOURCES = [
    "https://docs.aws.amazon.com/timestream/latest/developerguide/ApacheFlink.html",
    "https://docs.aws.amazon.com/firehose/latest/dev/what-is-this-service.html",
    "https://docs.aws.amazon.com/grafana/latest/userguide/timestream-datasource.html",
]
KEY_EXPLANATION_META = {
    "generation_status": "complete",
    "model_name": "reviewed-incident-20261220",
    "prompt_version": "incident-review-v1",
}


def typo_patch(original: dict[str, Any]) -> dict[str, str]:
    patch = {}
    for field, bucket in (("question_ko", "53 버킷"), ("question_en", "second 53 bucket")):
        text = original[field]
        if any(text.count(typo) != 1 for typo in ("AW5 Glue", bucket)):
            raise ValueError("Expected exactly one instance of each reviewed OCR typo")
        patch[field] = text.replace("AW5 Glue", "AWS Glue").replace(bucket, bucket.replace("53", "S3"))
    return patch


def _apply_incident(
    db: Session, payload: dict[str, Any], *, apply: bool, backup_dir: Path | None,
) -> dict[str, Any]:
    def rows(model: Any, *conditions: Any, order: tuple[Any, ...] = ()) -> list[Any]:
        query = select(model).where(*conditions).order_by(*(order or (model.id,)))
        if apply:
            query = query.with_for_update()
        return list(db.scalars(query.execution_options(populate_existing=True)))

    if not isinstance(payload, dict) or payload.keys() != {
        "report_snapshot", "original_question", "corrected_explanation", "resolution_notes",
    }:
        raise ValueError("Missing or unsupported incident payload fields")
    notes = payload["resolution_notes"]
    if not isinstance(notes, dict) or notes.keys() != {str(item) for item in TARGETS} or any(
        not isinstance(note, str) or not note.strip() for note in notes.values()
    ):
        raise ValueError("Expected exactly one nonempty note per scoped report")
    explanation_patch = Explanation.model_validate(payload["corrected_explanation"]).model_dump()
    explanation_patch.update(KEY_EXPLANATION_META)
    originals: dict[int, Any] = {}
    for item in payload["report_snapshot"]["items"]:
        report_id = item["report"]["id"]
        if type(report_id) is not int or report_id in originals:
            raise ValueError("Invalid or duplicate report in source snapshot")
        originals[report_id] = item
    if TARGETS.keys() - originals.keys():
        raise ValueError("Missing scoped report in source snapshot")

    original_key = dict(payload["original_question"])
    key_fingerprint = original_key.pop("fingerprint")
    if (
        (original_key["question_id"], original_key["question_uid"], original_key["certification_code"],
         original_key["answer_version_id"], original_key["verified_answers"])
        != (KEY_ID, KEY_UID, CERT_CODE, OLD_VERSION_ID, ["C"])
        or fingerprint(original_key) != key_fingerprint
    ):
        raise ValueError("Invalid original answer-key snapshot")

    cert = rows(Certification, Certification.certification_code == CERT_CODE)
    if not cert or not cert[0].is_active:
        raise ValueError("Active DEA-C01 certification missing")
    scoped = {question_id: report_id for report_id, (question_id, *_rest) in TARGETS.items()}
    staged = []
    replayed = 0
    for question_id in sorted({KEY_ID, *scoped}):
        questions = rows(Question, Question.id == question_id)
        if not questions or questions[0].certification_id != cert[0].id:
            raise ValueError(f"Question identity mismatch: {question_id}")
        question = questions[0]
        choices = rows(
            QuestionChoice, QuestionChoice.question_id == question_id,
            order=(QuestionChoice.sort_order, QuestionChoice.choice_key),
        )
        versions = rows(QuestionAnswerVersion, QuestionAnswerVersion.question_id == question_id)
        explanations = rows(
            QuestionExplanation, QuestionExplanation.question_id == question_id,
            order=(QuestionExplanation.language,),
        )
        audits = rows(QuestionReviewAudit, QuestionReviewAudit.question_id == question_id)
        own_audit = next((item for item in audits if item.audit_batch == AUDIT_BATCH), None)
        current = [item for item in versions if item.is_current]
        keys = {item.choice_key for item in choices}
        if len(current) != 1 or not keys or len(keys) != len(choices):
            raise ValueError(f"Invalid current answer or choices: {question_id}")
        choice_snapshot = [
            {"key": item.choice_key, "text_ko": item.text_ko, "text_en": item.text_en}
            for item in choices
        ]
        report = old_version = explanation = None
        question_patch: dict[str, str] = {}
        sources: list[str] = []
        if question_id == KEY_ID:
            old_version = next((version for version in versions if version.id == OLD_VERSION_ID), None)
            if (
                old_version is None or old_version.answer_source != "admin_final"
                or old_version.answers_json != ["C"] or old_version.is_current != (own_audit is None)
                or not question.is_active or question.verification_status not in {"verified", "provided"}
                or keys != explanation_patch["choice_analysis_json"].keys()
                or not {"A", "C"} <= keys or question.required_answer_count != 1
            ):
                raise ValueError(f"Answer-key source changed: {question_id}")
            key_snapshot = {
                "question_id": question.id, "certification_code": CERT_CODE,
                **fields(question, (
                    "question_uid", "domain_id", "question_type", "required_answer_count",
                    "question_ko", "question_en",
                )),
                "choices": choice_snapshot,
                "verified_answers": old_version.answers_json, "answer_version_id": old_version.id,
            }
            if key_snapshot != original_key:
                raise ValueError(f"Question source changed: {question_id}")
            explanation = next((item for item in explanations if item.language == "ko"), None)
            issue, note, answers, sources = KEY_ISSUE, KEY_REASON, ["A"], KEY_SOURCES
            source_hash = key_fingerprint
            if own_audit is not None and (
                answer_snapshot(current[0]) != {"answers": answers, "source": "admin_final", "reason": note}
                or explanation is None or fields(explanation, tuple(explanation_patch)) != explanation_patch
            ):
                raise ValueError(f"Replayed answer-key correction differs: {question_id}")
        else:
            report_id = scoped[question_id]
            _question_id, uid, answers, report_type = TARGETS[report_id]
            source = originals[report_id]
            original_question = dict(source["question"])
            original_answer = original_question.pop("current_answers")
            if report_id == 6:
                question_patch = typo_patch(original_question)
            expected = {**original_question, **(question_patch if own_audit else {})}
            question_snapshot = {
                "question_id": question.id, **fields(question, QUESTION_FIELDS),
                "choices": choice_snapshot,
            }
            if (question.question_uid != uid or question_snapshot != expected
                or len(answers) != question.required_answer_count or not set(answers) <= keys
                or original_answer != [answer_snapshot(current[0])]
                or current[0].answers_json != answers or current[0].answer_source != "admin_final"):
                raise ValueError(f"Question source changed for report {report_id}")
            if [fields(item, EXPLANATION_FIELDS) for item in explanations] != sorted(
                source["explanations"], key=lambda item: item["language"],
            ):
                raise ValueError(f"Explanation source changed for report {report_id}")

            reports = rows(QuestionReport, QuestionReport.id == report_id)
            source_report = source["report"]
            note = notes[str(report_id)]
            if not reports or source_report["status"] != "received":
                raise ValueError(f"Expected received report {report_id}")
            report = reports[0]
            expected_report = source_report
            if own_audit is not None:
                if report.resolved_at is None:
                    raise ValueError(f"Resolution time missing for report {report_id}")
                expected_report = {
                    **source_report, "status": "resolved", "resolution_note": note,
                    "resolved_at": str(report.resolved_at),
                }
            report_snapshot = fields(report, REPORT_FIELDS)
            for field in ("created_at", "resolved_at"):
                if report_snapshot[field] is not None:
                    report_snapshot[field] = str(report_snapshot[field])
            if (
                report.question_id != question_id or report.report_type != report_type
                or report_snapshot != expected_report
            ):
                raise ValueError(f"Report source changed for report {report_id}")
            issue = report.description
            source_hash = fingerprint(source)

        audit = {
            "question_id": question.id, "audit_batch": AUDIT_BATCH,
            "disposition": "corrected", "audit_status": "APPLIED",
            "issue_summary": issue, "correction_summary": note, "source_pdf_page": question.source_page,
            "sources_json": sources, "proposed_answers": answers, "content_fingerprint": source_hash,
        }
        if own_audit is not None:
            if fields(own_audit, tuple(audit)) != audit:
                raise ValueError(f"Review audit differs for question {question_id}")
            replayed += 1
            continue
        backup = {
            "question": columns(question), "report": columns(report) if report is not None else None,
            "choices": [columns(item) for item in choices],
            "answer_versions": [columns(item) for item in versions],
            "explanations": [columns(item) for item in explanations],
            "review_audits": [columns(item) for item in audits],
        }
        staged.append((question, question_patch, report, old_version, explanation, audit, backup))

    if staged and replayed:
        raise ValueError("Incident correction is only partially present")
    backup_path = None
    if apply and staged:
        if backup_dir is None:
            raise ValueError("Backup directory is required before writes")
        now = utcnow()
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / f"{AUDIT_BATCH}-before-{now:%Y%m%dT%H%M%S%fZ}.json"
        with backup_path.open("x", encoding="utf-8") as handle:
            json.dump({"captured_at": str(now), "items": [item[-1] for item in staged]},
                      handle, ensure_ascii=False, indent=2, default=str)
        for question, question_patch, report, old_version, explanation, audit, _backup in staged:
            before_snapshot = review_snapshot(db, question)
            for key, value in question_patch.items():
                setattr(question, key, value)
            if old_version is not None:
                old_version.is_current = False
                db.add(QuestionAnswerVersion(
                    question_id=question.id, answer_source="admin_final", answers_json=["A"],
                    reason=KEY_REASON, is_current=True,
                ))
                if explanation is None:
                    explanation = QuestionExplanation(question_id=question.id, language="ko")
                    db.add(explanation)
                for key, value in explanation_patch.items():
                    setattr(explanation, key, value)
            if report is not None:
                report.status = "resolved"
                report.resolution_note = audit["correction_summary"]
                report.resolved_at = now
            db.flush()
            db.add(QuestionReviewAudit(**audit, before_snapshot_json=before_snapshot,
                                       after_snapshot_json=review_snapshot(db, question)))
        db.flush()
    return {"pending": len(staged), "already_applied": replayed, "backup": str(backup_path) if backup_path else None}


def apply_incident(
    db: Session, payload: dict[str, Any], *, apply: bool = False, backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Validate all sources before changing anything; the caller owns the transaction."""
    with db.no_autoflush:
        try:
            return _apply_incident(db, payload, apply=apply, backup_dir=backup_dir)
        except (KeyError, TypeError) as error:
            raise ValueError("Malformed incident payload") from error


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--backup-dir", required=True, type=Path)
    parser.add_argument("--apply", action="store_true", help="Run only after verifying the deployed UI fix")
    args = parser.parse_args()
    from app.db.session import SessionLocal

    payload = read_json(args.file)
    with SessionLocal() as db:
        result = apply_incident(db, payload, apply=args.apply, backup_dir=args.backup_dir)
        if args.apply:
            db.commit()
            if apply_incident(db, payload)["already_applied"] != len(TARGETS) + 1:
                raise RuntimeError("Post-commit incident verification failed")
        print(json.dumps({"mode": "apply" if args.apply else "preflight", **result}))


if __name__ == "__main__":
    main()
