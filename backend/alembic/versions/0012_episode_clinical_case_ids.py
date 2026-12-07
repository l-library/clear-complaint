"""episode clinical case ids

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-07 09:40:00.000000

issue #108 的显式病例选择：创建问诊时带上的病例 id 落库，重试、澄清轮与
结果后补充沿用同一批。NULL 表示创建时没带，按近 12 个月自动选材；空数组
表示创建时明确一份都不带。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("episode", sa.Column("clinical_case_ids", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("episode", "clinical_case_ids")
