from typing import Any, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.schemas.base import APIResponse
from app.schemas.communication import (
    BroadcastMessageCreate,
    EventCreate,
    EventResponse,
    GalleryDetailResponse,
    GalleryResponse,
    MessageLogResponse,
    NoticeCreate,
    NoticeResponse,
    PollResponse,
    PollVoteCreate,
)
from app.services import communications as comms_service
from app.worker.queue import enqueue, find_by_key

router = APIRouter()


# --- NOTICEBOARD ---
@router.post(
    "/notices",
    response_model=APIResponse[NoticeResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def create_notice(
    notice_in: NoticeCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    notice = await comms_service.create_notice(db, school_id, notice_in)
    return APIResponse(success=True, data=notice)


@router.get("/notices", response_model=APIResponse[List[NoticeResponse]])
async def get_notices(
    target: Optional[str] = None,
    category: Optional[str] = None,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    notices = await comms_service.list_notices(db, school_id, token_data.role, target, category)
    return APIResponse(success=True, data=notices)


@router.put(
    "/notices/{id}/pin", dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))]
)
async def toggle_pin_notice(
    id: UUID,
    is_pinned: bool,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    await comms_service.set_notice_pin(db, school_id, id, is_pinned)
    return APIResponse(success=True, message="Notice pin status updated")


# --- BROADCAST MESSAGING ---
@router.post(
    "/broadcast",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def broadcast_message(
    msg_in: BroadcastMessageCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    from app.worker.jobs import MAX_FANOUT_RECIPIENTS

    if msg_in.channel not in ("WhatsApp", "Email"):
        raise HTTPException(status_code=400, detail="Unknown broadcast channel.")
    recipients = await comms_service.gather_broadcast_recipients(db, school_id, msg_in)
    if not recipients:
        raise HTTPException(status_code=400, detail="Broadcast has no recipients.")
    if len(recipients) > MAX_FANOUT_RECIPIENTS:
        raise HTTPException(
            status_code=400,
            detail=f"Broadcast exceeds {MAX_FANOUT_RECIPIENTS} recipients; narrow the audience.",
        )
    # Durable queue (G11) instead of fire-and-forget BackgroundTasks: an
    # identical double-submit dedupes to the one already-queued job. The
    # pre-check avoids an orphan log in the common sequential case; the
    # created flag closes the concurrent double-submit race atomically.
    key = comms_service.broadcast_idempotency_key(msg_in, recipients)
    existing = await find_by_key(db, UUID(school_id), key)
    if existing is None:
        log = await comms_service.create_broadcast_log(
            db, school_id, msg_in, recipients, UUID(token_data.user_id)
        )
        _, created = await enqueue(
            db,
            school_id=UUID(school_id),
            kind="broadcast_fanout",
            payload={
                "recipients": recipients,
                "channel": msg_in.channel,
                "subject": msg_in.subject,
                "message_content": msg_in.message_content,
                "log_id": str(log.id),
            },
            idempotency_key=key,
        )
        if not created:
            await comms_service.delete_broadcast_log(db, log.id)
    return APIResponse(
        success=True, message=f"Broadcast queued successfully for {len(recipients)} recipients."
    )


@router.get(
    "/broadcast/logs",
    response_model=APIResponse[List[MessageLogResponse]],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def get_message_logs(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    logs = await comms_service.list_message_logs(db, school_id)
    return APIResponse(success=True, data=logs)


# --- EVENTS ---
@router.post(
    "/events",
    response_model=APIResponse[EventResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def create_event(
    event_in: EventCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    event = await comms_service.create_event(db, school_id, event_in)
    return APIResponse(success=True, data=event)


@router.get("/events", response_model=APIResponse[List[EventResponse]])
async def get_events(
    month: Optional[int] = None,
    year: Optional[int] = None,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    events = await comms_service.list_events(db, school_id, token_data.role, month, year)
    return APIResponse(success=True, data=events)


# --- POLLS ---
@router.get("/polls", response_model=APIResponse[List[PollResponse]])
async def get_polls(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Active polls visible to the caller (audience 'All' or their role's audience), with
    per-option vote counts and the option the caller chose (if any)."""
    data = await comms_service.list_polls(db, school_id, token_data.role, token_data.user_id)
    return APIResponse(success=True, data=data)


@router.post("/polls/{poll_id}/vote", response_model=APIResponse)
async def vote_poll(
    poll_id: UUID,
    body: PollVoteCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Cast one vote. Tenant + audience checked; a user may vote at most once per poll."""
    await comms_service.vote_poll(db, school_id, poll_id, body, token_data.role, token_data.user_id)
    return APIResponse(success=True, message="Vote recorded.")


# --- GALLERIES ---
@router.get("/galleries", response_model=APIResponse[List[GalleryResponse]])
async def get_galleries(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Published galleries visible to the caller, with photo counts + a cover (the gallery
    cover_url or its first photo)."""
    data = await comms_service.list_galleries(db, school_id, token_data.role)
    return APIResponse(success=True, data=data)


@router.get("/galleries/{gallery_id}", response_model=APIResponse[GalleryDetailResponse])
async def get_gallery(
    gallery_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    data = await comms_service.get_gallery_detail(db, school_id, token_data.role, gallery_id)
    return APIResponse(success=True, data=data)
