from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "opt_out",
        sa.Column("author_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("opted_out_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("author_id"),
        schema="knowledge",
    )
    op.create_index("ix_message_author", "message", ["author_id"], unique=False, schema="knowledge")


def downgrade() -> None:
    op.drop_index("ix_message_author", table_name="message", schema="knowledge")
    op.drop_table("opt_out", schema="knowledge")
