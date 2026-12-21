import asyncio
import csv
import io
import logging
import re
import urllib.request
from functools import partial
from typing import List, Dict, Any, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from backend.config import get_settings
from backend.models.scrape_profile import ScrapeProfile
from backend.models.profile import Profile
from backend.models.profile_handle_history import ProfileHandleHistory
from backend.repositories import profile_repo
from backend.repositories.scrape_profile_repo import add_scrape_profiles_bulk, update_scrape_profile_fields
from backend.services.apify.normalizer import normalize_profile
from backend.services.apify.profiles_runner import run_profiles_actor

logger = logging.getLogger(__name__)

DEDICATED_SPREADSHEET_ID = "1rF7tGOjn5gdEWnn3DEwao51wPvDIf2xLgD_WJk47xA0"
DEDICATED_TABS = [
    {"name": "Grade A", "gid": "0", "grade": "A"},
    {"name": "Grade B", "gid": "1853726635", "grade": "B"},
    {"name": "Grade C", "gid": "690782911", "grade": "C"},
    {"name": "Grade D", "gid": "859249885", "grade": "D"},
    {"name": "Grade E", "gid": "200360753", "grade": "E"},
    {"name": "Inactive", "gid": "157504391", "grade": "Inactive"},
]

IHI_SPREADSHEET_ID = "1J027IUUkk6wWvbactK6qgRwYUWoEafIxIScQwiDq1BU"
IHI_TABS = [
    {"name": "Grade A", "gid": "397885559", "grade": "A"},
    {"name": "Grade B", "gid": "1717587509", "grade": "B"},
    {"name": "Grade C", "gid": "1113373526", "grade": "C"},
    {"name": "Grade D", "gid": "1151599086", "grade": "D"},
    {"name": "Grade E", "gid": "1769283056", "grade": "E"},
    {"name": "Inactive", "gid": "1922340728", "grade": "Inactive"},
]

INVALID_TERMS = {
    "na", "n/a", "nil", "none", "not created", "not yet", "not yet made",
    "work in progress", "don't have any", "dont have any", "no", "-", "--",
    "not decided yet", "reels", "p", "explore", "stories", "share", "tags",
    "about", "help", "instagram", "https", "http", "www", "null", "undefined",
    "reel", "tv", "profile", "user", "post", "posts", "youtube", "twitter",
    "linkedin", "facebook", "fb", "social", "media", "english", "regular"
}

SKIP_PHRASES = {
    "na", "n/a", "nil", "none", "no", "no account", "dont have", "don't have",
    "does not have", "does not have (yet)", "not created", "not yet", "not yet made",
    "work in progress", "will share", "will share once ready", "not decided",
    "not decided yet", "no channel", "no link", "not sure", "not applicable",
    "-", "--", ".", "...", "", "no insta", "no instagram", "no insta account", "nil.",
    "yet to open a new page", "yet to open", "not yet opened", "creating new page",
    "new page", "no page", "nil (will create new account)", "will create new account",
    "yet to create channel", "in module 2", "i only have my personal ac",
    "i only have my personal ac.", "i do not have any social media accounts", "india and aligarh",
    "i'm creating new channel", "i am creating new channel", "creating new channel",
    "yet to create channel - in module 2", "no channel link", "no link available", "not available"
}


VALID_GRADES = {"A", "B", "C", "D", "E", "INACTIVE"}
VALID_CATEGORIES = {"dedicated": "Dedicated", "in-house influencer": "In-house influencer"}


def normalize_valid_grade(raw_grade: Any, fallback: str = "Inactive") -> str:
    cleaned = str(raw_grade or "").strip()
    upper = cleaned.upper()
    if upper == "INACTIVE":
        return "Inactive"
    if upper in {"A", "B", "C", "D", "E"}:
        return upper
    if upper.startswith("GRADE "):
        suffix = upper[6:].strip()
        if suffix in {"A", "B", "C", "D", "E"}:
            return suffix
    return fallback


def normalize_valid_category(raw_category: Any, fallback: str = "Dedicated") -> str:
    cleaned = str(raw_category or "").strip().lower()
    return VALID_CATEGORIES.get(cleaned, fallback)


