"""Account lifecycle: consent records, data export and account closure (self-service and operator script).

Closure order (each step idempotent, so a re-run after a partial failure completes the job):
1. Record the closure request (tombstone) and deactivate the account (committed first): from this moment every
   request with that identity is refused, including still-valid ID tokens, and the profile can never be
   re-created. If any later step fails, the request stays open and maintenance resumes it with back-off.
2. Delete the Firebase sign-in identity (also revokes refresh tokens).
3. In ONE transaction: record the stored PDFs for deletion and delete the user (cascades to owned rows).
   Consent records are kept with the user link removed, as evidence of what was agreed.
4. Delete the stored objects now; failures stay queued for maintenance.
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import (
    AssistantConversation,
    AssistantMessage,
    ClosedAccount,
    Collection,
    CollectionPaper,
    ConsentRecord,
    Conversation,
    DeepResearchRun,
    Document,
    DocumentCitation,
    DocumentRevision,
    DocumentSource,
    GenerationEvidence,
    GenerationJob,
    LibraryItem,
    Message,
    Paper,
    PaperAuthor,
    PaperVisibility,
    PrivateDetail,
    ResearchProject,
    StorageDeletion,
    User,
)
from app.db.session import get_sessionmaker
from app.policy import POLICY_VERSION
from app.schemas import DeepResearchOut
from app.services import identity
from app.services.citations.interchange import to_bibtex
from app.services.maintenance import process_deletions, schedule_deletion
from app.services.papers import to_csl_json, visible_papers_clause
from app.services.storage import get_storage

log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class ClosureResult:
    papers_deleted: int
    files_deleted: int
    identity_deleted: bool
    pending: bool = False  # a step failed; maintenance will finish the closure automatically


RESUME_AFTER = timedelta(minutes=5)  # leave an in-progress request alone before maintenance takes over
MAX_RESUME_BACKOFF = timedelta(hours=6)


async def record_consents(
    db: AsyncSession, user: User, granted: dict[str, bool], *, country: str | None = None
) -> None:
    for document, value in granted.items():
        db.add(
            ConsentRecord(
                user_id=user.id,
                firebase_uid=user.firebase_uid,
                document=document,
                version=POLICY_VERSION,
                granted=value,
                country=country,
            )
        )


async def close_account(
    db: AsyncSession, user: User, *, purge_public: bool = False, delete_identity: bool = True
) -> ClosureResult:
    uid, user_id = user.firebase_uid, user.id
    # 1. Refuse the identity everywhere before touching data; the request itself is durable.
    await db.execute(
        insert(ClosedAccount)
        .values(
            firebase_uid=uid,
            user_id=user_id,
            purge_public=purge_public,
            delete_identity=delete_identity,
            not_before=_now() + RESUME_AFTER,
        )
        .on_conflict_do_update(index_elements=["firebase_uid"], set_={"user_id": user_id})
    )
    user.is_active = False
    await db.commit()
    try:
        return await _finish_closure_retrying(
            db, uid, user_id, purge_public=purge_public, delete_identity=delete_identity
        )
    except Exception as exc:
        await db.rollback()
        await _record_closure_failure(db, uid, exc)
        log.warning("account.closure_pending", extra={"user_id": str(user_id)}, exc_info=True)
        return ClosureResult(papers_deleted=0, files_deleted=0, identity_deleted=False, pending=True)


async def _record_closure_failure(db: AsyncSession, uid: str, exc: Exception) -> None:
    row = await db.get(ClosedAccount, uid)
    if row is not None:
        row.attempts += 1
        row.last_error = repr(exc)[:500]
        row.not_before = _now() + min(timedelta(minutes=2**row.attempts), MAX_RESUME_BACKOFF)
    await db.commit()


DEADLOCK_RETRIES = 3


async def _finish_closure_retrying(
    db: AsyncSession, uid: str, user_id: Any, *, purge_public: bool, delete_identity: bool
) -> ClosureResult:
    """A closure's cascade touches papers and jobs of the account. Workers take locks in the same order, but if
    any other transaction ever meets it the other way round and PostgreSQL aborts the closure, it runs again at
    once (bounded) instead of waiting for maintenance: every step is idempotent."""
    from app.services.processing import is_deadlock

    for remaining in range(DEADLOCK_RETRIES, -1, -1):
        try:
            return await _finish_closure(db, uid, user_id, purge_public=purge_public, delete_identity=delete_identity)
        except DBAPIError as exc:
            if not (remaining and is_deadlock(exc)):
                raise
            await db.rollback()
            log.warning("account.closure_deadlock_retry", extra={"user_id": str(user_id)})
    raise AssertionError("unreachable")


async def _finish_closure(
    db: AsyncSession, uid: str, user_id: Any, *, purge_public: bool, delete_identity: bool
) -> ClosureResult:
    # 2. Sign-in identity.
    identity_deleted = await identity.delete_firebase_account(uid) if delete_identity else False
    request = await db.get(ClosedAccount, uid)
    if request is not None and request.pending_keys and await db.get(User, user_id) is None:
        # A resumed closure whose data is already deleted: only stored files remain.
        return await _finish_files(db, uid, list(request.pending_keys), papers=0, identity_deleted=identity_deleted)
    # 3. Data, with durable storage-deletion records in the same transaction. Lock the account row first: an
    # upload that is attaching a file holds a share lock on it until it commits, so every committed file is seen.
    await db.execute(select(User.id).where(User.id == user_id).with_for_update())
    private = list((await db.execute(select(Paper).where(Paper.owner_id == user_id))).scalars())
    public: list[Paper] = []
    if purge_public:
        others_saved = exists().where(LibraryItem.paper_id == Paper.id, LibraryItem.user_id != user_id)
        public = list(
            (
                await db.execute(
                    select(Paper).where(
                        Paper.created_by_id == user_id, Paper.visibility == PaperVisibility.PUBLIC, ~others_saved
                    )
                )
            ).scalars()
        )
    paths = [p.storage_path for p in [*private, *public] if p.storage_path]
    await schedule_deletion(db, *paths)
    if public:
        await db.execute(delete(Paper).where(Paper.id.in_([p.id for p in public])))
    await db.execute(delete(User).where(User.id == user_id))  # cascades; consent records keep user_id NULL
    # The closure stays open (with the files it still has to remove) until the stored objects are really gone.
    await db.execute(
        update(ClosedAccount).where(ClosedAccount.firebase_uid == uid).values(pending_keys=paths, last_error=None)
    )
    await db.commit()
    return await _finish_files(db, uid, paths, papers=len(private) + len(public), identity_deleted=identity_deleted)


async def _finish_files(
    db: AsyncSession, uid: str, keys: list[str], *, papers: int, identity_deleted: bool
) -> ClosureResult:
    """4. Delete the account's stored files; complete the closure only when none remain queued."""
    removed = await process_deletions(db, limit=len(keys) or 1, keys=keys) if keys else 0
    remaining = (
        list((await db.execute(select(StorageDeletion.key).where(StorageDeletion.key.in_(keys)))).scalars())
        if keys
        else []
    )
    request = await db.get(ClosedAccount, uid)
    if request is not None:
        request.pending_keys = remaining
        if remaining:
            request.attempts += 1
            request.last_error = f"{len(remaining)} stored file(s) still to delete"
            request.not_before = _now() + min(timedelta(minutes=2**request.attempts), MAX_RESUME_BACKOFF)
        else:
            request.completed_at, request.last_error, request.not_before = _now(), None, None
    await db.commit()
    return ClosureResult(
        papers_deleted=papers, files_deleted=removed, identity_deleted=identity_deleted, pending=bool(remaining)
    )


