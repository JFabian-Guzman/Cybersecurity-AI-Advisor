"""add chunk embedding columns

Revision ID: b5e2d8f41c7a
Revises: a7c3e91f4b2d
Create Date: 2026-11-23 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

# revision identifiers, used by Alembic.
revision: str = "b5e2d8f41c7a"
down_revision: str | Sequence[str] | None = "a7c3e91f4b2d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add pgvector embedding storage to chunks (ADR-0005).

    Design notes:
    - ``embedding`` is ``vector(768)``: Gemini ``gemini-embedding-001`` with
      ``outputDimensionality: 768`` and the Ollama ``nomic-embed-text``
      fallback share this dimension.
    - Both columns are nullable. A NULL ``embedding`` means the chunk is not
      embedded (pending or failed) and is excluded from retrieval.
    - ``embedding_model`` records which model produced the vector, so
      retrieval only compares vectors from the same vector space.
    """
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.add_column("chunks", sa.Column("embedding", Vector(768), nullable=True))
    op.add_column("chunks", sa.Column("embedding_model", sa.Text(), nullable=True))


def downgrade() -> None:
    """Drop the embedding columns and the pgvector extension."""
    op.drop_column("chunks", "embedding_model")
    op.drop_column("chunks", "embedding")
    op.execute("DROP EXTENSION IF EXISTS vector")