def is_empty_or_placeholder(text_content: str) -> bool:
    if not text_content:
        return True
    cleaned = text_content.strip().lower()
    if not cleaned or cleaned in SKIP_PHRASES:
        return True
    return any(cleaned == phrase or cleaned.startswith(phrase + " ") or cleaned.startswith(phrase + "(") or cleaned.startswith(phrase + " -") for phrase in SKIP_PHRASES)


def is_valid_ig_handle(h: str) -> bool:
    if not h or len(h) < 3 or len(h) > 30:
        return False
    clean = h.strip().lower().lstrip('@')
    if clean in INVALID_TERMS or clean.startswith("share") or clean in ["reel", "p", "stories", "tv"]:
        return False
    if clean.isdigit() or not re.search(r'[a-zA-Z]', clean):
        return False
    return bool(re.match(r'^[a-zA-Z0-9._]{3,30}$', clean))


def extract_instagram_handles(text_content: str) -> List[str]:
    """
    STRICT Instagram-Only Extractor
    """
    if not text_content or is_empty_or_placeholder(text_content):
        return []

    text_content = text_content.replace("\\n", "\n").replace("\\r", "")

    cleaned_text = re.sub(
        r'https?:\/\/(?:www\.)?(?:youtube\.com|youtu\.be|linkedin\.com|twitter\.com|x\.com|facebook\.com|fb\.com)[^\s\n\r,;]*',
        ' ',
        text_content,
        flags=re.IGNORECASE
    )

    handles = []

    # 1. Instagram URLs (supports www. and m. mobile links anywhere in text)
    for m in re.finditer(r'(?:https?:\/\/)?(?:www\.|m\.)?instagram\.com\/([a-zA-Z0-9._]+)', cleaned_text, re.IGNORECASE):
        h = m.group(1).strip().rstrip('/')
        if is_valid_ig_handle(h):
            handles.append(h.lstrip('@').lower())

    # 2. Explicit @handle if cell mentions Instagram (negative lookbehind avoids email domains like user@gmail.com)
    if not handles and ("instagram" in text_content.lower() or "insta" in text_content.lower() or text_content.strip().startswith("@")):
        for m in re.finditer(r'(?<![a-zA-Z0-9._%+-])@([a-zA-Z0-9._]+)', cleaned_text):
            h = m.group(1).strip()
            if is_valid_ig_handle(h):
                handles.append(h.lstrip('@').lower())

    seen = set()
    result = []
    for h in handles:
        if h not in seen:
            seen.add(h)
            result.append(h)
    return result


def fetch_tab_csv_sync(spreadsheet_id: str, gid: str) -> str:
    url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/export?format=csv&gid={gid}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    )
    with urllib.request.urlopen(req, timeout=25) as response:
        return response.read().decode("utf-8", errors="replace")


def _extract_handle_from_apify_url(raw_url: Any) -> str:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return ""
    cleaned = re.sub(r"\?.*$", "", raw_url.strip()).rstrip("/")
    if not cleaned:
        return ""
    return cleaned.split("/")[-1].strip().lstrip("@").lower()


