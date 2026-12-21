"""Preserve before/after content; legacy audits remain explicitly unavailable."""

import sqlalchemy as sa

from alembic import op

revision = '0014_review_snapshots'
down_revision = '0013_question_reviews'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 0001 builds current metadata on fresh installs; never blindly duplicate it.
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    existing = {c['name']: c for c in inspector.get_columns('exam_question_review_audits')} if inspector else {}
    for name in ('before_snapshot_json', 'after_snapshot_json'):
        if name in existing:
            if not isinstance(existing[name]['type'], sa.JSON) or not existing[name]['nullable']:
                raise RuntimeError(f'Incompatible existing column exam_question_review_audits.{name}')
        else:
            op.add_column('exam_question_review_audits', sa.Column(name, sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('exam_question_review_audits', 'after_snapshot_json')
    op.drop_column('exam_question_review_audits', 'before_snapshot_json')
