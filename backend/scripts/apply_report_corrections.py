"""Preflight or atomically apply the four reviewed December 19 report corrections."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.models.entities import (
    Question,
    QuestionAnswerVersion,
    QuestionChoice,
    QuestionExplanation,
    QuestionReport,
    QuestionReviewAudit,
)
from app.services.question_review_history import review_snapshot

AUDIT_BATCH = "report-corrections-20261219"
TARGETS = {1: (149, ["B"]), 2: (191, ["A"]), 3: (232, ["A", "D"]), 4: (192, ["A"])}
REPORT_FIELDS = (
    "id", "question_id", "report_type", "description", "status", "resolution_note",
    "created_at", "resolved_at",
)
QUESTION_FIELDS = (
    "question_uid", "question_type", "required_answer_count", "question_ko", "question_en",
    "verification_status", "is_active", "source_page",
)
TEXT_FIELDS = frozenset({
    "correct_answer_summary", "core_reason", "related_concepts", "exam_traps", "memory_summary",
})
PATCH_FIELDS = TEXT_FIELDS | {"choice_analysis_json", "keywords_json"}
EXPLANATION_FIELDS = tuple(sorted((PATCH_FIELDS - {"keywords_json"}) | {
    "language", "generation_status", "model_name",
}))


@dataclass
class Change:
    report: QuestionReport
    explanation: QuestionExplanation
    current: QuestionAnswerVersion
    patch: dict[str, Any]
    audit: dict[str, Any]
    note: str
    answers: list[str]
    backup: dict[str, Any]


def fields(row: Any, names: tuple[str, ...]) -> dict[str, Any]:
    return {name: getattr(row, name) for name in names}


def columns(row: Any) -> dict[str, Any]:
    return fields(row, tuple(inspect(type(row)).column_attrs.keys()))


def answer_snapshot(row: QuestionAnswerVersion) -> dict[str, Any]:
    return {"answers": row.answers_json, "source": row.answer_source, "reason": row.reason}


def validate_patch(patch: Any, keys: set[str], explanation: QuestionExplanation) -> None:
    if not isinstance(patch, dict) or not patch or patch.keys() - PATCH_FIELDS:
        raise ValueError("Missing or unsupported explanation fields")
    if any(not isinstance(patch[key], str) for key in patch.keys() & TEXT_FIELDS):
        raise ValueError("Invalid explanation text")
    if "keywords_json" in patch and (
        not isinstance(patch["keywords_json"], list)
        or not all(isinstance(item, str) for item in patch["keywords_json"])
    ):
        raise ValueError("Invalid explanation keywords")
    analysis = patch.get("choice_analysis_json", explanation.choice_analysis_json)
    if not isinstance(analysis, dict) or analysis.keys() != keys or not all(
        isinstance(item, str) and item.strip() for item in analysis.values()
    ):
        raise ValueError("Explanation must cover each existing choice exactly once")


def preflight(db: Session, payload: dict[str, Any], *, lock: bool) -> list[Change]:
    def rows(model: Any, *conditions: Any, order: Any = None) -> list[Any]:
        query = select(model).where(*conditions).order_by(model.id if order is None else order)
        if lock:
            query = query.with_for_update()
        return list(db.scalars(query.execution_options(populate_existing=True)))

    corrections = payload["corrections"]
    ids = [item["report_id"] for item in corrections]
    if len(ids) != len(TARGETS) or any(type(item) is not int for item in ids) or set(ids) != TARGETS.keys():
        raise ValueError("Expected each scoped report ID exactly once")
    originals: dict[int, Any] = {}
    for item in payload["source_snapshot"]["items"]:
        report_id = item["report"]["id"]
        if report_id in originals:
            raise ValueError("Duplicate report in source snapshot")
        originals[report_id] = item
    if TARGETS.keys() - originals.keys():
        raise ValueError("Missing scoped report in source snapshot")

    pending = []
    for correction in sorted(corrections, key=lambda item: item["report_id"]):
        report_id = correction["report_id"]
        number, after = TARGETS[report_id]
        uid = f"AWS-DEA-C01-{number:06d}"
        status = "needs_review" if report_id == 1 else "verified"
        before = ["B"] if report_id == 4 else after
        if (correction["question_uid"], correction["answers_before"], correction["answers_after"]) != (uid, before, after):
            raise ValueError(f"Correction is outside the approved scope for report {report_id}")
        patch = correction["explanation_patch"]
        note = correction["resolution_note"]
        sources = correction.get("sources", [])
        if not isinstance(note, str) or not note.strip() or not isinstance(sources, list) or not all(
            isinstance(item, str) for item in sources
        ):
            raise ValueError(f"Invalid resolution note or sources for report {report_id}")

        original = originals[report_id]
        question_id = original["report"]["question_id"]
        questions = rows(Question, Question.id == question_id)
        reports = rows(QuestionReport, QuestionReport.id == report_id)
        if not questions or not reports:
            raise ValueError(f"Question or report missing for report {report_id}")
        question, report = questions[0], reports[0]
        choices = rows(QuestionChoice, QuestionChoice.question_id == question_id, order=QuestionChoice.sort_order)
        versions = rows(QuestionAnswerVersion, QuestionAnswerVersion.question_id == question_id)
        explanations = rows(QuestionExplanation, QuestionExplanation.question_id == question_id, order=QuestionExplanation.language)
        audits = rows(QuestionReviewAudit, QuestionReviewAudit.question_id == question_id)
        own_audit = next((item for item in audits if item.audit_batch == AUDIT_BATCH), None)
        current = [item for item in versions if item.is_current]
        question_snapshot = {
            "question_id": question.id, **fields(question, QUESTION_FIELDS),
            "choices": [{"key": item.choice_key, "text_ko": item.text_ko, "text_en": item.text_en} for item in choices],
        }
        original_question = original["question"]
        if (question.question_uid != uid or question.verification_status != status
            or question_snapshot != {key: value for key, value in original_question.items() if key != "current_answers"}):
            raise ValueError(f"Question source changed for report {report_id}")
        keys = {item.choice_key for item in choices}
        if any(len(answers) != question.required_answer_count or len(set(answers)) != len(answers)
               or not set(answers) <= keys for answers in (before, after)):
            raise ValueError(f"Invalid answer count or choice for report {report_id}")
        old_current = original_question["current_answers"]
        if (len(old_current) != 1 or old_current[0]["source"] != "admin_final"
            or old_current[0]["answers"] != before or len(current) != 1):
            raise ValueError(f"Current answer source changed for report {report_id}")
        explanation = next((item for item in explanations if item.language == "ko"), None)
        if explanation is None or explanation.generation_status != "complete":
            raise ValueError(f"Completed Korean explanation missing for report {report_id}")
        validate_patch(patch, keys, explanation)

        source_report = original["report"]
        report_snapshot = fields(report, REPORT_FIELDS)
        for key in ("created_at", "resolved_at"):
            if report_snapshot[key] is not None:
                report_snapshot[key] = str(report_snapshot[key])
        immutable_report = ("id", "question_id", "report_type", "description", "created_at")
        if source_report["status"] != "received" or any(
            source_report[key] != report_snapshot[key] for key in immutable_report
        ):
            raise ValueError(f"Report source changed for report {report_id}")
        audit = {
            "question_id": question.id,
            "audit_batch": AUDIT_BATCH,
            "disposition": "quarantined" if status == "needs_review" else "corrected",
            "audit_status": "HOLD_REVIEW" if status == "needs_review" else "APPLIED",
            "issue_summary": report.description,
            "correction_summary": note,
            "source_pdf_page": question.source_page,
            "sources_json": sources,
            "proposed_answers": after,
            "content_fingerprint": hashlib.sha256(
                json.dumps(question_snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8"),
            ).hexdigest(),
        }
        original_explanations = sorted(original["explanations"], key=lambda item: item["language"])
        explanation_snapshot = [fields(item, EXPLANATION_FIELDS) for item in explanations]
        if own_audit is not None or report.status == "resolved":
            desired_explanations = [
                {**item, **{key: patch[key] for key in patch.keys() & item.keys()}}
                if item["language"] == "ko" else item
                for item in original_explanations
            ]
            desired_answer = old_current[0] if before == after else {
                "answers": after, "source": "admin_final", "reason": note,
            }
            if (report.status != "resolved" or report.resolution_note != note or report.resolved_at is None
                or own_audit is None or fields(own_audit, tuple(audit)) != audit
                or answer_snapshot(current[0]) != desired_answer
                or (before != after and not any(not item.is_current and answer_snapshot(item) == old_current[0] for item in versions))
                or explanation_snapshot != desired_explanations
                or any(getattr(explanation, key) != value for key, value in patch.items())):
                raise ValueError(f"Resolved report differs from the approved correction: {report_id}")
            continue
        if report_snapshot != source_report or explanation_snapshot != original_explanations or answer_snapshot(current[0]) != old_current[0]:
            raise ValueError(f"Source snapshot no longer matches report {report_id}")
        pending.append(Change(report, explanation, current[0], patch, audit, note, after, {
            "question": columns(question), "report": columns(report),
            "choices": [columns(item) for item in choices],
            "answer_versions": [columns(item) for item in versions],
            "explanations": [columns(item) for item in explanations],
            "review_audits": [columns(item) for item in audits],
        }))
    return pending


def apply_report_corrections(
    db: Session, payload: dict[str, Any], *, apply: bool = False, backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Validate the complete batch before any write; caller owns the transaction."""
    with db.no_autoflush:
        pending = preflight(db, payload, lock=apply)
    backup_path = None
    if apply and pending:
        now = utcnow()
        if backup_dir is not None:
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup_path = backup_dir / f"{AUDIT_BATCH}-before-{now:%Y%m%dT%H%M%S%fZ}.json"
            with backup_path.open("x", encoding="utf-8") as handle:
                json.dump({"captured_at": str(now), "items": [item.backup for item in pending]},
                          handle, ensure_ascii=False, indent=2, default=str)
        for item in pending:
            question = db.get(Question, item.report.question_id)
            before_snapshot = review_snapshot(db, question)
            if item.current.answers_json != item.answers:
                item.current.is_current = False
                db.add(QuestionAnswerVersion(
                    question_id=item.report.question_id, answer_source="admin_final",
                    answers_json=item.answers, reason=item.note, is_current=True,
                ))
            for key, value in item.patch.items():
                setattr(item.explanation, key, value)
            item.report.status = "resolved"
            item.report.resolution_note = item.note
            item.report.resolved_at = now
            db.flush()
            db.add(QuestionReviewAudit(**item.audit, before_snapshot_json=before_snapshot,
                                       after_snapshot_json=review_snapshot(db, question)))
        db.flush()
    return {
        "pending": len(pending), "already_applied": len(TARGETS) - len(pending),
        "backup": str(backup_path) if backup_path is not None else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--backup-dir", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    from app.db.session import SessionLocal

    payload = json.loads(args.file.read_text(encoding="utf-8"))
    with SessionLocal() as db:
        result = apply_report_corrections(db, payload, apply=args.apply, backup_dir=args.backup_dir)
        if args.apply:
            db.commit()
            if apply_report_corrections(db, payload)["pending"]:
                raise RuntimeError("Post-commit verification did not find all corrections")
        print(json.dumps({"mode": "apply" if args.apply else "preflight", **result}))


if __name__ == "__main__":
    main()
