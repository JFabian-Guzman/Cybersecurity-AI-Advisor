from __future__ import annotations

import pytest

from app.worker import _queue_names


def test_queue_names_default_to_scans() -> None:
    assert _queue_names([]) == ["scans"]


def test_queue_names_accept_the_embeddings_queue() -> None:
    assert _queue_names(["embeddings"]) == ["embeddings"]


def test_queue_names_reject_an_unknown_queue() -> None:
    with pytest.raises(SystemExit, match="Unknown queue"):
        _queue_names(["emebddings"])
