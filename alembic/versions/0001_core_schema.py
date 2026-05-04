"""Initial core scheduler schema.

Revision ID: 0001_core_schema
Revises:
Create Date: 2026-04-20 00:00:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_core_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    job_status_enum = postgresql.ENUM(
        "PENDING",
        "AVAILABLE",
        "LEASED",
        "SUCCEEDED",
        "RETRY_WAIT",
        "DEAD_LETTERED",
        name="job_status",
        create_type=False,
    )
    job_status_enum.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "jobs",
        sa.Column(
            "job_id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("queue_name", sa.String(length=128), nullable=False),
        sa.Column("job_type", sa.String(length=128), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(
            astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status",
            job_status_enum,
            nullable=False,
            server_default=sa.text("'PENDING'::job_status"),
        ),
        sa.Column("priority", sa.Integer(), nullable=False,
                  server_default=sa.text("0")),
        sa.Column(
            "run_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("attempt_count", sa.Integer(),
                  nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(
            timezone=True), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("request_hash", sa.String(length=128), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_message", sa.Text(), nullable=True),
        sa.Column("dlq_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("attempt_count >= 0",
                           name="ck_jobs_attempt_count_non_negative"),
        sa.CheckConstraint("max_attempts >= 1",
                           name="ck_jobs_max_attempts_at_least_one"),
        sa.CheckConstraint(
            "status <> 'LEASED' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_jobs_leased_requires_lease_fields",
        ),
    )

    op.create_index("ix_jobs_status_run_at", "jobs", [
                    "status", "run_at"], unique=False)
    op.create_index(
        "ix_jobs_queue_status_run_priority_created",
        "jobs",
        ["queue_name", "status", "run_at", sa.text(
            "priority DESC"), "created_at"],
        unique=False,
    )
    op.create_index("ix_jobs_lease_expires_at", "jobs",
                    ["lease_expires_at"], unique=False)
    op.create_index(
        "ux_jobs_queue_idempotency_key",
        "jobs",
        ["queue_name", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "job_execution_history",
        sa.Column(
            "execution_id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.String(length=128), nullable=False),
        sa.Column("leased_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expired_at", sa.DateTime(
            timezone=True), nullable=False),
        sa.Column("heartbeat_count", sa.Integer(),
                  nullable=False, server_default=sa.text("0")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_status", sa.String(length=64), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.job_id"], ondelete="CASCADE"),
    )


def downgrade() -> None:
    op.drop_table("job_execution_history")

    op.drop_index("ux_jobs_queue_idempotency_key", table_name="jobs")
    op.drop_index("ix_jobs_lease_expires_at", table_name="jobs")
    op.drop_index("ix_jobs_queue_status_run_priority_created",
                  table_name="jobs")
    op.drop_index("ix_jobs_status_run_at", table_name="jobs")
    op.drop_table("jobs")

    job_status_enum = postgresql.ENUM(
        "PENDING",
        "AVAILABLE",
        "LEASED",
        "SUCCEEDED",
        "RETRY_WAIT",
        "DEAD_LETTERED",
        name="job_status",
    )
    job_status_enum.drop(op.get_bind(), checkfirst=True)
