"""Pending migrations support both historical schemas and 0001's current metadata."""
import importlib.util
import io
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

import app.models  # noqa: F401
from app.db.base import Base

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
FILES = (
    "0014_review_snapshots.py",
    "0015_explanation_integrity_notifications.py",
    "0016_web_push.py",
)


def upgrade(connection, files=FILES):
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        for filename in files:
            spec = importlib.util.spec_from_file_location(filename[:-3], VERSIONS / filename)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.upgrade()


def test_current_metadata_and_repeat_upgrade():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        upgrade(connection)
        upgrade(connection)
        inspector = sa.inspect(connection)
        # Metadata uses an unnamed unique constraint, not the migration's index.
        assert not any(i["name"] == "uq_exam_report_dedup"
                       for i in inspector.get_indexes("exam_question_reports"))


def legacy(connection, snapshot_type=None, nullable=True):
    metadata = sa.MetaData()
    for name in ("exam_questions", "exam_users", "exam_question_answer_versions",
                 "exam_question_explanations", "exam_question_reports"):
        sa.Table(name, metadata, sa.Column("id", sa.Integer, primary_key=True))
    columns = [sa.Column("id", sa.Integer, primary_key=True)]
    if snapshot_type is not None:
        columns.append(sa.Column("before_snapshot_json", snapshot_type, nullable=nullable))
    sa.Table("exam_question_review_audits", metadata, *columns)
    metadata.create_all(connection)
    connection.execute(sa.text("INSERT INTO exam_question_explanations (id) VALUES (7)"))


def test_legacy_upgrade_preserves_rows_and_adds_constraints():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        legacy(connection)
        upgrade(connection)
        upgrade(connection)
        assert connection.execute(sa.text("SELECT id, answer_keys_json FROM exam_question_explanations")).one() == (7, None)
        inspector = sa.inspect(connection)
        assert inspector.get_foreign_keys("exam_question_explanations")[0]["referred_table"] == "exam_question_answer_versions"
        assert inspector.get_unique_constraints("exam_web_push_deliveries")[0]["column_names"] == ["subscription_id", "notification_id", "window"]


@pytest.mark.parametrize("kind,nullable", [(sa.Text(), True), (sa.JSON(), False)])
def test_incompatible_existing_snapshot_fails(kind, nullable):
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        legacy(connection, kind, nullable)
        with pytest.raises(RuntimeError, match="Incompatible existing column"):
            upgrade(connection)


def test_offline_mysql_emits_normal_ddl():
    output = io.StringIO()
    context = MigrationContext.configure(dialect_name="mysql", opts={"as_sql": True, "output_buffer": output})
    with Operations.context(context):
        for filename in FILES:
            spec = importlib.util.spec_from_file_location(filename[:-3], VERSIONS / filename)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.upgrade()
    assert "ADD COLUMN before_snapshot_json JSON" in output.getvalue()
    assert "CREATE TABLE exam_web_push_deliveries" in output.getvalue()


@pytest.mark.parametrize("table,column", [
    ("exam_question_explanations", "answer_keys_json"),
    ("exam_web_push_subscriptions", "endpoint_hash"),
])
def test_incompatible_existing_later_columns_fail(table, column):
    # Historical migrations still describe retired tables even though their
    # runtime ORM models have been removed. Build this fixture from history.
    historical = sa.create_engine("sqlite://")
    with historical.begin() as connection:
        Base.metadata.create_all(connection)
        upgrade(connection)
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    metadata.reflect(historical)
    metadata.tables[table].c[column].nullable = not metadata.tables[table].c[column].nullable
    with engine.begin() as connection:
        metadata.create_all(connection)
        with pytest.raises(RuntimeError, match="Incompatible existing column"):
            upgrade(connection)
    historical.dispose()


def test_wrong_existing_foreign_key_fails():
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    for source in Base.metadata.sorted_tables:
        source.to_metadata(metadata)
    table = metadata.tables["exam_question_explanations"]
    for constraint in list(table.foreign_key_constraints):
        if list(constraint.column_keys) == ["answer_version_id"]:
            table.constraints.remove(constraint)
    table.append_constraint(sa.ForeignKeyConstraint(["answer_version_id"], ["exam_questions.id"]))
    with engine.begin() as connection:
        metadata.create_all(connection)
        with pytest.raises(RuntimeError, match="Incompatible foreign key"):
            upgrade(connection)
