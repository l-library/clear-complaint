"""冻结表哈希核对：平台回显的 controlled_hashes 与本地三表逐张比对。

平台的哈希是表对象按紧凑 JSON（ensure_ascii=False, separators=(",", ":")）
序列化后的 sha256，不是文件字节哈希（#49 现场核验实测口径，12/12 张表
对得上）。此前后端从不读这个字段——草稿出口加上核对，表内容漂移按平台
异常兜底：宁可不出结论，也不拿对不上的冻结表装作已核验。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

__all__ = ["mismatch", "table_version"]

DATA = Path(__file__).resolve().parent / "data"

_TABLES = ("departments", "vocab", "red_flags")


@lru_cache(maxsize=1)
def _table_hashes() -> dict[str, str]:
    digests: dict[str, str] = {}
    for table in _TABLES:
        payload = json.loads((DATA / f"{table}.json").read_text(encoding="utf-8"))
        canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        digests[table] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return digests


def table_version(table: str) -> int:
    """冻结表 JSON 顶层的 version 字段。

    出站请求声明的受控表版本必须从加载的表里读，写死字面量会在单侧升版后
    与平台校验静默错位（红旗表升 v2 后组装层仍声明 1，平台一律按
    controlled_versions 校验拒收 2005，issue #70）。
    """
    payload = json.loads((DATA / f"{table}.json").read_text(encoding="utf-8"))
    return int(payload["version"])


def mismatch(reported: object) -> str | None:
    """对照响应回显的 controlled_hashes，返回第一张对不上的表名。

    只核三张冻结表里回显确实携带的键：旧响应没有这个字段整体跳过；
    携带了但值不符（含非字符串）即漂移。全部相符或缺省返回 None。
    """
    if not isinstance(reported, Mapping):
        return None
    for table, digest in _table_hashes().items():
        if table in reported and reported[table] != digest:
            return table
    return None
