import asyncio
import logging
import re
from functools import partial
from typing import Any, TypedDict
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.models.profile import Profile
from backend.models.profile_handle_history import ProfileHandleHistory
from backend.models.scrape_profile import ScrapeProfile
from backend.repositories import profile_repo
from backend.services.apify.normalizer import normalize_profile
from backend.services.apify.profiles_runner import run_profiles_actor

logger = logging.getLogger(__name__)


class HandleValidationResultItem(TypedDict):
    submitted_handle: str
    normalized_handle: str
    status: str             # "FOUND" | "NOT_FOUND" | "ERROR"
    instagram_id: str | None
    current_handle: str | None
    source: str | None       # "database" | "apify_lookup" | None
    instagram_url: str
    error_message: str | None


class HandleValidationResponse(TypedDict):
    total: int
    found_count: int
    not_found_count: int
    error_count: int
    results: list[HandleValidationResultItem]


def normalize_input_handle(raw_handle: str) -> str:
    cleaned = (raw_handle or "").strip().lstrip("@").rstrip("/")
    cleaned = re.sub(r"\?.*$", "", cleaned)
    if not cleaned:
        return ""
    if "/" in cleaned:
        cleaned = cleaned.split("/")[-1]
    return cleaned.strip()


async def _sync_scrape_profile_handle(
    db: AsyncSession,
    old_handle: str,
    new_handle: str,
    prof_id: str,
) -> None:
    """Safely update scrape_profiles to new_handle, merging any duplicate alias rows."""
    old_lower = (old_handle or "").strip().lstrip("@").lower()
    new_lower = (new_handle or "").strip().lstrip("@").lower()
    if not new_lower:
        return

    match_usernames = {u for u in (old_lower, new_lower) if u}
    stmt = (
        select(ScrapeProfile)
        .where(
            or_(
                func.lower(ScrapeProfile.username).in_(match_usernames),
                ScrapeProfile.instagram_id == prof_id,
                ScrapeProfile.instagram_user_id == prof_id,
            )
        )
        .order_by(ScrapeProfile.id.asc())
    )
    matched_rows = list((await db.execute(stmt)).scalars().all())
    if not matched_rows:
        return

    kept = next((r for r in matched_rows if (r.username or "").strip().lower() == new_lower), matched_rows[0])
    for row in matched_rows:
        if row.id == kept.id:
            continue
        if not kept.category and row.category:
            kept.category = row.category
        if not kept.grade and row.grade:
            kept.grade = row.grade
        await db.delete(row)

    # Flush deletions first so updating kept.username cannot hit scrape_profiles_username_key
    await db.flush()
    kept.username = new_handle
    kept.instagram_id = prof_id
    kept.instagram_user_id = prof_id
    await db.flush()
    await profile_repo.sync_channel_handles_by_identity(
        db,
        profile_id=prof_id,
        new_username=new_handle,
        old_username=old_handle,
    )


