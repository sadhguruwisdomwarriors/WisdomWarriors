import json
from collections import defaultdict
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert
from backend.models.micro_unit_channel import MicroUnitChannel
from backend.models.post_snapshot import PostSnapshot
from backend.models.monthly_channel_metric import MonthlyChannelMetric
from backend.models.profile import Profile
from backend.models.profile_handle_history import ProfileHandleHistory
from backend.models.scrape_profile import ScrapeProfile
from backend.repositories.analytics_repo import check_post_matches_filters
from backend.repositories.profile_repo import is_numeric_ig_id


def _get_prior_6_months(year: int, month: int) -> list[str]:
    prior_months = []
    cur_y, cur_m = year, month
    for _ in range(6):
        cur_m -= 1
        if cur_m <= 0:
            cur_m = 12
            cur_y -= 1
        prior_months.append(f"{cur_y}-{cur_m:02d}")
    return prior_months


def _extract_coauthors(raw_coauthors) -> list[str]:
    if not raw_coauthors:
        return []
    if isinstance(raw_coauthors, str):
        try:
            raw_coauthors = json.loads(raw_coauthors)
        except Exception:
            return []
    result = []
    if isinstance(raw_coauthors, list):
        for item in raw_coauthors:
            if isinstance(item, str):
                c = item.strip().lstrip("@").lower()
                if c and c not in result:
                    result.append(c)
            elif isinstance(item, dict):
                for k in ("username", "userName", "ownerUsername", "handle"):
                    val = item.get(k)
                    if isinstance(val, str) and val.strip():
                        c = val.strip().lstrip("@").lower()
                        if c and c not in result:
                            result.append(c)
                        break
    return result


async def _get_views_and_posts_for_snapshot_month(
    db: AsyncSession,
    run_id: int,
    month_str: str,
    alias_to_canons: dict[str, set[str]],
    target_canons: set[str],
    category_map: dict[str, str],
) -> tuple[dict[str, float], dict[str, int], dict[str, int], dict[str, int]]:
    stmt = (
        select(PostSnapshot)
        .where(
            (PostSnapshot.run_id == run_id)
            & (PostSnapshot.timestamp.is_not(None))
            & (func.to_char(PostSnapshot.timestamp, "YYYY-MM") == month_str)
        )
    )
    res = await db.execute(stmt)
    raw_posts = res.scalars().all()

    # Deduplicate co-authored posts scraped under multiple channels in the same run
    unique_posts_by_id = {}
    for p in raw_posts:
        pid = p.post_id
        if pid not in unique_posts_by_id or (p.video_play_count or 0) > (unique_posts_by_id[pid].video_play_count or 0):
            unique_posts_by_id[pid] = p
    posts = list(unique_posts_by_id.values())

    views_by_canon = {c: 0.0 for c in target_canons}
    post_counts = {c: 0 for c in target_canons}
    reels_counts = {c: 0 for c in target_canons}
    static_counts = {c: 0 for c in target_canons}

    for p in posts:
        owner = (p.owner_username or "").strip().lstrip("@").lower()
        coauthors = _extract_coauthors(p.coauthor_producers)
        participants = []
        for part in [owner, *coauthors]:
            if part and part not in participants:
                participants.append(part)

        if not participants:
            continue

        split_factor = max(1, len(participants))
        shared_views = float(p.video_play_count or 0) / split_factor

        is_reel = (
            (p.type in ("Video", "ReelVideo"))
            or (p.product_type == "clips")
            or bool(p.video_play_count and p.video_play_count > 0)
            or bool(p.video_view_count and p.video_view_count > 0)
        )

        matches_filter, _, _, _ = check_post_matches_filters(p)

        seen_canons: set[str] = set()
        for part in participants:
            for canon in alias_to_canons.get(part, ()):
                if canon in seen_canons:
                    continue
                seen_canons.add(canon)
                user_cat = category_map.get(canon, "Dedicated")
                is_ihi = user_cat.strip().lower() == "in-house influencer"

                # Dedicated channels get all posts/reels; IHI channels get only filtered ones
                if is_ihi and not matches_filter:
                    continue

                views_by_canon[canon] += shared_views
                post_counts[canon] += 1
                if is_reel:
                    reels_counts[canon] += 1
                else:
                    static_counts[canon] += 1

    return views_by_canon, post_counts, reels_counts, static_counts


