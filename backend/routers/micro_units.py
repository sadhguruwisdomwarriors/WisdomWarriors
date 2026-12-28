import asyncio
import logging
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete
from typing import List, Optional
from collections import defaultdict
from backend.db.engine import AsyncSessionLocal, get_db
from backend.models.user import User
from backend.models.micro_unit import MicroUnit
from backend.models.micro_unit_creator import MicroUnitCreator
from backend.models.micro_unit_channel import MicroUnitChannel
from backend.models.monthly_channel_metric import MonthlyChannelMetric
from backend.models.scrape_run import ScrapeRun
from backend.models.profile import Profile
from backend.models.profile_handle_history import ProfileHandleHistory
from backend.models.scrape_profile import ScrapeProfile
from backend.models.post_snapshot import PostSnapshot
from backend.config import get_settings
from backend.repositories import profile_repo
from backend.services.auth_service import get_current_user, require_admin, require_admin_or_mu_lead, get_optional_user
from backend.services.handle_validation_service import validate_and_resolve_handles
from backend.services.monthly_calculation_service import calculate_monthly_metrics
from backend.services.youtube_read_service import fetch_available_youtube_channels, calculate_youtube_monthly_metrics

router = APIRouter(prefix="/api/micro-units", tags=["micro-units"])
logger = logging.getLogger(__name__)

_AUTO_REFRESH_COOLDOWN = timedelta(hours=6)
_AUTO_REFRESH_LAST_AT: dict[str, datetime] = {}
_AUTO_REFRESH_IN_FLIGHT: set[str] = set()
_AUTO_REFRESH_TASKS: set[asyncio.Task] = set()

class MicroUnitCreate(BaseModel):
    unit_number: int
    name: str

class MicroUnitUpdate(BaseModel):
    name: Optional[str] = None
    poc_user_id: Optional[int] = None

class CreatorAdd(BaseModel):
    name: str

class ChannelAdd(BaseModel):
    creator_id: Optional[int] = None
    platform: Optional[str] = "INSTAGRAM" # "INSTAGRAM" or "YOUTUBE"
    username: str
    instagram_id: Optional[str] = None
    creator_name: Optional[str] = None
    channel_title: Optional[str] = None
    channel_handle: Optional[str] = None


class RefreshHandlesRequest(BaseModel):
    unit_id: Optional[int] = None
    apify_token: Optional[str] = None
    resolve_all_ig: bool = True

class MonthCalculation(BaseModel):
    month: int
    snapshot1_run_id: Optional[int] = None
    snapshot2_run_id: Optional[int] = None

class CalculateRequest(BaseModel):
    year: int
    months: List[MonthCalculation]

async def check_unit_access(unit_id: int, user: Optional[User], db: AsyncSession) -> MicroUnit:
    result = await db.execute(select(MicroUnit).where(MicroUnit.id == unit_id))
    unit = result.scalars().first()
    if not unit:
        raise HTTPException(status_code=404, detail="Micro Unit not found")
    if user and user.role not in ("ADMIN", "MU_LEAD") and unit.poc_user_id != user.id:
        raise HTTPException(status_code=403, detail="You do not have permission to access or modify this Micro Unit")
    return unit

async def auto_calculate_unit_metrics_helper(unit_id: int, db: AsyncSession):
    """
    Automatically calculates monthly metrics for all distinct year_month configurations
    previously recorded in monthly_channel_metrics (or default Aug 2026 runs 97/111).
    """
    existing_metrics_res = await db.execute(
        select(
            MonthlyChannelMetric.year_month,
            MonthlyChannelMetric.snapshot1_run_id,
            MonthlyChannelMetric.snapshot2_run_id
        ).distinct()
    )
    metric_configs = existing_metrics_res.all()
    if not metric_configs:
        metric_configs = [("2026-08", 97, 111)]
    
    for ym, s1, s2 in metric_configs:
        try:
            parts = ym.split("-")
            y, m = int(parts[0]), int(parts[1])
            if s1 and s2:
                await calculate_monthly_metrics(db, y, m, s1, s2)
        except Exception as e:
            print(f"Auto-calc warning for {ym}: {e}")

async def _load_ig_lookup(db: AsyncSession):
    """Load Profile and ProfileHandleHistory lookup tables for fast handle/ID resolution."""
    prof_res = await db.execute(select(Profile))
    profs = prof_res.scalars().all()
    prof_by_id = {str(p.id).strip(): p for p in profs if p.id}
    prof_by_lower = {p.username.strip().lstrip("@").lower(): p for p in profs if p.username}

    hist_res = await db.execute(select(ProfileHandleHistory))
    hist_by_lower: dict[str, str] = {}
    aliases_by_pid: dict[str, set[str]] = defaultdict(set)
    for h_row in hist_res.scalars().all():
        if h_row.handle and h_row.profile_id:
            hl = h_row.handle.strip().lstrip("@").lower()
            pid = str(h_row.profile_id).strip()
            hist_by_lower[hl] = pid
            aliases_by_pid[pid].add(hl)
    for p in profs:
        if p.id and p.username:
            aliases_by_pid[str(p.id).strip()].add(p.username.strip().lstrip("@").lower())
    return prof_by_id, prof_by_lower, hist_by_lower, aliases_by_pid


async def _build_yt_live_map() -> dict[str, dict[str, str]]:
    """Build lookup from YouTube channel ID / internal ID / handle / title to live metadata."""
    yt_map: dict[str, dict[str, str]] = {}
    try:
        for yc in await fetch_available_youtube_channels():
            uc_id = str(yc.get("youtube_channel_id") or yc.get("id") or "").strip()
            title = str(yc.get("title") or "").strip()
            custom_url = str(yc.get("custom_url") or "").strip()
            if custom_url and not custom_url.startswith("@"):
                custom_url = f"@{custom_url}"
            info = {
                "youtube_channel_id": uc_id,
                "title": title or custom_url or uc_id,
                "custom_url": custom_url,
            }
            for raw_k in (yc.get("youtube_channel_id"), yc.get("id"), custom_url, custom_url.lstrip("@"), title):
                k = str(raw_k or "").strip()
                if k:
                    yt_map[k] = info
                    yt_map[k.lower()] = info
    except Exception:
        pass
    return yt_map


