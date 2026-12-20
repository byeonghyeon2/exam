"""Preserve before/after content; legacy audits remain explicitly unavailable."""

import sqlalchemy as sa

from alembic import op

revision = '0014_review_snapshots'
down_revision = '0013_question_reviews'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('exam_question_review_audits', sa.Column('before_snapshot_json', sa.JSON(), nullable=True))
    op.add_column('exam_question_review_audits', sa.Column('after_snapshot_json', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('exam_question_review_audits', 'after_snapshot_json')
    op.drop_column('exam_question_review_audits', 'before_snapshot_json')
