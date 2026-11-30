from __future__ import annotations

import itertools
import os
import uuid

import structlog
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.db.db import SessionLocal
from app.embeddings.factory import get_embedding_provider, new_scan_budget
from app.embeddings.provider import EmbeddingConfigError, EmbeddingError, EmbeddingTask
from app.ingestion.classify import ANALYZED_CATEGORIES, inspect_repo
from app.ingestion.redact import redact_secrets
from app.models.scan import Scan
from app.services.chunk_services import (
    chunk_scan_files,
    delete_superseded_chunks,
    get_unembedded_chunks,
    save_chunk_embeddings,
)
from app.services.scan_services import get_scan
from app.worker import get_embeddings_queue

log = structlog.get_logger()


def _read_analyzed_files(repo_path: str) -> list[tuple[str, str]]:
    """Return (relative_path, redacted_content) pairs for the files the scanner analyzes.

    Only Docker and Kubernetes files are chunked: they are what findings point at, and every chunk
    costs an embedding request. Secret values are redacted here, before chunking, so neither the
    stored chunks nor the embedding provider ever see them (ADR-0005 data policy).
    """
    manifest = inspect_repo(repo_path)
    result: list[tuple[str, str]] = []
    for entry in manifest.files:
        if entry.category not in ANALYZED_CATEGORIES:
            continue
        full_path = os.path.join(repo_path, entry.path)
        try:
            with open(full_path, encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError:
            continue
        result.append((entry.path, redact_secrets(content)))
    return result


def index_scan_files(session: Session, scan: Scan, repo_path: str) -> bool:
    """Chunk the scan's files and drop older scans' chunks; return whether chunks were written.

    Does not commit: the caller commits when it marks the scan succeeded, so the new chunks and the
    superseded-chunk delete land together. A failure here is logged and never fails the scan.
    """
    try:
        analyzed_files = _read_analyzed_files(repo_path)
        chunk_count = chunk_scan_files(session, scan.id, scan.user_id, analyzed_files)
        superseded_count = delete_superseded_chunks(session, scan)
        log.info(
            "job.chunking_done",
            scan_id=str(scan.id),
            chunks=chunk_count,
            superseded_chunks=superseded_count,
        )
        return True
    except Exception as chunk_exc:
        # Without the rollback, a database error here would leave the session unusable and
        # the status update below would fail the scan. Rolling back also keeps the previous
        # scan's chunks, since their delete never commits.
        session.rollback()
        log.warning("job.chunking_failed", scan_id=str(scan.id), error=str(chunk_exc))
        return False


def embed_scan(scan_id: uuid.UUID) -> None:
    """Embed the scan's chunks that have no embedding yet (ADR-0005).

    Runs on the ``embeddings`` queue after the scan succeeded. Each batch is committed on its own,
    so a later failure keeps earlier progress and a retry only embeds what is still missing.
    Embedding failures, including the per-scan budget cap, are logged and never change the scan.
    """
    with SessionLocal() as session:
        scan = get_scan(session, scan_id)
        if scan is None:
            log.warning("job.embed_scan_not_found", scan_id=str(scan_id))
            return

        try:
            provider = get_embedding_provider()
        except EmbeddingConfigError as exc:
            log.warning("job.embed_scan_skipped", scan_id=str(scan_id), reason=str(exc))
            return

        budget = new_scan_budget()
        pending: list[tuple[uuid.UUID, str]] = []
        embedded = 0
        log.info("job.embed_scan_started", scan_id=str(scan_id), model=provider.model_name)
        try:
            pending = get_unembedded_chunks(session, scan.id, scan.user_id)
            for batch in itertools.batched(pending, provider.max_batch_size, strict=False):
                texts = [content for _, content in batch]
                budget.reserve(texts)
                vectors = provider.embed(texts, EmbeddingTask.DOCUMENT)
                chunk_ids = [chunk_id for chunk_id, _ in batch]
                save_chunk_embeddings(session, list(zip(chunk_ids, vectors, strict=True)), provider.model_name)
                session.commit()
                embedded += len(batch)
            log.info("job.embed_scan_done", scan_id=str(scan_id), embedded=embedded, pending=len(pending))
        except EmbeddingError as exc:
            session.rollback()
            log.warning(
                "job.embed_scan_stopped",
                scan_id=str(scan_id),
                reason=str(exc),
                embedded=embedded,
                remaining=len(pending) - embedded,
            )
        finally:
            provider.close()


def enqueue_embed_scan(scan_id: uuid.UUID) -> None:
    """Queue the embedding job. The scan has already succeeded, so a queue outage is logged
    rather than raised: findings and the report must stay available without embeddings."""
    try:
        get_embeddings_queue().enqueue(embed_scan, scan_id)
    except RedisError as exc:
        log.warning("job.embed_enqueue_failed", scan_id=str(scan_id), error=str(exc))
        return
    log.info("job.embed_enqueued", scan_id=str(scan_id))
