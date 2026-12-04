from typing import Any, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.schemas.base import APIResponse
from app.schemas.jobs import JobDetailResponse, JobResponse, JobStatsResponse
from app.worker.queue import get_job, recent_jobs, stats_by_status

router = APIRouter()


@router.get(
    "/stats",
    response_model=APIResponse[JobStatsResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def get_job_stats(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_user_school_id),
) -> Any:
    counts = await stats_by_status(db, UUID(school_id))
    return APIResponse(success=True, data=JobStatsResponse(**counts))


@router.get(
    "",
    response_model=APIResponse[List[JobResponse]],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def list_jobs(
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_user_school_id),
) -> Any:
    rows = await recent_jobs(db, UUID(school_id), min(limit, 200))
    return APIResponse(success=True, data=[JobResponse(**r) for r in rows])


@router.get(
    "/{job_id}",
    response_model=APIResponse[JobDetailResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def get_job_detail(
    job_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_user_school_id),
) -> Any:
    job = await get_job(db, job_id)
    # Explicit tenant check: RLS enforces this for the app role, but defense
    # in depth (and correctness under the owner role in dev).
    if not job or str(job["school_id"]) != school_id:
        raise HTTPException(status_code=404, detail="Job not found")
    return APIResponse(success=True, data=JobDetailResponse(**job))


@router.get(
    "/{job_id}/artifact",
    response_model=APIResponse[dict],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def get_job_artifact(
    job_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_user_school_id),
) -> Any:
    """Download a completed job's binary result (payslip ZIP, large export)
    as a short-lived signed URL. Only jobs whose result carries a
    storage_key have artifacts; only finished jobs serve them."""
    from app.utils.cloudinary import require_moderation_clear, signed_download_url

    job = await get_job(db, job_id)
    if not job or str(job["school_id"]) != school_id:
        raise HTTPException(status_code=404, detail="Job not found")
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail=f"Job is {job['status']}, not done.")
    key = (job.get("result") or {}).get("storage_key")
    if not key:
        raise HTTPException(status_code=404, detail="This job has no file artifact.")
    await require_moderation_clear(key)
    return APIResponse(
        success=True,
        data={
            "download_url": signed_download_url(key),
            "expires_in": 300,
            "filename": (job.get("result") or {}).get("filename"),
        },
    )
