"""research generator and AI assistant

Revision ID: d4c9e2a7b815
Revises: b3d7e1a9c4f2
Create Date: 2026-12-06 12:00:00

Expand-only: new tables. Running code never reads them, so the migration can precede the release safely.
The foreign keys on users, documents and papers take a short SHARE ROW EXCLUSIVE lock on those tables; a lock
timeout keeps the migration from queuing behind a long writer (and new writes from queuing behind it): it fails
cleanly and the release can be run again (audit RG08). Every referencing column is indexed, so deleting a user or a
paper never scans these tables (RG22). See docs/RESEARCH_GENERATOR_DESIGN.md.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4c9e2a7b815"
down_revision: str | None = "b3d7e1a9c4f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB_OBJECT = sa.text("'{}'::jsonb")
JSONB_LIST = sa.text("'[]'::jsonb")


def _user() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)


def _created() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()"))


def _updated() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()"))


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "research_projects",
        sa.Column("id", UUID, primary_key=True),
        _user(),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("level", sa.String(20), nullable=False),
        sa.Column("rulebook_id", sa.String(60), nullable=False),
        sa.Column("inputs", postgresql.JSONB(), nullable=False),
        sa.Column("title_page", postgresql.JSONB(), nullable=False, server_default=JSONB_OBJECT),
        sa.Column("plan", postgresql.JSONB(), nullable=True),
        sa.Column("plan_status", sa.String(20), nullable=False, server_default=sa.text("'none'")),
        sa.Column("plan_version", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("plan_review", postgresql.JSONB(), nullable=False, server_default=JSONB_OBJECT),
        sa.Column("sections", postgresql.JSONB(), nullable=False, server_default=JSONB_OBJECT),
        _created(),
        _updated(),
    )
    op.create_index("ix_research_projects_user_updated", "research_projects", ["user_id", "updated_at"])

    op.create_table(
        "generation_jobs",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("research_projects.id", ondelete="CASCADE"), nullable=False),
        _user(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("chapter", sa.Integer(), nullable=True),
        sa.Column("request", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("status", sa.String(20), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("stage", sa.String(40), nullable=False, server_default=sa.text("''")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("warnings", postgresql.JSONB(), nullable=False, server_default=JSONB_LIST),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_token", UUID, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("base_plan_version", sa.Integer(), nullable=True),
        sa.Column("usage", postgresql.JSONB(), nullable=False, server_default=JSONB_OBJECT),
        sa.Column("result", postgresql.JSONB(), nullable=False, server_default=JSONB_OBJECT),
        _created(),
    )
    op.create_index("ix_generation_jobs_project", "generation_jobs", ["project_id", "created_at"])
    op.create_index("ix_generation_jobs_user_status", "generation_jobs", ["user_id", "status"])
    op.create_index("ix_generation_jobs_status_queued", "generation_jobs", ["status", "queued_at"])
    op.create_index(
        "uq_generation_jobs_active_project",
        "generation_jobs",
        ["project_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )

    op.create_table(
        "generation_evidence",
        sa.Column("project_id", UUID, sa.ForeignKey("research_projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", sa.String(7), primary_key=True),
        sa.Column("identity", sa.String(64), nullable=False),
        sa.Column("paper_id", UUID, sa.ForeignKey("papers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("chapter", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("need", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("passage", sa.Text(), nullable=False),
        sa.Column("source", postgresql.JSONB(), nullable=False, server_default=JSONB_OBJECT),
        sa.Column("usable", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        _created(),
        sa.UniqueConstraint("project_id", "identity", name="uq_generation_evidence_identity"),
    )
    op.create_index("ix_generation_evidence_paper", "generation_evidence", ["paper_id"])

    op.create_table(
        "assistant_conversations",
        sa.Column("id", UUID, primary_key=True),
        _user(),
        sa.Column("title", sa.String(200), nullable=False, server_default=sa.text("'New conversation'")),
        sa.Column("pending_since", sa.DateTime(timezone=True), nullable=True),
        _created(),
        _updated(),
    )
    op.create_index("ix_assistant_conversations_user_updated", "assistant_conversations", ["user_id", "updated_at"])
    op.create_table(
        "assistant_messages",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "conversation_id",
            UUID,
            sa.ForeignKey("assistant_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("citations", postgresql.JSONB(), nullable=False, server_default=JSONB_LIST),
        sa.Column("model", sa.String(100), nullable=True),
        sa.Column("client_id", UUID, nullable=True),
        _created(),
    )
    op.create_index("ix_assistant_messages_conversation", "assistant_messages", ["conversation_id", "created_at"])
    op.create_index(
        "uq_assistant_messages_client",
        "assistant_messages",
        ["conversation_id", "client_id"],
        unique=True,
        postgresql_where=sa.text("client_id IS NOT NULL"),
    )


def downgrade() -> None:
    # Destructive for the feature's own records (proposals, steps, evidence, conversations); never for older tables.
    op.drop_index("uq_assistant_messages_client", table_name="assistant_messages")
    op.drop_index("ix_assistant_messages_conversation", table_name="assistant_messages")
    op.drop_table("assistant_messages")
    op.drop_index("ix_assistant_conversations_user_updated", table_name="assistant_conversations")
    op.drop_table("assistant_conversations")
    op.drop_index("ix_generation_evidence_paper", table_name="generation_evidence")
    op.drop_table("generation_evidence")
    op.drop_index("ix_generation_jobs_status_queued", table_name="generation_jobs")
    op.drop_index("ix_generation_jobs_user_status", table_name="generation_jobs")
    op.drop_index("uq_generation_jobs_active_project", table_name="generation_jobs")
    op.drop_index("ix_generation_jobs_project", table_name="generation_jobs")
    op.drop_table("generation_jobs")
    op.drop_index("ix_research_projects_user_updated", table_name="research_projects")
    op.drop_table("research_projects")