async def validate_and_resolve_handles(
    db: AsyncSession,
    handles: list[str],
    apify_token: str | None = None,
    force_live: bool = False,
) -> HandleValidationResponse:
    results_by_handle: dict[str, HandleValidationResultItem] = {}
    normalized_to_submitted: dict[str, str] = {}

    # Step 1: Normalize handles / numeric IDs and remove duplicate inputs
    for raw in handles:
        norm = normalize_input_handle(raw)
        if not norm:
            continue
        lower_key = norm.lower()
        if lower_key not in normalized_to_submitted:
            normalized_to_submitted[lower_key] = norm

    distinct_handles = list(normalized_to_submitted.values())
    numeric_inputs = [h for h in distinct_handles if profile_repo.is_numeric_ig_id(h)]
    non_numeric_lower = [h.lower() for h in distinct_handles if not profile_repo.is_numeric_ig_id(h)]

    # Step 2: Bulk database + history lookup first
    profile_by_lower: dict[str, Profile] = {}
    profile_by_id: dict[str, Profile] = {}
    history_rows_by_lower: dict[str, str] = {}
    existing_history_pairs: set[tuple[str, str]] = set()

    if non_numeric_lower or numeric_inputs:
        if non_numeric_lower:
            direct_res = await db.execute(
                select(Profile).where(func.lower(Profile.username).in_(non_numeric_lower))
            )
            for prof in direct_res.scalars().all():
                if prof.username:
                    profile_by_lower[prof.username.lower()] = prof
                if prof.id:
                    profile_by_id[str(prof.id)] = prof

            hist_res = await db.execute(
                select(ProfileHandleHistory).where(func.lower(ProfileHandleHistory.handle).in_(non_numeric_lower))
            )
            missing_profile_ids: set[str] = set()
            for h_row in hist_res.scalars().all():
                if h_row.handle and h_row.profile_id:
                    h_lower = h_row.handle.lower()
                    history_rows_by_lower[h_lower] = str(h_row.profile_id)
                    existing_history_pairs.add((str(h_row.profile_id), h_lower))
                    if str(h_row.profile_id) not in profile_by_id:
                        missing_profile_ids.add(str(h_row.profile_id))
        else:
            missing_profile_ids = set()

        all_lookup_ids = set(numeric_inputs) | missing_profile_ids
        all_lookup_ids = {pid for pid in all_lookup_ids if pid not in profile_by_id}
        if all_lookup_ids:
            hist_profs_res = await db.execute(
                select(Profile).where(Profile.id.in_(all_lookup_ids))
            )
            for prof in hist_profs_res.scalars().all():
                if prof.id:
                    profile_by_id[str(prof.id)] = prof
                    if prof.username:
                        profile_by_lower[prof.username.lower()] = prof

    unresolved_items: list[dict[str, Any]] = []
    for norm_handle in distinct_handles:
        lower_key = norm_handle.lower()
        is_num_input = profile_repo.is_numeric_ig_id(norm_handle)

        existing_profile = profile_by_id.get(norm_handle) if is_num_input else profile_by_lower.get(lower_key)
        if existing_profile is None and not is_num_input:
            mapped_pid = history_rows_by_lower.get(lower_key)
            if mapped_pid:
                existing_profile = profile_by_id.get(mapped_pid)

        if not force_live and existing_profile is not None and existing_profile.id:
            # Case A: Found in DB with valid Instagram ID (fast cached path)
            prof_id = str(existing_profile.id)
            display_handle = existing_profile.username or norm_handle
            results_by_handle[lower_key] = {
                "submitted_handle": norm_handle,
                "normalized_handle": norm_handle,
                "status": "FOUND",
                "instagram_id": prof_id,
                "current_handle": display_handle,
                "source": "database",
                "instagram_url": f"https://instagram.com/{display_handle}",
                "error_message": None,
            }
            if not is_num_input and (prof_id, lower_key) not in existing_history_pairs:
                await profile_repo.record_handle_history(db, prof_id, norm_handle)
                existing_history_pairs.add((prof_id, lower_key))

            if not is_num_input and display_handle.lower() != lower_key:
                await _sync_scrape_profile_handle(db, norm_handle, display_handle, prof_id)
        else:
            # Queue for live Apify profile lookup.
            # When we already know the permanent numeric ID, query Apify by that numeric ID
            # so renamed Instagram handles still resolve accurately.
            expected_id = (
                norm_handle
                if is_num_input
                else (
                    str(existing_profile.id).strip()
                    if existing_profile is not None and profile_repo.is_numeric_ig_id(existing_profile.id)
                    else ""
                )
            )
            apify_query = expected_id or norm_handle
            old_handle_hint = (
                (existing_profile.username or "").strip().lstrip("@")
                if existing_profile is not None and existing_profile.username
                else ("" if is_num_input else norm_handle)
            )
            unresolved_items.append({
                "norm_handle": norm_handle,
                "lower_key": lower_key,
                "is_num_input": is_num_input,
                "expected_id": expected_id,
                "apify_query": apify_query,
                "old_handle_hint": old_handle_hint,
                "existing_profile": existing_profile,
            })

    # Step 3: For unresolved or force_live items, query Apify profile scraper
    if unresolved_items:
        logger.info("Resolving %d handles via live Apify lookup (force_live=%s)", len(unresolved_items), force_live)
        try:
            queries: list[str] = []
            seen_q: set[str] = set()
            for it in unresolved_items:
                q = it["apify_query"]
                if q and q.lower() not in seen_q:
                    seen_q.add(q.lower())
                    queries.append(q)

            fetched_by_id: dict[str, dict[str, Any]] = {}
            fetched_by_username: dict[str, dict[str, Any]] = {}
            fetched_by_input: dict[str, dict[str, Any]] = {}

            def _index_raw_items(items_list: list[Any]) -> None:
                for raw in items_list:
                    if not isinstance(raw, dict) or raw.get("error"):
                        continue
                    norm_prof = normalize_profile(raw)
                    pid = str(norm_prof.get("id") or "").strip()
                    uname = normalize_input_handle(norm_prof.get("username", ""))
                    if pid:
                        fetched_by_id[pid] = norm_prof
                    if uname:
                        fetched_by_username[uname.lower()] = norm_prof
                    raw_in = raw.get("inputUrl") or raw.get("url")
                    if raw_in:
                        in_tok = normalize_input_handle(str(raw_in))
                        if in_tok:
                            fetched_by_input[in_tok.lower()] = norm_prof

            timeout_secs = max(60, int(get_settings().apify_actor_timeout_seconds))
            batch_size = 30
            for i in range(0, len(queries), batch_size):
                batch_q = queries[i:i + batch_size]
                apify_result = await asyncio.wait_for(
                    asyncio.get_event_loop().run_in_executor(
                        None,
                        partial(run_profiles_actor, batch_q, apify_token),
                    ),
                    timeout=timeout_secs,
                )
                raw_items = apify_result[0] if isinstance(apify_result, tuple) else apify_result
                _index_raw_items(raw_items or [])

            # Fallback: if a numeric-ID query returned nothing for any item, try its last known handle
            fallback_handles: list[str] = []
            seen_fb: set[str] = set()
            for it in unresolved_items:
                exp_id = it["expected_id"]
                matched = (
                    (fetched_by_id.get(exp_id) if exp_id else None)
                    or fetched_by_username.get(it["lower_key"])
                    or fetched_by_input.get(it["apify_query"].lower())
                )
                if matched is None and profile_repo.is_numeric_ig_id(it["apify_query"]) and it["old_handle_hint"]:
                    fb = it["old_handle_hint"]
                    if fb.lower() not in seen_fb and fb.lower() not in seen_q:
                        seen_fb.add(fb.lower())
                        fallback_handles.append(fb)

            if fallback_handles:
                for i in range(0, len(fallback_handles), batch_size):
                    batch_fb = fallback_handles[i:i + batch_size]
                    fb_res = await asyncio.wait_for(
                        asyncio.get_event_loop().run_in_executor(
                            None,
                            partial(run_profiles_actor, batch_fb, apify_token),
                        ),
                        timeout=timeout_secs,
                    )
                    fb_items = fb_res[0] if isinstance(fb_res, tuple) else fb_res
                    _index_raw_items(fb_items or [])

            for it in unresolved_items:
                norm_handle = it["norm_handle"]
                lower_key = it["lower_key"]
                exp_id = it["expected_id"]
                old_hint = it["old_handle_hint"]
                norm_prof = (
                    (fetched_by_id.get(exp_id) if exp_id else None)
                    or fetched_by_username.get(lower_key)
                    or (fetched_by_username.get(old_hint.lower()) if old_hint else None)
                    or fetched_by_input.get(it["apify_query"].lower())
                )

                if norm_prof and norm_prof.get("id") and norm_prof.get("username"):
                    profile = await profile_repo.upsert_profile(db, norm_prof)
                    display_handle = (profile.username or norm_handle).strip().lstrip("@")
                    sync_old = old_hint or display_handle
                    if not it["is_num_input"]:
                        await profile_repo.record_handle_history(db, profile.id, norm_handle)
                    if sync_old and not profile_repo.is_numeric_ig_id(sync_old):
                        await profile_repo.record_handle_history(db, profile.id, sync_old)
                    await profile_repo.record_handle_history(db, profile.id, display_handle)

                    if profile.username:
                        await _sync_scrape_profile_handle(db, sync_old, display_handle, str(profile.id))

                    results_by_handle[lower_key] = {
                        "submitted_handle": norm_handle,
                        "normalized_handle": norm_handle,
                        "status": "FOUND",
                        "instagram_id": str(profile.id),
                        "current_handle": display_handle,
                        "source": "apify_lookup",
                        "instagram_url": f"https://instagram.com/{display_handle}",
                        "error_message": None,
                    }
                else:
                    results_by_handle[lower_key] = {
                        "submitted_handle": norm_handle,
                        "normalized_handle": norm_handle,
                        "status": "NOT_FOUND",
                        "instagram_id": exp_id or None,
                        "current_handle": None,
                        "source": None,
                        "instagram_url": f"https://instagram.com/{old_hint or norm_handle}",
                        "error_message": "Instagram ID could not be resolved.",
                    }

        except Exception as exc:
            logger.warning("Apify profile lookup failed: %s", exc, exc_info=True)
            for it in unresolved_items:
                norm_handle = it["norm_handle"]
                lower_key = it["lower_key"]
                if lower_key not in results_by_handle:
                    results_by_handle[lower_key] = {
                        "submitted_handle": norm_handle,
                        "normalized_handle": norm_handle,
                        "status": "ERROR",
                        "instagram_id": None,
                        "current_handle": None,
                        "source": None,
                        "instagram_url": f"https://instagram.com/{norm_handle}",
                        "error_message": f"Lookup error: {str(exc)}",
                    }

    await db.commit()

    results_list: list[HandleValidationResultItem] = list(results_by_handle.values())
    found_count = sum(1 for item in results_list if item["status"] == "FOUND")
    not_found_count = sum(1 for item in results_list if item["status"] == "NOT_FOUND")
    error_count = sum(1 for item in results_list if item["status"] == "ERROR")

    return {
        "total": len(results_list),
        "found_count": found_count,
        "not_found_count": not_found_count,
        "error_count": error_count,
        "results": results_list,
    }
