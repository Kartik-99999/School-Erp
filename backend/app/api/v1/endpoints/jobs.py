from typing import Any, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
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
    limit: int = 50,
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
