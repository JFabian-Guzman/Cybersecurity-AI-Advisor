from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

import app.jobs.indexing as indexing
from app.db.db import engine
from app.embeddings.budget import EmbeddingBudget
from app.embeddings.provider import EmbeddingConfigError, EmbeddingProviderError, EmbeddingTask
from app.models import Chunk, Scan
from tests.conftest import create_scan

DIMENSIONS = 768
MODEL = "fake/embedding-model"


class FakeProvider:
    """In-memory ``EmbeddingProvider``: deterministic vectors, records every call."""

    def __init__(
        self,
        batch_size: int = 2,
        fail_on_call: int | None = None,
        on_call: Callable[[int], None] | None = None,
    ) -> None:
        self._batch_size = batch_size
        self._fail_on_call = fail_on_call
        self._on_call = on_call
        self.calls: list[tuple[list[str], EmbeddingTask]] = []
        self.closed = False

    @property
    def model_name(self) -> str:
        return MODEL

    @property
    def dimensions(self) -> int:
        return DIMENSIONS

    @property
    def max_batch_size(self) -> int:
        return self._batch_size

    def embed(self, texts: list[str], task: EmbeddingTask) -> list[list[float]]:
        self.calls.append((texts, task))
        call_number = len(self.calls)
        if self._on_call is not None:
            self._on_call(call_number)
        if call_number == self._fail_on_call:
            raise EmbeddingProviderError("provider exploded")
        return [[float(call_number)] * DIMENSIONS for _ in texts]

    def close(self) -> None:
        self.closed = True


def _use_provider(
    monkeypatch: pytest.MonkeyPatch,
    provider: FakeProvider,
    budget: EmbeddingBudget | None = None,
) -> None:
    monkeypatch.setattr(indexing, "get_embedding_provider", lambda: provider)
    monkeypatch.setattr(
        indexing, "new_scan_budget", lambda: budget or EmbeddingBudget(max_requests=100, max_tokens=1_000_000)
    )


def _add_chunks(scan_id: uuid.UUID, count: int, embedded: int = 0) -> list[uuid.UUID]:
    """Insert *count* chunks for the scan; the first *embedded* already carry a vector."""
    with Session(engine) as session:
        scan = session.get(Scan, scan_id)
        assert scan is not None
        chunks = []
        for index in range(count):
            content = f"chunk {index}"
            chunk = Chunk(
                scan_id=scan.id,
                user_id=scan.user_id,
                source_path="Dockerfile",
                chunk_index=index,
                content=content,
                token_count=Chunk.compute_token_count(content),
            )
            if index < embedded:
                chunk.embedding = [0.5] * DIMENSIONS
                chunk.embedding_model = "earlier/model"
            chunks.append(chunk)
        session.add_all(chunks)
        session.commit()
        return [chunk.id for chunk in chunks]


def _chunk_state(scan_id: uuid.UUID) -> list[tuple[int, str | None, bool]]:
    """``(chunk_index, embedding_model, has_embedding)`` for each of the scan's chunks, in order."""
    with Session(engine) as session:
        rows = session.execute(
            select(Chunk.chunk_index, Chunk.embedding_model, Chunk.embedding.is_not(None))
            .where(Chunk.scan_id == scan_id)
            .order_by(Chunk.chunk_index)
        )
        return [(row[0], row[1], row[2]) for row in rows]


def _scan_status(scan_id: uuid.UUID) -> str:
    with Session(engine) as session:
        scan = session.get(Scan, scan_id)
        assert scan is not None
        return scan.status


def test_embed_scan_embeds_every_chunk_in_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    scan_id = create_scan()
    _add_chunks(scan_id, 5)
    provider = FakeProvider(batch_size=2)
    _use_provider(monkeypatch, provider)

    indexing.embed_scan(scan_id)

    assert [len(texts) for texts, _ in provider.calls] == [2, 2, 1]
    assert all(task == EmbeddingTask.DOCUMENT for _, task in provider.calls)
    assert provider.calls[0][0] == ["chunk 0", "chunk 1"]
    assert _chunk_state(scan_id) == [(index, MODEL, True) for index in range(5)]
    assert provider.closed


def test_embed_scan_skips_chunks_that_already_have_an_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    scan_id = create_scan()
    _add_chunks(scan_id, 3, embedded=2)
    provider = FakeProvider(batch_size=2)
    _use_provider(monkeypatch, provider)

    indexing.embed_scan(scan_id)

    assert [texts for texts, _ in provider.calls] == [["chunk 2"]]
    assert _chunk_state(scan_id) == [(0, "earlier/model", True), (1, "earlier/model", True), (2, MODEL, True)]


def test_embed_scan_keeps_earlier_batches_when_the_budget_runs_out(monkeypatch: pytest.MonkeyPatch) -> None:
    scan_id = create_scan()
    _add_chunks(scan_id, 5)
    provider = FakeProvider(batch_size=2)
    _use_provider(monkeypatch, provider, EmbeddingBudget(max_requests=1, max_tokens=1_000_000))

    indexing.embed_scan(scan_id)

    assert len(provider.calls) == 1
    assert [has for _, _, has in _chunk_state(scan_id)] == [True, True, False, False, False]
    assert provider.closed


def test_embed_scan_keeps_earlier_batches_when_the_provider_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    scan_id = create_scan()
    _add_chunks(scan_id, 5)
    provider = FakeProvider(batch_size=2, fail_on_call=2)
    _use_provider(monkeypatch, provider)

    indexing.embed_scan(scan_id)

    assert [has for _, _, has in _chunk_state(scan_id)] == [True, True, False, False, False]
    assert provider.closed


def test_embed_scan_ignores_chunks_deleted_while_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """A re-scan or repository disconnect can delete chunks mid-job; that is not an error."""
    scan_id = create_scan()
    chunk_ids = _add_chunks(scan_id, 4)

    def delete_last_chunk(call_number: int) -> None:
        if call_number == 1:
            with Session(engine) as session:
                session.execute(delete(Chunk).where(Chunk.id == chunk_ids[-1]))
                session.commit()

    provider = FakeProvider(batch_size=2, on_call=delete_last_chunk)
    _use_provider(monkeypatch, provider)

    indexing.embed_scan(scan_id)

    assert len(provider.calls) == 2
    assert _chunk_state(scan_id) == [(0, MODEL, True), (1, MODEL, True), (2, MODEL, True)]


def test_embed_scan_does_nothing_without_provider_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    scan_id = create_scan()
    _add_chunks(scan_id, 2)

    def missing_key() -> FakeProvider:
        raise EmbeddingConfigError("GEMINI_API_KEY is not set")

    monkeypatch.setattr(indexing, "get_embedding_provider", missing_key)

    indexing.embed_scan(scan_id)

    assert [has for _, _, has in _chunk_state(scan_id)] == [False, False]


def test_embed_scan_ignores_an_unknown_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = FakeProvider()
    _use_provider(monkeypatch, provider)

    indexing.embed_scan(uuid.uuid4())

    assert provider.calls == []


def test_embed_scan_never_changes_the_scan_status(monkeypatch: pytest.MonkeyPatch) -> None:
    scan_id = create_scan()
    _add_chunks(scan_id, 3)
    status_before = _scan_status(scan_id)
    _use_provider(monkeypatch, FakeProvider(batch_size=2, fail_on_call=1))

    indexing.embed_scan(scan_id)

    assert _scan_status(scan_id) == status_before
