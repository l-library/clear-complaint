"""AgentArts 事件流的行读取：UTF-8 行切分与累计体积上限。

平台在模型生成期间可能长时间无字节，一行也可能跨多个 chunk 才结束；
`httpx` 的 aiter_lines 既没有体积上限，也会把整个 chunk 读进来，
未设上限时一条坏流可以把内存吃满。超限与流尾残留半行都说明流不可用，
一律抛平台不可用，让调用方终止读取。
"""

import re
from collections.abc import AsyncIterator

import httpx

from app.common.codes import ErrorCode
from app.common.errors import BizException

MAX_RESPONSE_BYTES = 4_000_000
_LINE_ENDING = re.compile(rb"\r\n|[\r\n]")


async def read_sse_lines(
    response: httpx.Response, *, max_bytes: int = MAX_RESPONSE_BYTES
) -> AsyncIterator[str]:
    """逐行产出 SSE 文本，第一行的开头 BOM 剥掉。

    体积按收到的原始字节累计，注释行（冒号开头）与尚未结束的半行都算在内：
    先限体积再等行结束，否则超长的一行会先撑爆内存。
    """
    size = 0
    pending = bytearray()
    previous_cr = False
    first_line = True
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > max_bytes:
            raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
        # A CR at the end of one chunk already terminated the line; skip its paired LF.
        start = int(previous_cr and chunk.startswith(b"\n"))
        for ending in _LINE_ENDING.finditer(chunk, start):
            pending.extend(chunk[start : ending.start()])
            line = pending.decode("utf-8")
            if first_line:
                line = line.removeprefix("\ufeff")
                first_line = False
            yield line
            pending.clear()
            start = ending.end()
        pending.extend(chunk[start:])
        previous_cr = chunk.endswith(b"\r")
    if pending:
        raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
