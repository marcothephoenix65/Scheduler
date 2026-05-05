import enum
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, String, Text, desc, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class JobStatus(str, enum.Enum):
    PENDING = "PENDING"
    AVAILABLE = "AVAILABLE"
    LEASED = "LEASED"
    SUCCEEDED = "SUCCEEDED"
    RETRY_WAIT = "RETRY_WAIT"
    DEAD_LETTERED = "DEAD_LETTERED"


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0",
                        name="ck_jobs_attempt_count_non_negative"),
        CheckConstraint("max_attempts >= 1",
                        name="ck_jobs_max_attempts_at_least_one"),
        CheckConstraint(
            "status <> 'LEASED' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_jobs_leased_requires_lease_fields",
        ),
        Index("ix_jobs_status_run_at", "status", "run_at"),
        Index(
            "ix_jobs_queue_status_run_priority_created",
            "queue_name",
            "status",
            "run_at",
            desc("priority"),
            "created_at",
        ),
        Index("ix_jobs_lease_expires_at", "lease_expires_at"),
        Index(
            "ux_jobs_queue_idempotency_key",
            "queue_name",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    queue_name: Mapped[str] = mapped_column(String(128), nullable=False)
    job_type: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus, name="job_status", native_enum=True),
        nullable=False,
        server_default=text("'PENDING'::job_status"),
    )
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"))
    run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True)
    request_hash: Mapped[str | None] = mapped_column(
        String(128), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(
        String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    dlq_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=text("now()"),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)

    execution_history: Mapped[list["JobExecutionHistory"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )


class JobExecutionHistory(Base):
    __tablename__ = "job_execution_history"

    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    leased_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    lease_expired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    heartbeat_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"))
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    result_status: Mapped[str | None] = mapped_column(
        String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)

    job: Mapped[Job] = relationship(back_populates="execution_history")


__all__ = ["Job", "JobExecutionHistory", "JobStatus"]
