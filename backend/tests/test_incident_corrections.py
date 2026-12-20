import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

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
)
from scripts.apply_incident_corrections import KEY_EXPLANATION_META, apply_incident
from scripts.apply_report_corrections import (
    EXPLANATION_FIELDS,
    QUESTION_FIELDS,
    REPORT_FIELDS,
    answer_snapshot,
    columns,
    fields,
)
from scripts.explanation_bundle import fingerprint, snapshot


def explanation_content(text: str, keys: str) -> dict[str, Any]:
    return {
        "correct_answer_summary": text,
        "core_reason": text,
        "keywords_json": [text],
        "choice_analysis_json": {key: text for key in keys},
        "related_concepts": text,
        "exam_traps": text,
        "memory_summary": text,
    }


@pytest.fixture
def batch() -> Iterator[tuple[Session, dict[str, Any]]]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Certification(
            id=1, certification_code="DEA-C01", name_en="Fixture",
            default_question_count=65, default_duration_minutes=130, passing_score=720,
        ))
        db.add(Domain(id=1, certification_id=1, domain_code="D1", name_en="Fixture", exam_weight=100))
        items = []
        original_key = {}
        for qid, number, keys, answers in (
            (437, 5, "ABCD", ["C"]), (543, 111, "ABCD", ["B"]), (600, 169, "ABCDE", ["B", "E"]),
        ):
            uid = f"AWS-DEA-C01-{number:06d}"
            question = Question(
                id=qid, certification_id=1, domain_id=1, question_uid=uid, content_hash=uid,
                question_type="multiple_choice" if len(answers) == 1 else "multiple_response",
                required_answer_count=len(answers),
                question_ko="AW5 Glue로 53 버킷에 Dairy.csv 저장" if qid == 543 else "Fixture KO",
                question_en="AW5 Glue writes Dairy.csv to a second 53 bucket" if qid == 543 else "Fixture EN",
                verification_status="verified", is_active=True, source_page=number,
                answer_versions=[
                    QuestionAnswerVersion(
                        id=qid + 2000, answer_source="provided", answers_json=answers, is_current=False,
                    ),
                    QuestionAnswerVersion(
                        id=1311 if qid == 437 else qid + 3000, answer_source="admin_final",
                        answers_json=answers, reason="Original reason", is_current=True,
                    ),
                ],
                choices=[
                    QuestionChoice(choice_key=key, text_ko=f"선택지 {key}", text_en=f"Choice {key}", sort_order=index)
                    for index, key in enumerate(keys)
                ],
            )
            db.add(question)
            explanation = QuestionExplanation(
                question_id=qid, language="en" if qid == 437 else "ko", model_name="fixture",
                **explanation_content("Original", keys),
            )
            db.add(explanation)
            if qid == 437:
                db.flush()
                key_data = snapshot(question, "DEA-C01")
                original_key = {**key_data, "fingerprint": fingerprint(key_data)}
                continue
            report = QuestionReport(
                id=6 if qid == 543 else 5, question_id=qid,
                report_type="missing_content" if qid == 543 else "other",
                description="Original report",
            )
            db.add(report)
            db.flush()
            report_data = fields(report, REPORT_FIELDS)
            report_data["created_at"] = str(report.created_at.replace(tzinfo=None))
            items.append({
                "report": report_data,
                "question": {
                    "question_id": qid, **fields(question, QUESTION_FIELDS),
                    "choices": [
                        {"key": choice.choice_key, "text_en": choice.text_en, "text_ko": choice.text_ko}
                        for choice in question.choices
                    ],
                    "current_answers": [answer_snapshot(question.answer_versions[-1])],
                },
                "explanations": [fields(explanation, EXPLANATION_FIELDS)],
            })
        db.commit()
        yield db, {
            "report_snapshot": {"items": items},
            "original_question": original_key,
            "corrected_explanation": explanation_content("Reviewed answer A", "ABCD"),
            "resolution_notes": {"5": "UI deployed and verified", "6": "OCR corrected"},
        }
    engine.dispose()


def query_explanation(db: Session, question_id: int, language: str = "ko") -> QuestionExplanation | None:
    return db.scalar(select(QuestionExplanation).filter_by(question_id=question_id, language=language))


