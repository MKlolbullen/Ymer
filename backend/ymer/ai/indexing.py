"""Keeping embeddings in step with the workspace.

When a page changes (a collab save, a rename, a database row edit) it is marked in
``ai_index_queue``. The worker (``flask --app wsgi ai-worker``) takes marked pages,
splits them into chunks, embeds the chunks that changed, and replaces the page's rows
in ``ai_chunks``. Chunks whose text did not change keep their embedding, so an edit to
one paragraph re-embeds one chunk, not the whole page.

With ``YMER_AI_INDEX_INLINE=true`` a marked page is indexed in the same request, which
is convenient in development with the fake embedder.

What is indexed: every page's title; documents, mind maps and drawings through their
outline (``ymer.content.outline``); each database row as one chunk under its database.
"""

import hashlib
import logging
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable

from flask import current_app, has_app_context
from sqlalchemy import delete, func, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ymer.ai.providers import AiError, Embedder
from ymer.content import outline
from ymer.models import (
    LIVE_PAGE_TYPES,
    AiChunk,
    AiIndexJob,
    DatabaseProperty,
    DatabaseRow,
    DocumentContent,
    Page,
    PageType,
    PropertyType,
)

log = logging.getLogger(__name__)

CHUNK_CHARS = 1000
EMBED_BATCH = 64
MAX_ATTEMPTS = 5


# --- chunking -------------------------------------------------------------------------


