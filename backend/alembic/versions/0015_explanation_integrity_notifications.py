"""Bind explanations to answers and persist deduplicated application incidents."""
import sqlalchemy as sa

from alembic import op

revision = '0015_explanation_integrity'
down_revision = '0014_review_snapshots'
branch_labels = None
depends_on = None


def _inspector():
    return None if op.get_context().as_sql else sa.inspect(op.get_bind())


def _validate_column(table, expected, actual):
    # Compare portable type families; MySQL's JSON and reflected SQLite JSON
    # must remain JSON rather than accepting an arbitrary text column.
    wanted, found = expected.type, actual["type"]
    compatible = isinstance(found, type(wanted))
    if isinstance(wanted, sa.Boolean):
        from sqlalchemy.dialects.mysql import TINYINT
        compatible = compatible or (isinstance(found, TINYINT) and found.display_width == 1)
    if isinstance(wanted, sa.String) and not isinstance(wanted, sa.Text):
        compatible = compatible and found.length == wanted.length
    if not compatible or actual["nullable"] != expected.nullable:
        raise RuntimeError(f"Incompatible existing column {table}.{expected.name}: "
                           f"expected {wanted}, nullable={expected.nullable}; "
                           f"found {found}, nullable={actual['nullable']}")


def _column(table, column):
    inspector = _inspector()
    existing = {c["name"]: c for c in inspector.get_columns(table)} if inspector else {}
    if column.name in existing:
        _validate_column(table, column, existing[column.name])
    else:
        op.add_column(table, column)


def _index(name, table, columns, unique=False):
    inspector = _inspector()
    if inspector:
        candidates = inspector.get_indexes(table)
        if unique:
            candidates += inspector.get_unique_constraints(table)
        for index in candidates:
            if list(index.get("column_names") or []) == list(columns) and (not unique or index.get("unique", True)):
                return
        if any(index.get("name") == name for index in candidates):
            raise RuntimeError(f"Incompatible existing index {table}.{name}")
    op.create_index(name, table, columns, unique=unique)


def _table(name, *definitions):
    inspector = _inspector()
    if not inspector or not inspector.has_table(name):
        op.create_table(name, *definitions)
        return
    expected = sa.Table(name, sa.MetaData(), *definitions)
    definitions = list(expected.columns) + list(expected.constraints)
    actual = {c["name"]: c for c in inspector.get_columns(name)}
    for definition in definitions:
        if isinstance(definition, sa.Column):
            if definition.name not in actual:
                raise RuntimeError(f"Missing existing-table column {name}.{definition.name}")
            _validate_column(name, definition, actual[definition.name])
            if definition.primary_key and definition.name not in inspector.get_pk_constraint(name)["constrained_columns"]:
                raise RuntimeError(f"Incompatible primary key on {name}")
            for fk in definition.foreign_keys:
                target_table, target_column = fk.target_fullname.rsplit(".", 1)
                _foreign_key(name, [definition.name], target_table, [target_column], fk.ondelete, require=True)
            if definition.unique:
                _index(f"uq_{name}_{definition.name}", name, [definition.name], unique=True)
        elif isinstance(definition, sa.UniqueConstraint):
            _index(definition.name, name, [c.name for c in definition.columns], unique=True)


def _foreign_key(table, columns, target, remote, ondelete=None, require=False, name=None):
    inspector = _inspector()
    if inspector:
        for fk in inspector.get_foreign_keys(table):
            if fk["constrained_columns"] == columns:
                if fk["referred_table"] == target and fk["referred_columns"] == remote and (fk.get("options", {}).get("ondelete") or "").upper() == (ondelete or "").upper():
                    return
                raise RuntimeError(f"Incompatible foreign key on {table}.{columns}")
        if require:
            raise RuntimeError(f"Missing foreign key on {table}.{columns}")
    name = name or f"fk_{table}_{columns[0]}"
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table(table) as batch:
            batch.create_foreign_key(name, target, columns, remote, ondelete=ondelete)
    else:
        op.create_foreign_key(name, table, target, columns, remote, ondelete=ondelete)

def upgrade():
    _column('exam_question_explanations', sa.Column('answer_version_id', sa.Integer(), nullable=True))
    _column('exam_question_explanations', sa.Column('answer_keys_json', sa.JSON(), nullable=True))
    _column('exam_question_explanations', sa.Column('source_fingerprint', sa.String(64), nullable=True))
    _foreign_key('exam_question_explanations', ['answer_version_id'], 'exam_question_answer_versions', ['id'], name='fk_exam_explanation_answer_version')
    _column('exam_question_reports', sa.Column('dedup_key', sa.String(128), nullable=True))
    _index('uq_exam_report_dedup', 'exam_question_reports', ['dedup_key'], unique=True)
    _table('exam_admin_notifications',
                    sa.Column('id', sa.Integer(), primary_key=True),
                    sa.Column('kind', sa.String(32), nullable=False),
                    sa.Column('severity', sa.String(16), nullable=False),
                    sa.Column('title', sa.String(255), nullable=False),
                    sa.Column('message', sa.Text(), nullable=False),
                    sa.Column('dedup_key', sa.String(128), nullable=False, unique=True),
                    sa.Column('question_id', sa.Integer(), sa.ForeignKey('exam_questions.id', ondelete='SET NULL'), nullable=True),
                    sa.Column('occurrence_count', sa.Integer(), nullable=False),
                    sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('read_at', sa.DateTime(timezone=True), nullable=True))
    _index('ix_exam_admin_notifications_kind', 'exam_admin_notifications', ['kind'])
    _index('ix_exam_admin_notifications_last_seen_at', 'exam_admin_notifications', ['last_seen_at'])


def downgrade():
    op.drop_table('exam_admin_notifications')
    op.drop_index('uq_exam_report_dedup', table_name='exam_question_reports')
    op.drop_column('exam_question_reports', 'dedup_key')
    if op.get_bind().dialect.name != 'sqlite':
        op.drop_constraint('fk_exam_explanation_answer_version', 'exam_question_explanations', type_='foreignkey')
    for column in ('source_fingerprint', 'answer_keys_json', 'answer_version_id'):
        op.drop_column('exam_question_explanations', column)
