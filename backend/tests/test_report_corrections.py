import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.api.v1.router import reports
from app.db.base import Base
from app.models.entities import (
    Certification,
    Domain,
    Question,
    QuestionAnswerVersion,
    QuestionChoice,
    QuestionExplanation,
    QuestionReport,
    QuestionReviewAudit,
    StudyAttempt,
)
from app.repositories.exams import ExamRepository
from scripts.apply_report_corrections import apply_report_corrections


@pytest.fixture
def batch() -> Iterator[tuple[Session, dict[str, Any]]]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        cert = Certification(
            id=1, certification_code="DEA-C01", name_en="Fixture",
            default_question_count=65, default_duration_minutes=130, passing_score=720,
        )
        db.add(cert)
        db.add(Domain(id=1, certification_id=1, domain_code="D1", name_en="Fixture", exam_weight=100))
        corrections = []
        items = []
        for report_id, number, before, after in (
            (1, 149, ["B"], ["B"]), (2, 191, ["A"], ["A"]),
            (3, 232, ["A", "D"], ["A", "D"]), (4, 192, ["B"], ["A"]),
        ):
            uid = f"AWS-DEA-C01-{number:06d}"
            status = "needs_review" if number == 149 else "verified"
            keys = "ABCDE" if number == 232 else "ABCD"
            option_explanations = {key: f"Before {key}" for key in keys}
            choices = [{"key": key, "text_ko": f"선택지 {key}", "text_en": f"Choice {key}"} for key in keys]
            question = {
                "question_uid": uid, "question_type": "multiple_choice",
                "required_answer_count": len(before), "question_ko": f"문제 {number}",
                "question_en": f"Question {number}", "verification_status": status,
                "is_active": True, "source_page": number,
            }
            db.add(Question(
                id=number, certification_id=1, domain_id=1, content_hash=uid, is_reported=True,
                **question,
                choices=[QuestionChoice(
                    choice_key=item["key"], text_en=item["text_en"], text_ko=item["text_ko"],
                    sort_order=index,
                ) for index, item in enumerate(choices)],
                answer_versions=[
                    QuestionAnswerVersion(answer_source="provided", answers_json=before),
                    QuestionAnswerVersion(
                        answer_source="admin_final", answers_json=before,
                        reason="Reviewed before", is_current=True,
                    ),
                ],
            ))
            report = QuestionReport(id=report_id, question_id=number, report_type="wrong_answer", description="Fixture")
            db.add(report)
            explanation = {
                "language": "ko", "generation_status": "complete", "model_name": "fixture",
                "correct_answer_summary": "Before", "core_reason": "Before",
                "choice_analysis_json": option_explanations, "exam_traps": "Before",
                "related_concepts": "Before", "memory_summary": "Before",
            }
            db.add(QuestionExplanation(question_id=number, keywords_json=["preserve"], **explanation))
            db.flush()
            items.append({
                "report": {"id": report_id, "question_id": number, "report_type": "wrong_answer",
                           "description": "Fixture", "status": "received", "resolution_note": None,
                           "created_at": str(report.created_at.replace(tzinfo=None)), "resolved_at": None},
                "question": {"question_id": number, **question, "choices": choices, "current_answers": [
                    {"answers": before, "source": "admin_final", "reason": "Reviewed before"},
                ]},
                "explanations": [explanation],
            })
            corrections.append({
                "report_id": report_id, "question_uid": uid,
                "answers_before": before, "answers_after": after,
                "explanation_patch": {
                    "correct_answer_summary": f"After {number}",
                    "choice_analysis_json": {key: f"After {key}" for key in keys},
                    **({"keywords_json": ["new keyword"]} if number == 192 else {}),
                },
                "resolution_note": f"Reviewed correction {number}", "sources": ["Fixture reference"],
            })
        db.add(QuestionReport(id=5, question_id=192, report_type="typo", description="Unrelated"))
        db.add(StudyAttempt(session_id="history", question_id=192, selected_answers_json=["B"], is_correct=True))
        db.commit()
        yield db, {"corrections": corrections, "source_snapshot": {"items": items}}
    engine.dispose()


def assert_original(db: Session) -> None:
    assert not db.new and not db.dirty
    assert db.scalar(select(QuestionReviewAudit.id)) is None
    assert all(item.status == "received" for item in db.scalars(select(QuestionReport)))
    assert all(item.correct_answer_summary == "Before" for item in db.scalars(select(QuestionExplanation)))
    assert [(item.answers_json, item.is_current) for item in db.scalars(
        select(QuestionAnswerVersion).where(QuestionAnswerVersion.question_id == 192).order_by(QuestionAnswerVersion.id)
    )] == [(["B"], False), (["B"], True)]


