"""Durable admin push subscriptions and leased transactional outbox.

Keep delivery independent of provider availability and recover interrupted workers.
"""
import sqlalchemy as sa

from alembic import op

revision = "0016_web_push"
down_revision = "0015_explanation_integrity"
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
    _table("exam_web_push_subscriptions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("exam_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("endpoint_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("p256dh", sa.String(128), nullable=False),
        sa.Column("auth", sa.String(64), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    _index("ix_exam_web_push_subscriptions_user_id", "exam_web_push_subscriptions", ["user_id"])
    _table("exam_web_push_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("subscription_id", sa.Integer(), sa.ForeignKey("exam_web_push_subscriptions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("notification_id", sa.Integer(), sa.ForeignKey("exam_admin_notifications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("window", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("subscription_id", "notification_id", "window", name="uq_push_incident_window"))
    for column in ("subscription_id", "notification_id", "state", "available_at"):
        _index(f"ix_exam_web_push_deliveries_{column}", "exam_web_push_deliveries", [column])


def downgrade():
    op.drop_table("exam_web_push_deliveries")
    op.drop_table("exam_web_push_subscriptions")