def split_text(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """Split text into pieces of about ``size`` characters on line and sentence ends."""
    units: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if len(line) <= size:
            units.append(line)
            continue
        units.extend(s for s in re.split(r"(?<=[.!?])\s+", line) if s)
    chunks: list[str] = []
    current: list[str] = []
    length = 0
    for unit in units:
        while len(unit) > size:  # a single very long sentence
            chunks.append(unit[:size])
            unit = unit[size:]
        if current and length + len(unit) + 1 > size:
            chunks.append("\n".join(current))
            # Carry the last line over so a fact split across the boundary keeps context.
            current = current[-1:] if len(current[-1]) < size // 4 else []
            length = sum(len(c) + 1 for c in current)
        current.append(unit)
        length += len(unit) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks


def row_text(props: list[DatabaseProperty], values: dict) -> str:
    """A row as "Property: value" lines, with select options by name."""
    lines = []
    for prop in props:
        value = values.get(str(prop.id))
        if value in (None, "", []):
            continue
        if prop.type in (PropertyType.SELECT, PropertyType.MULTI_SELECT):
            names = {o["id"]: o["name"] for o in prop.config.get("options", [])}
            ids = value if isinstance(value, list) else [value]
            value = ", ".join(names.get(i, "") for i in ids if names.get(i))
        elif prop.type is PropertyType.CHECKBOX:
            value = "yes" if value else "no"
        elif prop.type is PropertyType.PERSON:
            # Member ids say nothing useful; names of people who are not members do.
            value = ", ".join(p["name"] for p in value if isinstance(p, dict) and p.get("name"))
        elif prop.type is PropertyType.DATE_RANGE:
            value = " to ".join(v for v in (value.get("start"), value.get("end")) if v)
        elif prop.type is PropertyType.FILE:
            value = ", ".join(f.get("name") or "" for f in value)
        if value not in (None, ""):
            lines.append(f"{prop.name}: {value}")
    return "\n".join(lines)


def page_chunks(session: Session, page: Page) -> list[tuple[uuid.UUID | None, str]]:
    """(row id, text) for each chunk of a page. Each chunk names its page."""
    title = page.title or "Untitled"
    header = f"{title} ({page.type.value})"
    if page.type in LIVE_PAGE_TYPES:
        content = session.get(DocumentContent, page.id)
        text = outline(content.state if content else None, page.type)
        pieces = split_text(text)
        if not pieces:
            return [(None, header)]
        return [(None, f"{header}\n{piece}") for piece in pieces]
    if page.type is PageType.DATABASE:
        props = list(
            session.scalars(
                select(DatabaseProperty)
                .where(DatabaseProperty.database_id == page.id)
                .order_by(DatabaseProperty.position)
            )
        )
        chunks: list[tuple[uuid.UUID | None, str]] = [
            (None, f"{header}\nProperties: {', '.join(p.name for p in props)}")
        ]
        rows = session.scalars(
            select(DatabaseRow)
            .where(DatabaseRow.database_id == page.id)
            .order_by(DatabaseRow.position)
        )
        for row in rows:
            text = row_text(props, row.values)
            if text:
                chunks.append((row.id, f"Row in {title}\n{text}"[: CHUNK_CHARS * 2]))
        return chunks
    return [(None, header)]


# --- indexing -------------------------------------------------------------------------


def _hash(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\0{text}".encode()).hexdigest()


def _to_embed(session: Session, page: Page, model: str) -> dict[str, str]:
    """The chunks ``page`` should have and has no row for yet, as text by content hash.
    Reads only, so it locks nothing."""
    have = Counter(
        session.scalars(
            select(AiChunk.content_hash).where(AiChunk.page_id == page.id, AiChunk.model == model)
        )
    )
    want: Counter[str] = Counter()
    texts: dict[str, str] = {}
    for _, text in page_chunks(session, page):
        digest = _hash(model, text)
        want[digest] += 1
        texts[digest] = text
    return {digest: texts[digest] for digest in want if want[digest] > have[digest]}


def _embed(embedder: Embedder, texts: dict[str, str]) -> dict[str, list[float]]:
    """A vector for each text, by content hash. This is the slow part (the network)."""
    digests = list(texts)
    vectors: dict[str, list[float]] = {}
    for start in range(0, len(digests), EMBED_BATCH):
        batch = digests[start : start + EMBED_BATCH]
        embedded = embedder.embed([texts[digest] for digest in batch])
        vectors.update(zip(batch, embedded, strict=True))
    return vectors


def _write_chunks(
    session: Session, page: Page, model: str, vectors: dict[str, list[float]]
) -> tuple[int, bool]:
    """Replace ``page``'s rows with its chunks as they are now, taking new embeddings
    from ``vectors``. Returns how many rows were added, and whether the page is now up
    to date: it is not when a chunk has no vector, which happens when the page changed
    after the vectors were made. Such a chunk is left out until it is embedded."""
    # A page can hold the same chunk more than once (two database rows that read the
    # same), so the rows it has are counted per text, as ``_to_embed`` counts them.
    # Last first, so that ``pop`` hands them out in the order they had.
    existing: defaultdict[str, list[AiChunk]] = defaultdict(list)
    for chunk in session.scalars(
        select(AiChunk)
        .where(AiChunk.page_id == page.id, AiChunk.model == model)
        .order_by(AiChunk.position.desc())
    ):
        existing[chunk.content_hash].append(chunk)
    keep: set[uuid.UUID] = set()
    new: list[tuple[int, uuid.UUID | None, str, str]] = []
    complete = True
    for position, (row_id, text) in enumerate(page_chunks(session, page)):
        digest = _hash(model, text)
        if existing[digest]:
            chunk = existing[digest].pop()
            keep.add(chunk.id)
            chunk.position = position
            chunk.row_id = row_id  # the same text may now belong to another row
        elif digest in vectors:
            new.append((position, row_id, text, digest))
        else:
            complete = False
    session.execute(
        delete(AiChunk).where(
            AiChunk.page_id == page.id,
            ~AiChunk.id.in_(keep) if keep else true(),
        )
    )
    for position, row_id, text, digest in new:
        session.add(
            AiChunk(
                workspace_id=page.workspace_id,
                page_id=page.id,
                row_id=row_id,
                position=position,
                content=text,
                content_hash=digest,
                model=model,
                embedding=vectors[digest],
            )
        )
    return len(new), complete


def index_page(session: Session, page: Page, embedder: Embedder) -> int:
    """Bring ``page``'s chunks up to date. Returns how many were embedded. Caller commits."""
    vectors = _embed(embedder, _to_embed(session, page, embedder.model))
    return _write_chunks(session, page, embedder.model, vectors)[0]


# --- the queue ------------------------------------------------------------------------


def mark_dirty(session: Session, page_ids: Iterable[uuid.UUID]) -> None:
    """Queue pages for re-indexing (or index them now in inline mode). Caller commits."""
    ids = list(dict.fromkeys(page_ids))
    if not ids:
        return
    session.execute(
        insert(AiIndexJob)
        .values([{"page_id": pid} for pid in ids])
        .on_conflict_do_update(
            index_elements=[AiIndexJob.page_id],
            set_={"attempts": 0, "last_error": None, "enqueued_at": AiIndexJob.enqueued_at},
        )
    )
    if has_app_context():
        from ymer.ai import get_ai
        from ymer.app import settings_for

        ai = current_app.extensions.get("ymer_ai")
        if ai is not None and ai.embedder is not None and settings_for(current_app).ai_index_inline:
            session.flush()
            for pid in ids:
                _run_job(session, pid, get_ai().embedder)


def _run_job(session: Session, page_id: uuid.UUID, embedder: Embedder) -> bool:
    """Index one queued page inside a savepoint. True if it is done (or gone)."""
    page = session.get(Page, page_id)
    if page is None:
        return True
    try:
        with session.begin_nested():
            index_page(session, page, embedder)
            session.execute(delete(AiIndexJob).where(AiIndexJob.page_id == page_id))
        return True
    except AiError as exc:
        job = session.get(AiIndexJob, page_id)
        if job is not None:
            job.attempts += 1
            job.last_error = str(exc)[:1000]
        log.warning("Indexing page %s failed: %s", page_id, exc)
        return False


# The advisory lock a worker holds while it indexes a page: this number ("YMIX") with a
# number from the page's id. Two-number locks never meet the one-number locks used
# elsewhere; two pages that share a number only take turns.
CLAIM_SPACE = 0x59_4D_49_58


def _claim(session: Session, page_id: uuid.UUID) -> bool:
    key = int.from_bytes(page_id.bytes[:4], "big", signed=True)
    return bool(session.scalar(select(func.pg_try_advisory_xact_lock(CLAIM_SPACE, key))))


def _index_queued(session: Session, page_id: uuid.UUID, embedder: Embedder) -> bool:
    """Index one queued page, in a transaction of its own. True if its job is done.

    While the embedder is called (the network, possibly for minutes) the worker holds
    only an advisory lock, which nothing but another worker asks for. A page save marks
    the job's row, so it would wait for a lock on that row; the row is therefore locked
    only for the final write, which is quick. A worker that dies loses its claim with
    its connection and leaves the job as it was.
    """
    model = embedder.model
    if not _claim(session, page_id):
        return False  # another worker is on this page
    queued = select(AiIndexJob.page_id).where(AiIndexJob.page_id == page_id)
    if session.scalar(queued.where(AiIndexJob.attempts < MAX_ATTEMPTS)) is None:
        return False  # that worker finished it between our look at the queue and now
    page = session.get(Page, page_id)
    if page is None:
        return True
    try:
        vectors = _embed(embedder, _to_embed(session, page, model))
    except AiError as exc:
        session.execute(
            update(AiIndexJob)
            .where(AiIndexJob.page_id == page_id)
            .values(attempts=AiIndexJob.attempts + 1, last_error=str(exc)[:1000])
        )
        log.warning("Indexing page %s failed: %s", page_id, exc)
        return False
    # From here a save of this page waits for us (and we for one that is committing),
    # so what is read next is what the page holds when the job is taken off the queue.
    if session.scalar(queued.with_for_update()) is None:
        return True  # the page was deleted meanwhile, and its job with it
    session.expire_all()
    page = session.get(Page, page_id)
    if page is None:
        return True
    _, complete = _write_chunks(session, page, model, vectors)
    if complete:
        session.execute(delete(AiIndexJob).where(AiIndexJob.page_id == page_id))
    # Otherwise the page changed while it was being embedded. What is still right is
    # kept, and the job stays queued for the rest.
    return complete


def process_queue(session: Session, embedder: Embedder, limit: int = 20) -> int:
    """Index up to ``limit`` queued pages, oldest first. Returns how many were done.

    Each page is claimed, indexed and committed by itself, so several workers can share
    the queue and a page save never waits for the embedder (see ``_index_queued``).
    """
    ids = list(
        session.scalars(
            select(AiIndexJob.page_id)
            .where(AiIndexJob.attempts < MAX_ATTEMPTS)
            .order_by(AiIndexJob.enqueued_at)
            .limit(limit)
        )
    )
    session.commit()
    done = 0
    for page_id in ids:
        try:
            done += _index_queued(session, page_id, embedder)
            session.commit()
        except BaseException:
            session.rollback()  # gives up the claim; the job is as it was
            raise
    return done


def enqueue_workspace(session: Session, workspace_id: uuid.UUID | None = None) -> int:
    """Queue every page (of one workspace, or all). Returns the number queued."""
    query = select(Page.id)
    if workspace_id is not None:
        query = query.where(Page.workspace_id == workspace_id)
    ids = list(session.scalars(query))
    if ids:
        session.execute(
            insert(AiIndexJob).values([{"page_id": pid} for pid in ids]).on_conflict_do_nothing()
        )
    return len(ids)
