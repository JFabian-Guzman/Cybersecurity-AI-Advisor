from __future__ import annotations

from pathlib import Path

import pytest

from app.ingestion.classify import classify_file
from app.jobs.indexing import _read_analyzed_files


def _write(root: Path, relative_path: str, content: str = "x\n") -> None:
    path = root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def test_read_analyzed_files_keeps_only_docker_and_kubernetes_files(tmp_path: Path) -> None:
    for relative_path in (
        "Dockerfile",
        "docker-compose.yml",
        "k8s/deploy.yaml",
        "app.py",
        "web/index.js",
        ".github/workflows/ci.yml",
        "package.json",
        "README.md",
        "docs/notes.txt",
        ".env",
        ".env.example",
        "config/secrets.yaml",
        "credentials.json",
        "logo.png",
    ):
        _write(tmp_path, relative_path)

    collected = {path.replace("\\", "/") for path, _ in _read_analyzed_files(str(tmp_path))}

    assert collected == {"Dockerfile", "docker-compose.yml", "k8s/deploy.yaml"}


@pytest.mark.parametrize(
    ("relative_path", "category"),
    [
        ("secrets.yaml", "secret"),
        ("credentials.json", "secret"),
        ("db-secret.yml", "secret"),
        (".env", "secret"),
        ("README.md", "documentation"),
        ("docker-compose.yml", "docker"),
        ("settings.json", "config"),
    ],
)
def test_classify_file_detects_secret_files_before_their_extension(
    tmp_path: Path, relative_path: str, category: str
) -> None:
    _write(tmp_path, relative_path)

    assert classify_file(str(tmp_path / relative_path)) == category


def test_read_analyzed_files_redacts_secret_values(tmp_path: Path) -> None:
    _write(tmp_path, "Dockerfile", "FROM python:3.14-slim\nENV DB_PASSWORD=hunter2\n")

    [(_, content)] = _read_analyzed_files(str(tmp_path))

    assert "hunter2" not in content
    assert "DB_PASSWORD=[REDACTED]" in content