def _lookup_yt_live(yt_map: dict[str, dict[str, str]], ch: MicroUnitChannel) -> Optional[dict[str, str]]:
    for cand in (ch.username, ch.instagram_id, getattr(ch, "channel_handle", None), getattr(ch, "channel_title", None)):
        s = str(cand or "").strip()
        if not s:
            continue
        hit = yt_map.get(s) or yt_map.get(s.lower()) or yt_map.get(s.lstrip("@").lower())
        if hit:
            return hit
    return None


async def _sync_unit_channels_from_live_sources(
    db: AsyncSession,
    channels: list[MicroUnitChannel],
    prof_by_id: dict[str, Profile],
    prof_by_lower: dict[str, Profile],
    hist_by_lower: dict[str, str],
    yt_map: dict[str, dict[str, str]],
) -> tuple[int, int]:
    """Persist any resolved Instagram or YouTube handle/title updates back to micro_unit_channels."""
    updated_ig = 0
    updated_yt = 0
    dirty = False

    for c in channels:
        plat = (getattr(c, "platform", "INSTAGRAM") or "INSTAGRAM").upper()
        if plat == "INSTAGRAM":
            cur_pid = str(c.instagram_id or "").strip()
            prof = prof_by_id.get(cur_pid) if profile_repo.is_numeric_ig_id(cur_pid) else None
            if prof is None and c.username:
                cl = c.username.strip().lstrip("@").lower()
                prof = prof_by_lower.get(cl) or prof_by_id.get(hist_by_lower.get(cl, ""))
            if prof is not None and profile_repo.is_numeric_ig_id(prof.id):
                live_pid = str(prof.id).strip()
                live_uname = (prof.username or c.username or "").strip().lstrip("@")
                live_handle = f"@{live_uname}" if live_uname else None
                if (
                    str(c.instagram_id or "").strip() != live_pid
                    or (live_uname and (c.username or "").strip().lower() != live_uname.lower())
                    or (live_handle and getattr(c, "channel_handle", None) != live_handle)
                ):
                    c.instagram_id = live_pid
                    if live_uname:
                        c.username = live_uname
                        c.channel_handle = live_handle
                        c.channel_title = live_handle
                    updated_ig += 1
                    dirty = True
        else:
            yt_info = _lookup_yt_live(yt_map, c)
            if yt_info:
                live_uc_id = yt_info["youtube_channel_id"]
                live_title = yt_info["title"]
                live_handle = yt_info["custom_url"]
                if (
                    (live_uc_id and (c.username or "").strip() != live_uc_id)
                    or (live_uc_id and (c.instagram_id or "").strip() != live_uc_id)
                    or (live_title and (c.channel_title or "").strip() != live_title)
                    or (live_handle and (getattr(c, "channel_handle", None) or "").strip() != live_handle)
                ):
                    if live_uc_id:
                        c.username = live_uc_id
                        c.instagram_id = live_uc_id
                    if live_title:
                        c.channel_title = live_title
                    if live_handle:
                        c.channel_handle = live_handle
                    updated_yt += 1
                    dirty = True

    if dirty:
        try:
            await db.commit()
        except Exception:
            await db.rollback()
    return updated_ig, updated_yt


def _collect_ig_lookup_targets(channels: list[MicroUnitChannel], only_missing_numeric: bool = False) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for c in channels:
        if (getattr(c, "platform", "INSTAGRAM") or "INSTAGRAM").upper() != "INSTAGRAM":
            continue
        has_num = profile_repo.is_numeric_ig_id(c.instagram_id)
        if only_missing_numeric and has_num:
            continue
        cand = str(c.instagram_id).strip() if has_num else (c.username or "").strip().lstrip("@")
        if cand and cand.lower() not in seen:
            seen.add(cand.lower())
            targets.append(cand)
    return targets


async def _run_background_ig_refresh(scope_key: str, targets: list[str], apify_token: str) -> None:
    try:
        async with AsyncSessionLocal() as bg_db:
            await validate_and_resolve_handles(bg_db, targets, apify_token=apify_token, force_live=True)
    except Exception as exc:
        logger.warning("Background Micro Unit IG handle refresh (%s) failed: %s", scope_key, exc)
    finally:
        _AUTO_REFRESH_IN_FLIGHT.discard(scope_key)


def _schedule_stale_ig_refresh_if_needed(
    scope_key: str,
    channels: list[MicroUnitChannel],
    prof_by_id: dict[str, Profile],
) -> None:
    effective_token = (get_settings().apify_token or "").strip()
    if not effective_token or not channels or scope_key in _AUTO_REFRESH_IN_FLIGHT:
        return
    now = datetime.now(timezone.utc)
    last_at = _AUTO_REFRESH_LAST_AT.get(scope_key)
    if last_at and (now - last_at) < _AUTO_REFRESH_COOLDOWN:
        return

    stale_cutoff = now - _AUTO_REFRESH_COOLDOWN
    stale_channels: list[MicroUnitChannel] = []
    for c in channels:
        if (getattr(c, "platform", "INSTAGRAM") or "INSTAGRAM").upper() != "INSTAGRAM":
            continue
        pid = str(c.instagram_id or "").strip()
        prof = prof_by_id.get(pid) if profile_repo.is_numeric_ig_id(pid) else None
        if prof is None or not prof.last_updated_at:
            stale_channels.append(c)
            continue
        last_upd = prof.last_updated_at
        if last_upd.tzinfo is None:
            last_upd = last_upd.replace(tzinfo=timezone.utc)
        if last_upd < stale_cutoff:
            stale_channels.append(c)

    targets = _collect_ig_lookup_targets(stale_channels)
    if not targets:
        _AUTO_REFRESH_LAST_AT[scope_key] = now
        return

    _AUTO_REFRESH_LAST_AT[scope_key] = now
    _AUTO_REFRESH_IN_FLIGHT.add(scope_key)
    task = asyncio.create_task(_run_background_ig_refresh(scope_key, targets, effective_token))
    _AUTO_REFRESH_TASKS.add(task)
    task.add_done_callback(_AUTO_REFRESH_TASKS.discard)


