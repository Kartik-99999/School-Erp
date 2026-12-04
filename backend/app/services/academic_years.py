"""Academic-year domain service (G10).

Moved out of ``app/api/v1/endpoints/academic_years.py`` so the HTTP layer stays thin
(auth, validation, response shaping) while year CRUD and the per-user active-year
setting live here. Behavior is unchanged.
"""

import logging
from typing import List, Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api import deps
from app.crud.crud_setup import crud_academic_year
from app.models.users import User
from app.schemas.setup import AcademicYearCreate

logger = logging.getLogger(__name__)


async def list_years(db: AsyncSession, school_id: str, skip: int, limit: int) -> List:
    return await crud_academic_year.get_multi(db, skip=skip, limit=limit, school_id=school_id)


async def create_year(db: AsyncSession, school_id: str, year_in: AcademicYearCreate):
    return await crud_academic_year.create(db, obj_in=year_in, school_id=school_id)


async def get_active_year_id(db: AsyncSession, token_data: deps.TokenData) -> Optional[str]:
    """The user's selected active academic year (per-user setting), or None."""
    user = (
        (await db.execute(select(User).filter(User.id == UUID(token_data.user_id))))
        .scalars()
        .first()
    )
    return str(user.active_academic_year_id) if user and user.active_academic_year_id else None


async def set_active_year_id(
    db: AsyncSession, school_id: str, token_data: deps.TokenData, academic_year_id: UUID
) -> str:
    """Persist the user's active academic year. The year must belong to the caller's
    school (tenant-checked). Year-scoped reads can honor users.active_academic_year_id
    (or a ?academic_year_id= param)."""
    year = await crud_academic_year.get(db, id=academic_year_id, school_id=school_id)
    if not year:
        raise HTTPException(status_code=404, detail="Academic year not found for this school.")
    user = (
        (await db.execute(select(User).filter(User.id == UUID(token_data.user_id))))
        .scalars()
        .first()
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.active_academic_year_id = academic_year_id
    db.add(user)
    await db.commit()
    logger.info("User %s set active academic year %s", token_data.user_id, academic_year_id)
    return str(academic_year_id)
