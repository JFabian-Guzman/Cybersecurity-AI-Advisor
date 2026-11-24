from __future__ import annotations

import os
import sys

import structlog
from redis import Redis
from rq import Queue, SimpleWorker

log = structlog.get_logger()


def get_redis() -> Redis:
    return Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"))


def get_queue(redis: Redis | None = None) -> Queue:
    return Queue("scans", connection=redis or get_redis())


def get_embeddings_queue(redis: Redis | None = None) -> Queue:
    """Dedicated queue so a large embedding job never delays other users' scans (ADR-0005)."""
    return Queue("embeddings", connection=redis or get_redis())


KNOWN_QUEUES = ("scans", "embeddings")


def _queue_names(args: list[str]) -> list[str]:
    """Queues to serve, from the command-line arguments; ``scans`` when none are given.

    Embeddings run in their own worker process (``python -m app.worker embeddings``) so a long
    embedding job never blocks scans (ADR-0005).
    """
    names = args or ["scans"]
    unknown = [name for name in names if name not in KNOWN_QUEUES]
    if unknown:
        raise SystemExit(f"Unknown queue(s): {', '.join(unknown)}; expected any of {', '.join(KNOWN_QUEUES)}")
    return names


if __name__ == "__main__":
    queue_names = _queue_names(sys.argv[1:])
    redis = get_redis()
    queues = [Queue(name, connection=redis) for name in queue_names]
    log.info("SimpleWorker.starting", queues=queue_names)
    SimpleWorker(queues, connection=redis).work()
