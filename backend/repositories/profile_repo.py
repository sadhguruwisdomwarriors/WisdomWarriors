from typing import Optional, Sequence
from sqlalchemy import select, func, or_, update, delete
from sqlalchemy.ext.asyncio import AsyncSession
from backend.models.profile import Profile
from backend.models.post import Post
from backend.models.profile_snapshot import ProfileSnapshot
from backend.models.profile_handle_history import ProfileHandleHistory
from backend.models.scrape_profile import ScrapeProfile
from backend.models.micro_unit_channel import MicroUnitChannel
from backend.models.monthly_channel_metric import MonthlyChannelMetric


def is_numeric_ig_id(val: Optional[str]) -> bool:
    """Return True if val looks like a real Instagram numeric user ID (>=6 digits)."""
    s = str(val or "").strip()
    return bool(s and s.isdigit() and len(s) >= 6)


async def sync_channel_handles_by_identity(
    db: AsyncSession,
    profile_id: str,
    new_username: str,
    old_username: Optional[str] = None,
) -> None:
    """Cascade a profile handle update into micro_unit_channels and monthly_channel_metrics."""
    clean_pid = str(profile_id or "").strip()
    clean_new = (new_username or "").strip().lstrip("@")
    if not clean_new:
        return
    new_lower = clean_new.lower()
    old_lower = (old_username or "").strip().lstrip("@").lower()
    alias_lowers = {h for h in (old_lower, new_lower) if h}

    if is_numeric_ig_id(clean_pid):
        await record_handle_history(db, clean_pid, clean_new)
        if old_lower:
            await record_handle_history(db, clean_pid, old_lower)
        # Also gather all known historical aliases for this numeric ID
        hist_res = await db.execute(
            select(ProfileHandleHistory.handle).where(ProfileHandleHistory.profile_id == clean_pid)
        )
        for (h_val,) in hist_res.all():
            if h_val:
                alias_lowers.add(h_val.strip().lstrip("@").lower())

    conds = [func.lower(MicroUnitChannel.username).in_(alias_lowers)]
    if is_numeric_ig_id(clean_pid):
        conds.append(MicroUnitChannel.instagram_id == clean_pid)

    mu_res = await db.execute(
        select(MicroUnitChannel).where(
            func.upper(MicroUnitChannel.platform) == "INSTAGRAM",
            or_(*conds),
        )
    )
    for ch in mu_res.scalars().all():
        if is_numeric_ig_id(clean_pid):
            ch.instagram_id = clean_pid
        ch.username = clean_new
        ch.channel_handle = f"@{clean_new}"
        cur_title = (ch.channel_title or "").strip()
        cur_title_lower = cur_title.lstrip("@").lower()
        if not cur_title or cur_title_lower in alias_lowers:
            ch.channel_title = f"@{clean_new}"

    if is_numeric_ig_id(clean_pid):
        mcm_res = await db.execute(
            select(MonthlyChannelMetric).where(MonthlyChannelMetric.instagram_id == clean_pid)
        )
        for m in mcm_res.scalars().all():
            m.username = clean_new
    await db.flush()


async def resolve_ig_identity(
    db: AsyncSession,
    raw_handle: str,
    raw_id: Optional[str] = None,
) -> tuple[Optional[str], str, Optional[str]]:
    """
    Resolve (numeric_instagram_id, latest_handle, full_name) from profiles,
    profile_handle_history, and scrape_profiles.
    """
    clean_handle = (raw_handle or "").strip().lstrip("@")
    clean_lower = clean_handle.lower()
    raw_id_str = str(raw_id or "").strip()

    profile: Optional[Profile] = None
    if is_numeric_ig_id(raw_id_str):
        profile = await db.get(Profile, raw_id_str)
    if profile is None and clean_lower:
        profile = await get_profile_by_handle_or_history(db, clean_lower)

    if profile is not None:
        prof_id = str(profile.id).strip()
        latest_handle = (profile.username or clean_handle).strip().lstrip("@")
        if is_numeric_ig_id(prof_id):
            return prof_id, latest_handle, profile.full_name

    # Check ScrapeProfile for an existing numeric instagram_id / instagram_user_id
    sp_conds = []
    if clean_lower:
        sp_conds.append(func.lower(ScrapeProfile.username) == clean_lower)
    if is_numeric_ig_id(raw_id_str):
        sp_conds.append(ScrapeProfile.instagram_id == raw_id_str)
        sp_conds.append(ScrapeProfile.instagram_user_id == raw_id_str)

    if sp_conds:
        sp_res = await db.execute(select(ScrapeProfile).where(or_(*sp_conds)).limit(1))
        sp = sp_res.scalars().first()
        if sp is not None:
            for cand in (sp.instagram_id, sp.instagram_user_id):
                if is_numeric_ig_id(cand):
                    prof_by_sp = await db.get(Profile, str(cand).strip())
                    if prof_by_sp is not None:
                        return str(prof_by_sp.id).strip(), (prof_by_sp.username or clean_handle).strip().lstrip("@"), prof_by_sp.full_name
                    return str(cand).strip(), (sp.username or clean_handle).strip().lstrip("@"), None

    return None, clean_handle, (profile.full_name if profile is not None else None)


async def record_handle_history(db: AsyncSession, profile_id: str, handle: str) -> None:
    clean_handle = (handle or "").strip().lstrip("@").lower()
    if not clean_handle or not profile_id or is_numeric_ig_id(clean_handle):
        return
    existing = await db.execute(
        select(ProfileHandleHistory)
        .where(ProfileHandleHistory.profile_id == profile_id)
        .where(func.lower(ProfileHandleHistory.handle) == clean_handle)
        .limit(1)
    )
    if existing.scalar_one_or_none() is None:
        db.add(ProfileHandleHistory(profile_id=profile_id, handle=clean_handle))
        await db.flush()


