from __future__ import annotations

import math
import uuid

import pytest
from sqlalchemy.orm import Session

from app.db.db import engine
from app.embeddings.provider import EmbeddingProviderError, EmbeddingTask
from app.models import Chunk, RetrievedChunk, Scan
from app.services.chunk_services import retrieve_chunks
from tests.conftest import create_scan

DIMENSIONS = 768
MODEL = "fake/embedding-model"


def _vector(x: float, y: float) -> list[float]:
    """A 768-dim vector whose only non-zero values are the first two, so cosine scores are easy to predict."""
    return [x, y] + [0.0] * (DIMENSIONS - 2)


QUERY_VECTOR = _vector(1.0, 0.0)


class FakeQueryProvider:
    """In-memory ``EmbeddingProvider`` that returns a fixed query vector and records every call."""

    def __init__(self, vector: list[float] = QUERY_VECTOR, fail: bool = False) -> None:
        self._vector = vector
        self._fail = fail
        self.calls: list[tuple[list[str], EmbeddingTask]] = []

    @property
    def model_name(self) -> str:
        return MODEL

    @property
    def dimensions(self) -> int:
        return DIMENSIONS

    @property
    def max_batch_size(self) -> int:
        return 50

    def embed(self, texts: list[str], task: EmbeddingTask) -> list[list[float]]:
        self.calls.append((texts, task))
        if self._fail:
            raise EmbeddingProviderError("provider exploded")
        return [self._vector for _ in texts]

    def close(self) -> None:
        pass


def _add_chunk(
    scan_id: uuid.UUID,
    index: int,
    embedding: list[float] | None,
    model: str | None = MODEL,
) -> None:
    with Session(engine) as session:
        scan = session.get(Scan, scan_id)
        assert scan is not None
        content = f"chunk {index}"
        session.add(
            Chunk(
                scan_id=scan.id,
                user_id=scan.user_id,
                source_path="Dockerfile",
                chunk_index=index,
                content=content,
                token_count=Chunk.compute_token_count(content),
                embedding=embedding,
                embedding_model=model if embedding is not None else None,
            )
        )
        session.commit()


def _owner(scan_id: uuid.UUID) -> uuid.UUID:
    with Session(engine) as session:
        scan = session.get(Scan, scan_id)
        assert scan is not None
        return scan.user_id


def _retrieve(
    scan_id: uuid.UUID, user_id: uuid.UUID, neighbors: int, provider: FakeQueryProvider | None = None
) -> list[RetrievedChunk]:
    with Session(engine) as session:
        return retrieve_chunks(
            session,
            provider or FakeQueryProvider(),
            scan_id=scan_id,
            user_id=user_id,
            query="Is the container running as root?",
            neighbors=neighbors,
        )


def test_retrieve_chunks_ranks_by_similarity_with_scores() -> None:
    scan_id = create_scan()
    _add_chunk(scan_id, 0, _vector(0.0, 1.0))  # orthogonal: score 0
    _add_chunk(scan_id, 1, _vector(1.0, 0.0))  # same direction: score 1
    _add_chunk(scan_id, 2, _vector(1.0, 1.0))  # 45 degrees: score ~0.707

    results = _retrieve(scan_id, _owner(scan_id), neighbors=3)

    assert [result.content for result in results] == ["chunk 1", "chunk 2", "chunk 0"]
    assert [result.score for result in results] == pytest.approx([1.0, 1 / math.sqrt(2), 0.0], abs=1e-6)
    assert results[0].source_path == "Dockerfile"
    assert results[0].chunk_index == 1


def test_retrieve_chunks_returns_at_most_neighbors_results() -> None:
    scan_id = create_scan()
    for index in range(5):
        _add_chunk(scan_id, index, _vector(1.0, float(index)))

    results = _retrieve(scan_id, _owner(scan_id), neighbors=2)

    assert [result.content for result in results] == ["chunk 0", "chunk 1"]


def test_retrieve_chunks_embeds_the_query_once_as_a_query() -> None:
    scan_id = create_scan()
    _add_chunk(scan_id, 0, _vector(1.0, 0.0))
    provider = FakeQueryProvider()

    _retrieve(scan_id, _owner(scan_id), neighbors=1, provider=provider)

    assert provider.calls == [(["Is the container running as root?"], EmbeddingTask.QUERY)]


def test_retrieve_chunks_skips_chunks_without_an_embedding() -> None:
    scan_id = create_scan()
    _add_chunk(scan_id, 0, None)
    _add_chunk(scan_id, 1, _vector(0.0, 1.0))

    results = _retrieve(scan_id, _owner(scan_id), neighbors=5)

    assert [result.content for result in results] == ["chunk 1"]


def test_retrieve_chunks_skips_chunks_embedded_by_another_model() -> None:
    scan_id = create_scan()
    _add_chunk(scan_id, 0, _vector(1.0, 0.0), model="other/model")
    _add_chunk(scan_id, 1, _vector(0.0, 1.0))

    results = _retrieve(scan_id, _owner(scan_id), neighbors=5)

    assert [result.content for result in results] == ["chunk 1"]


def test_retrieve_chunks_returns_empty_when_no_chunk_is_embedded() -> None:
    scan_id = create_scan()
    _add_chunk(scan_id, 0, None)

    assert _retrieve(scan_id, _owner(scan_id), neighbors=5) == []


def test_retrieve_chunks_never_returns_another_users_chunks() -> None:
    scan_id = create_scan()
    _add_chunk(scan_id, 0, _vector(1.0, 0.0))

    assert _retrieve(scan_id, uuid.uuid4(), neighbors=5) == []


def test_retrieve_chunks_only_searches_the_requested_scan() -> None:
    scan_id = create_scan()
    other_scan_id = create_scan()
    _add_chunk(scan_id, 0, _vector(0.0, 1.0))
    _add_chunk(other_scan_id, 0, _vector(1.0, 0.0))

    results = _retrieve(scan_id, _owner(scan_id), neighbors=5)

    assert len(results) == 1
    assert results[0].score == pytest.approx(0.0, abs=1e-6)


def test_retrieve_chunks_propagates_provider_errors() -> None:
    scan_id = create_scan()
    _add_chunk(scan_id, 0, _vector(1.0, 0.0))

    with pytest.raises(EmbeddingProviderError):
        _retrieve(scan_id, _owner(scan_id), neighbors=1, provider=FakeQueryProvider(fail=True))


@pytest.mark.parametrize("neighbors", [0, -1])
def test_retrieve_chunks_rejects_neighbors_below_one(neighbors: int) -> None:
    provider = FakeQueryProvider()

    with pytest.raises(ValueError, match="neighbors"):
        _retrieve(uuid.uuid4(), uuid.uuid4(), neighbors=neighbors, provider=provider)
    assert provider.calls == []


def test_retrieve_chunks_rejects_a_blank_query() -> None:
    provider = FakeQueryProvider()

    with Session(engine) as session, pytest.raises(ValueError, match="query"):
        retrieve_chunks(session, provider, scan_id=uuid.uuid4(), user_id=uuid.uuid4(), query="   ", neighbors=1)
    assert provider.calls == []
