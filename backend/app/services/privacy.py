"""Details that never reach an AI provider (re-audit S01).

The proposal generator prints the student's title page (name, registration number, supervisor) on Chapter One. That
cover is ordinary document text, so the editor's AI actions could otherwise send it: inline suggestions send the text
before the cursor, rewriting sends a selection, the passage check sends a passage. Every such route passes its
outbound text through a `Redaction` built from the student's own title pages: each detail is replaced by a neutral
placeholder before the request leaves, and put back in what comes back, so the student still sees their own words."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResearchProject

PRIVATE_FIELDS = ("student_name", "reg_number", "supervisor")
_TITLES = re.compile(r"^(?:dr|prof|professor|mr|mrs|ms|miss|rev|assoc\.?\s+prof)\.?\s+", re.I)
_PLACEHOLDER = re.compile(r"\[private detail (\d+)\]")


def _details(page: dict[str, object]) -> set[str]:
    out: set[str] = set()
    for key in PRIVATE_FIELDS:
        value = str(page.get(key) or "").strip()
        if len(value) < 3:
            continue
        out.add(value)
        if key != "reg_number":  # a name is also redacted part by part ("Nakato (2026)", "Dr Okello")
            bare = _TITLES.sub("", value)
            out.add(bare)
            out |= {part for part in re.split(r"[\s,]+", bare) if len(part) >= 3 and part[0].isupper()}
    return {d for d in out if len(d) >= 3}


@dataclass
class Redaction:
    details: list[str] = field(default_factory=list)  # longest first, so a full name wins over its parts
    _pattern: re.Pattern[str] | None = None

    def __post_init__(self) -> None:
        self.details = sorted(set(self.details), key=len, reverse=True)
        if self.details:
            alternatives = "|".join(re.escape(d) for d in self.details)
            self._pattern = re.compile(rf"(?<![\w/-])(?:{alternatives})(?![\w/-])", re.I)

    def redact(self, text: str | None) -> str:
        if not text or self._pattern is None:
            return text or ""

        def placeholder(match: re.Match[str]) -> str:
            lowered = [d.casefold() for d in self.details]
            return f"[private detail {lowered.index(match.group(0).casefold()) + 1}]"

        return self._pattern.sub(placeholder, text)

    def restore(self, text: str) -> str:
        def original(match: re.Match[str]) -> str:
            index = int(match.group(1)) - 1
            return self.details[index] if 0 <= index < len(self.details) else ""

        return _PLACEHOLDER.sub(original, text)


async def redaction_for(db: AsyncSession, user_id: uuid.UUID) -> Redaction:
    """The student's title-page details, from every proposal they have."""
    pages = (await db.execute(select(ResearchProject.title_page).where(ResearchProject.user_id == user_id))).scalars()
    details: set[str] = set()
    for page in pages:
        if isinstance(page, dict):
            details |= _details(page)
    return Redaction(sorted(details))