async def resume_closures(db: AsyncSession, limit: int = 20) -> int:
    """Finish closure requests that did not complete (identity provider outage, lost connection, ...).
    Each request is claimed with a lease, so concurrent maintenance runs never process the same one."""
    now = _now()
    due = (
        select(ClosedAccount.firebase_uid)
        .where(ClosedAccount.completed_at.is_(None), ClosedAccount.not_before <= now)
        .order_by(ClosedAccount.not_before)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    claimed = list(
        (
            await db.execute(
                update(ClosedAccount)
                .where(ClosedAccount.firebase_uid.in_(due.scalar_subquery()))
                .values(not_before=now + RESUME_AFTER)
                .returning(
                    ClosedAccount.firebase_uid,
                    ClosedAccount.user_id,
                    ClosedAccount.purge_public,
                    ClosedAccount.delete_identity,
                )
            )
        ).all()
    )
    await db.commit()
    completed = 0
    for uid, user_id, purge_public, delete_identity in claimed:
        try:
            result = await _finish_closure(db, uid, user_id, purge_public=purge_public, delete_identity=delete_identity)
            completed += 0 if result.pending else 1
        except Exception as exc:
            await db.rollback()
            await _record_closure_failure(db, uid, exc)
            log.warning("account.closure_resume_failed", extra={"firebase_uid_suffix": uid[-4:]}, exc_info=True)
    return completed


# At most two archives are built at once per instance, so exports cannot crowd out ordinary requests.
EXPORT_SLOTS = asyncio.Semaphore(2)


async def export_account(db: AsyncSession, user: User) -> tempfile.SpooledTemporaryFile[bytes]:
    async with EXPORT_SLOTS:
        return await _build_export(db, user)


async def _build_export(db: AsyncSession, user: User) -> tempfile.SpooledTemporaryFile[bytes]:
    """A ZIP of everything the person created, all with stable IDs: profile, consents, library (BibTeX, CSL-JSON,
    notes and tags), collections and their papers, documents (structured JSON, Word, revision history and the
    citation records their content refers to), research conversations and every PDF they uploaded (whether or not
    it is still in the library). `manifest.json` lists every file and any that could not be read.

    Only papers the person may CURRENTLY see are included: a stale library link, collection entry or citation never
    discloses another person's private paper."""
    from app.services.documents import render_citations
    from app.services.export import to_docx

    buffer: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024)
    storage = get_storage()
    visible = visible_papers_clause(user)
    files: list[str] = []
    missing: list[dict[str, str]] = []
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:

        def write(name: str, data: bytes | str) -> None:
            archive.writestr(name, data)
            files.append(name)

        def write_json(name: str, value: Any) -> None:
            write(name, json.dumps(value, ensure_ascii=False, indent=2, default=str))

        write_json(
            "profile.json",
            {
                "id": user.id,
                "email": user.email,
                "name": user.name,
                "created_at": user.created_at,
                "role": user.role.value,
                "accepted_policy_version": user.accepted_policy_version,
                "preferences": user.preferences,
                # Details PaperAid keeps out of every AI request (title-page name, registration number, supervisor).
                "private_details": list(
                    (
                        await db.execute(
                            select(PrivateDetail.detail)
                            .where(PrivateDetail.user_id == user.id)
                            .order_by(PrivateDetail.created_at)
                        )
                    ).scalars()
                ),
            },
        )
        consents = (
            await db.execute(
                select(ConsentRecord).where(ConsentRecord.user_id == user.id).order_by(ConsentRecord.created_at)
            )
        ).scalars()
        write_json(
            "consents.json",
            [
                {"document": c.document, "version": c.version, "granted": c.granted, "at": c.created_at}
                for c in consents
            ],
        )
        items = list(
            (
                await db.execute(
                    select(LibraryItem)
                    .join(Paper, Paper.id == LibraryItem.paper_id)
                    .where(LibraryItem.user_id == user.id, visible)
                    .order_by(LibraryItem.created_at)
                    .options(
                        selectinload(LibraryItem.paper).selectinload(Paper.authors).selectinload(PaperAuthor.author)
                    )
                )
            ).scalars()
        )
        csl = [to_csl_json(i.paper) for i in items]
        write("library/library.bib", to_bibtex(csl))
        write_json("library/library.csl.json", csl)
        write_json(
            "library/items.json",
            [
                {
                    "paper_id": i.paper_id,
                    "title": i.paper.title,
                    "notes": i.notes,
                    "tags": i.tags,
                    "added_at": i.created_at,
                    "user_supplied": i.paper.metadata_source == "user",
                }
                for i in items
            ],
        )
        collections = list(
            (
                await db.execute(
                    select(Collection).where(Collection.user_id == user.id).order_by(Collection.created_at)
                )
            ).scalars()
        )
        members: dict[Any, list[Any]] = {}
        if collections:
            rows = await db.execute(
                select(CollectionPaper.collection_id, CollectionPaper.paper_id)
                .join(Paper, Paper.id == CollectionPaper.paper_id)
                .where(CollectionPaper.collection_id.in_([c.id for c in collections]), visible)
                .order_by(CollectionPaper.added_at)
            )
            for collection_id, paper_id in rows:
                members.setdefault(collection_id, []).append(paper_id)
        write_json(
            "library/collections.json",
            [
                {
                    "id": c.id,
                    "name": c.name,
                    "description": c.description,
                    "color": c.color,
                    "created_at": c.created_at,
                    "paper_ids": members.get(c.id, []),
                }
                for c in collections
            ],
        )
        # Every PDF this person uploaded, in the library or not.
        owned = (
            await db.execute(
                select(Paper.id, Paper.title, Paper.storage_path)
                .where(Paper.owner_id == user.id, Paper.storage_path.is_not(None))
                .order_by(Paper.created_at)
            )
        ).all()
        await db.commit()  # release the database connection while files are read from storage
        for paper_id, title, storage_path in owned:
            name = f"uploads/{paper_id}.pdf"
            try:
                write(name, await storage.get(storage_path or ""))
            except Exception:  # a missing object must not block the rest of the export
                missing.append({"file": name, "title": title, "reason": "could not be read from storage"})
        documents = list(
            (
                await db.execute(select(Document).where(Document.user_id == user.id).order_by(Document.created_at))
            ).scalars()
        )
        for doc in documents:
            citations = (
                await db.execute(
                    select(DocumentCitation, Paper.title)
                    .join(Paper, Paper.id == DocumentCitation.paper_id)
                    .where(DocumentCitation.document_id == doc.id, visible)
                    .order_by(DocumentCitation.created_at)
                )
            ).all()
            # Papers attached to the document (its source list), cited or not (re-audit S12).
            attached = (
                await db.execute(
                    select(DocumentSource.paper_id, Paper.title)
                    .join(Paper, Paper.id == DocumentSource.paper_id)
                    .where(DocumentSource.document_id == doc.id, visible)
                    .order_by(DocumentSource.added_at)
                )
            ).all()
            write_json(
                f"documents/{doc.id}.json",
                {
                    "id": doc.id,
                    "title": doc.title,
                    "type": doc.doc_type.value,
                    "citation_style": doc.csl_style,
                    "version": doc.version,
                    "created_at": doc.created_at,
                    "updated_at": doc.updated_at,
                    "content": doc.content,
                    # The content's citation nodes refer to these ids.
                    "citations": [
                        {
                            "id": c.id,
                            "paper_id": c.paper_id,
                            "paper_title": title,
                            "locator": c.locator,
                            "label": c.label,
                            "prefix": c.prefix,
                            "suffix": c.suffix,
                        }
                        for c, title in citations
                    ],
                    "sources": [{"paper_id": paper_id, "paper_title": title} for paper_id, title in attached],
                },
            )
            revisions = (
                await db.execute(
                    select(DocumentRevision)
                    .where(DocumentRevision.document_id == doc.id)
                    .order_by(DocumentRevision.version, DocumentRevision.created_at)
                )
            ).scalars()
            write_json(
                f"documents/{doc.id}.history.json",
                [
                    {
                        "id": r.id,
                        "version": r.version,
                        "title": r.title,
                        "reason": r.reason,
                        "citation_style": r.csl_style,
                        "created_at": r.created_at,
                        "content": r.content,
                    }
                    for r in revisions
                ],
            )
            # End the archive's transaction first, so this export never holds two connections at once (two exports
            # on a small pool could otherwise each hold one and wait forever for a second). Values stay loaded.
            await db.commit()
            try:
                # A short-lived session per document: a failed statement here cannot abort the archive's own
                # transaction, and the connection is released before the Word file is built.
                async with get_sessionmaker()() as render_db:
                    rendered = await render_citations(render_db, doc, user, output="text")
                write(f"documents/{doc.id}.docx", await asyncio.to_thread(to_docx, doc.title, doc.content, rendered))
            except Exception:  # one document that cannot be rendered must not lose the whole archive
                log.warning("account.export_render_failed", extra={"document_id": str(doc.id)}, exc_info=True)
                missing.append(
                    {
                        "file": f"documents/{doc.id}.docx",
                        "title": doc.title,
                        "reason": "the Word version could not be produced; the JSON copy is included",
                    }
                )
        conversations = list(
            (
                await db.execute(
                    select(Conversation).where(Conversation.user_id == user.id).order_by(Conversation.created_at)
                )
            ).scalars()
        )
        for convo in conversations:
            messages = (
                await db.execute(
                    select(Message)
                    .where(Message.conversation_id == convo.id)
                    .order_by(Message.turn_index, Message.created_at)
                )
            ).scalars()
            write_json(
                f"research/{convo.id}.json",
                {
                    "id": convo.id,
                    "title": convo.title,
                    "messages": [
                        {"role": m.role.value, "content": m.content, "citations": m.citations, "at": m.created_at}
                        for m in messages
                    ],
                },
            )
        runs = list(
            (
                await db.execute(
                    select(DeepResearchRun)
                    .where(DeepResearchRun.user_id == user.id)
                    .order_by(DeepResearchRun.created_at)
                )
            ).scalars()
        )
        for run in runs:
            # The same fields the report page shows (DeepResearchOut), so nothing a reader saw is lost after the
            # account closes (audit F15); "searches" and "at" stay as stable aliases from the first export format.
            report = DeepResearchOut.model_validate(run).model_dump(mode="json")
            write_json(
                f"research/deep/{run.id}.json",
                {**report, "searches": report["queries"], "at": report["created_at"]},
            )
        # Research proposals the generator wrote: what the person told PaperAid, the plan, the evidence it could
        # cite and every generation step (the chapters themselves are in documents/).
        projects = list(
            (
                await db.execute(
                    select(ResearchProject)
                    .where(ResearchProject.user_id == user.id)
                    .order_by(ResearchProject.created_at)
                )
            ).scalars()
        )
        for project in projects:
            evidence = (
                await db.execute(select(GenerationEvidence).where(GenerationEvidence.project_id == project.id))
            ).scalars()
            steps = (
                await db.execute(
                    select(GenerationJob)
                    .where(GenerationJob.project_id == project.id)
                    .order_by(GenerationJob.created_at)
                )
            ).scalars()
            write_json(
                f"proposals/{project.id}.json",
                {
                    "id": project.id,
                    "title": project.title,
                    "level": project.level,
                    "guide": project.rulebook_id,
                    "inputs": project.inputs,
                    "title_page": project.title_page,
                    "plan": project.plan,
                    "plan_status": project.plan_status,
                    "plan_version": project.plan_version,
                    "plan_review": project.plan_review,
                    # Per chapter: its document (in documents/) and each section's text and decision stamps.
                    "chapters": project.sections,
                    "evidence": [
                        {
                            "id": e.id,
                            "paper_id": e.paper_id,
                            "chapter": e.chapter,
                            "identity": e.identity,
                            "statement": e.statement,
                            "passage": e.passage,
                            "source": e.source,
                        }
                        for e in evidence
                    ],
                    "steps": [
                        {
                            "id": j.id,
                            "kind": j.kind,
                            "chapter": j.chapter,
                            "request": j.request,
                            "status": j.status,
                            "error": j.error,
                            "warnings": j.warnings,
                            "usage": j.usage,
                            "result": j.result,
                            "at": j.created_at,
                            "finished_at": j.finished_at,
                        }
                        for j in steps
                    ],
                    "created_at": project.created_at,
                },
            )
        chats = list(
            (
                await db.execute(
                    select(AssistantConversation)
                    .where(AssistantConversation.user_id == user.id)
                    .order_by(AssistantConversation.created_at)
                )
            ).scalars()
        )
        for chat in chats:
            said = (
                await db.execute(
                    select(AssistantMessage)
                    .where(AssistantMessage.conversation_id == chat.id)
                    .order_by(AssistantMessage.created_at)
                )
            ).scalars()
            write_json(
                f"assistant/{chat.id}.json",
                {
                    "id": chat.id,
                    "title": chat.title,
                    "messages": [
                        {
                            "id": m.id,
                            "role": m.role,
                            "content": m.content,
                            "citations": m.citations,
                            "model": m.model,
                            "client_id": m.client_id,
                            "reply_to": m.reply_to,  # an answer: the question it answers
                            "at": m.created_at,
                        }
                        for m in said
                    ],
                },
            )
        write("README.txt", README)
        archive.writestr(
            "manifest.json",
            json.dumps({"files": [*files, "manifest.json"], "missing": missing}, ensure_ascii=False, indent=2),
        )
    buffer.seek(0)
    return buffer


README = (
    "Your PaperAid Pro data export.\n\n"
    "library/: your references (BibTeX for Zotero, Mendeley, EndNote; CSL-JSON), notes, tags and collections\n"
    "documents/: each document as Word and as structured JSON with its citation records, plus its version history "
    "(*.history.json)\n"
    "research/: your research conversations; research/deep/: your Deep research reports and the sources found\n"
    "proposals/: research proposals PaperAid generated for you: your details, the plan, each chapter's sections, the\n"
    "  evidence and each step with what it used and produced (the chapters are in documents/)\n"
    "assistant/: your conversations with the AI assistant\n"
    "uploads/: every PDF you uploaded\n"
    "consents.json: what you agreed to and when\n"
    "manifest.json: every file in this archive and any that could not be included\n"
)
