from fastapi import APIRouter
from fastapi.responses import Response

from app.core.metrics import metric_payload


router = APIRouter()


@router.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    payload, content_type = metric_payload()
    return Response(content=payload, media_type=content_type)