def _verify_handles_via_apify_sync(
    handles: List[str],
    apify_token: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    raw_items, _logs, metadata = run_profiles_actor(handles, apify_token)
    run_status = str(metadata.get("status", "")).upper()

    by_handle: Dict[str, Dict[str, Any]] = {}
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        input_handle = _extract_handle_from_apify_url(raw.get("inputUrl") or raw.get("url"))
        if raw.get("error"):
            if input_handle:
                by_handle[input_handle] = {"status": "DELETED", "user_id": None, "username": None}
            continue

        norm_prof = normalize_profile(raw)
        prof_id = str(norm_prof.get("id") or "").strip()
        live_username = str(norm_prof.get("username") or "").strip().lstrip("@")
        if prof_id and live_username:
            entry = {"status": "VALID", "user_id": prof_id, "username": live_username}
            by_handle[live_username.lower()] = entry
            if input_handle:
                by_handle[input_handle] = entry

    status_map: Dict[str, Dict[str, Any]] = {}
    for handle in handles:
        key = handle.strip().lower().lstrip("@")
        if key in by_handle:
            status_map[handle] = by_handle[key]
        elif run_status == "SUCCEEDED":
            status_map[handle] = {"status": "DELETED", "user_id": None, "username": None}
        else:
            status_map[handle] = {"status": "UNVERIFIED", "user_id": None, "username": key}
    return status_map


def check_instagram_handle_live_sync(
    handle: str,
    apify_token: Optional[str] = None,
) -> Dict[str, Any]:
    clean_h = handle.strip().lower().lstrip('@')
    if not is_valid_ig_handle(clean_h):
        return {"status": "INVALID", "user_id": None, "username": None}

    effective_token = (apify_token or "").strip() or (get_settings().apify_token or "").strip()
    if not effective_token:
        return {"status": "UNVERIFIED", "user_id": None, "username": clean_h}

    try:
        res_map = _verify_handles_via_apify_sync([clean_h], effective_token)
        return res_map.get(clean_h, {"status": "UNVERIFIED", "user_id": None, "username": clean_h})
    except Exception as exc:
        logger.warning("Single handle Apify check failed for @%s: %s", clean_h, exc)
        return {"status": "UNVERIFIED", "user_id": None, "username": clean_h}


async def check_handles_live_concurrent(
    handles: List[str],
    apify_token: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    if not handles:
        return {}

    settings = get_settings()
    effective_token = (apify_token or "").strip() or (settings.apify_token or "").strip()
    if not effective_token:
        logger.info("No Apify token available for live handle check; treating %d extracted handles as unverified new channels", len(handles))
        return {
            h: {"status": "UNVERIFIED", "user_id": None, "username": h.strip().lower().lstrip("@")}
            for h in handles
        }

    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(None, partial(_verify_handles_via_apify_sync, handles, effective_token)),
            timeout=max(60, int(settings.apify_actor_timeout_seconds)),
        )
    except Exception as exc:
        logger.warning("Apify live check failed during Google Sheets sync preview (%s); falling back to unverified", exc)
        return {
            h: {"status": "UNVERIFIED", "user_id": None, "username": h.strip().lower().lstrip("@")}
            for h in handles
        }


async def analyze_google_sheets(
    db: AsyncSession,
    source: str = "dedicated",
    apify_token: Optional[str] = None,
) -> Dict[str, Any]:
    loop = asyncio.get_running_loop()
    source_lower = (source or "dedicated").strip().lower()

    if source_lower == "ihi":
        spreadsheet_id = IHI_SPREADSHEET_ID
        tabs = IHI_TABS
        default_category = "In-house influencer"
    else:
        spreadsheet_id = DEDICATED_SPREADSHEET_ID
        tabs = DEDICATED_TABS
        default_category = "Dedicated"

    # Step 1: Query DB tables
    scrape_profiles_res = await db.execute(select(ScrapeProfile))
    all_scrape_profiles = scrape_profiles_res.scalars().all()
    sp_by_username = {p.username.lower(): p for p in all_scrape_profiles if p.username}
    sp_by_ig_id: Dict[str, ScrapeProfile] = {}
    for sp_row in all_scrape_profiles:
        for cid in (sp_row.instagram_id, sp_row.instagram_user_id):
            cid_s = str(cid or "").strip()
            if cid_s:
                sp_by_ig_id[cid_s] = sp_row

    profiles_res = await db.execute(select(Profile))
    all_profiles = profiles_res.scalars().all()
    profile_by_id = {str(p.id): p for p in all_profiles if p.id}
    profile_by_lower = {p.username.lower(): p for p in all_profiles if p.username}

    history_res = await db.execute(select(ProfileHandleHistory))
    all_history = history_res.scalars().all()
    history_to_pid = {h.handle.lower(): str(h.profile_id) for h in all_history if h.handle}

    # Step 2: Parallel fetch all tabs
    csv_tasks = [loop.run_in_executor(None, fetch_tab_csv_sync, spreadsheet_id, tab["gid"]) for tab in tabs]
    csv_results = await asyncio.gather(*csv_tasks, return_exceptions=True)

    raw_items: List[Dict[str, Any]] = []
    seen_channel_keys = set()
    candidate_handles_to_check = set()

    summary = {
        "total_rows_scanned": 0,
        "new_channels": 0,
        "handle_changed": 0,
        "link_invalid": 0,
        "channel_deleted": 0,
        "already_tracked": 0,
        "source": source_lower,
    }

    for idx, tab in enumerate(tabs):
        csv_text = csv_results[idx]
        if isinstance(csv_text, Exception) or not isinstance(csv_text, str):
            logger.error(f"Error fetching tab {tab['name']}: {csv_text}")
            continue

        reader = list(csv.reader(io.StringIO(csv_text)))
        header_idx = -1
        for i, row in enumerate(reader):
            row_str = " ".join(row).lower()
            if "name" in row_str or "channel" in row_str or "link" in row_str or "account" in row_str or "s.no" in row_str or "s no" in row_str:
                header_idx = i
                break
        if header_idx == -1:
            header_idx = 0

        header = reader[header_idx]
        col_id = 0
        col_name = 1
        col_ig_name = -1
        col_ig_link = -1
        col_grade = -1

        for idx_c, cell in enumerate(header):
            cell_clean = cell.strip().lower()
            if cell_clean in ["id", "s.no", "s no", "sno... new"]:
                if col_id == 0 or cell_clean == "id":
                    col_id = idx_c
            elif "full name" in cell_clean or cell_clean == "name":
                col_name = idx_c
            elif "account / user name" in cell_clean or "instagram channel name" in cell_clean or cell_clean == "account":
                col_ig_name = idx_c
            elif "instagram channel link" in cell_clean or "channel links" in cell_clean or cell_clean in ["links", "reel", "link"]:
                col_ig_link = idx_c
            elif cell_clean in ["grade", "status"]:
                col_grade = idx_c

        for r_idx, row in enumerate(reader):
            if not row or len(row) == 0:
                continue

            # Skip the detected header row unless it actually contains an Instagram URL
            if r_idx == header_idx and not any("instagram.com" in (c or "").lower() for c in row):
                continue

            member_id = row[col_id].strip() if (col_id >= 0 and len(row) > col_id and row[col_id].strip()) else f"ROW_{r_idx + 1}"
            creator_name = row[col_name].strip() if (col_name >= 0 and len(row) > col_name) else ""
            if not creator_name:
                for c_val in row:
                    cv = (c_val or "").strip()
                    if cv and cv != member_id and "http" not in cv.lower() and "@" not in cv:
                        creator_name = cv
                        break

            ig_link_cell = row[col_ig_link].strip() if (col_ig_link >= 0 and len(row) > col_ig_link) else ""
            ig_name_cell = row[col_ig_name].strip() if (col_ig_name >= 0 and len(row) > col_ig_name) else ""

            row_grade = tab["grade"]
            if col_grade >= 0 and len(row) > col_grade and row[col_grade].strip():
                row_grade = normalize_valid_grade(row[col_grade], fallback=tab["grade"])

            # Position-independent scan: inspect EVERY cell in the row irrespective of column position
            row_handles_with_raw: List[tuple[str, str]] = []
            seen_in_row = set()
            invalid_ig_raw = None

            for c_idx, raw_cell in enumerate(row):
                cell_text = (raw_cell or "").strip()
                if is_empty_or_placeholder(cell_text):
                    continue

                is_designated_ig_col = c_idx in (col_ig_link, col_ig_name)
                has_ig_url = "instagram.com" in cell_text.lower()
                has_ig_hint = ("instagram" in cell_text.lower() or "insta" in cell_text.lower() or cell_text.startswith("@"))

                if has_ig_url or is_designated_ig_col or has_ig_hint:
                    found = extract_instagram_handles(cell_text)
                    if not found and is_designated_ig_col and c_idx == col_ig_name:
                        clean_account = cell_text.split("(")[0].split("-")[0].strip().split()[0].lstrip('/@')
                        if is_valid_ig_handle(clean_account):
                            found.append(clean_account.lower())

                    if found:
                        for h in found:
                            if h not in seen_in_row:
                                seen_in_row.add(h)
                                row_handles_with_raw.append((h, cell_text))
                    elif has_ig_url or (is_designated_ig_col and ("instagram" in cell_text.lower() or "insta" in cell_text.lower())):
                        if invalid_ig_raw is None:
                            invalid_ig_raw = cell_text

            if not row_handles_with_raw:
                if invalid_ig_raw:
                    raw_items.append({
                        "channel_id": member_id,
                        "creator_name": creator_name,
                        "username": "",
                        "instagram_url": "",
                        "raw_input": invalid_ig_raw,
                        "grade": row_grade,
                        "category": default_category,
                        "tab_name": tab["name"],
                        "case_type": "LINK_INVALID",
                        "status_label": "Link Invalid",
                        "status_color": "red",
                        "can_add": False,
                    })
                    summary["link_invalid"] += 1
                continue

            summary["total_rows_scanned"] += 1

            for handle, matched_raw_cell in row_handles_with_raw:
                if handle in seen_channel_keys:
                    continue
                seen_channel_keys.add(handle)

                instagram_url = f"https://www.instagram.com/{handle}/"

                pid = history_to_pid.get(handle)
                prof = profile_by_id.get(pid) if pid else profile_by_lower.get(handle)
                if not pid and prof and prof.id:
                    pid = str(prof.id)

                # Only consider a channel tracked if it actually exists in scrape_profiles
                # (either by username or via its linked Instagram ID / profile username).
                tracked_sp = sp_by_username.get(handle)
                if tracked_sp is None and pid:
                    tracked_sp = sp_by_ig_id.get(pid)
                if tracked_sp is None and prof and prof.username:
                    tracked_sp = sp_by_username.get(prof.username.lower())

                if tracked_sp is not None and tracked_sp.username and tracked_sp.username.lower() != handle:
                    raw_items.append({
                        "channel_id": member_id,
                        "creator_name": creator_name,
                        "username": handle,
                        "old_username": tracked_sp.username,
                        "instagram_url": instagram_url,
                        "raw_input": matched_raw_cell or handle,
                        "grade": row_grade,
                        "category": default_category,
                        "tab_name": tab["name"],
                        "case_type": "HANDLE_CHANGED",
                        "status_label": "Handle Changed",
                        "status_color": "amber",
                        "can_add": False,
                    })
                    summary["handle_changed"] += 1
                elif tracked_sp is not None:
                    raw_items.append({
                        "channel_id": member_id,
                        "creator_name": creator_name,
                        "username": handle,
                        "instagram_url": instagram_url,
                        "raw_input": matched_raw_cell or handle,
                        "grade": row_grade,
                        "category": default_category,
                        "tab_name": tab["name"],
                        "case_type": "ALREADY_TRACKED",
                        "status_label": "Already Tracked",
                        "status_color": "gray",
                        "can_add": False,
                    })
                    summary["already_tracked"] += 1
                else:
                    candidate_handles_to_check.add(handle)
                    raw_items.append({
                        "channel_id": member_id,
                        "creator_name": creator_name,
                        "username": handle,
                        "instagram_url": instagram_url,
                        "raw_input": matched_raw_cell or handle,
                        "grade": row_grade,
                        "category": default_category,
                        "tab_name": tab["name"],
                        "case_type": "PENDING_CHECK",
                        "status_label": "Checking...",
                        "status_color": "green",
                        "can_add": True,
                    })

    if candidate_handles_to_check:
        live_status_map = await check_handles_live_concurrent(
            list(candidate_handles_to_check),
            apify_token=apify_token,
        )
    else:
        live_status_map = {}

    final_items: List[Dict[str, Any]] = []
    for item in raw_items:
        if item["case_type"] == "PENDING_CHECK":
            h = item["username"]
            res_obj = live_status_map.get(h, {"status": "UNVERIFIED", "user_id": None, "username": h})
            st = res_obj.get("status", "UNVERIFIED")
            user_id = res_obj.get("user_id")
            resolved_username = (res_obj.get("username") or h).strip().lstrip("@")

            if st == "DELETED":
                item["case_type"] = "CHANNEL_DELETED"
                item["status_label"] = "Channel Deleted / Not Found"
                item["status_color"] = "red"
                item["can_add"] = False
                summary["channel_deleted"] += 1
            elif st == "INVALID":
                item["case_type"] = "LINK_INVALID"
                item["status_label"] = "Link Invalid"
                item["status_color"] = "red"
                item["can_add"] = False
                summary["link_invalid"] += 1
            else:
                matched_prof = profile_by_id.get(user_id) if user_id else None
                tracked_sp = sp_by_username.get(resolved_username.lower())
                if tracked_sp is None and user_id:
                    tracked_sp = sp_by_ig_id.get(str(user_id).strip())
                if tracked_sp is None and matched_prof and matched_prof.username:
                    tracked_sp = sp_by_username.get(matched_prof.username.lower())

                if tracked_sp is not None and tracked_sp.username and tracked_sp.username.lower() != resolved_username.lower():
                    item["case_type"] = "HANDLE_CHANGED"
                    item["status_label"] = "Handle Changed"
                    item["status_color"] = "amber"
                    item["old_username"] = tracked_sp.username
                    item["username"] = resolved_username
                    item["instagram_url"] = f"https://www.instagram.com/{resolved_username}/"
                    item["can_add"] = False
                    summary["handle_changed"] += 1
                elif tracked_sp is not None:
                    item["case_type"] = "ALREADY_TRACKED"
                    item["status_label"] = "Already Tracked"
                    item["status_color"] = "gray"
                    item["username"] = resolved_username
                    item["instagram_url"] = f"https://www.instagram.com/{resolved_username}/"
                    item["can_add"] = False
                    summary["already_tracked"] += 1
                else:
                    item["case_type"] = "NEW_CHANNEL"
                    item["status_label"] = "New Channel" if st == "VALID" else "New Channel (Unverified)"
                    item["status_color"] = "green"
                    item["username"] = resolved_username
                    item["instagram_url"] = f"https://www.instagram.com/{resolved_username}/"
                    item["can_add"] = True
                    summary["new_channels"] += 1
        final_items.append(item)

    return {
        "summary": summary,
        "items": final_items,
    }


async def apply_google_sheets_sync(
    db: AsyncSession,
    channels_to_add: List[Dict[str, Any]],
    handles_to_update: Optional[List[Dict[str, Any]]] = None
) -> Dict[str, Any]:
    added_count = 0
    updated_count = 0

    if channels_to_add:
        payload = [
            {
                "username": item["username"],
                "category": normalize_valid_category(item.get("category"), fallback="Dedicated"),
                "grade": normalize_valid_grade(item.get("grade"), fallback="Inactive"),
            }
            for item in channels_to_add
            if item.get("username")
        ]
        created, _ = await add_scrape_profiles_bulk(db, payload)
        for sp_row in created:
            ig_pid, _, _ = await profile_repo.resolve_ig_identity(db, sp_row.username)
            if ig_pid:
                sp_row.instagram_id = ig_pid
                sp_row.instagram_user_id = ig_pid
        added_count = len(created)

    if handles_to_update:
        for update_item in handles_to_update:
            sp_row_id = update_item.get("profile_id")
            new_username = update_item.get("new_username")
            if sp_row_id and new_username:
                sp_obj = await db.get(ScrapeProfile, sp_row_id)
                old_username = sp_obj.username if sp_obj else None
                ig_pid = None
                if sp_obj:
                    ig_pid, _, _ = await profile_repo.resolve_ig_identity(
                        db,
                        old_username or new_username,
                        sp_obj.instagram_id or sp_obj.instagram_user_id,
                    )
                if not ig_pid:
                    ig_pid, _, _ = await profile_repo.resolve_ig_identity(db, new_username)

                set_fields = {"username"}
                update_kwargs = {"username": new_username}
                if ig_pid:
                    update_kwargs["instagram_id"] = ig_pid
                    update_kwargs["instagram_user_id"] = ig_pid
                    set_fields.update({"instagram_id", "instagram_user_id"})

                await update_scrape_profile_fields(
                    db,
                    sp_row_id,
                    set_fields=set_fields,
                    **update_kwargs,
                )
                if ig_pid:
                    prof_obj = await db.get(Profile, ig_pid)
                    if prof_obj:
                        prof_obj.username = new_username.strip().lstrip("@")
                    await profile_repo.sync_channel_handles_by_identity(
                        db,
                        profile_id=ig_pid,
                        new_username=new_username,
                        old_username=old_username,
                    )
                else:
                    await profile_repo.sync_channel_handles_by_identity(
                        db,
                        profile_id="",
                        new_username=new_username,
                        old_username=old_username,
                    )
                updated_count += 1

    await db.commit()

    return {
        "status": "success",
        "added_count": added_count,
        "updated_count": updated_count,
    }
