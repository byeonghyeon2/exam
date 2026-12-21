from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.v1.auth import require_authenticated_admin
from app.db.session import get_db
from app.services.question_review_restore import restore_review

admin_question_reviews = APIRouter(prefix='/admin/question-reviews', dependencies=[Depends(require_authenticated_admin)])


class RestoreReviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_current_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirmation: Literal[True]


@admin_question_reviews.post('/{audit_id}/restore')
def restore_question_review(audit_id: int, payload: RestoreReviewRequest, db: Annotated[Session, Depends(get_db)]) -> dict:
    try:
        result = restore_review(db, audit_id, payload.expected_current_fingerprint)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
