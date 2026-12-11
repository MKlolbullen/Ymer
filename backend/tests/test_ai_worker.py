# ruff: noqa: F811  (the live and owner fixtures are imported from test_factory_scaling)
"""The ai-worker beside page saves and other workers, on separate database connections
as in production (most AI tests share one rolled-back connection, where nothing waits)."""

import threading

import pytest
from sqlalchemy import func, select, text

from tests.test_factory_scaling import live, owner  # noqa: F401 (fixtures)
from ymer.ai.fake import HashEmbedder
from ymer.ai.indexing import mark_dirty, process_queue
from ymer.db import SessionLocal
from ymer.models import AiChunk, AiIndexJob, Page, PageType

pytestmark = pytest.mark.db


def _queued_page(owner, title: str):
    with SessionLocal() as session:
        page = Page(workspace_id=owner.ws_id, type=PageType.DOCUMENT, title=title)
        session.add(page)
        session.flush()
        mark_dirty(session, [page.id])
        session.commit()
        return page.id


class _Held(HashEmbedder):
    """An embedder that waits, mid-call, until the test lets it go."""

    def __init__(self):
        super().__init__("hash-256")
        self.started, self.release = threading.Event(), threading.Event()
        self.texts: list[str] = []

    def embed(self, texts):
        self.texts.extend(texts)
        self.started.set()
        assert self.release.wait(30)
        return super().embed(texts)


def _work(live, embedder, out: list):
    def run():
        with live.app_context(), SessionLocal() as session:
            out.append(process_queue(session, embedder))

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def test_a_page_save_never_waits_for_the_worker_and_its_edit_is_not_lost(live, owner):
    page_id = _queued_page(owner, "First title")
    slow, done = _Held(), []
    worker = _work(live, slow, done)
    try:
        assert slow.started.wait(30)
        # A save while the worker is at the embedder: it must not wait for the answer.
        with live.app_context(), SessionLocal() as session:
            session.execute(text("SET LOCAL lock_timeout = '3s'"))
            session.get(Page, page_id).title = "Second title"
            mark_dirty(session, [page_id])
            session.commit()
    finally:
        slow.release.set()
        worker.join(30)
    # What the worker embedded was the old text, so the page stays queued for the new.
    assert done == [0]
    with live.app_context(), SessionLocal() as session:
        assert session.get(AiIndexJob, page_id) is not None
        assert process_queue(session, HashEmbedder("hash-256")) == 1
        assert session.get(AiIndexJob, page_id) is None
        chunks = session.scalars(select(AiChunk.content).where(AiChunk.page_id == page_id)).all()
    assert chunks == ["Second title (document)"]


def test_two_workers_share_the_queue_and_embed_each_page_once(live, owner):
    pages = [_queued_page(owner, f"Shared {n}") for n in range(2)]
    first, second, done = _Held(), _Held(), []
    workers = [_work(live, first, done), _work(live, second, done)]
    try:
        # Both are at the embedder at once: each with a page of its own.
        assert first.started.wait(30) and second.started.wait(30)
    finally:
        first.release.set()
        second.release.set()
        for worker in workers:
            worker.join(30)
    assert sorted(first.texts + second.texts) == ["Shared 0 (document)", "Shared 1 (document)"]
    assert sorted(done) == [1, 1]
    with live.app_context(), SessionLocal() as session:
        assert session.scalar(select(func.count()).where(AiIndexJob.page_id.in_(pages))) == 0
        assert session.scalar(select(func.count()).where(AiChunk.page_id.in_(pages))) == 2


def test_a_worker_that_dies_at_the_embedder_leaves_the_page_for_the_next(live, owner):
    class Dies(HashEmbedder):
        def embed(self, texts):
            raise RuntimeError("killed")

    page_id = _queued_page(owner, "Survivor")
    with live.app_context(), SessionLocal() as session, pytest.raises(RuntimeError):
        process_queue(session, Dies("hash-256"))
    with live.app_context(), SessionLocal() as session:
        assert session.get(AiIndexJob, page_id).attempts == 0
        assert process_queue(session, HashEmbedder("hash-256")) == 1
        assert session.scalar(select(func.count()).where(AiChunk.page_id == page_id)) == 1
