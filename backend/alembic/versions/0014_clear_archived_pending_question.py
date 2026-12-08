"""clear pending question on archived episodes

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-08 16:02:00.000000

结果后的补充轮里平台仍发问时，旧代码把已归档（saved_at 有值）的问诊挂回
clarifying，档案页点开就渲染追问输入框。代码侧已改为不再发问（见
app/episode/service.py `_dispatch_v2`）；这里把已经落成那种状态的问诊恢复
成归档态：清掉待答指针，状态回到 saved。问题原文留在 clarify_state
["questions"] 里，台账不丢。
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE episode
        SET status = 'saved',
            clarify_state = clarify_state - 'pending' - 'pending_question_id'
        WHERE saved_at IS NOT NULL AND status = 'clarifying'
        """
    )


def downgrade() -> None:
    # 状态修复不可逆：被清掉的待答指针没有可靠来源可以重建（平台那次响应
    # 早已丢弃），重建一个假问题比留着已归档更糟。
    pass
