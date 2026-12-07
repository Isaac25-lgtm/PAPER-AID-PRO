"""research generator audit fixes (forward revision)

Revision ID: e7a1c5d9f3b2
Revises: d4c9e2a7b815
Create Date: 2026-12-07 09:00:00

The schema the audit fixes need, as a forward revision (re-audit S11). A database that received d4c9e2a7b815 before
the fixes, and one that received the interim amended version of it (staging), both end here with the same shape.
Every statement is idempotent (IF [NOT] EXISTS), so either starting shape works:
- generation jobs: queue time, the plan version a step was asked for, usage and result (RG01, RG02, RG09, RG13);
- evidence identity, one per project (RG12), and the lookup indexes deletions need (RG22); the unused singular
  research_projects.document_id link is removed (chapters are linked through `sections`);
- one active step per student, enforced by the database (S02), and a durable admission ledger independent of
  rate-limit buckets and of project deletion (S03);
- assistant turns: client ids, a pending marker with its owner's token, and each answer linked to its question
  (RG18, S10).

Expand-only for the running revision: it never reads these tables. Same lock timeout as d4c9e2a7b815 (RG08).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e7a1c5d9f3b2"
down_revision: str | None = "d4c9e2a7b815"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Shared with the verification revision f3b8d2c6a915.
RECONCILE_ACTIVE = (
    "UPDATE generation_jobs SET status = 'failed', attempt_token = NULL, lease_expires_at = NULL, stage = '', "
    "finished_at = now(), error = 'Closed during an upgrade: only one step per student can be active. Please run it "
    "again.' WHERE status IN ('queued', 'running') AND id IN (SELECT id FROM (SELECT id, row_number() OVER "
    "(PARTITION BY user_id ORDER BY created_at DESC, id DESC) AS position FROM generation_jobs WHERE status IN "
    "('queued', 'running')) ranked WHERE position > 1)"
)
# The constraint is looked up on its own table in the current schema (PA15), never by name alone.
ENSURE_EVIDENCE_CONSTRAINT = (
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
    "JOIN pg_namespace n ON n.oid = t.relnamespace WHERE c.conname = 'uq_generation_evidence_identity' "
    "AND t.relname = 'generation_evidence' AND n.nspname = current_schema() AND c.contype = 'u') "
    "THEN ALTER TABLE generation_evidence ADD CONSTRAINT uq_generation_evidence_identity "
    "UNIQUE (project_id, identity); END IF; END $$"
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Research projects: chapters are linked through `sections` only.
    op.execute("ALTER TABLE research_projects DROP COLUMN IF EXISTS document_id")

    # Generation jobs.
    op.execute(
        "ALTER TABLE generation_jobs "
        "ADD COLUMN IF NOT EXISTS queued_at timestamptz NOT NULL DEFAULT now(), "
        "ADD COLUMN IF NOT EXISTS base_plan_version integer, "
        "ADD COLUMN IF NOT EXISTS usage jsonb NOT NULL DEFAULT '{}'::jsonb, "
        "ADD COLUMN IF NOT EXISTS result jsonb NOT NULL DEFAULT '{}'::jsonb"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_generation_jobs_user_status ON generation_jobs (user_id, status)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_generation_jobs_status_queued ON generation_jobs (status, queued_at)")
    # Before the index: a database may hold several active steps for one student from before the rule (release audit
    # PA14). The newest stays; the others are closed with a plain reason, deterministically.
    op.execute(RECONCILE_ACTIVE)
    # S02: at most one active step per student, whatever the request interleaving.
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_generation_jobs_active_user ON generation_jobs (user_id) "
        "WHERE status IN ('queued', 'running')"
    )

    # Evidence identity. Rows stored before identities existed get a unique placeholder (they simply never match a
    # new identity); every new row carries the real one.
    op.execute("ALTER TABLE generation_evidence ADD COLUMN IF NOT EXISTS identity varchar(64)")
    op.execute(
        "UPDATE generation_evidence SET identity = encode(sha256(convert_to('legacy|' || project_id::text || '|' || id,"
        " 'UTF8')), 'hex') WHERE identity IS NULL"
    )
    op.execute("ALTER TABLE generation_evidence ALTER COLUMN identity SET NOT NULL")
    op.execute(ENSURE_EVIDENCE_CONSTRAINT)
    op.execute("CREATE INDEX IF NOT EXISTS ix_generation_evidence_paper ON generation_evidence (paper_id)")

    # S03: one row per admitted step, kept for two days by maintenance; never deleted with a project.
    op.execute(
        "CREATE TABLE IF NOT EXISTS generation_admissions ("
        "id uuid PRIMARY KEY, "
        "user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "created_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_generation_admissions_user ON generation_admissions (user_id, created_at)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_generation_admissions_created ON generation_admissions (created_at)")

    # Assistant turns.
    op.execute(
        "ALTER TABLE assistant_conversations "
        "ADD COLUMN IF NOT EXISTS pending_since timestamptz, "
        "ADD COLUMN IF NOT EXISTS pending_token uuid"
    )
    op.execute(
        "ALTER TABLE assistant_messages "
        "ADD COLUMN IF NOT EXISTS client_id uuid, "
        "ADD COLUMN IF NOT EXISTS reply_to uuid REFERENCES assistant_messages(id) ON DELETE CASCADE"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_assistant_messages_client ON assistant_messages "
        "(conversation_id, client_id) WHERE client_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_assistant_messages_reply_to ON assistant_messages (reply_to) "
        "WHERE reply_to IS NOT NULL"
    )


def downgrade() -> None:
    # Back to d4c9e2a7b815's original shape. Destructive only for what this revision added.
    op.execute("DROP INDEX IF EXISTS uq_assistant_messages_reply_to")
    op.execute("DROP INDEX IF EXISTS uq_assistant_messages_client")
    op.execute("ALTER TABLE assistant_messages DROP COLUMN IF EXISTS reply_to, DROP COLUMN IF EXISTS client_id")
    op.execute(
        "ALTER TABLE assistant_conversations DROP COLUMN IF EXISTS pending_token, DROP COLUMN IF EXISTS pending_since"
    )
    op.execute("DROP TABLE IF EXISTS generation_admissions")
    op.execute("DROP INDEX IF EXISTS ix_generation_evidence_paper")
    op.execute("ALTER TABLE generation_evidence DROP CONSTRAINT IF EXISTS uq_generation_evidence_identity")
    op.execute("ALTER TABLE generation_evidence DROP COLUMN IF EXISTS identity")
    op.execute("DROP INDEX IF EXISTS uq_generation_jobs_active_user")
    op.execute("DROP INDEX IF EXISTS ix_generation_jobs_status_queued")
    op.execute("DROP INDEX IF EXISTS ix_generation_jobs_user_status")
    op.execute(
        "ALTER TABLE generation_jobs DROP COLUMN IF EXISTS result, DROP COLUMN IF EXISTS usage, "
        "DROP COLUMN IF EXISTS base_plan_version, DROP COLUMN IF EXISTS queued_at"
    )
    op.execute(
        "ALTER TABLE research_projects ADD COLUMN IF NOT EXISTS document_id uuid "
        "REFERENCES documents(id) ON DELETE SET NULL"
    )