def test_report_corrections_dry_run_apply_and_replay(batch: tuple[Session, dict], tmp_path: Path) -> None:
    db, payload = batch
    backup_dir = tmp_path / "backup"
    assert apply_report_corrections(db, payload, backup_dir=backup_dir) == {
        "pending": 4, "already_applied": 0, "backup": None,
    }
    assert not backup_dir.exists()
    assert_original(db)
    before_ids = set(db.scalars(select(QuestionAnswerVersion.id)))

    result = apply_report_corrections(db, payload, apply=True, backup_dir=backup_dir)
    assert result["pending"] == 4
    db.commit()
    backup = json.loads(Path(result["backup"]).read_text(encoding="utf-8"))["items"]
    assert [item["report"]["id"] for item in backup] == [1, 2, 3, 4]
    assert backup[-1]["explanations"][0]["keywords_json"] == ["preserve"]
    assert [item["answers_json"] for item in backup[-1]["answer_versions"] if item["is_current"]] == [["B"]]

    assert [item.id for item in reports(db, "received", None)] == [5]
    assert {item.id for item in reports(db, "resolved", None)} == {1, 2, 3, 4}
    for correction in payload["corrections"]:
        stored_report = db.get(QuestionReport, correction["report_id"])
        assert stored_report.resolution_note == correction["resolution_note"]
        assert stored_report.resolved_at is not None
        question = db.get(Question, stored_report.question_id)
        assert question.is_active and question.is_reported
        assert (question.verification_status == "needs_review") == (question.id == 149)
        explanation = db.scalar(select(QuestionExplanation).filter_by(question_id=question.id))
        for key, value in correction["explanation_patch"].items():
            assert getattr(explanation, key) == value
        assert explanation.core_reason == "Before"
        [current] = [item for item in question.answer_versions if item.is_current]
        assert current.answers_json == correction["answers_after"]
        assert (current.id not in before_ids) == (question.id == 192)
        audit = db.scalar(select(QuestionReviewAudit).filter_by(question_id=question.id))
        assert audit.disposition == ("quarantined" if question.id == 149 else "corrected")
        assert audit.sources_json == ["Fixture reference"]
    versions = list(db.scalars(select(QuestionAnswerVersion).order_by(QuestionAnswerVersion.id)))
    assert len(versions) == len(before_ids) + 1 and before_ids <= {item.id for item in versions}
    assert [(item.answer_source, item.answers_json) for item in versions if item.question_id == 192 and not item.is_current] == [
        ("provided", ["B"]), ("admin_final", ["B"]),
    ]
    assert {item.id for item in ExamRepository(db).eligible_questions(1)} == {191, 192, 232}
    attempt = db.scalar(select(StudyAttempt))
    assert attempt.selected_answers_json == ["B"] and attempt.is_correct

    assert apply_report_corrections(db, payload, apply=True, backup_dir=backup_dir) == {
        "pending": 0, "already_applied": 4, "backup": None,
    }
    assert len(list(backup_dir.iterdir())) == 1
    assert not db.new and not db.dirty


@pytest.mark.parametrize("field", ["question_ko", "description", "core_reason", "reason"])
def test_report_corrections_last_conflict_writes_nothing(batch: tuple[Session, dict], tmp_path: Path, field: str) -> None:
    db, payload = batch
    row = {
        "question_ko": db.get(Question, 192), "description": db.get(QuestionReport, 4),
        "core_reason": db.scalar(select(QuestionExplanation).filter_by(question_id=192)),
        "reason": db.scalar(select(QuestionAnswerVersion).filter_by(question_id=192, is_current=True)),
    }[field]
    setattr(row, field, "Unexpected change")
    db.commit()

    backup_dir = tmp_path / "backup"
    with pytest.raises(ValueError, match=r"[Ss]ource .* report 4"):
        apply_report_corrections(db, payload, apply=True, backup_dir=backup_dir)
    assert not backup_dir.exists()
    assert_original(db)


@pytest.mark.parametrize("invalid", ["unsupported", "missing_choice", "duplicate", "missing", "answer"])
def test_report_corrections_reject_out_of_scope_changes(batch: tuple[Session, dict], invalid: str) -> None:
    db, payload = batch
    corrections = payload["corrections"]
    if invalid == "unsupported":
        corrections[-1]["explanation_patch"]["generation_status"] = "failed"
    elif invalid == "missing_choice":
        del corrections[-1]["explanation_patch"]["choice_analysis_json"]["B"]
    elif invalid == "duplicate":
        corrections[-1] = corrections[0]
    elif invalid == "missing":
        corrections.pop()
    else:
        corrections[-1]["answers_after"] = ["C"]
    with pytest.raises(ValueError):
        apply_report_corrections(db, payload, apply=True)
    assert_original(db)
