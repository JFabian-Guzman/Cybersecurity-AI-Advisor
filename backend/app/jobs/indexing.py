from __future__ import annotations

import os
import uuid

import structlog
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.ingestion.classify import inspect_repo
from app.models.scan import Scan
from app.services.chunk_services import chunk_scan_files, delete_superseded_chunks
from app.worker import get_embeddings_queue

log = structlog.get_logger()


def _collect_text_files(repo_path: str) -> list[tuple[str, str]]:
    """Return (relative_path, content) pairs for all non-unknown files in the repo."""
    manifest = inspect_repo(repo_path)
    result: list[tuple[str, str]] = []
    for entry in manifest.files:
        if entry.category == "unknown":
            continue
        full_path = os.path.join(repo_path, entry.path)
        try:
            with open(full_path, encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError:
            continue
        result.append((entry.path, content))
    return result


def index_scan_files(session: Session, scan: Scan, repo_path: str) -> bool:
    """Chunk the scan's files and drop older scans' chunks; return whether chunks were written.

    Does not commit: the caller commits when it marks the scan succeeded, so the new chunks and the
    superseded-chunk delete land together. A failure here is logged and never fails the scan.
    """
    try:
        text_files = _collect_text_files(repo_path)
        chunk_count = chunk_scan_files(session, scan.id, scan.user_id, text_files)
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
    """Embed a succeeded scan's chunks (ADR-0005). Placeholder until the embedding job lands."""
    log.info("job.embed_scan_started", scan_id=str(scan_id))


def enqueue_embed_scan(scan_id: uuid.UUID) -> None:
    """Queue the embedding job. The scan has already succeeded, so a queue outage is logged
    rather than raised: findings and the report must stay available without embeddings."""
    try:
        get_embeddings_queue().enqueue(embed_scan, scan_id)
    except RedisError as exc:
        log.warning("job.embed_enqueue_failed", scan_id=str(scan_id), error=str(exc))
        return
    log.info("job.embed_enqueued", scan_id=str(scan_id))
