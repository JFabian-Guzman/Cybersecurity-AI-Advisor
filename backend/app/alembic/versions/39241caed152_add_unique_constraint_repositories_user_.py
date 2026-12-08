"""add unique constraint repositories user_id source_ref

Revision ID: 39241caed152
Revises: b5e2d8f41c7a
Create Date: 2026-12-07 14:50:11.483401

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "39241caed152"
down_revision: str | Sequence[str] | None = "b5e2d8f41c7a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Make a repository unique per owner and source.

    The connect endpoint's check-then-insert can't stop two concurrent requests from both
    inserting; only the database can.
    """
    op.create_unique_constraint(
        "uq_repositories_user_id_source_ref",
        "repositories",
        ["user_id", "source_ref"],
    )


def downgrade() -> None:
    """Allow duplicate repositories per owner and source again."""
    op.drop_constraint("uq_repositories_user_id_source_ref", "repositories", type_="unique")