@router.get("")
async def list_micro_units(db: AsyncSession = Depends(get_db), current_user: Optional[User] = Depends(get_optional_user)):
    query = select(MicroUnit).order_by(MicroUnit.unit_number.asc())
    if current_user and current_user.role == "POC":
        query = query.where(MicroUnit.poc_user_id == current_user.id)
    result = await db.execute(query)
    units = result.scalars().all()

    prof_by_id, prof_by_lower, hist_by_lower, _ = await _load_ig_lookup(db)
    yt_live_map = await _build_yt_live_map()

    unit_ids = [u.id for u in units]
    all_creators_by_unit: dict[int, list[MicroUnitCreator]] = defaultdict(list)
    all_channels_by_unit: dict[int, list[MicroUnitChannel]] = defaultdict(list)
    all_channels: list[MicroUnitChannel] = []
    if unit_ids:
        cr_res = await db.execute(
            select(MicroUnitCreator).where(MicroUnitCreator.micro_unit_id.in_(unit_ids)).order_by(MicroUnitCreator.name.asc())
        )
        for cr in cr_res.scalars().all():
            all_creators_by_unit[cr.micro_unit_id].append(cr)

        ch_res = await db.execute(
            select(MicroUnitChannel).where(MicroUnitChannel.micro_unit_id.in_(unit_ids))
        )
        for ch in ch_res.scalars().all():
            all_channels_by_unit[ch.micro_unit_id].append(ch)
            all_channels.append(ch)

    if all_channels:
        await _sync_unit_channels_from_live_sources(db, all_channels, prof_by_id, prof_by_lower, hist_by_lower, yt_live_map)
        _schedule_stale_ig_refresh_if_needed("all", all_channels, prof_by_id)

    poc_ids = {u.poc_user_id for u in units if u.poc_user_id}
    users_by_id: dict[int, User] = {}
    if poc_ids:
        u_res = await db.execute(select(User).where(User.id.in_(poc_ids)))
        for u_obj in u_res.scalars().all():
            users_by_id[u_obj.id] = u_obj

    response = []
    for unit in units:
        creators = all_creators_by_unit.get(unit.id, [])
        channels = all_channels_by_unit.get(unit.id, [])

        poc = None
        poc_name = None
        if unit.poc_user_id and unit.poc_user_id in users_by_id:
            user = users_by_id[unit.poc_user_id]
            poc_name = user.full_name
            poc = {"id": user.id, "full_name": user.full_name, "email": user.email}

        ch_list_out = []
        for c in channels:
            plat = getattr(c, "platform", "INSTAGRAM") or "INSTAGRAM"
            disp_ig_id = c.instagram_id
            disp_username = c.username
            disp_title = getattr(c, "channel_title", None) or c.username
            disp_handle = getattr(c, "channel_handle", None)
            if plat.upper() == "INSTAGRAM":
                if not disp_handle and disp_username:
                    disp_handle = f"@{disp_username.lstrip('@')}"
            else:
                yt_info = _lookup_yt_live(yt_live_map, c)
                if yt_info:
                    if yt_info["title"]:
                        disp_title = yt_info["title"]
                    if yt_info["custom_url"]:
                        disp_handle = yt_info["custom_url"]
            ch_list_out.append({
                "id": c.id,
                "creator_id": getattr(c, "creator_id", None),
                "platform": plat,
                "instagram_id": disp_ig_id,
                "username": disp_username,
                "channel_title": disp_title,
                "channel_handle": disp_handle,
                "creator_name": c.creator_name or disp_username
            })

        response.append({
            "id": unit.id,
            "unit_number": unit.unit_number,
            "name": unit.name,
            "status": unit.status,
            "poc_user_id": unit.poc_user_id,
            "poc_name": poc_name,
            "poc": poc,
            "creators": [{"id": cr.id, "name": cr.name} for cr in creators],
            "channels": ch_list_out,
        })
    return response


