from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from integrateiq.infrastructure.database import Base


class TriggerEvent(Base):
    __tablename__ = "trigger_events"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "kind",
            "trigger_id",
            "event_key",
            name="uq_trigger_receipt",
        ),
        ForeignKeyConstraint(
            ["organization_id", "actor_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_trigger_actor",
        ),
        CheckConstraint(
            "(kind IN ('manual','repair','gateway') AND actor_id IS NOT NULL "
            "AND event_type IS NULL) OR "
            "(kind = 'webhook' AND actor_id IS NULL AND event_type IS NOT NULL) OR "
            "(kind = 'schedule' AND actor_id IS NULL AND event_type IS NULL)",
            name="ck_trigger_source",
        ),
        CheckConstraint(
            "(input_bytes IS NULL) <> (object_id IS NULL) AND input_size > 0 "
            "AND octet_length(input_hash) = 32 "
            "AND (input_bytes IS NULL OR octet_length(input_bytes) = input_size)",
            name="ck_trigger_input",
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id"), primary_key=True
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    kind: Mapped[str]
    trigger_id: Mapped[UUID]
    event_key: Mapped[str]
    event_type: Mapped[str | None]
    actor_id: Mapped[UUID | None]
    correlation_id: Mapped[UUID]
    input_hash: Mapped[bytes]
    input_size: Mapped[int]
    input_bytes: Mapped[bytes | None]
    object_id: Mapped[UUID | None]
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class BusinessEffect(Base):
    """One logical destination operation, independent of delivery and execution."""

    __tablename__ = "business_effects"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "destination_id",
            "operation",
            "business_key_hash",
            name="uq_business_effect",
        ),
        CheckConstraint(
            "octet_length(business_key_hash) = 32 AND octet_length(request_hash) = 32",
            name="ck_effect_hashes",
        ),
        CheckConstraint(
            "status IN ('unresolved', 'confirmed', 'retryable', 'rejected') AND "
            "(status = 'confirmed') = (external_reference IS NOT NULL)",
            name="ck_effect_status",
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id"), primary_key=True
    )
    operation_key: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    destination_id: Mapped[UUID]
    operation: Mapped[str]
    business_key_hash: Mapped[bytes]
    request_hash: Mapped[bytes]
    status: Mapped[str]
    external_reference: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Execution(Base):
    __tablename__ = "executions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "trigger_event_id"],
            ["trigger_events.organization_id", "trigger_events.id"],
            name="fk_execution_receipt",
        ),
        ForeignKeyConstraint(
            ["organization_id", "replay_of"],
            ["executions.organization_id", "executions.id"],
            name="fk_replay_source",
        ),
        CheckConstraint(
            "(replay_of IS NULL) = (replay_request_id IS NULL) AND replay_of <> id",
            name="ck_replay_source",
        ),
        UniqueConstraint(
            "organization_id",
            "trigger_event_id",
            "replay_of",
            "replay_request_id",
            name="uq_replay_request",
            postgresql_nulls_not_distinct=True,
        ),
        ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.version",
            ],
            name="fk_execution_version",
        ),
        CheckConstraint("generation > 0", name="ck_execution_generation"),
        ForeignKeyConstraint(
            ["organization_id", "verification_key"],
            ["business_effects.organization_id", "business_effects.operation_key"],
            name="fk_execution_verification",
        ),
        Index("ix_execution_history", "organization_id", "created_at", "id"),
        Index(
            "ix_execution_unfinished",
            "organization_id",
            "workflow_id",
            postgresql_where=text(
                "status IN ('pending', 'running', 'retry_wait', 'outcome_unknown')"
            ),
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'retry_wait', 'succeeded', "
            "'failed', 'outcome_unknown', 'cancelled')",
            name="ck_execution_status",
        ),
        CheckConstraint(
            "(status = 'running') = (lease_owner IS NOT NULL) AND "
            "(status = 'running') = (lease_expires_at IS NOT NULL) AND "
            "(status <> 'running' OR (deadline_at IS NOT NULL AND "
            "lease_expires_at <= deadline_at))",
            name="ck_execution_lease",
        ),
        CheckConstraint(
            "(status = 'retry_wait') = (next_attempt_at IS NOT NULL) AND "
            "retry_count >= 0 AND fencing_token >= 0",
            name="ck_execution_retry",
        ),
        Index(
            "ix_execution_expiry",
            "lease_expires_at",
            postgresql_where=text("lease_expires_at IS NOT NULL"),
        ),
        Index(
            "ix_execution_retry",
            "next_attempt_at",
            postgresql_where=text("next_attempt_at IS NOT NULL"),
        ),
        Index(
            "ix_execution_deadline",
            "deadline_at",
            postgresql_where=text("status IN ('pending', 'retry_wait')"),
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    trigger_event_id: Mapped[UUID]
    replay_of: Mapped[UUID | None]
    replay_request_id: Mapped[UUID | None]
    cancel_requested: Mapped[bool] = mapped_column(server_default=text("false"))
    workflow_id: Mapped[UUID]
    workflow_version: Mapped[int]
    status: Mapped[str] = mapped_column(default="pending")
    generation: Mapped[int] = mapped_column(default=1)
    fencing_token: Mapped[int] = mapped_column(server_default="0")
    lease_owner: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_count: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None]
    verification_key: Mapped[UUID | None]
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class StepExecution(Base):
    __tablename__ = "step_executions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_step_execution",
        ),
        UniqueConstraint(
            "organization_id", "execution_id", "position", name="uq_step_position"
        ),
        CheckConstraint("position > 0 AND attempt_count >= 0", name="ck_step_counts"),
        CheckConstraint(
            "status IN ('running', 'retry_wait', 'interrupted', 'succeeded', "
            "'failed', 'skipped', 'outcome_unknown', 'cancelled')",
            name="ck_step_status",
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    execution_id: Mapped[UUID] = mapped_column(primary_key=True)
    step_id: Mapped[str] = mapped_column(primary_key=True)
    position: Mapped[int]
    status: Mapped[str]
    attempt_count: Mapped[int]
    error_code: Mapped[str | None]
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


class StepAttempt(Base):
    __tablename__ = "step_attempts"
    __table_args__ = (
        Index("ix_attempt_time", "organization_id", "started_at"),
        Index(
            "ix_attempt_reconciliation",
            "organization_id",
            "step_id",
            "operation_key",
            "finished_at",
            postgresql_where=text("operation_key IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["organization_id", "execution_id", "step_id"],
            [
                "step_executions.organization_id",
                "step_executions.execution_id",
                "step_executions.step_id",
            ],
            name="fk_attempt_step",
        ),
        CheckConstraint("number > 0 AND fencing_token > 0", name="ck_attempt_counts"),
        ForeignKeyConstraint(
            ["organization_id", "operation_key"],
            ["business_effects.organization_id", "business_effects.operation_key"],
            name="fk_attempt_effect",
        ),
        CheckConstraint(
            "kind IN ('read', 'batch', 'write', 'verify', 'reuse') AND "
            "(kind IN ('read','batch')) = (operation_key IS NULL)",
            name="ck_attempt_kind",
        ),
        CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'interrupted', "
            "'outcome_unknown') AND "
            "(status = 'running') = (finished_at IS NULL)",
            name="ck_attempt_status",
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    execution_id: Mapped[UUID] = mapped_column(primary_key=True)
    step_id: Mapped[str] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    connector: Mapped[str | None]
    kind: Mapped[str] = mapped_column(server_default="read")
    operation_key: Mapped[UUID | None]
    fencing_token: Mapped[int]
    trace_id: Mapped[UUID]
    status: Mapped[str]
    http_status: Mapped[int | None]
    error_code: Mapped[str | None]
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Outbox(Base):
    __tablename__ = "outbox"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "execution_id"],
            ["executions.organization_id", "executions.id"],
            name="fk_outbox_execution",
        ),
        UniqueConstraint(
            "organization_id",
            "execution_id",
            "generation",
            "message_type",
            name="uq_outbox_dispatch",
        ),
        CheckConstraint("generation > 0 AND attempts >= 0", name="ck_outbox_counts"),
        CheckConstraint(
            "(dead_lettered_at IS NULL)=(dead_letter_reason IS NULL) AND "
            "(dead_lettered_at IS NULL)=(delivery_count IS NULL) AND "
            "delivery_count>=0 AND "
            "(redriven_at IS NULL OR dead_lettered_at IS NOT NULL)",
            name="ck_dispatch_dead_letter",
        ),
        Index(
            "ix_dispatch_dead_letters",
            "organization_id",
            "dead_lettered_at",
            "id",
            postgresql_where=text("dead_lettered_at IS NOT NULL"),
        ),
        Index(
            "ix_outbox_due",
            "due_at",
            "id",
            postgresql_where=text("published_at IS NULL"),
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    execution_id: Mapped[UUID]
    generation: Mapped[int]
    message_type: Mapped[str]
    traceparent: Mapped[str | None] = mapped_column(String(55))
    due_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(default=0)
    dead_lettered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dead_letter_reason: Mapped[str | None]
    delivery_count: Mapped[int | None]
    redriven_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
