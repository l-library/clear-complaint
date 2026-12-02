"""vital temperature_c spo2

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-03 10:00:00.000000

体温与血氧补采集面：两列都可空，旧行保持 NULL；kind 是新取值而不是新表，
同类体征继续沿用「按 kind 取列、其余为 NULL」的既有形状。temperature_c 与
height_cm/weight_kg 一样是一位小数的 Numeric，spo2 与 systolic 一样是 Integer。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "vital", sa.Column("temperature_c", sa.Numeric(precision=3, scale=1), nullable=True)
    )
    op.add_column("vital", sa.Column("spo2", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("vital", "spo2")
    op.drop_column("vital", "temperature_c")
