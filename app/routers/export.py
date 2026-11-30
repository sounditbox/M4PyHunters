from fastapi import APIRouter, HTTPException, Request

from app.core.rabbitmq import ExportPublishError
from app.dependencies.auth import AdminUserDep
from app.schemas.export import ExportAccepted, ExportRequest
from app.services.export import make_export

router = APIRouter(prefix="/products", tags=["Exports"])


@router.post("/exports", response_model=ExportAccepted, status_code=202)
async def request_export(
    data: ExportRequest, request: Request, _admin: AdminUserDep,
) -> ExportAccepted:
    try:
        job = await make_export(request, data)
    except ExportPublishError:
        raise HTTPException(
            status_code=503,
            detail="Не удалось подтвердить публикацию заявки",
        ) from None
    return ExportAccepted(
        export_id=job.export_id,
        filename=f"{job.export_id}.{job.format}",
    )
