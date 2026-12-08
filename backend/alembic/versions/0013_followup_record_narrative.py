"""followup record narrative

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-08 13:45:00.000000

随访叙述：独立叙述子流生成、后端 N3 校验后落库；缺席（未配置、超时、校验
不过）存 NULL，第一层结论与第二层补充都不受影响。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("followup_record", sa.Column("narrative", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("followup_record", "narrative")
