"""病例结构化预填路由（docs/api.md 第 18 节）。前缀只在 main.py 出现一次。"""

from collections.abc import Callable, Coroutine

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.account.service import get_current_user
from app.common.api import ApiResponse, ok
from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.record_prefill import schema, service


class RecordPrefillRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                # 字段路径与错误详情里可能带调用方正文，统一折成 400 并且不回显原值
                raise BizException(ErrorCode.INVALID_PARAM) from None

        return handle


router = APIRouter(
    prefix="/record-prefill",
    tags=["record-prefill"],
    dependencies=[Depends(get_current_user)],
    route_class=RecordPrefillRoute,
)


@router.post("/generate")
async def generate_record_prefill(
    payload: schema.RecordPrefillRequest,
    response: Response,
) -> ApiResponse[schema.RecordPrefillOut]:
    """从病例正文抽出八字段预填，字段待人工核对，原文与结果都不落库。"""
    data = await service.generate_prefill(payload.record_text)
    response.headers["Cache-Control"] = "no-store"
    return ok(data)
