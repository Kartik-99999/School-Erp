"""Communications domain service (G10).

Moved out of ``app/api/v1/endpoints/communication.py`` so the HTTP layer stays thin
(auth, validation, response shaping) while notices (+ notification fan-out),
broadcast messaging (+ recipient gathering), events, polls, and galleries live
here. Behavior is unchanged.
"""

import logging
from typing import List, Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import extract, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.crud.crud_communication import crud_event, crud_notice
from app.models.communication import (
    Event,
    Gallery,
    GalleryPhoto,
    MessageLog,
    Notice,
    Poll,
    PollOption,
    PollVote,
)
from app.models.staff import Staff
from app.models.students import Parent, Student
from app.schemas.communication import (
    BroadcastMessageCreate,
    EventCreate,
    GalleryDetailResponse,
    GalleryPhotoResponse,
    GalleryResponse,
    NoticeCreate,
    PollOptionResponse,
    PollResponse,
    PollVoteCreate,
)
from app.utils.email import send_email
from app.utils.twilio import send_whatsapp_if_enabled

logger = logging.getLogger(__name__)


def _audience_for(role: str) -> str:
    """Map a portal role to the audience tag polls/notices use."""
    return {"Student": "Students", "Parent": "Parents", "Teacher": "Staff"}.get(role, "All")


def _audience_tags(role: str):
    """Audience tags a role may read: staff (admins + accountant) see every
    audience (they manage all of them); portals see 'All' plus their own."""
    if role in ("School Admin", "Super Admin", "Accountant"):
        return None  # no audience restriction
    return ["All", _audience_for(role)]


# --- NOTICEBOARD ---
async def create_notice(db: AsyncSession, school_id: str, notice_in: NoticeCreate) -> Notice:
    notice = await crud_notice.create(db, obj_in=notice_in, school_id=school_id)
    # Fan-out an in-app notification (+ best-effort push) to the targeted users.
    try:
        from app.models.users import Role, User
        from app.utils.push import notify_users

        role_map = {
            "All": ["Student", "Parent", "Teacher"],
            "Students": ["Student"],
            "Parents": ["Parent"],
            "Staff": ["Teacher"],
        }
        roles = role_map.get(notice.target_audience, [])
        if roles:
            uids = (
                (
                    await db.execute(
                        select(User.id)
                        .join(Role, Role.id == User.role_id)
                        .filter(User.school_id == UUID(school_id), Role.name.in_(roles))
                    )
                )
                .scalars()
                .all()
            )
            await notify_users(
                db,
                school_id,
                uids,
                notice.title,
                (notice.body or "")[:140],
                ntype="notice",
                ref_id=notice.id,
            )
            await db.commit()
    except Exception:
        pass  # the notice is saved; the fan-out is best-effort
    return notice


async def list_notices(
    db: AsyncSession,
    school_id: str,
    role: str,
    target: Optional[str],
    category: Optional[str],
) -> List[Notice]:
    # Audience is derived from the caller's ROLE (like polls/galleries) — the
    # optional `target` param can only narrow within it, never widen it (a
    # student passing target=Staff must not read staff-only notices).
    tags = _audience_tags(role)
    query = select(Notice).filter(Notice.school_id == UUID(school_id))
    if tags is not None:
        query = query.filter(func.coalesce(Notice.target_audience, "All").in_(tags))
    if target:
        query = query.filter(Notice.target_audience == target)
    if category:
        query = query.filter(Notice.category == category)
    query = query.order_by(Notice.is_pinned.desc(), Notice.created_at.desc())
    return (await db.execute(query)).scalars().all()


async def set_notice_pin(db: AsyncSession, school_id: str, id: UUID, is_pinned: bool) -> None:
    notice = await crud_notice.get(db, id=id, school_id=school_id)
    if not notice:
        raise HTTPException(404)
    notice.is_pinned = is_pinned
    db.add(notice)
    await db.commit()