async def upsert_profile(db: AsyncSession, data: dict) -> Profile:
    profile_id = str(data.get("id", "")).strip()
    new_username = data.get("username", "").strip()

    # Release unique username if held by a different profile row (legacy non-numeric stub or old owner)
    legacy_stubs_to_delete: list[Profile] = []
    if profile_id and new_username:
        conf_res = await db.execute(
            select(Profile).where(
                func.lower(Profile.username) == new_username.lower(),
                Profile.id != profile_id,
            )
        )
        conflicts = list(conf_res.scalars().all())
        if conflicts:
            for conf in conflicts:
                conf_id = str(conf.id).strip()
                if conf.username:
                    await record_handle_history(db, conf_id, conf.username)
                conf.username = f"{new_username}__stale_{conf_id}"
                if not is_numeric_ig_id(conf_id):
                    legacy_stubs_to_delete.append(conf)
            await db.flush()

    old_username: Optional[str] = None
    profile = await db.get(Profile, profile_id) if profile_id else None
    if profile is None:
        profile = Profile(**data)
        db.add(profile)
    else:
        old_username = profile.username
        for k, v in data.items():
            setattr(profile, k, v)
        if old_username:
            await record_handle_history(db, profile_id, old_username)

    await db.flush()

    # Merge any legacy non-numeric stub references into the canonical numeric profile row
    if profile_id and legacy_stubs_to_delete:
        for stub in legacy_stubs_to_delete:
            stub_id = str(stub.id).strip()
            await db.execute(
                update(Post).where(Post.profile_id == stub_id).values(profile_id=profile_id)
            )
            await db.execute(
                update(ProfileSnapshot)
                .where(ProfileSnapshot.profile_id == stub_id)
                .values(profile_id=profile_id)
            )
            hist_rows = (
                await db.execute(
                    select(ProfileHandleHistory).where(ProfileHandleHistory.profile_id == stub_id)
                )
            ).scalars().all()
            for hr in hist_rows:
                if hr.handle:
                    await record_handle_history(db, profile_id, hr.handle)
            await db.execute(
                delete(ProfileHandleHistory).where(ProfileHandleHistory.profile_id == stub_id)
            )
            await db.delete(stub)
        await db.flush()

    if profile_id and new_username:
        await record_handle_history(db, profile_id, new_username)
        if is_numeric_ig_id(profile_id):
            await sync_channel_handles_by_identity(
                db,
                profile_id=profile_id,
                new_username=new_username,
                old_username=old_username,
            )
    return profile


async def get_profile_by_username(db: AsyncSession, username: str) -> Optional[Profile]:
    clean_name = (username or "").strip().lstrip("@").lower()
    result = await db.execute(select(Profile).where(func.lower(Profile.username) == clean_name))
    return result.scalar_one_or_none()


async def get_profile_by_handle_or_history(db: AsyncSession, handle: str) -> Optional[Profile]:
    clean_handle = (handle or "").strip().lstrip("@").lower()
    if not clean_handle:
        return None

    # First check profiles.username
    direct_match = await get_profile_by_username(db, clean_handle)
    if direct_match is not None:
        return direct_match

    # Second check profile_handle_history table
    history_match = await db.execute(
        select(ProfileHandleHistory.profile_id)
        .where(func.lower(ProfileHandleHistory.handle) == clean_handle)
        .limit(1)
    )
    profile_id = history_match.scalar_one_or_none()
    if profile_id:
        return await db.get(Profile, profile_id)
    return None


async def list_profiles(
    db: AsyncSession,
    search: Optional[str] = None,
    verified: Optional[bool] = None,
    business: Optional[bool] = None,
    followers_min: Optional[int] = None,
    followers_max: Optional[int] = None,
    category: Optional[str] = None,
    sort: str = "followers_count",
    limit: int = 50,
    offset: int = 0,
) -> tuple[Sequence[Profile], int]:
    q = select(Profile)
    if search:
        term = f"%{search}%"
        q = q.where(or_(Profile.username.ilike(term), Profile.full_name.ilike(term)))
    if verified is not None:
        q = q.where(Profile.is_verified == verified)
    if business is not None:
        q = q.where(Profile.is_business_account == business)
    if followers_min is not None:
        q = q.where(Profile.followers_count >= followers_min)
    if followers_max is not None:
        q = q.where(Profile.followers_count <= followers_max)
    if category:
        q = q.where(Profile.business_category == category)

    count_result = await db.execute(select(func.count()).select_from(q.subquery()))
    total = count_result.scalar_one()

    sort_col = getattr(Profile, sort, Profile.followers_count)
    q = q.order_by(sort_col.desc()).limit(limit).offset(offset)
    result = await db.execute(q)
    return result.scalars().all(), total


async def get_snapshots(db: AsyncSession, profile_id: str) -> Sequence[ProfileSnapshot]:
    result = await db.execute(
        select(ProfileSnapshot)
        .where(ProfileSnapshot.profile_id == profile_id)
        .order_by(ProfileSnapshot.scraped_at)
    )
    return result.scalars().all()


async def insert_snapshot(db: AsyncSession, data: dict) -> ProfileSnapshot:
    snap = ProfileSnapshot(**data)
    db.add(snap)
    await db.flush()
    return snap
