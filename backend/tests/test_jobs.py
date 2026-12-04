from __future__ import annotations

import os
import uuid

import pytest
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

import app.jobs as jobs
import app.jobs.indexing as indexing
import app.jobs.scan as scan_job
from app.db.db import engine
from app.models import Scan
from tests.conftest import create_scan


def test_run_scan_always_requests_all_analyzers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for K8s findings never showing up in reports: jobs.run_scan used to
    gate which sandbox analyzers ran on ingestion/classify.py's pre-clone heuristic, which
    silently missed common layouts (e.g. a multi-document YAML with a non-workload document
    before the workload document, outside any k8s/kubernetes/manifests folder). The fix is
    to always request every analyzer and let each one decide for itself whether it finds
    anything, so this asserts "kubernetes" is requested regardless of repo content."""
    scan_id = create_scan()
    captured_analyzers: list[str] = []

    def fake_clone_repo(url: str, dest_dir: str, timeout_seconds: int, max_clone_mb: int) -> None:
        with open(os.path.join(dest_dir, "manifests.yaml"), "w") as fh:
            fh.write(
                "apiVersion: v1\n"
                "kind: Namespace\n"
                "metadata:\n"
                "  name: demo\n"
                "---\n"
                "apiVersion: apps/v1\n"
                "kind: Deployment\n"
                "metadata:\n"
                "  name: demo\n"
                "spec:\n"
                "  template:\n"
                "    spec:\n"
                "      containers:\n"
                "        - name: app\n"
                "          image: demo:latest\n"
                "          securityContext:\n"
                "            privileged: true\n"
            )

    def fake_run_sandbox(repo_dir: str, analyzers: list[str]) -> list[dict]:
        captured_analyzers.extend(analyzers)
        return []

    monkeypatch.setattr(scan_job, "clone_repo", fake_clone_repo)
    monkeypatch.setattr(scan_job, "_run_sandbox", fake_run_sandbox)

    jobs.run_scan(scan_id)

    assert "kubernetes" in captured_analyzers
    assert "docker" in captured_analyzers

    with Session(engine) as session:
        scan = session.get(Scan, scan_id)
        assert scan is not None
        assert scan.status == "succeeded"


def test_run_scan_records_started_and_finished_timestamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test: run_scan flipped the status to "running" without ever writing
    scan.started_at, so ScanResponse.started_at was always null even on succeeded scans
    (finished_at was written correctly, which made the gap easy to miss). The scan history
    view depends on both timestamps being present."""
    scan_id = create_scan()

    def fake_clone_repo(url: str, dest_dir: str, timeout_seconds: int, max_clone_mb: int) -> None:
        with open(os.path.join(dest_dir, "Dockerfile"), "w") as fh:
            fh.write("FROM python:3.14-slim\nUSER app\n")

    def fake_run_sandbox(repo_dir: str, analyzers: list[str]) -> list[dict]:
        return []

    monkeypatch.setattr(scan_job, "clone_repo", fake_clone_repo)
    monkeypatch.setattr(scan_job, "_run_sandbox", fake_run_sandbox)

    jobs.run_scan(scan_id)

    with Session(engine) as session:
        scan = session.get(Scan, scan_id)
        assert scan is not None
        assert scan.status == "succeeded"
        assert scan.started_at is not None
        assert scan.finished_at is not None
        assert scan.started_at <= scan.finished_at


def test_run_scan_records_started_at_even_when_the_scan_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed scan still needs a start timestamp: the error state in the UI shows when the
    run began. started_at is committed before the work that can raise, so the rollback in
    run_scan's except branch does not undo it."""
    scan_id = create_scan()

    def failing_clone_repo(url: str, dest_dir: str, timeout_seconds: int, max_clone_mb: int) -> None:
        raise RuntimeError("clone exploded")

    monkeypatch.setattr(scan_job, "clone_repo", failing_clone_repo)

    jobs.run_scan(scan_id)

    with Session(engine) as session:
        scan = session.get(Scan, scan_id)
        assert scan is not None
        assert scan.status == "failed"
        assert scan.error is not None
        assert scan.started_at is not None
        assert scan.finished_at is not None


class _RecordingQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[object, tuple[object, ...]]] = []

    def enqueue(self, func: object, *args: object, **kwargs: object) -> None:
        self.calls.append((func, args))


class _BrokenQueue:
    def enqueue(self, *args: object, **kwargs: object) -> None:
        raise RedisError("connection refused")


def _fake_clone_with_dockerfile(url: str, dest_dir: str, timeout_seconds: int, max_clone_mb: int) -> None:
    with open(os.path.join(dest_dir, "Dockerfile"), "w") as fh:
        fh.write("FROM python:3.14-slim\nUSER app\n")


def _fake_run_sandbox(repo_dir: str, analyzers: list[str]) -> list[dict]:
    return []


def _scan_status(scan_id: uuid.UUID) -> str:
    with Session(engine) as session:
        scan = session.get(Scan, scan_id)
        assert scan is not None
        return scan.status


def test_run_scan_enqueues_embed_scan_after_success(monkeypatch: pytest.MonkeyPatch) -> None:
    scan_id = create_scan()
    queue = _RecordingQueue()
    monkeypatch.setattr(scan_job, "clone_repo", _fake_clone_with_dockerfile)
    monkeypatch.setattr(scan_job, "_run_sandbox", _fake_run_sandbox)
    monkeypatch.setattr(indexing, "get_embeddings_queue", lambda: queue)

    jobs.run_scan(scan_id)

    assert _scan_status(scan_id) == "succeeded"
    assert queue.calls == [(jobs.embed_scan, (scan_id,))]


def test_run_scan_stays_succeeded_when_embed_enqueue_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scan is already succeeded when embedding is queued; a queue outage must not undo that."""
    scan_id = create_scan()
    monkeypatch.setattr(scan_job, "clone_repo", _fake_clone_with_dockerfile)
    monkeypatch.setattr(scan_job, "_run_sandbox", _fake_run_sandbox)
    monkeypatch.setattr(indexing, "get_embeddings_queue", lambda: _BrokenQueue())

    jobs.run_scan(scan_id)

    assert _scan_status(scan_id) == "succeeded"


def test_run_scan_does_not_enqueue_embed_scan_when_the_scan_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    scan_id = create_scan()
    queue = _RecordingQueue()

    def failing_clone_repo(url: str, dest_dir: str, timeout_seconds: int, max_clone_mb: int) -> None:
        raise RuntimeError("clone exploded")

    monkeypatch.setattr(scan_job, "clone_repo", failing_clone_repo)
    monkeypatch.setattr(indexing, "get_embeddings_queue", lambda: queue)

    jobs.run_scan(scan_id)

    assert _scan_status(scan_id) == "failed"
    assert queue.calls == []


def test_run_scan_does_not_enqueue_embed_scan_when_chunking_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    scan_id = create_scan()
    queue = _RecordingQueue()

    def failing_chunk_scan_files(*args: object, **kwargs: object) -> int:
        raise RuntimeError("chunking exploded")

    monkeypatch.setattr(scan_job, "clone_repo", _fake_clone_with_dockerfile)
    monkeypatch.setattr(scan_job, "_run_sandbox", _fake_run_sandbox)
    monkeypatch.setattr(indexing, "chunk_scan_files", failing_chunk_scan_files)
    monkeypatch.setattr(indexing, "get_embeddings_queue", lambda: queue)

    jobs.run_scan(scan_id)

    assert _scan_status(scan_id) == "succeeded"
    assert queue.calls == []