# --- BROADCAST MESSAGING ---
def process_broadcast_fanout(
    recipients: list, channel: str, subject: str, message_content: str, school
):
    success_count = 0
    for r in recipients:
        if channel == "WhatsApp":
            if send_whatsapp_if_enabled(school, r, message_content):
                success_count += 1
        elif channel == "Email":
            if send_email(r, subject or "School Notice", message_content):
                success_count += 1
    return success_count


async def gather_broadcast_recipients(
    db: AsyncSession, school_id: str, msg_in: BroadcastMessageCreate
) -> List[str]:
    school_uuid = UUID(school_id)
    recipients = []

    # Gather Recipients
    if msg_in.recipient_type == "Parents":
        parents = (
            (await db.execute(select(Parent).filter(Parent.school_id == school_uuid)))
            .scalars()
            .all()
        )
        for p in parents:
            if msg_in.channel == "WhatsApp" and (p.father_phone or p.mother_phone):
                recipients.append(p.father_phone or p.mother_phone)
            elif msg_in.channel == "Email" and p.primary_contact_email:
                recipients.append(p.primary_contact_email)

    elif msg_in.recipient_type == "Class" and msg_in.target_class_id:
        students = (
            (
                await db.execute(
                    select(Student).filter(Student.current_class_id == msg_in.target_class_id)
                )
            )
            .scalars()
            .all()
        )
        parent_ids = list(set([s.parent_id for s in students]))
        parents = (
            (await db.execute(select(Parent).filter(Parent.id.in_(parent_ids)))).scalars().all()
        )
        for p in parents:
            if msg_in.channel == "WhatsApp" and (p.father_phone or p.mother_phone):
                recipients.append(p.father_phone or p.mother_phone)
            elif msg_in.channel == "Email" and p.primary_contact_email:
                recipients.append(p.primary_contact_email)

    elif msg_in.recipient_type == "Staff":
        if msg_in.channel == "Email":
            from app.models.users import User

            emails = (
                (
                    await db.execute(
                        select(User.email)
                        .join(Staff, Staff.user_id == User.id)
                        .filter(Staff.school_id == school_uuid)
                    )
                )
                .scalars()
                .all()
            )
            recipients.extend([e for e in emails if e])
        else:
            staff_members = (
                (await db.execute(select(Staff).filter(Staff.school_id == school_uuid)))
                .scalars()
                .all()
            )
            recipients.extend([s.phone for s in staff_members if s.phone])

    # Remove duplicates
    recipients = list(set(recipients))
    if not recipients:
        raise HTTPException(400, "No valid recipients found for this target group.")
    return recipients


def broadcast_idempotency_key(msg_in: BroadcastMessageCreate, recipients: List[str]) -> str:
    """Stable key for a broadcast's content: an identical double-submit (retry,
    double-click) maps to the same key and is deduped to one job."""
    import hashlib

    canonical = "|".join(
        [
            msg_in.channel,
            msg_in.recipient_type,
            msg_in.subject or "",
            msg_in.message_content,
            ",".join(sorted(recipients)),
        ]
    )
    return "broadcast:" + hashlib.sha256(canonical.encode()).hexdigest()


async def create_broadcast_log(
    db: AsyncSession,
    school_id: str,
    msg_in: BroadcastMessageCreate,
    recipients: List[str],
    sent_by: UUID,
) -> MessageLog:
    """Log the broadcast as Processing; the worker resolves it to
    Sent / Partial / Failed after the fan-out job runs."""
    log = MessageLog(
        school_id=UUID(school_id),
        channel=msg_in.channel,
        recipient_type=msg_in.recipient_type,
        recipient_count=len(recipients),
        message_content=msg_in.message_content,
        sent_by=sent_by,
        status="Processing",
    )
    db.add(log)
    await db.commit()
    await db.refresh(log)
    return log


async def delete_broadcast_log(db: AsyncSession, log_id) -> None:
    """Remove a just-created log whose job lost the enqueue race (the winning
    job references the winner's log)."""
    log = await db.get(MessageLog, log_id)
    if log is not None:
        await db.delete(log)
        await db.commit()


