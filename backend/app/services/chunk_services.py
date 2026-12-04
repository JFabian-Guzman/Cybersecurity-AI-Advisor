from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.embeddings.provider import EmbeddingProvider, EmbeddingTask
from app.models.chunk import Chunk, RetrievedChunk
from app.models.scan import Scan

# ---------------------------------------------------------------------------
# Chunking configuration
# ---------------------------------------------------------------------------

CHUNK_SIZE: int = 1500
CHUNK_OVERLAP: int = 200
MAX_CHUNKS_PER_FILE: int = 50
MAX_CHUNKS_PER_SCAN: int = 2000


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def chunk_file_content(content: str, source_path: str, scan_id: uuid.UUID, user_id: uuid.UUID) -> list[Chunk]:
    """Split *content* into overlapping chunks and return unsaved ``Chunk`` objects.

    The caller is responsible for committing the session.  This function
    never touches the database — it only builds the ORM objects.
    """
    chunks: list[Chunk] = []
    step = CHUNK_SIZE - CHUNK_OVERLAP
    position = 0
    chunk_index = 0

    while position < len(content) and chunk_index < MAX_CHUNKS_PER_FILE:
        fragment = content[position : position + CHUNK_SIZE]
        chunks.append(
            Chunk(
                scan_id=scan_id,
                user_id=user_id,
                source_path=source_path,
                chunk_index=chunk_index,
                content=fragment,
                token_count=Chunk.compute_token_count(fragment),
            )
        )
        position += step
        chunk_index += 1

    return chunks


def chunk_scan_files(
    session: Session,
    scan_id: uuid.UUID,
    user_id: uuid.UUID,
    files: list[tuple[str, str]],
) -> int:
    """Chunk a list of *(source_path, content)* pairs and persist the results.

    Returns the total number of chunks persisted.
    Stops when MAX_CHUNKS_PER_SCAN is reached.
    """
    total = 0
    for source_path, content in files:
        if total >= MAX_CHUNKS_PER_SCAN:
            break
        remaining = MAX_CHUNKS_PER_SCAN - total
        file_chunks = chunk_file_content(content, source_path, scan_id, user_id)
        file_chunks = file_chunks[:remaining]
        for chunk in file_chunks:
            session.add(chunk)
        total += len(file_chunks)

    session.flush()
    return total


def delete_superseded_chunks(session: Session, scan: Scan) -> int:
    """Delete chunks from this repository's older scans; return how many were removed.

    Only scans created before *scan* count as superseded, so an older scan that finishes late
    never wipes a newer scan's chunks. The caller commits, so the delete lands atomically with
    the scan being marked ``succeeded`` and is rolled back if that fails.
    """
    older_scan_ids = select(Scan.id).where(
        Scan.repository_id == scan.repository_id,
        Scan.user_id == scan.user_id,
        Scan.id != scan.id,
        Scan.created_at < scan.created_at,
    )
    statement = (
        delete(Chunk)
        .where(Chunk.user_id == scan.user_id, Chunk.scan_id.in_(older_scan_ids))
        .execution_options(synchronize_session=False)
    )
    result = cast(CursorResult[Any], session.execute(statement))
    return result.rowcount


def get_unembedded_chunks(session: Session, scan_id: uuid.UUID, user_id: uuid.UUID) -> list[tuple[uuid.UUID, str]]:
    """Return ``(id, content)`` for the scan's chunks that have no embedding yet, in file order.

    Plain tuples rather than ORM objects: the embedding job saves vectors with bulk updates, so a
    chunk deleted while the job runs is skipped instead of failing the flush.
    """
    statement = (
        select(Chunk.id, Chunk.content)
        .where(Chunk.scan_id == scan_id, Chunk.user_id == user_id, Chunk.embedding.is_(None))
        .order_by(Chunk.source_path, Chunk.chunk_index)
    )
    return [(row.id, row.content) for row in session.execute(statement)]


def save_chunk_embeddings(session: Session, embeddings: list[tuple[uuid.UUID, list[float]]], model: str) -> int:
    """Store each ``(chunk_id, vector)`` with the model that produced it; return the rows updated.

    A chunk deleted meanwhile (re-scan retention, repository disconnect) matches no row and is
    ignored. The caller commits.
    """
    updated = 0
    for chunk_id, vector in embeddings:
        statement = (
            update(Chunk)
            .where(Chunk.id == chunk_id)
            .values(embedding=vector, embedding_model=model)
            .execution_options(synchronize_session=False)
        )
        result = cast(CursorResult[Any], session.execute(statement))
        updated += result.rowcount
    return updated


def get_chunks_by_scan_id(session: Session, scan_id: uuid.UUID, user_id: uuid.UUID) -> list[Chunk]:
    """Return all chunks for *scan_id* owned by *user_id*, ordered by path and index."""
    return (
        session.query(Chunk)
        .filter(Chunk.scan_id == scan_id, Chunk.user_id == user_id)
        .order_by(Chunk.source_path, Chunk.chunk_index)
        .all()
    )


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------


def retrieve_chunks(
    session: Session,
    provider: EmbeddingProvider,
    *,
    scan_id: uuid.UUID,
    user_id: uuid.UUID,
    query: str,
    neighbors: int,
) -> list[RetrievedChunk]:
    if neighbors < 1:
        raise ValueError(f"neighbors must be at least 1, got {neighbors}")
    if not query.strip():
        raise ValueError("query must not be blank")

    [query_vector] = provider.embed([query], EmbeddingTask.QUERY)

    distance = Chunk.embedding.cosine_distance(query_vector).label("distance")
    statement = (
        select(Chunk.id, Chunk.source_path, Chunk.chunk_index, Chunk.content, distance)
        .where(
            Chunk.scan_id == scan_id,
            Chunk.user_id == user_id,
            Chunk.embedding.is_not(None),
            Chunk.embedding_model == provider.model_name,
        )
        .order_by(distance, Chunk.source_path, Chunk.chunk_index)
        .limit(neighbors)
    )
    return [
        RetrievedChunk(
            id=row.id,
            source_path=row.source_path,
            chunk_index=row.chunk_index,
            content=row.content,
            score=1.0 - float(row.distance),
        )
        for row in session.execute(statement)
    ]
