from collections.abc import Callable, Coroutine

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.account.service import get_current_user
from app.common.api import ApiResponse, ok
from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.record_summary import platform, schema


class RecordSummaryRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                # Even the field path may contain caller-supplied record text.
                raise BizException(ErrorCode.INVALID_PARAM) from None

        return handle


router = APIRouter(
    prefix="/record-summary",
    tags=["record-summary"],
    dependencies=[Depends(get_current_user)],
    route_class=RecordSummaryRoute,
)


@router.post("/generate")
async def generate_record_summary(
    payload: schema.RecordSummaryRequest,
    response: Response,
) -> ApiResponse[schema.RecordSummaryOut]:
    """整理病历文书草稿，须对照原文人工核对，不自动存档或执行。"""
    summary = await platform.generate_record_summary(payload.record_text)
    response.headers["Cache-Control"] = "no-store"
    return ok(schema.RecordSummaryOut(summary=summary))