async def list_message_logs(db: AsyncSession, school_id: str) -> List[MessageLog]:
    query = (
        select(MessageLog)
        .filter(MessageLog.school_id == UUID(school_id))
        .order_by(MessageLog.created_at.desc())
    )
    return (await db.execute(query)).scalars().all()


# --- EVENTS ---
async def create_event(db: AsyncSession, school_id: str, event_in: EventCreate) -> Event:
    return await crud_event.create(db, obj_in=event_in, school_id=school_id)


async def list_events(
    db: AsyncSession,
    school_id: str,
    role: str,
    month: Optional[int],
    year: Optional[int],
) -> List[Event]:
    # Audience comes from the caller's role (like polls/notices/galleries).
    tags = _audience_tags(role)
    query = select(Event).filter(Event.school_id == UUID(school_id))
    if tags is not None:
        query = query.filter(func.coalesce(Event.target_audience, "All").in_(tags))
    # Month/year filter for the UI calendar view
    if month and year:
        query = query.filter(
            extract("month", Event.start_date) == month,
            extract("year", Event.start_date) == year,
        )
    query = query.order_by(Event.start_date)
    return (await db.execute(query)).scalars().all()


# --- POLLS ---
async def list_polls(
    db: AsyncSession, school_id: str, role: str, user_id: str
) -> List[PollResponse]:
    """Active polls visible to the caller (audience 'All' or their role's audience), with
    per-option vote counts and the option the caller chose (if any)."""
    tags = _audience_tags(role)
    poll_q = select(Poll).filter(
        Poll.school_id == UUID(school_id),
        Poll.is_active == True,  # noqa: E712
        Poll.is_deleted == False,  # noqa: E712
    )
    if tags is not None:
        poll_q = poll_q.filter(Poll.target_audience.in_(tags))
    polls = (await db.execute(poll_q.order_by(Poll.created_at.desc()))).scalars().all()
    if not polls:
        return []
    poll_ids = [p.id for p in polls]
    options = (
        (
            await db.execute(
                select(PollOption)
                .filter(PollOption.poll_id.in_(poll_ids))
                .order_by(PollOption.position)
            )
        )
        .scalars()
        .all()
    )
    count_rows = (
        await db.execute(
            select(PollVote.option_id, func.count())
            .filter(PollVote.poll_id.in_(poll_ids))
            .group_by(PollVote.option_id)
        )
    ).all()
    counts = {oid: c for oid, c in count_rows}
    my_rows = (
        await db.execute(
            select(PollVote.poll_id, PollVote.option_id).filter(
                PollVote.poll_id.in_(poll_ids), PollVote.user_id == UUID(user_id)
            )
        )
    ).all()
    my_vote = {pid: oid for pid, oid in my_rows}
    opts_by_poll: dict = {}
    for o in options:
        opts_by_poll.setdefault(o.poll_id, []).append(o)

    data = []
    for p in polls:
        opt_resp = [
            PollOptionResponse(id=o.id, text=o.text, votes=int(counts.get(o.id, 0)))
            for o in opts_by_poll.get(p.id, [])
        ]
        data.append(
            PollResponse(
                id=p.id,
                question=p.question,
                target_audience=p.target_audience,
                is_active=p.is_active,
                closes_at=p.closes_at,
                options=opt_resp,
                total_votes=sum(r.votes for r in opt_resp),
                my_option_id=my_vote.get(p.id),
            )
        )
    return data


