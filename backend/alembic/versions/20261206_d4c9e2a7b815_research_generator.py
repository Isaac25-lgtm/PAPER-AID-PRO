"""research generator and AI assistant

Revision ID: d4c9e2a7b815
Revises: b3d7e1a9c4f2
Create Date: 2026-12-06 12:00:00

Expand-only: new tables. Running code never reads them, so the migration can precede the release safely.
See docs/RESEARCH_GENERATOR_DESIGN.md.

This revision keeps exactly the shape it was first written with (re-audit S11: one revision id, one schema). The
audit fixes are a separate forward revision, e7a1c5d9f3b2. The lock timeout changes no shape: the foreign keys on
users, documents and papers take a short SHARE ROW EXCLUSIVE lock, and the migration fails cleanly instead of
queuing behind a long writer (audit RG08).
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
        sa.Column("document_id", UUID, sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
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
        _created(),
    )
    op.create_index("ix_generation_jobs_project", "generation_jobs", ["project_id", "created_at"])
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
        sa.Column("paper_id", UUID, sa.ForeignKey("papers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("chapter", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("need", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("passage", sa.Text(), nullable=False),
        sa.Column("source", postgresql.JSONB(), nullable=False, server_default=JSONB_OBJECT),
        sa.Column("usable", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        _created(),
    )

    op.create_table(
        "assistant_conversations",
        sa.Column("id", UUID, primary_key=True),
        _user(),
        sa.Column("title", sa.String(200), nullable=False, server_default=sa.text("'New conversation'")),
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
        _created(),
    )
    op.create_index("ix_assistant_messages_conversation", "assistant_messages", ["conversation_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_assistant_messages_conversation", table_name="assistant_messages")
    op.drop_table("assistant_messages")
    op.drop_index("ix_assistant_conversations_user_updated", table_name="assistant_conversations")
    op.drop_table("assistant_conversations")
    op.drop_table("generation_evidence")
    op.drop_index("uq_generation_jobs_active_project", table_name="generation_jobs")
    op.drop_index("ix_generation_jobs_project", table_name="generation_jobs")
    op.drop_table("generation_jobs")
    op.drop_index("ix_research_projects_user_updated", table_name="research_projects")
    op.drop_table("research_projects")
