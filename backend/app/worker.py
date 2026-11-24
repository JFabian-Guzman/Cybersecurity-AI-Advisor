from __future__ import annotations

import os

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


if __name__ == "__main__":
    redis = get_redis()
    queue = get_queue(redis)
    log.info("SimpleWorker.starting", queues=["scans"])
    SimpleWorker([queue], connection=redis).work()