async def vote_poll(
    db: AsyncSession,
    school_id: str,
    poll_id: UUID,
    vote_in: PollVoteCreate,
    role: str,
    user_id: str,
) -> None:
    """Cast one vote. Tenant + audience checked; a user may vote at most once per poll."""
    poll = (
        (
            await db.execute(
                select(Poll).filter(Poll.id == poll_id, Poll.school_id == UUID(school_id))
            )
        )
        .scalars()
        .first()
    )
    if not poll or poll.is_deleted or not poll.is_active:
        raise HTTPException(status_code=404, detail="Poll not found or closed.")
    vote_tags = _audience_tags(role)
    if vote_tags is not None and poll.target_audience not in vote_tags:
        raise HTTPException(status_code=403, detail="This poll isn't open to you.")
    option = (
        (
            await db.execute(
                select(PollOption).filter(
                    PollOption.id == vote_in.option_id, PollOption.poll_id == poll_id
                )
            )
        )
        .scalars()
        .first()
    )
    if not option:
        raise HTTPException(status_code=400, detail="Invalid option for this poll.")
    existing = (
        (
            await db.execute(
                select(PollVote).filter(
                    PollVote.poll_id == poll_id, PollVote.user_id == UUID(user_id)
                )
            )
        )
        .scalars()
        .first()
    )
    if existing:
        raise HTTPException(status_code=400, detail="You have already voted in this poll.")
    db.add(
        PollVote(
            school_id=UUID(school_id),
            poll_id=poll_id,
            option_id=vote_in.option_id,
            user_id=UUID(user_id),
        )
    )
    try:
        await db.commit()
    except IntegrityError:
        # Lost a concurrent double-vote race: the unique backstop fired.
        # Roll back and report the same outcome as the check above (400),
        # never a 500 — the winner recorded this user's single vote.
        await db.rollback()
        raise HTTPException(status_code=400, detail="You have already voted in this poll.")


# --- GALLERIES ---
async def list_galleries(db: AsyncSession, school_id: str, role: str) -> List[GalleryResponse]:
    """Published galleries visible to the caller, with photo counts + a cover (the gallery
    cover_url or its first photo)."""
    tags = _audience_tags(role)
    gal_q = select(Gallery).filter(
        Gallery.school_id == UUID(school_id),
        Gallery.is_published == True,  # noqa: E712
        Gallery.is_deleted == False,  # noqa: E712
    )
    if tags is not None:
        gal_q = gal_q.filter(Gallery.target_audience.in_(tags))
    gals = (await db.execute(gal_q.order_by(Gallery.created_at.desc()))).scalars().all()
    if not gals:
        return []
    gids = [g.id for g in gals]
    count_rows = (
        await db.execute(
            select(GalleryPhoto.gallery_id, func.count())
            .filter(GalleryPhoto.gallery_id.in_(gids))
            .group_by(GalleryPhoto.gallery_id)
        )
    ).all()
    counts = {gid: c for gid, c in count_rows}
    first_photo: dict = {}
    if any(not g.cover_url for g in gals):
        photos = (
            (
                await db.execute(
                    select(GalleryPhoto)
                    .filter(GalleryPhoto.gallery_id.in_(gids))
                    .order_by(GalleryPhoto.position)
                )
            )
            .scalars()
            .all()
        )
        for p in photos:
            first_photo.setdefault(p.gallery_id, p.image_url)
    return [
        GalleryResponse(
            id=g.id,
            title=g.title,
            description=g.description,
            cover_url=g.cover_url or first_photo.get(g.id),
            event_date=g.event_date,
            photo_count=int(counts.get(g.id, 0)),
        )
        for g in gals
    ]


async def get_gallery_detail(
    db: AsyncSession, school_id: str, role: str, gallery_id: UUID
) -> GalleryDetailResponse:
    tags = _audience_tags(role)
    g = (
        (
            await db.execute(
                select(Gallery).filter(
                    Gallery.id == gallery_id, Gallery.school_id == UUID(school_id)
                )
            )
        )
        .scalars()
        .first()
    )
    if (
        not g
        or g.is_deleted
        or not g.is_published
        or (tags is not None and g.target_audience not in tags)
    ):
        raise HTTPException(status_code=404, detail="Gallery not found.")
    photos = (
        (
            await db.execute(
                select(GalleryPhoto)
                .filter(GalleryPhoto.gallery_id == gallery_id)
                .order_by(GalleryPhoto.position)
            )
        )
        .scalars()
        .all()
    )
    return GalleryDetailResponse(
        id=g.id,
        title=g.title,
        description=g.description,
        event_date=g.event_date,
        photos=[GalleryPhotoResponse.model_validate(p) for p in photos],
    )
