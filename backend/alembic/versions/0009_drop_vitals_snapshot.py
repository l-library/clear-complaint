"""drop episode vitals_snapshot

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-02 20:00:00.000000

episode.vitals_snapshot 建列至今没有任何写入点，读到的永远是 NULL（回显为
空对象），且 v2 请求已不再携带它：删列。downgrade 按 0003 建列时的定义
（JSONB、可空、无默认值）加回。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("episode", "vitals_snapshot")


def downgrade() -> None:
    op.add_column("episode", sa.Column("vitals_snapshot", JSONB(), nullable=True))
