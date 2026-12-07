"""PaperAid AI release audit fixes (forward revision)

Revision ID: f3b8d2c6a915
Revises: e7a1c5d9f3b2
Create Date: 2026-12-07 12:00:00

- private_details (release audit PA08): the private values from title pages, kept on the account so chapters stay
  protected from AI after their proposal is deleted. Backfilled from every existing title page.
- Verification for databases already at e7a1c5d9f3b2 (PA14, PA15): duplicate active steps are reconciled before the
  one-active-step index is ensured, and the evidence identity constraint is ensured on its own table in this schema
  (a same-named constraint elsewhere no longer hides its absence).
- A functional index on the canonical arXiv id (PA16), the exact expression discovery compares on, so stored
  spellings such as "arXiv:2301.00001v2" match "2301.00001" in both directions.

Expand-only for the running revision; idempotent; same lock timeout as the earlier revisions (RG08).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f3b8d2c6a915"
down_revision: str | None = "e7a1c5d9f3b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Kept identical to app.services.scholarly.identifiers.CANONICAL_ARXIV_SQL (discovery compares on it).
CANONICAL_ARXIV = r"regexp_replace(lower(arxiv_id), '^arxiv:\s*|v[0-9]+$', '', 'g')"


# Identical to the statements in e7a1c5d9f3b2.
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

    op.execute(
        "CREATE TABLE IF NOT EXISTS private_details ("
        "id uuid PRIMARY KEY, "
        "user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "detail varchar(300) NOT NULL, "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "CONSTRAINT uq_private_details_user_detail UNIQUE (user_id, detail))"
    )
    for field in ("student_name", "reg_number", "supervisor"):
        op.execute(
            "INSERT INTO private_details (id, user_id, detail) "
            f"SELECT gen_random_uuid(), user_id, left(btrim(title_page->>'{field}'), 300) FROM research_projects "
            f"WHERE length(btrim(coalesce(title_page->>'{field}', ''))) >= 3 "
            "ON CONFLICT (user_id, detail) DO NOTHING"
        )

    op.execute(RECONCILE_ACTIVE)
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_generation_jobs_active_user ON generation_jobs (user_id) "
        "WHERE status IN ('queued', 'running')"
    )
    op.execute(ENSURE_EVIDENCE_CONSTRAINT)

    op.execute(
        f"CREATE INDEX IF NOT EXISTS ix_papers_arxiv_canonical ON papers (({CANONICAL_ARXIV})) "
        "WHERE arxiv_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_papers_arxiv_canonical")
    op.execute("DROP TABLE IF EXISTS private_details")