async def calculate_monthly_metrics(
    db: AsyncSession,
    year: int,
    month: int,
    snapshot1_run_id: int,
    snapshot2_run_id: int,
) -> dict:
    channels_result = await db.execute(select(MicroUnitChannel))
    channels = channels_result.scalars().all()
    if not channels:
        return {"channels_processed": 0}

    profs_res = await db.execute(select(Profile))
    profs = profs_res.scalars().all()
    prof_by_id = {str(p.id).strip(): p for p in profs if p.id}
    pid_by_lower: dict[str, str] = {}
    aliases_by_pid: dict[str, set[str]] = defaultdict(set)
    for p in profs:
        pid = str(p.id or "").strip()
        if p.username and is_numeric_ig_id(pid):
            ul = p.username.strip().lstrip("@").lower()
            pid_by_lower[ul] = pid
            aliases_by_pid[pid].add(ul)

    hist_res = await db.execute(select(ProfileHandleHistory))
    for h_row in hist_res.scalars().all():
        pid = str(h_row.profile_id or "").strip()
        if h_row.handle and is_numeric_ig_id(pid):
            hl = h_row.handle.strip().lstrip("@").lower()
            pid_by_lower.setdefault(hl, pid)
            aliases_by_pid[pid].add(hl)

    profiles_result = await db.execute(select(ScrapeProfile))
    sp_rows = profiles_result.scalars().all()
    raw_sp_cat_by_lower: dict[str, str] = {}
    raw_sp_cat_by_pid: dict[str, str] = {}
    for sp in sp_rows:
        cat = sp.category or "Dedicated"
        if sp.username and sp.username.strip():
            ul = sp.username.strip().lstrip("@").lower()
            raw_sp_cat_by_lower[ul] = cat
            mapped_pid = pid_by_lower.get(ul)
            if mapped_pid:
                raw_sp_cat_by_pid[mapped_pid] = cat
        for cand in (sp.instagram_id, sp.instagram_user_id):
            if is_numeric_ig_id(cand):
                raw_sp_cat_by_pid[str(cand).strip()] = cat
                if sp.username and sp.username.strip():
                    ul = sp.username.strip().lstrip("@").lower()
                    pid_by_lower.setdefault(ul, str(cand).strip())
                    aliases_by_pid[str(cand).strip()].add(ul)

    target_year_month = f"{year}-{month:02d}"
    prior_months = _get_prior_6_months(year, month)

    ig_channels = [
        c for c in channels
        if (getattr(c, "platform", "INSTAGRAM") or "INSTAGRAM").upper() == "INSTAGRAM"
    ]
    channel_to_canon: dict[int, str] = {}
    alias_to_canons: dict[str, set[str]] = defaultdict(set)
    category_map: dict[str, str] = {}
    target_canons: set[str] = set()

    for ch in ig_channels:
        clean_u = (ch.username or "").strip().lstrip("@").lower()
        ch_pid = str(ch.instagram_id or "").strip()
        resolved_pid = (
            ch_pid if is_numeric_ig_id(ch_pid)
            else pid_by_lower.get(clean_u)
        )
        canon = resolved_pid or clean_u
        if not canon:
            continue
        channel_to_canon[ch.id] = canon
        target_canons.add(canon)
        if clean_u:
            alias_to_canons[clean_u].add(canon)
        if resolved_pid:
            for al in aliases_by_pid.get(resolved_pid, set()):
                alias_to_canons[al].add(canon)
        category_map[canon] = (
            (raw_sp_cat_by_pid.get(resolved_pid) if resolved_pid else None)
            or raw_sp_cat_by_lower.get(clean_u)
            or "Dedicated"
        )

    channel_totals: dict[str, float] = {c: 0.0 for c in target_canons}
    s2_window_totals: dict[str, float] = {c: 0.0 for c in target_canons}
    channel_active_months: dict[str, set[str]] = {c: set() for c in target_canons}

    # Identify channels that were actively scraped in Snapshot 1
    s1_check_stmt = (
        select(PostSnapshot.owner_username, PostSnapshot.input_url, PostSnapshot.coauthor_producers)
        .where(PostSnapshot.run_id == snapshot1_run_id)
    )
    s1_check_res = await db.execute(s1_check_stmt)
    s1_rows = s1_check_res.all()
    s1_active_users: set[str] = set()
    for row in s1_rows:
        owner = (row[0] or "").strip().lstrip("@").lower()
        if owner:
            for c_key in alias_to_canons.get(owner, ()):
                s1_active_users.add(c_key)
        url = (row[1] or "").lower()
        for alias_u, c_keys in alias_to_canons.items():
            if alias_u in url:
                s1_active_users.update(c_keys)
        coauthors = _extract_coauthors(row[2])
        for ca in coauthors:
            for c_key in alias_to_canons.get(ca, ()):
                s1_active_users.add(c_key)

    s1_prior_window_totals: dict[str, float] = {c: 0.0 for c in target_canons}
    s1_active_months: dict[str, set[str]] = {c: set() for c in target_canons}

    # 1. Calculate prior 6 months decay/growth delta (S2 - S1)
    for prior_m in prior_months:
        s1_views, _, _, _ = await _get_views_and_posts_for_snapshot_month(
            db=db,
            run_id=snapshot1_run_id,
            month_str=prior_m,
            alias_to_canons=alias_to_canons,
            target_canons=target_canons,
            category_map=category_map,
        )
        s2_views, s2_posts, _, _ = await _get_views_and_posts_for_snapshot_month(
            db=db,
            run_id=snapshot2_run_id,
            month_str=prior_m,
            alias_to_canons=alias_to_canons,
            target_canons=target_canons,
            category_map=category_map,
        )

        for canon in target_canons:
            s1_prior_window_totals[canon] += s1_views[canon]
            if s1_views[canon] > 0:
                s1_active_months[canon].add(prior_m)

            s2_window_totals[canon] += s2_views[canon]
            if s2_views[canon] > 0 or s2_posts.get(canon, 0) > 0:
                channel_active_months[canon].add(prior_m)

            if canon in s1_active_users:
                month_delta = max(0.0, s2_views[canon] - s1_views[canon])
                channel_totals[canon] += month_delta

    # 2. Add target month views and post counts directly from S2
    target_s2_views, post_counts_by_user, reels_counts_by_user, static_counts_by_user = (
        await _get_views_and_posts_for_snapshot_month(
            db=db,
            run_id=snapshot2_run_id,
            month_str=target_year_month,
            alias_to_canons=alias_to_canons,
            target_canons=target_canons,
            category_map=category_map,
        )
    )

    max_window_months = len(prior_months) + 1  # e.g., 6 prior months + 1 target month = 7 months

    for canon in target_canons:
        s2_window_totals[canon] += target_s2_views[canon]
        if target_s2_views[canon] > 0 or post_counts_by_user.get(canon, 0) > 0:
            channel_active_months[canon].add(target_year_month)

        if canon in s1_active_users:
            # Check Case 2: Total Channel Crawl Dropout (S1 > 0, but S2 completely failed = 0 posts/views)
            if not channel_active_months[canon] and s1_prior_window_totals[canon] > 0:
                s1_div = max(1, len(s1_active_months[canon]))
                channel_totals[canon] = s1_prior_window_totals[canon] / s1_div
            else:
                channel_totals[canon] += target_s2_views[canon]
        else:
            # Case 6: Newly Scraped Channel (not in Snapshot 1).
            # Avoid attributing multiple months of lifetime cumulative views to this single month.
            # Dynamically determine the number of months based on available scraped data from start date:
            if channel_active_months[canon]:
                earliest_ym = min(channel_active_months[canon])
                ey, em = map(int, earliest_ym.split("-"))
                ty, tm = year, month
                span_months = (ty - ey) * 12 + (tm - em) + 1
                months_divisor = max(1, min(max_window_months, span_months))
            else:
                months_divisor = 1

            channel_totals[canon] = s2_window_totals[canon] / months_divisor

    # 3. Upsert into monthly_channel_metrics
    prev_month_num = month - 1
    prev_year_num = year
    if prev_month_num <= 0:
        prev_month_num = 12
        prev_year_num -= 1
    prev_year_month_str = f"{prev_year_num}-{prev_month_num:02d}"

    channels_processed = 0

    for channel in ig_channels:
        canon = channel_to_canon.get(channel.id)
        if not canon:
            continue
        prof = prof_by_id.get(canon) if is_numeric_ig_id(canon) else None
        live_ig_id = canon if is_numeric_ig_id(canon) else (channel.instagram_id or channel.username)
        live_username = (prof.username.strip().lstrip("@") if (prof and prof.username) else channel.username)
        if is_numeric_ig_id(canon) and not is_numeric_ig_id(channel.instagram_id):
            channel.instagram_id = canon
        if prof and prof.username and (channel.username or "").strip().lstrip("@").lower() != live_username.lower():
            channel.username = live_username
            channel.channel_handle = f"@{live_username}"
            channel.channel_title = f"@{live_username}"

        total_delta = channel_totals.get(canon, 0.0)
        p_count = post_counts_by_user.get(canon, 0)
        r_count = reels_counts_by_user.get(canon, 0)
        s_count = static_counts_by_user.get(canon, 0)
        views_per_post = total_delta / p_count if p_count > 0 else 0.0

        prev_metric_query = select(MonthlyChannelMetric.monthly_views).where(
            (MonthlyChannelMetric.instagram_id == live_ig_id)
            & (MonthlyChannelMetric.year_month == prev_year_month_str)
        )
        prev_metric_result = await db.execute(prev_metric_query)
        prev_views = prev_metric_result.scalar_one_or_none()

        growth_percent = None
        if prev_views and prev_views > 0:
            growth_percent = ((total_delta - prev_views) / prev_views) * 100

        stmt = insert(MonthlyChannelMetric).values(
            instagram_id=live_ig_id,
            username=live_username,
            year_month=target_year_month,
            monthly_views=total_delta,
            previous_monthly_views=prev_views,
            growth_percent=growth_percent,
            post_count=p_count,
            reels_count=r_count,
            static_post_count=s_count,
            views_per_post=views_per_post,
            snapshot1_run_id=snapshot1_run_id,
            snapshot2_run_id=snapshot2_run_id,
        )

        do_update_stmt = stmt.on_conflict_do_update(
            constraint="uq_channel_month",
            set_={
                "username": stmt.excluded.username,
                "monthly_views": stmt.excluded.monthly_views,
                "previous_monthly_views": stmt.excluded.previous_monthly_views,
                "growth_percent": stmt.excluded.growth_percent,
                "post_count": stmt.excluded.post_count,
                "reels_count": stmt.excluded.reels_count,
                "static_post_count": stmt.excluded.static_post_count,
                "views_per_post": stmt.excluded.views_per_post,
                "snapshot1_run_id": stmt.excluded.snapshot1_run_id,
                "snapshot2_run_id": stmt.excluded.snapshot2_run_id,
                "calculated_at": func.now(),
            },
        )

        await db.execute(do_update_stmt)
        channels_processed += 1

    await db.commit()
    return {"channels_processed": channels_processed}