@pytest.mark.parametrize("existing", [False, True])
def test_incident_dry_run_apply_replay(
    batch: tuple[Session, dict], tmp_path: Path, existing: bool,
) -> None:
    db, payload = batch
    if existing:
        stale = QuestionExplanation(
            question_id=437, language="ko", generation_status="failed", model_name="old-source",
            **explanation_content("Stale answer C", "ABCD"),
        )
        db.add(stale)
        db.commit()
        stale_id = stale.id
    backup_dir = tmp_path / "backup"
    before_attempts = {
        version.id: columns(version) for version in db.scalars(select(QuestionAnswerVersion))
    }
    before_explanations = [columns(query_explanation(db, qid, lang)) for qid, lang in (
        (437, "en"), (543, "ko"), (600, "ko"),
    )]
    assert apply_incident(db, payload, backup_dir=backup_dir) == {
        "pending": 3, "already_applied": 0, "backup": None,
    }
    assert not backup_dir.exists() and not db.dirty and not db.new

    result = apply_incident(db, payload, apply=True, backup_dir=backup_dir)
    db.commit()
    backup = json.loads(Path(result["backup"]).read_text(encoding="utf-8"))["items"]
    assert [item["question"]["id"] for item in backup] == [437, 543, 600]
    if existing:
        assert backup[0]["explanations"][1]["correct_answer_summary"] == "Stale answer C"
    assert result["pending"] == 3
    question = db.get(Question, 543)
    assert question.question_ko == "AWS Glue로 S3 버킷에 Dairy.csv 저장"
    assert question.question_en == "AWS Glue writes Dairy.csv to a second S3 bucket"
    for qid, item in zip((543, 600), payload["report_snapshot"]["items"], strict=True):
        question = db.get(Question, qid)
        assert question.is_active and question.verification_status == "verified"
        assert [
            {"key": choice.choice_key, "text_en": choice.text_en, "text_ko": choice.text_ko}
            for choice in question.choices
        ] == item["question"]["choices"]
    assert [columns(query_explanation(db, qid, lang)) for qid, lang in (
        (437, "en"), (543, "ko"), (600, "ko"),
    )] == before_explanations
    explanation = query_explanation(db, 437)
    assert fields(explanation, tuple(payload["corrected_explanation"])) == payload["corrected_explanation"]
    assert fields(explanation, tuple(KEY_EXPLANATION_META)) == KEY_EXPLANATION_META
    if existing:
        assert explanation.id == stale_id
    assert len(list(db.scalars(select(QuestionAnswerVersion)))) == len(before_attempts) + 1
    for version_id, values in before_attempts.items():
        if version_id == 1311:
            values["is_current"] = False
        assert columns(db.get(QuestionAnswerVersion, version_id)) == values
    [current] = [version for version in db.get(Question, 437).answer_versions if version.is_current]
    assert current.answer_source == "admin_final" and current.answers_json == ["A"]
    assert {report.id for report in db.scalars(select(QuestionReport)) if report.status == "resolved"} == {5, 6}
    assert {audit.question_id for audit in db.scalars(select(QuestionReviewAudit))} == {437, 543, 600}
    assert apply_incident(db, payload, apply=True, backup_dir=backup_dir) == {
        "pending": 0, "already_applied": 3, "backup": None,
    }
    assert len(list(backup_dir.iterdir())) == 1 and not db.dirty and not db.new


@pytest.mark.parametrize("conflict", ["last_report", "old_key", "typo_choice", "last_question"])
def test_incident_source_conflict_writes_nothing(
    batch: tuple[Session, dict], tmp_path: Path, conflict: str,
) -> None:
    db, payload = batch
    if conflict == "last_report":
        db.get(QuestionReport, 5).description = "Changed"
    elif conflict == "old_key":
        db.get(QuestionAnswerVersion, 1311).answers_json = ["B"]
    elif conflict == "typo_choice":
        db.get(Question, 543).choices[1].text_en = "Changed"
    else:
        db.get(Question, 600).is_active = False
    db.commit()
    backup_dir = tmp_path / "backup"
    with pytest.raises(ValueError, match="[Ss]ource changed"):
        apply_incident(db, payload, apply=True, backup_dir=backup_dir)
    assert not backup_dir.exists() and not db.dirty and not db.new
    assert db.get(QuestionAnswerVersion, 1311).is_current
    assert query_explanation(db, 437) is None
    assert db.scalar(select(QuestionReviewAudit)) is None
    assert all(report.status == "received" for report in db.scalars(select(QuestionReport)))


@pytest.mark.parametrize("invalid", ["unsupported", "missing_choice", "duplicate", "out_of_scope"])
def test_incident_rejects_invalid_payload(batch: tuple[Session, dict], tmp_path: Path, invalid: str) -> None:
    db, payload = batch
    if invalid == "unsupported":
        payload["corrected_explanation"]["generation_status"] = "unreviewed"
    elif invalid == "missing_choice":
        del payload["corrected_explanation"]["choice_analysis_json"]["A"]
    elif invalid == "duplicate":
        payload["report_snapshot"]["items"].append(payload["report_snapshot"]["items"][0])
    else:
        payload["resolution_notes"]["7"] = "Unexpected"
    backup_dir = tmp_path / "backup"
    with pytest.raises(ValueError):
        apply_incident(db, payload, apply=True, backup_dir=backup_dir)
    assert not backup_dir.exists() and not db.dirty and not db.new


def test_incident_blocks_partial_replay(batch: tuple[Session, dict], tmp_path: Path) -> None:
    db, payload = batch
    apply_incident(db, payload, apply=True, backup_dir=tmp_path)
    db.delete(db.scalar(select(QuestionReviewAudit).filter_by(question_id=600)))
    report = db.get(QuestionReport, 5)
    report.status, report.resolution_note, report.resolved_at = "received", None, None
    db.commit()
    with pytest.raises(ValueError, match="partially present"):
        apply_incident(db, payload, apply=True, backup_dir=tmp_path)
    assert len(list(tmp_path.iterdir())) == 1 and not db.dirty and not db.new