@router.post("/refresh-handles")
async def refresh_micro_unit_handles(
    body: Optional[RefreshHandlesRequest] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Refresh Instagram & YouTube channel handles/titles for Micro Units and persist updates.
    Uses Apify profile lookup for Instagram when an Apify token is configured/supplied,
    and reads latest title + custom_url (@handle) from the YouTube database.
    """
    req = body or RefreshHandlesRequest()
    if req.unit_id is not None:
        await check_unit_access(req.unit_id, current_user, db)
        stmt = select(MicroUnitChannel).where(MicroUnitChannel.micro_unit_id == req.unit_id)
    else:
        stmt = select(MicroUnitChannel)
        if current_user.role == "POC":
            unit_res = await db.execute(select(MicroUnit.id).where(MicroUnit.poc_user_id == current_user.id))
            allowed_ids = [r[0] for r in unit_res.all()]
            if not allowed_ids:
                return {"status": "ok", "updated_ig": 0, "updated_yt": 0, "apify_resolved": 0, "unresolved_ig": []}
            stmt = stmt.where(MicroUnitChannel.micro_unit_id.in_(allowed_ids))

    channels = list((await db.execute(stmt)).scalars().all())
    before_state = {
        c.id: (
            str(c.instagram_id or "").strip(),
            (c.username or "").strip().lower(),
            (getattr(c, "channel_handle", None) or "").strip().lower(),
            (getattr(c, "channel_title", None) or "").strip(),
        )
        for c in channels
    }
    prof_by_id, prof_by_lower, hist_by_lower, _ = await _load_ig_lookup(db)
    yt_live_map = await _build_yt_live_map()

    await _sync_unit_channels_from_live_sources(
        db, channels, prof_by_id, prof_by_lower, hist_by_lower, yt_live_map
    )

    # Refresh Instagram handles live via Apify (querying by permanent numeric ID when available)
    effective_token = (req.apify_token or "").strip() or (get_settings().apify_token or "").strip()
    ig_channels = [c for c in channels if (getattr(c, "platform", "INSTAGRAM") or "INSTAGRAM").upper() == "INSTAGRAM"]
    ig_targets = _collect_ig_lookup_targets(ig_channels, only_missing_numeric=not req.resolve_all_ig)

    apify_resolved = 0
    if effective_token and ig_targets:
        try:
            val_res = await validate_and_resolve_handles(
                db,
                ig_targets,
                apify_token=effective_token,
                force_live=True,
            )
            for item in val_res.get("results", []):
                if item.get("status") == "FOUND" and profile_repo.is_numeric_ig_id(item.get("instagram_id")):
                    apify_resolved += 1
                    live_u = (item.get("current_handle") or item.get("normalized_handle") or "").strip().lstrip("@")
                    sub_u = (item.get("submitted_handle") or "").strip().lstrip("@")
                    if live_u:
                        await profile_repo.sync_channel_handles_by_identity(
                            db,
                            profile_id=str(item["instagram_id"]).strip(),
                            new_username=live_u,
                            old_username=("" if profile_repo.is_numeric_ig_id(sub_u) else sub_u),
                        )
            await db.commit()
        except Exception as exc:
            logger.warning("Refresh handles Apify lookup warning: %s", exc)
            await db.rollback()

    # Reload after Apify pass so any newly upserted profiles also backfill legacy rows
    channels_after = list((await db.execute(stmt)).scalars().all())
    prof_by_id, prof_by_lower, hist_by_lower, _ = await _load_ig_lookup(db)
    await _sync_unit_channels_from_live_sources(
        db, channels_after, prof_by_id, prof_by_lower, hist_by_lower, yt_live_map
    )

    updated_ig_total = 0
    updated_yt_total = 0
    for c in channels_after:
        plat = (getattr(c, "platform", "INSTAGRAM") or "INSTAGRAM").upper()
        cur_state = (
            str(c.instagram_id or "").strip(),
            (c.username or "").strip().lower(),
            (getattr(c, "channel_handle", None) or "").strip().lower(),
            (getattr(c, "channel_title", None) or "").strip(),
        )
        if before_state.get(c.id) != cur_state:
            if plat == "INSTAGRAM":
                updated_ig_total += 1
            else:
                updated_yt_total += 1

    unresolved_ig = [
        c.username
        for c in channels_after
        if (getattr(c, "platform", "INSTAGRAM") or "INSTAGRAM").upper() == "INSTAGRAM"
        and not profile_repo.is_numeric_ig_id(c.instagram_id)
    ]

    return {
        "status": "ok",
        "updated_ig": updated_ig_total,
        "updated_yt": updated_yt_total,
        "apify_resolved": apify_resolved,
        "unresolved_ig": unresolved_ig,
    }

@router.post("")
async def create_micro_unit(request: MicroUnitCreate, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_admin_or_mu_lead)):
    unit = MicroUnit(unit_number=request.unit_number, name=request.name)
    db.add(unit)
    await db.commit()
    await db.refresh(unit)
    return unit

@router.put("/{id}")
async def update_micro_unit(id: int, request: MicroUnitUpdate, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_admin_or_mu_lead)):
    result = await db.execute(select(MicroUnit).where(MicroUnit.id == id))
    unit = result.scalars().first()
    if not unit:
        raise HTTPException(status_code=404, detail="Micro Unit not found")
    
    if request.name is not None:
        unit.name = request.name
    if request.poc_user_id is not None:
        unit.poc_user_id = request.poc_user_id
    await db.commit()
    return {"status": "updated"}

@router.delete("/{id}")
async def delete_micro_unit(id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_admin_or_mu_lead)):
    result = await db.execute(select(MicroUnit).where(MicroUnit.id == id))
    unit = result.scalars().first()
    if not unit:
        raise HTTPException(status_code=404, detail="Micro Unit not found")
    
    await db.delete(unit)
    await db.commit()
    return {"status": "deleted"}

@router.post("/{id}/creators")
async def add_creator(id: int, request: CreatorAdd, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    await check_unit_access(id, current_user, db)
    clean_name = request.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Creator name cannot be empty")
    creator = MicroUnitCreator(micro_unit_id=id, name=clean_name)
    db.add(creator)
    await db.commit()
    await db.refresh(creator)
    return {"id": creator.id, "name": creator.name, "micro_unit_id": creator.micro_unit_id}

@router.delete("/{id}/creators/{creator_id}")
async def delete_creator(id: int, creator_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    await check_unit_access(id, current_user, db)
    result = await db.execute(select(MicroUnitCreator).where(MicroUnitCreator.id == creator_id, MicroUnitCreator.micro_unit_id == id))
    creator = result.scalars().first()
    if not creator:
        raise HTTPException(status_code=404, detail="Creator not found")
    # Delete channels associated with this creator
    await db.execute(delete(MicroUnitChannel).where(MicroUnitChannel.creator_id == creator_id))
    await db.delete(creator)
    await db.commit()
    return {"status": "deleted"}

@router.get("/profiles")
async def list_available_profiles(
    exclude_assigned: bool = Query(True),
    db: AsyncSession = Depends(get_db),
):
    prof_by_id, prof_by_lower, hist_by_lower, aliases_by_pid = await _load_ig_lookup(db)
    assigned_ig_ids: set[str] = set()
    assigned_ig_usernames: set[str] = set()
    if exclude_assigned:
        assigned_res = await db.execute(select(MicroUnitChannel))
        for ch in assigned_res.scalars().all():
            if (getattr(ch, "platform", "INSTAGRAM") or "INSTAGRAM").upper() != "INSTAGRAM":
                continue
            pid_s = str(ch.instagram_id or "").strip()
            uname_l = (ch.username or "").strip().lstrip("@").lower()
            if profile_repo.is_numeric_ig_id(pid_s):
                assigned_ig_ids.add(pid_s)
                assigned_ig_usernames.update(aliases_by_pid.get(pid_s, set()))
            if uname_l:
                assigned_ig_usernames.add(uname_l)
                mapped_pid = hist_by_lower.get(uname_l)
                if mapped_pid:
                    assigned_ig_ids.add(mapped_pid)
                    assigned_ig_usernames.update(aliases_by_pid.get(mapped_pid, set()))

    profiles_dict = {}

    for p in prof_by_id.values():
        if p.username:
            u_clean = p.username.strip().lstrip("@")
            profiles_dict[u_clean.lower()] = {
                "id": str(p.id).strip(),
                "username": u_clean,
                "creator_name": p.full_name or u_clean
            }

    sp_result = await db.execute(select(ScrapeProfile).order_by(ScrapeProfile.username.asc()))
    for sp in sp_result.scalars().all():
        u_clean = (sp.username or "").strip().lstrip("@")
        u_key = u_clean.lower()
        if not u_key:
            continue
        # Prefer resolved latest Profile via username, handle history, or stored numeric IG ID
        prof = prof_by_lower.get(u_key) or prof_by_id.get(hist_by_lower.get(u_key, ""))
        if prof is None:
            for cand in (sp.instagram_id, sp.instagram_user_id):
                if profile_repo.is_numeric_ig_id(cand):
                    prof = prof_by_id.get(str(cand).strip())
                    if prof is not None:
                        break
        if prof is not None and prof.username and profile_repo.is_numeric_ig_id(prof.id):
            latest_u = prof.username.strip().lstrip("@")
            profiles_dict[latest_u.lower()] = {
                "id": str(prof.id).strip(),
                "username": latest_u,
                "creator_name": prof.full_name or latest_u
            }
            continue
        if u_key not in profiles_dict and u_key not in hist_by_lower:
            num_id = next((str(c).strip() for c in (sp.instagram_id, sp.instagram_user_id) if profile_repo.is_numeric_ig_id(c)), None)
            profiles_dict[u_key] = {
                "id": num_id or "",
                "username": u_clean,
                "creator_name": u_clean
            }

    # Include any distinct owner_usernames from post_snapshots that don't alias an existing profile
    ps_result = await db.execute(
        select(PostSnapshot.owner_username).where(PostSnapshot.owner_username.isnot(None)).distinct()
    )
    for row in ps_result.all():
        u_name = row[0]
        if u_name:
            u_clean = u_name.strip().lstrip("@")
            u_key = u_clean.lower()
            if u_key and u_key not in profiles_dict and u_key not in hist_by_lower:
                profiles_dict[u_key] = {
                    "id": u_clean,
                    "username": u_clean,
                    "creator_name": u_clean
                }

    def _is_assigned_ig(pid_val: str | None, uname_val: str | None) -> bool:
        if not exclude_assigned:
            return False
        pid_clean = str(pid_val or "").strip()
        u_clean_l = (uname_val or "").strip().lstrip("@").lower()
        if profile_repo.is_numeric_ig_id(pid_clean) and pid_clean in assigned_ig_ids:
            return True
        if u_clean_l and u_clean_l in assigned_ig_usernames:
            return True
        mapped_pid = hist_by_lower.get(u_clean_l, "") if u_clean_l else ""
        return bool(mapped_pid and mapped_pid in assigned_ig_ids)

    return sorted(
        [
            entry
            for entry in profiles_dict.values()
            if not _is_assigned_ig(entry.get("id"), entry.get("username"))
        ],
        key=lambda x: x["username"].lower(),
    )

@router.get("/youtube-channels")
async def list_available_yt_channels(
    exclude_assigned: bool = Query(True),
    db: AsyncSession = Depends(get_db),
):
    channels = await fetch_available_youtube_channels()
    if not exclude_assigned:
        return channels

    assigned_res = await db.execute(select(MicroUnitChannel))
    assigned_yt_keys: set[str] = set()
    for ch in assigned_res.scalars().all():
        if (getattr(ch, "platform", "INSTAGRAM") or "INSTAGRAM").upper() != "YOUTUBE":
            continue
        for cand in (ch.username, ch.instagram_id, getattr(ch, "channel_handle", None)):
            val = str(cand or "").strip().lower()
            if val:
                assigned_yt_keys.add(val)
                assigned_yt_keys.add(val.lstrip("@"))

    filtered = []
    for yc in channels:
        cands = (
            yc.get("youtube_channel_id"),
            yc.get("id"),
            yc.get("custom_url"),
            str(yc.get("custom_url") or "").lstrip("@"),
        )
        if any(str(v or "").strip().lower() in assigned_yt_keys for v in cands if v):
            continue
        filtered.append(yc)
    return filtered

@router.get("/configured-runs")
async def get_configured_runs(year: int = Query(...), db: AsyncSession = Depends(get_db)):
    prefix = f"{year}-"
    result = await db.execute(
        select(
            MonthlyChannelMetric.year_month,
            MonthlyChannelMetric.snapshot1_run_id,
            MonthlyChannelMetric.snapshot2_run_id
        )
        .where(MonthlyChannelMetric.year_month.startswith(prefix))
        .order_by(MonthlyChannelMetric.calculated_at.desc())
    )
    rows = result.all()
    configured = {}
    for row in rows:
        ym, s1, s2 = row
        try:
            m = int(ym.split("-")[1])
            if m not in configured and s1 is not None and s2 is not None:
                configured[m] = {
                    "snapshot1_run_id": s1,
                    "snapshot2_run_id": s2
                }
        except Exception:
            continue
    return configured

@router.post("/{id}/channels")
async def add_channel(id: int, request: ChannelAdd, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    await check_unit_access(id, current_user, db)
    platform = (request.platform or "INSTAGRAM").upper()
    clean_username = request.username.strip()
    if platform == "INSTAGRAM":
        clean_username = clean_username.lstrip("@")
    
    instagram_id = request.instagram_id
    creator_name = request.creator_name
    creator_id = request.creator_id
    channel_title = request.channel_title
    channel_handle = request.channel_handle
    
    # If creator_id is provided, get the creator name
    if creator_id:
        cr_res = await db.execute(select(MicroUnitCreator).where(MicroUnitCreator.id == creator_id))
        cr_obj = cr_res.scalars().first()
        if cr_obj:
            creator_name = cr_obj.name
    elif creator_name and creator_name.strip():
        # Check if creator already exists by name in this micro unit
        clean_cr_name = creator_name.strip()
        cr_res = await db.execute(select(MicroUnitCreator).where(MicroUnitCreator.micro_unit_id == id, MicroUnitCreator.name.ilike(clean_cr_name)))
        cr_obj = cr_res.scalars().first()
        if not cr_obj:
            cr_obj = MicroUnitCreator(micro_unit_id=id, name=clean_cr_name)
            db.add(cr_obj)
            await db.flush()
        creator_id = cr_obj.id
        creator_name = cr_obj.name
    
    if platform == "INSTAGRAM":
        resolved_pid, resolved_handle, resolved_full_name = await profile_repo.resolve_ig_identity(
            db, clean_username, instagram_id
        )
        # If not yet in profiles/history/scrape_profiles and Apify is configured, fetch live numeric ID
        if not resolved_pid and clean_username:
            apify_tok = (get_settings().apify_token or "").strip()
            if apify_tok:
                try:
                    val_res = await validate_and_resolve_handles(db, [clean_username], apify_token=apify_tok)
                    for item in val_res.get("results", []):
                        if item.get("status") == "FOUND" and profile_repo.is_numeric_ig_id(item.get("instagram_id")):
                            resolved_pid = str(item["instagram_id"]).strip()
                            resolved_handle = (item.get("current_handle") or clean_username).strip().lstrip("@")
                            break
                except Exception:
                    pass

        if resolved_handle:
            clean_username = resolved_handle
        if resolved_pid:
            instagram_id = resolved_pid
            channel_title = f"@{clean_username}"
            channel_handle = f"@{clean_username}"
        else:
            instagram_id = instagram_id if profile_repo.is_numeric_ig_id(instagram_id) else None
            if not channel_title:
                channel_title = f"@{clean_username}"
            if not channel_handle:
                channel_handle = f"@{clean_username}"

        if not creator_name:
            creator_name = resolved_full_name
    else:
        # YouTube
        yt_live_map = await _build_yt_live_map()
        yt_hit = yt_live_map.get(clean_username) or yt_live_map.get(clean_username.lower()) or yt_live_map.get(clean_username.lstrip("@").lower())
        if yt_hit:
            if yt_hit["youtube_channel_id"]:
                clean_username = yt_hit["youtube_channel_id"]
            if yt_hit["title"]:
                channel_title = yt_hit["title"]
            if yt_hit["custom_url"]:
                channel_handle = yt_hit["custom_url"]
        if not channel_title:
            channel_title = clean_username
        if not instagram_id or not str(instagram_id).startswith("UC"):
            instagram_id = clean_username

    channel = MicroUnitChannel(
        micro_unit_id=id,
        creator_id=creator_id,
        platform=platform,
        instagram_id=instagram_id,
        username=clean_username,
        channel_title=channel_title or clean_username,
        channel_handle=channel_handle,
        creator_name=creator_name or channel_title or clean_username
    )
    db.add(channel)
    await db.commit()
    await db.refresh(channel)
    return channel

@router.delete("/{id}/channels/{channel_id}")
async def remove_channel(id: int, channel_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    await check_unit_access(id, current_user, db)
    result = await db.execute(select(MicroUnitChannel).where(MicroUnitChannel.id == channel_id, MicroUnitChannel.micro_unit_id == id))
    channel = result.scalars().first()
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    
    await db.delete(channel)
    await db.commit()
    return {"status": "deleted"}

@router.post("/{id}/auto-calculate")
async def auto_calculate(id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    await check_unit_access(id, current_user, db)
    await auto_calculate_unit_metrics_helper(id, db)
    return {"status": "success", "message": "Calculated metrics successfully"}

@router.delete("/calculations")
async def clear_calculations(year: int = Query(...), month: Optional[int] = Query(None), db: AsyncSession = Depends(get_db), current_user: User = Depends(require_admin)):
    if month:
        year_month_str = f"{year}-{month:02d}"
        await db.execute(delete(MonthlyChannelMetric).where(MonthlyChannelMetric.year_month == year_month_str))
    else:
        prefix = f"{year}-"
        await db.execute(delete(MonthlyChannelMetric).where(MonthlyChannelMetric.year_month.startswith(prefix)))
    await db.commit()
    return {"status": "cleared"}

@router.post("/calculate")
async def calculate_metrics(request: CalculateRequest, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_admin)):
    submitted_months = set()
    results = []
    for m in request.months:
        if m.snapshot1_run_id is not None and m.snapshot2_run_id is not None:
            submitted_months.add(m.month)
            res = await calculate_monthly_metrics(db, request.year, m.month, m.snapshot1_run_id, m.snapshot2_run_id)
            results.append({"month": m.month, "result": res})
        elif (m.snapshot1_run_id is not None and m.snapshot2_run_id is None) or (m.snapshot1_run_id is None and m.snapshot2_run_id is not None):
            raise HTTPException(status_code=400, detail=f"Both snapshot1_run_id and snapshot2_run_id required for month {m.month}")
        
    # Delete records for any months of this year that are NOT in submitted_months
    for month_idx in range(1, 13):
        if month_idx not in submitted_months:
            year_month_str = f"{request.year}-{month_idx:02d}"
            await db.execute(
                delete(MonthlyChannelMetric).where(MonthlyChannelMetric.year_month == year_month_str)
            )
            
    await db.commit()
    return {"status": "completed", "results": results}

@router.get("/{id}/dashboard")
async def get_dashboard(id: int, year: int = Query(...), db: AsyncSession = Depends(get_db), current_user: Optional[User] = Depends(get_optional_user)):
    unit_result = await db.execute(select(MicroUnit).where(MicroUnit.id == id))
    unit = unit_result.scalars().first()
    if not unit:
        raise HTTPException(status_code=404, detail="Micro Unit not found")
        
    poc_name = None
    if unit.poc_user_id:
        user_result = await db.execute(select(User).where(User.id == unit.poc_user_id))
        user = user_result.scalars().first()
        if user:
            poc_name = user.full_name

    # Fetch explicit creators
    creators_res = await db.execute(
        select(MicroUnitCreator).where(MicroUnitCreator.micro_unit_id == id).order_by(MicroUnitCreator.name.asc())
    )
    explicit_creators = creators_res.scalars().all()

    channels_result = await db.execute(select(MicroUnitChannel).where(MicroUnitChannel.micro_unit_id == id))
    channels = list(channels_result.scalars().all())

    prof_by_id, prof_by_lower, hist_by_lower, aliases_by_pid = await _load_ig_lookup(db)
    yt_live_map = await _build_yt_live_map()
    if channels:
        await _sync_unit_channels_from_live_sources(db, channels, prof_by_id, prof_by_lower, hist_by_lower, yt_live_map)
        _schedule_stale_ig_refresh_if_needed(f"unit:{id}", channels, prof_by_id)
    
    # Identify available months from Instagram calculations
    available_months_set = set()
    prefix = f"{year}-"
    ig_metrics_res = await db.execute(
        select(MonthlyChannelMetric).where(MonthlyChannelMetric.year_month.startswith(prefix))
    )
    ig_all_metrics = ig_metrics_res.scalars().all()
    ig_metrics_map = defaultdict(dict) # [instagram_id or username][year_month] -> metric
    for m in ig_all_metrics:
        available_months_set.add(m.year_month)
        if m.instagram_id:
            ig_metrics_map[str(m.instagram_id).strip()][m.year_month] = m
            if str(m.instagram_id).startswith("sp_"):
                ig_metrics_map[str(m.instagram_id)[3:]][m.year_month] = m
        if m.username:
            clean_u = str(m.username).strip().lower().lstrip("@")
            ig_metrics_map[clean_u][m.year_month] = m

    available_months = sorted(list(available_months_set)) if available_months_set else []

    # Identify YouTube channels in this unit
    yt_channels = [c for c in channels if (getattr(c, "platform", "INSTAGRAM") or "INSTAGRAM").upper() == "YOUTUBE"]
    yt_channel_ids = [c.username for c in yt_channels]

    # Pre-calculate YouTube monthly metrics on-the-fly for available months
    yt_metrics_cache = {} # [year_month][channel_username] -> {views, video_count, title, custom_url}
    for ym in available_months:
        try:
            m_num = int(ym.split("-")[1])
            yt_res = await calculate_youtube_monthly_metrics(yt_channel_ids, year, m_num)
            yt_metrics_cache[ym] = yt_res
        except Exception:
            yt_metrics_cache[ym] = {}

    def _resolve_ig_channel_live(ch_obj):
        pid = str(ch_obj.instagram_id or "").strip()
        prof = prof_by_id.get(pid)
        if prof is None and ch_obj.username:
            cl = str(ch_obj.username).strip().lstrip("@").lower()
            prof = prof_by_lower.get(cl) or prof_by_id.get(hist_by_lower.get(cl, ""))
        if prof is not None and profile_repo.is_numeric_ig_id(prof.id):
            live_pid = str(prof.id).strip()
            live_uname = (prof.username or ch_obj.username or "").strip().lstrip("@")
            aliases = set(aliases_by_pid.get(live_pid, set()))
            if ch_obj.username:
                aliases.add(str(ch_obj.username).strip().lower().lstrip("@"))
            return live_pid, live_uname, aliases
        cl = str(ch_obj.username or "").strip().lower().lstrip("@")
        return (pid if profile_repo.is_numeric_ig_id(pid) else ch_obj.instagram_id), ch_obj.username, ({cl} if cl else set())

    # Group channels by creator
    # If explicit creators exist, initialize them
    creator_groups = {}
    for cr in explicit_creators:
        creator_groups[cr.name] = []

    # Assign channels to creator groups
    for c in channels:
        c_name = (c.creator_name or c.channel_title or c.username or "Unassigned Creator").strip()
        if c_name not in creator_groups:
            creator_groups[c_name] = []
        creator_groups[c_name].append(c)

    creators_data = []
    unit_totals = defaultdict(lambda: {"total_views": 0.0, "yt_views": 0.0, "ig_views": 0.0, "reels": 0, "videos": 0})

    for creator_name, c_list in creator_groups.items():
        months_dict = {}
        for ym in available_months:
            yt_ch_data = []
            ig_ch_data = []
            creator_yt_views = 0.0
            creator_ig_views = 0.0
            creator_videos = 0
            creator_reels = 0

            for ch in c_list:
                platform = (getattr(ch, "platform", "INSTAGRAM") or "INSTAGRAM").upper()
                if platform == "YOUTUBE":
                    yt_metric = yt_metrics_cache.get(ym, {}).get(ch.username, {})
                    v_views = float(yt_metric.get("views", 0.0) or 0.0)
                    v_count = int(yt_metric.get("video_count", 0) or 0)
                    yt_info = _lookup_yt_live(yt_live_map, ch)
                    title = yt_metric.get("title") or (yt_info["title"] if yt_info else None) or getattr(ch, "channel_title", None) or ch.username
                    yt_handle = yt_metric.get("custom_url") or (yt_info["custom_url"] if yt_info else None) or getattr(ch, "channel_handle", None) or ""
                    if yt_handle and not yt_handle.startswith("@"):
                        yt_handle = f"@{yt_handle}"
                    creator_yt_views += v_views
                    creator_videos += v_count
                    yt_ch_data.append({
                        "id": ch.id,
                        "channel_id": ch.username,
                        "title": title,
                        "channel_handle": yt_handle,
                        "views": v_views,
                        "videos": v_count,
                    })
                else:
                    # Instagram
                    live_pid, live_uname, ig_aliases = _resolve_ig_channel_live(ch)
                    metric = ig_metrics_map.get(live_pid, {}).get(ym) if live_pid else None
                    if not metric and ch.instagram_id:
                        metric = ig_metrics_map.get(ch.instagram_id, {}).get(ym)
                        if not metric and str(ch.instagram_id).startswith("sp_"):
                            metric = ig_metrics_map.get(str(ch.instagram_id)[3:], {}).get(ym)
                    if not metric:
                        for alias_u in [live_uname.strip().lower().lstrip("@"), *sorted(ig_aliases)]:
                            metric = ig_metrics_map.get(alias_u, {}).get(ym)
                            if metric:
                                break
                    
                    ig_views = float(metric.monthly_views if metric else 0.0)
                    ig_reels = int((metric.reels_count if metric and metric.reels_count is not None else (metric.post_count if metric else 0)) or 0)
                    creator_ig_views += ig_views
                    creator_reels += ig_reels
                    ig_ch_data.append({
                        "id": ch.id,
                        "username": live_uname,
                        "instagram_id": live_pid,
                        "creator_name": ch.creator_name or live_uname,
                        "views": ig_views,
                        "reels": ig_reels,
                    })

            total_views = creator_yt_views + creator_ig_views
            months_dict[ym] = {
                "total_views": total_views,
                "yt_views": creator_yt_views,
                "ig_views": creator_ig_views,
                "videos": creator_videos,
                "reels": creator_reels,
                "yt_channels": yt_ch_data,
                "ig_channels": ig_ch_data,
            }

            # Accumulate to unit totals
            unit_totals[ym]["total_views"] += total_views
            unit_totals[ym]["yt_views"] += creator_yt_views
            unit_totals[ym]["ig_views"] += creator_ig_views
            unit_totals[ym]["videos"] += creator_videos
            unit_totals[ym]["reels"] += creator_reels

        creators_data.append({
            "creator_name": creator_name,
            "channels_count": len(c_list),
            "months": months_dict
        })

    # Legacy channels array for backwards compatibility
    channels_data = []
    for channel in channels:
        platform = (getattr(channel, "platform", "INSTAGRAM") or "INSTAGRAM").upper()
        months_data = {}
        for ym in available_months:
            if platform == "YOUTUBE":
                yt_m = yt_metrics_cache.get(ym, {}).get(channel.username, {})
                months_data[ym] = {
                    "views": float(yt_m.get("views", 0.0) or 0.0),
                    "post_count": int(yt_m.get("video_count", 0) or 0),
                    "reels_count": int(yt_m.get("video_count", 0) or 0),
                    "static_post_count": 0,
                }
            else:
                live_pid, live_uname, ig_aliases = _resolve_ig_channel_live(channel)
                metric = ig_metrics_map.get(live_pid, {}).get(ym) if live_pid else None
                if not metric and channel.instagram_id:
                    metric = ig_metrics_map.get(channel.instagram_id, {}).get(ym)
                    if not metric and str(channel.instagram_id).startswith("sp_"):
                        metric = ig_metrics_map.get(str(channel.instagram_id)[3:], {}).get(ym)
                if not metric:
                    for alias_u in [live_uname.strip().lower().lstrip("@"), *sorted(ig_aliases)]:
                        metric = ig_metrics_map.get(alias_u, {}).get(ym)
                        if metric:
                            break
                r_count = getattr(metric, "reels_count", None) if metric else 0
                s_count = getattr(metric, "static_post_count", None) if metric else 0
                if r_count is None and metric:
                    r_count = metric.post_count or 0
                months_data[ym] = {
                    "views": (metric.monthly_views if metric else 0.0) or 0.0,
                    "post_count": (metric.post_count if metric else 0) or 0,
                    "reels_count": r_count or 0,
                    "static_post_count": s_count or 0,
                }
                
        if platform == "YOUTUBE":
            yt_info = _lookup_yt_live(yt_live_map, channel)
            yt_live_t = next((yt_metrics_cache.get(m, {}).get(channel.username, {}).get("title") for m in available_months if yt_metrics_cache.get(m, {}).get(channel.username, {}).get("title")), None)
            yt_live_h = next((yt_metrics_cache.get(m, {}).get(channel.username, {}).get("custom_url") for m in available_months if yt_metrics_cache.get(m, {}).get(channel.username, {}).get("custom_url")), None)
            disp_h = yt_live_h or (yt_info["custom_url"] if yt_info else None) or getattr(channel, "channel_handle", None) or ""
            if disp_h and not disp_h.startswith("@"):
                disp_h = f"@{disp_h}"
            channels_data.append({
                "id": channel.id,
                "platform": platform,
                "instagram_id": channel.instagram_id,
                "username": channel.username,
                "channel_title": yt_live_t or (yt_info["title"] if yt_info else None) or getattr(channel, "channel_title", None) or channel.username,
                "channel_handle": disp_h,
                "creator_name": channel.creator_name or channel.username,
                "months": months_data
            })
        else:
            live_pid, live_uname, _ = _resolve_ig_channel_live(channel)
            channels_data.append({
                "id": channel.id,
                "platform": platform,
                "instagram_id": live_pid,
                "username": live_uname,
                "channel_title": f"@{live_uname}" if (live_pid and profile_repo.is_numeric_ig_id(live_pid)) else (getattr(channel, "channel_title", None) or live_uname),
                "channel_handle": f"@{live_uname}" if live_uname else None,
                "creator_name": channel.creator_name or live_uname,
                "months": months_data
            })
        
    return {
        "unit": {"id": unit.id, "name": unit.name, "poc": poc_name},
        "available_months": available_months,
        "unit_totals": dict(unit_totals),
        "creators": creators_data,
        "channels": channels_data
    }

@router.get("/my-unit")
async def get_my_unit(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = await db.execute(select(MicroUnit).where(MicroUnit.poc_user_id == current_user.id))
    unit = result.scalars().first()
    if not unit:
        raise HTTPException(status_code=404, detail="No unit assigned")
    return {"id": unit.id, "name": unit.name}

@router.get("/scrape-runs")
async def list_scrape_runs(db: AsyncSession = Depends(get_db), current_user: Optional[User] = Depends(get_optional_user)):
    result = await db.execute(select(ScrapeRun).order_by(ScrapeRun.started_at.desc()).limit(50))
    runs = result.scalars().all()
    return [{"id": r.id, "started_at": r.started_at, "status": r.status} for r in runs]
