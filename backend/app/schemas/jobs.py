from datetime import datetime
from typing import Any, Dict, Optional
from uuid import UUID

from pydantic import BaseModel


class JobResponse(BaseModel):
    id: UUID
    kind: str
    status: str
    attempts: int
    max_attempts: int
    run_at: datetime
    last_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class JobDetailResponse(JobResponse):
    idempotency_key: str
    payload: Dict[str, Any] = {}
    result: Dict[str, Any] = {}
    locked_by: Optional[str] = None
    locked_at: Optional[datetime] = None


class JobStatsResponse(BaseModel):
    queued: int = 0
    running: int = 0
    done: int = 0
    failed: int = 0
