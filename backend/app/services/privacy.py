"""Details that never reach an AI provider (re-audit S01, release audit PA08/PA09).

The proposal generator prints the student's title page (name, registration number, supervisor) on Chapter One. That
cover is ordinary document text, so the editor's AI actions could otherwise send it: inline suggestions send the text
before the cursor, rewriting sends a selection, the passage check sends a passage. Every such route passes its
outbound text through a `Redaction` built from the student's private details: each detail is replaced by a neutral
placeholder before the request leaves, and put back in what comes back.

The details live in `private_details`, one row per value, recorded when a title page is saved. They belong to the
account, not to a proposal: deleting a proposal keeps its chapters, so it keeps their protection too (PA08). They are
removed with the account and listed in its data export.

Restoration only expands the placeholders this request actually issued (PA09): a placeholder the model invented, or
one that was never sent, stays exactly as written, so no private word can enter a reply the model did not echo."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PrivateDetail, ResearchProject

PRIVATE_FIELDS = ("student_name", "reg_number", "supervisor")
_TITLES = re.compile(r"^(?:dr|prof|professor|mr|mrs|ms|miss|rev|assoc\.?\s+prof)\.?\s+", re.I)
_PLACEHOLDER = re.compile(r"\[private detail (\d+)\]")
MAX_DETAIL = 300


def page_details(page: dict[str, Any]) -> list[str]:
    """The private values on a title page, as the student typed them."""
    out = []
    for key in PRIVATE_FIELDS:
        value = str(page.get(key) or "").strip()[:MAX_DETAIL]
        if len(value) >= 3:
            out.append(value)
    return out


def _expanded(value: str, *, is_name: bool) -> set[str]:
    out = {value}
    if is_name:  # a name is also redacted part by part ("Nakato (2026)", "Dr Okello")
        bare = _TITLES.sub("", value)
        out.add(bare)
        out |= {part for part in re.split(r"[\s,]+", bare) if len(part) >= 3 and part[0].isupper()}
    return {d for d in out if len(d) >= 3}


@dataclass
class Redaction:
    details: list[str] = field(default_factory=list)  # longest first, so a full name wins over its parts
    issued: set[int] = field(default_factory=set)  # the placeholders this request actually sent
    _pattern: re.Pattern[str] | None = None

    def __post_init__(self) -> None:
        self.details = sorted(set(self.details), key=len, reverse=True)
        if self.details:
            alternatives = "|".join(re.escape(d) for d in self.details)
            self._pattern = re.compile(rf"(?<![\w/-])(?:{alternatives})(?![\w/-])", re.I)

    def redact(self, text: str | None) -> str:
        if not text or self._pattern is None:
            return text or ""
        lowered = [d.casefold() for d in self.details]

        def placeholder(match: re.Match[str]) -> str:
            number = lowered.index(match.group(0).casefold()) + 1
            self.issued.add(number)
            return f"[private detail {number}]"

        return self._pattern.sub(placeholder, text)

    def restore(self, text: str) -> str:
        """Expand only the placeholders issued by `redact` in this request; leave every other bracket untouched."""

        def original(match: re.Match[str]) -> str:
            number = int(match.group(1))
            return self.details[number - 1] if number in self.issued else match.group(0)

        return _PLACEHOLDER.sub(original, text)


async def remember(db: AsyncSession, user_id: uuid.UUID, page: dict[str, Any]) -> None:
    """Record a title page's private values on the account (in the caller's transaction)."""
    values = page_details(page)
    if values:
        await db.execute(
            insert(PrivateDetail)
            .values([{"user_id": user_id, "detail": v} for v in values])
            .on_conflict_do_nothing(index_elements=["user_id", "detail"])
        )


async def redaction_for(db: AsyncSession, user_id: uuid.UUID) -> Redaction:
    """Every private detail the account has recorded, plus any still only on a proposal's title page."""
    stored = (await db.execute(select(PrivateDetail.detail).where(PrivateDetail.user_id == user_id))).scalars()
    pages = (await db.execute(select(ResearchProject.title_page).where(ResearchProject.user_id == user_id))).scalars()
    values = set(stored)
    for page in pages:
        if isinstance(page, dict):
            values |= set(page_details(page))
    details: set[str] = set()
    for value in values:
        details |= _expanded(value, is_name=not any(c.isdigit() for c in value))
    return Redaction(sorted(details))
