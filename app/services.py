"""Live Instagram features: insights history, content ranking, comments, publishing.

Metric names follow Meta's Instagram API docs (2025-2026). Meta renames/retires metrics
regularly, so every metric is fetched defensively: a metric that errors is skipped and
remembered as unsupported instead of breaking the whole page.
"""

import asyncio
import json
import logging
from datetime import date, datetime, timedelta, timezone

from .db import connect, get_setting, set_settings
from .ig import IG, IGError, NotConnected, refresh_token_if_needed

log = logging.getLogger("igdash")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _day_from_end_time(end_time: str) -> str:
    """Insights 'day' values carry the END of the day; step back to the day they describe."""
    return (datetime.fromisoformat(end_time.replace("+0000", "+00:00")) - timedelta(days=1)).date().isoformat()


def _upsert_day(conn, day: str, **cols) -> None:
    cols = {k: v for k, v in cols.items() if v is not None}
    if not cols:
        return
    names = ", ".join(cols)
    marks = ", ".join("?" for _ in cols)
    updates = ", ".join(f"{k} = excluded.{k}" for k in cols)
    conn.execute(
        f"INSERT INTO account_daily (day, {names}) VALUES (?, {marks}) "
        f"ON CONFLICT(day) DO UPDATE SET {updates}, updated_at = datetime('now')",
        (day, *cols.values()),
    )


# ================================================================ #985 insights

async def sync_account(backfill_days: int = 30) -> dict:
    """Capture today's counts and fill daily insights for recent days."""
    errors: dict[str, str] = {}
    async with IG() as ig:
        # Ask for the Instagram account by id: on the Facebook Graph API "me" is the Facebook user.
        uid = ig.user_id
        me = await ig.get(uid, fields="username,followers_count,follows_count,media_count")
        today = _utcnow().date()

        # Time-series metrics: one call covers up to 30 days (Meta excludes today).
        since = int(datetime.combine(today - timedelta(days=backfill_days), datetime.min.time(), timezone.utc).timestamp())
        until = int(datetime.combine(today, datetime.min.time(), timezone.utc).timestamp())
        series: dict[str, dict[str, int]] = {}
        for metric in ("follower_count", "reach"):
            try:
                data = await ig.get(f"{uid}/insights", metric=metric, period="day", since=since, until=until)
                for m in data.get("data", []):
                    series[metric] = {_day_from_end_time(v["end_time"]): v.get("value") for v in m.get("values", [])}
            except IGError as exc:
                errors[metric] = str(exc)
                if exc.code in PERMISSION_CODES:
                    break

        # Total-value metrics need one call per day. Only fetch days we don't have yet
        # (plus the last 2, which Meta may still be updating).
        with connect() as conn:
            have = {r["day"] for r in conn.execute(
                "SELECT day FROM account_daily WHERE new_follows IS NOT NULL OR views IS NOT NULL")}
        per_day: dict[str, dict] = {}
        for back in range(1, backfill_days + 1):
            if any(k in errors for k in ("follower_count", "reach")) and \
                    "#10" in (errors.get("follower_count", "") + errors.get("reach", "")):
                errors["follows_and_unfollows"] = errors["views"] = "skipped: no insights permission"
                break
            d = today - timedelta(days=back)
            if d.isoformat() in have and back > 2:
                continue
            start = int(datetime.combine(d, datetime.min.time(), timezone.utc).timestamp())
            row = per_day.setdefault(d.isoformat(), {})
            try:
                data = await ig.get(f"{uid}/insights", metric="follows_and_unfollows",
                                    period="day", metric_type="total_value", breakdown="follow_type",
                                    since=start, until=start + 86400)
                for m in data.get("data", []):
                    for b in (m.get("total_value") or {}).get("breakdowns", []):
                        for r in b.get("results", []):
                            kind = (r.get("dimension_values") or [""])[0]
                            # Meta: FOLLOWER = accounts that followed, NON_FOLLOWER = accounts that unfollowed
                            if kind == "FOLLOWER":
                                row["new_follows"] = r.get("value", 0)
                            elif kind == "NON_FOLLOWER":
                                row["unfollows"] = r.get("value", 0)
                    if m.get("total_value") and not (m["total_value"].get("breakdowns")):
                        row.setdefault("new_follows", 0)
                        row.setdefault("unfollows", 0)
            except IGError as exc:
                errors["follows_and_unfollows"] = str(exc)
                break  # same error every day: stop early
            try:
                data = await ig.get(f"{uid}/insights", metric="views", period="day",
                                    metric_type="total_value", since=start, until=start + 86400)
                for m in data.get("data", []):
                    row["views"] = (m.get("total_value") or {}).get("value")
            except IGError as exc:
                errors["views"] = str(exc)
                if exc.code in PERMISSION_CODES:
                    break

    with connect() as conn:
        _upsert_day(conn, today.isoformat(), followers=me.get("followers_count"),
                    follows=me.get("follows_count"), media_count=me.get("media_count"))
        days = set(per_day) | set(series.get("follower_count", {})) | set(series.get("reach", {}))
        for d in days:
            _upsert_day(conn, d,
                        net_change=series.get("follower_count", {}).get(d),
                        reach=series.get("reach", {}).get(d),
                        **per_day.get(d, {}))
    if any("#10" in e for e in errors.values()):
        errors = {"insights": _permission_hint(IGError(next(e for e in errors.values() if "#10" in e)))}
    set_settings(last_account_sync=_utcnow().isoformat(timespec="seconds"),
                 last_account_sync_errors=json.dumps(errors) if errors else None)
    return {"followers": me.get("followers_count"), "errors": errors}


def account_history(days: int = 90) -> dict:
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM account_daily WHERE day >= ? ORDER BY day",
            ((date.today() - timedelta(days=days)).isoformat(),))]
    errs = get_setting("last_account_sync_errors")
    return {"days": rows, "last_sync": get_setting("last_account_sync"),
            "errors": json.loads(errs) if errs else {}}


# ================================================================ #986 content ranking

MEDIA_FIELDS = ("id,caption,media_type,media_product_type,permalink,thumbnail_url,media_url,"
                "timestamp,like_count,comments_count")

# Candidate metrics per product type; unsupported ones are discovered and dropped.
METRICS = {
    "FEED": ["reach", "views", "likes", "comments", "shares", "saved", "total_interactions",
             "follows", "profile_visits"],
    "REELS": ["reach", "views", "likes", "comments", "shares", "saved", "total_interactions",
              "ig_reels_avg_watch_time", "ig_reels_video_view_total_time", "follows", "profile_visits"],
    "STORY": ["reach", "views", "replies", "shares", "follows", "profile_visits", "total_interactions"],
}
_unsupported: dict[str, set[str]] = {}

# ---------------------------------------------------------------- response cache

MEDIA_LIST_CACHE_MINUTES = 60
COMMENTS_CACHE_MINUTES = 30


def _cache_get(key: str, max_minutes: int):
    """Cached data and its age in minutes, or (None, None) if missing or too old."""
    with connect() as conn:
        row = conn.execute("SELECT data, fetched_at FROM api_cache WHERE key = ?", (key,)).fetchone()
    if not row:
        return None, None
    fetched = datetime.fromisoformat(row["fetched_at"]).replace(tzinfo=timezone.utc)
    age = (_utcnow() - fetched).total_seconds() / 60
    return (json.loads(row["data"]), age) if age <= max_minutes else (None, None)


def _cache_put(key: str, data) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO api_cache (key, data) VALUES (?, ?) ON CONFLICT(key) "
                     "DO UPDATE SET data = excluded.data, fetched_at = datetime('now')", (key, json.dumps(data)))


def _cache_drop(prefix: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM api_cache WHERE key LIKE ?", (prefix + "%",))


def _fetched_at(age_minutes: float | None) -> str:
    return (_utcnow() - timedelta(minutes=age_minutes or 0)).isoformat()

CACHE_HOURS = 6
PERMISSION_CODES = {10, 200, 190}  # no permission / not authorised / bad token: retrying won't help


class InsightsDenied(IGError):
    pass


def _permission_hint(exc: IGError) -> str:
    return (f"{exc}. The token doesn't include the insights permission: in the Meta app add "
            "instagram_manage_insights (and instagram_business_manage_insights) under Permissions and "
            "features, include it in the Unified login configuration, then generate a new token.")


async def _media_insights(ig: IG, media: dict) -> tuple[dict, dict]:
    ptype = media.get("media_product_type") or "FEED"
    wanted = [m for m in METRICS.get(ptype, METRICS["FEED"]) if m not in _unsupported.get(ptype, set())]
    values, errors = {}, {}

    def take(data):
        for m in data.get("data", []):
            vals = m.get("values") or [{}]
            values[m["name"]] = (m.get("total_value") or {}).get("value", vals[0].get("value"))

    try:
        take(await ig.get(f"{media['id']}/insights", metric=",".join(wanted)))
    except IGError as exc:
        if exc.code in PERMISSION_CODES:
            raise InsightsDenied(_permission_hint(exc), exc.code) from exc
        for metric in wanted:  # find out which metric(s) Meta rejected
            try:
                take(await ig.get(f"{media['id']}/insights", metric=metric))
            except IGError as exc:
                if exc.code in PERMISSION_CODES:
                    raise InsightsDenied(_permission_hint(exc), exc.code) from exc
                errors[metric] = str(exc)
                if exc.code == 100:  # invalid parameter = metric not available for this type
                    _unsupported.setdefault(ptype, set()).add(metric)
    return values, errors


async def content_ranking(limit: int = 50, refresh: bool = False) -> dict:
    async with IG() as ig:
        key = f"media:{limit}"
        media, age = (None, None) if refresh else _cache_get(key, MEDIA_LIST_CACHE_MINUTES)
        if media is None:
            media, age = await ig.paged(f"{ig.user_id}/media", limit, fields=MEDIA_FIELDS), 0
            _cache_put(key, media)
        with connect() as conn:
            cache = {r["media_id"]: (json.loads(r["data"]), r["fetched_at"]) for r in conn.execute(
                "SELECT * FROM media_cache")}
        stale_before = (_utcnow() - timedelta(hours=CACHE_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
        out, all_errors = [], {}
        denied = False
        excluded, trials = excluded_media(), trial_media()
        at_ages = metrics_at_ages([m["id"] for m in media])
        for m in media:
            cached = cache.get(m["id"])
            if cached and not refresh and cached[1] > stale_before and cached[0].get("insights"):
                insights = cached[0]["insights"]
            elif denied:
                insights = {}  # no permission: don't spend calls on the remaining posts
            else:
                try:
                    insights, errs = await _media_insights(ig, m)
                    all_errors.update(errs)
                except InsightsDenied as exc:
                    denied, insights = True, {}
                    all_errors["insights"] = str(exc)
                if insights:  # failures aren't cached, so they're retried next time
                    with connect() as conn:
                        conn.execute(
                            "INSERT INTO media_cache (media_id, data) VALUES (?, ?) ON CONFLICT(media_id) "
                            "DO UPDATE SET data = excluded.data, fetched_at = datetime('now')",
                            (m["id"], json.dumps({"insights": insights})))
            # Likes and comment counts come with the post itself: show them even without insights.
            insights = {"likes": m.get("like_count"), "comments": m.get("comments_count"), **insights}
            reach = insights.get("reach") or 0
            interactions = insights.get("total_interactions")
            if interactions is None:
                interactions = sum(insights.get(k) or 0 for k in ("likes", "comments", "shares", "saved"))
            out.append({
                **m,
                "insights": insights,
                "excluded": m["id"] in excluded,
                "trial": m["id"] in trials,
                "reach_at": at_ages.get(m["id"], {}).get("reach", {}),
                "at_ages": at_ages.get(m["id"], {}),
                "engagement_rate": round(100 * interactions / reach, 1) if reach else None,
                # Follows per 1,000 accounts reached: compares posts of different sizes.
                "follows_per_1k": round(1000 * insights["follows"] / reach, 2)
                    if reach and insights.get("follows") is not None else None,
            })
    return {"media": out, "errors": all_errors, "fetched_at": _fetched_at(age)}


# ---------------------------------------------------------------- same-age comparison

SNAPSHOT_MAX_AGE_HOURS = 8 * 24     # track posts for their first 8 days
SNAPSHOT_EVERY_HOURS = 3
AGES = {"24h": 24, "3d": 72, "7d": 168}
AGE_TOLERANCE_HOURS = 12            # accept a snapshot up to this long after the target age


def _posted_at(m: dict) -> datetime:
    return datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00"))


async def capture_media_snapshots() -> int:
    """Record insights for posts younger than 8 days. Called every few hours by the scheduler."""
    now = _utcnow()
    saved = 0
    async with IG() as ig:
        media = await ig.paged(f"{ig.user_id}/media", 25, fields=MEDIA_FIELDS)
        for m in media:
            age = (now - _posted_at(m)).total_seconds() / 3600
            if age > SNAPSHOT_MAX_AGE_HOURS:
                continue
            try:
                ins, _ = await _media_insights(ig, m)
            except InsightsDenied:
                return saved
            with connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO media_snapshots (media_id, captured_at, age_hours, reach, views, likes, "
                    "comments, shares, saved, follows) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (m["id"], now.isoformat(timespec="seconds"), round(age, 2), ins.get("reach"), ins.get("views"),
                     ins.get("likes", m.get("like_count")), ins.get("comments", m.get("comments_count")),
                     ins.get("shares"), ins.get("saved"), ins.get("follows")))
            saved += 1
    return saved


SNAPSHOT_METRICS = ("reach", "views", "shares", "follows")


def metrics_at_ages(media_ids: list[str]) -> dict[str, dict[str, dict[str, int | None]]]:
    """For each post and metric, the value at 24h / 3d / 7d: the first snapshot at or after
    that age (within tolerance). {media_id: {"reach": {"24h": .., "3d": .., "7d": ..}, "views": {...}}}"""
    if not media_ids:
        return {}
    with connect() as conn:
        rows = conn.execute(
            f"SELECT media_id, age_hours, {', '.join(SNAPSHOT_METRICS)} FROM media_snapshots WHERE media_id IN "
            f"({','.join('?' for _ in media_ids)}) ORDER BY age_hours", media_ids).fetchall()
    by_media: dict[str, list] = {}
    for r in rows:
        by_media.setdefault(r["media_id"], []).append(r)
    out = {}
    for mid, snaps in by_media.items():
        out[mid] = {}
        for metric in SNAPSHOT_METRICS:
            out[mid][metric] = {
                label: next((r[metric] for r in snaps
                             if hours <= r["age_hours"] <= hours + AGE_TOLERANCE_HOURS and r[metric] is not None), None)
                for label, hours in AGES.items()}
    return out


def excluded_media() -> set[str]:
    with connect() as conn:
        return {r["media_id"] for r in conn.execute("SELECT media_id FROM media_flags WHERE excluded = 1")}


def trial_media() -> set[str]:
    """Reels marked as trial reels by hand, or published as trials from the dashboard
    (a hand-set flag wins either way)."""
    with connect() as conn:
        flags = {r["media_id"]: r["trial"] for r in conn.execute(
            "SELECT media_id, trial FROM media_flags WHERE trial IS NOT NULL")}
        published = {r["media_id"] for r in conn.execute(
            "SELECT media_id FROM scheduled_posts WHERE trial = 1 AND media_id IS NOT NULL")}
    return {m for m in published if flags.get(m, 1)} | {m for m, t in flags.items() if t}


def set_trial(media_id: str, trial: bool) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO media_flags (media_id, trial) VALUES (?, ?) "
                     "ON CONFLICT(media_id) DO UPDATE SET trial = excluded.trial", (media_id, int(trial)))


def set_excluded(media_id: str, excluded: bool) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO media_flags (media_id, excluded) VALUES (?, ?) "
                     "ON CONFLICT(media_id) DO UPDATE SET excluded = excluded.excluded", (media_id, int(excluded)))


# ---------------------------------------------------------------- other accounts' public stats

LOOKUP_CACHE_DAYS = 7


def cached_lookups(usernames: list[str]) -> dict[str, dict]:
    if not usernames:
        return {}
    with connect() as conn:
        rows = conn.execute(f"SELECT * FROM account_lookup WHERE username IN ({','.join('?' for _ in usernames)})",
                            usernames).fetchall()
    return {r["username"]: dict(r) for r in rows}


async def lookup_accounts(usernames: list[str]) -> dict[str, dict]:
    """Follower counts for other accounts via business discovery (works for Business/Creator
    accounts; personal accounts can't be looked up). Cached for a week."""
    usernames = sorted({u.strip().lstrip("@").lower() for u in usernames if u.strip()})
    cached = cached_lookups(usernames)
    fresh_after = (_utcnow() - timedelta(days=LOOKUP_CACHE_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    todo = [u for u in usernames if u not in cached or cached[u]["checked_at"] < fresh_after
            or cached[u]["status"] == "error"]
    if todo:
        async with IG() as ig:
            for u in todo:
                row = {"username": u, "followers": None, "follows": None, "media": None, "name": None,
                       "status": "ok", "error": None}
                try:
                    data = await ig.get(ig.user_id, fields=f"business_discovery.username({u})"
                                        "{username,name,followers_count,follows_count,media_count}")
                    bd = data.get("business_discovery") or {}
                    row.update(followers=bd.get("followers_count"), follows=bd.get("follows_count"),
                               media=bd.get("media_count"), name=bd.get("name"))
                except IGError as exc:
                    if exc.code in (4, 17, 32, 613):  # rate limited: stop, keep what we have
                        break
                    if exc.code in PERMISSION_CODES:
                        raise
                    # Most other errors mean a personal (or missing) account, which can't be looked up.
                    row.update(status="personal" if exc.code in (100, 110) else "error", error=str(exc)[:200])
                with connect() as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO account_lookup (username, followers, follows, media, name, status, error, "
                        "checked_at) VALUES (:username, :followers, :follows, :media, :name, :status, :error, datetime('now'))",
                        row)
    return cached_lookups(usernames)


# ================================================================ audience

AUDIENCE_CACHE_MINUTES = 24 * 60
AUDIENCE_BREAKDOWNS = ("country", "city", "age", "gender")


async def audience(refresh: bool = False) -> dict:
    """Where followers are, their age and gender (follower_demographics). Meta needs 100+ followers."""
    data, age = (None, None) if refresh else _cache_get("audience", AUDIENCE_CACHE_MINUTES)
    if data is None:
        data = {"breakdowns": {}, "errors": {}}
        async with IG() as ig:
            for b in AUDIENCE_BREAKDOWNS:
                params = dict(metric="follower_demographics", period="lifetime", metric_type="total_value", breakdown=b)
                try:
                    try:
                        res = await ig.get(f"{ig.user_id}/insights", **params)
                    except IGError as exc:
                        if exc.code in PERMISSION_CODES:
                            raise
                        # Some API versions want a timeframe for demographics.
                        res = await ig.get(f"{ig.user_id}/insights", timeframe="this_month", **params)
                except IGError as exc:
                    data["errors"][b] = str(exc)
                    if exc.code in PERMISSION_CODES:
                        break
                    continue
                rows = []
                for m in res.get("data", []):
                    for bd in (m.get("total_value") or {}).get("breakdowns", []):
                        for r in bd.get("results", []):
                            rows.append({"key": (r.get("dimension_values") or [""])[0], "value": r.get("value", 0)})
                data["breakdowns"][b] = sorted(rows, key=lambda r: r["value"], reverse=True)
        if data["breakdowns"]:  # don't cache a complete failure
            _cache_put("audience", data)
        age = 0
    return {**data, "fetched_at": _fetched_at(age)}


# ================================================================ #987 comments

async def comment_inbox(media_limit: int = 25, refresh: bool = False) -> dict:
    key = f"comments:{media_limit}"
    comments, age = (None, None) if refresh else _cache_get(key, COMMENTS_CACHE_MINUTES)
    if comments is None:
        comments, age = await _fetch_comments(media_limit), 0
        _cache_put(key, comments)
    with connect() as conn:
        handled = {r["comment_id"] for r in conn.execute("SELECT comment_id FROM comment_state WHERE handled = 1")}
    for c in comments:
        c["handled"] = c["id"] in handled
    return {"comments": comments, "fetched_at": _fetched_at(age)}


async def _fetch_comments(media_limit: int) -> list[dict]:
    username = (get_setting("username") or "").lower()
    async with IG() as ig:
        media = await ig.paged(f"{ig.user_id}/media", media_limit,
                               fields="id,caption,permalink,thumbnail_url,media_url,media_type,comments_count,timestamp")
        comments = []
        for m in media:
            if not m.get("comments_count"):
                continue
            for c in await ig.paged(f"{m['id']}/comments", 100,
                                    fields="id,text,username,timestamp,like_count,hidden,"
                                           "replies{id,text,username,timestamp}"):
                if (c.get("username") or "").lower() == username:
                    continue  # your own top-level comment
                replies = (c.get("replies") or {}).get("data", [])
                comments.append({
                    **c,
                    "replies": sorted(replies, key=lambda r: r.get("timestamp", "")),
                    "answered": any((r.get("username") or "").lower() == username for r in replies),
                    "media": {k: m.get(k) for k in ("id", "permalink", "thumbnail_url", "media_url", "media_type")}
                             | {"caption": (m.get("caption") or "")[:80]},
                })
    comments.sort(key=lambda c: c.get("timestamp", ""), reverse=True)
    return comments


async def reply_to_comment(comment_id: str, message: str) -> dict:
    _cache_drop("comments:")  # the list changed on Instagram
    async with IG() as ig:
        res = await ig.post(f"{comment_id}/replies", message=message)
    mark_comment(comment_id, True)
    return res


async def hide_comment(comment_id: str, hide: bool) -> dict:
    _cache_drop("comments:")  # the list changed on Instagram
    async with IG() as ig:
        return await ig.post(comment_id, hide=str(hide).lower())


async def delete_comment(comment_id: str) -> dict:
    _cache_drop("comments:")  # the list changed on Instagram
    async with IG() as ig:
        return await ig.delete(comment_id)


def mark_comment(comment_id: str, handled: bool) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO comment_state (comment_id, handled) VALUES (?, ?) "
                     "ON CONFLICT(comment_id) DO UPDATE SET handled = excluded.handled",
                     (comment_id, int(handled)))


# ================================================================ #988 publishing

VIDEO_EXT = (".mp4", ".mov", ".m4v")


def _is_video(url: str) -> bool:
    return url.lower().split("?")[0].endswith(VIDEO_EXT)


async def _wait_finished(ig: IG, container_id: str, timeout: float = 180) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        st = await ig.get(container_id, fields="status_code,status")
        code = st.get("status_code")
        if code in ("FINISHED", "PUBLISHED"):
            return
        if code in ("ERROR", "EXPIRED"):
            raise IGError(f"Media processing {code.lower()}: {st.get('status', '')}")
        if asyncio.get_running_loop().time() > deadline:
            raise IGError("Timed out waiting for Instagram to process the media.")
        await asyncio.sleep(5)


async def _create_container(ig: IG, post: dict) -> str:
    urls = json.loads(post["media_urls"])
    caption = post.get("caption") or ""
    kind = post["kind"]
    uid = ig.user_id
    if kind == "IMAGE":
        return (await ig.post(f"{uid}/media", image_url=urls[0], caption=caption))["id"]
    if kind == "REELS":
        params = {"media_type": "REELS", "video_url": urls[0], "caption": caption,
                  "share_to_feed": str(bool(post.get("share_to_feed"))).lower()}
        if post.get("trial"):
            # Trial reels: shown to non-followers first. MANUAL = you choose whether to share
            # with followers; SS_PERFORMANCE = Instagram shares it if it performs well.
            params["trial_params"] = json.dumps({"graduation_strategy": post.get("graduation") or "MANUAL"})
        return (await ig.post(f"{uid}/media", **params))["id"]
    if kind == "STORIES":
        key = "video_url" if _is_video(urls[0]) else "image_url"
        return (await ig.post(f"{uid}/media", media_type="STORIES", **{key: urls[0]}))["id"]
    if kind == "CAROUSEL":
        children = []
        for u in urls:
            params = {"is_carousel_item": "true"}
            params.update({"media_type": "VIDEO", "video_url": u} if _is_video(u) else {"image_url": u})
            cid = (await ig.post(f"{uid}/media", **params))["id"]
            if _is_video(u):
                await _wait_finished(ig, cid)
            children.append(cid)
        return (await ig.post(f"{uid}/media", media_type="CAROUSEL", children=",".join(children),
                              caption=caption))["id"]
    raise IGError(f"Unknown post type {kind}")


def _set_post(pid: int, **cols) -> None:
    with connect() as conn:
        sets = ", ".join(f"{k} = ?" for k in cols)
        conn.execute(f"UPDATE scheduled_posts SET {sets} WHERE id = ?", (*cols.values(), pid))


async def process_scheduled_posts() -> int:
    """Advance due posts one step. Called by the scheduler loop; never blocks for long."""
    now = _utcnow().isoformat(timespec="seconds")
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM scheduled_posts WHERE (status = 'scheduled' AND publish_at <= ?) "
            "OR status = 'publishing' ORDER BY publish_at", (now,))]
    if not rows:
        return 0
    done = 0
    async with IG() as ig:
        for post in rows:
            try:
                if post["status"] == "scheduled":
                    cid = await _create_container(ig, post)
                    _set_post(post["id"], status="publishing", container_id=cid, error=None)
                    post["container_id"] = cid
                st = await ig.get(post["container_id"], fields="status_code,status")
                code = st.get("status_code")
                if code in ("ERROR", "EXPIRED"):
                    raise IGError(f"Media processing {code.lower()}: {st.get('status', '')}")
                if code != "FINISHED":
                    continue  # video still processing: check again next tick
                media_id = (await ig.post(f"{ig.user_id}/media_publish", creation_id=post["container_id"]))["id"]
                info = await ig.get(media_id, fields="permalink")
                _set_post(post["id"], status="published", media_id=media_id, permalink=info.get("permalink"))
                done += 1
                _cache_drop("media:")  # the new post should show on the Content tab
            except IGError as exc:
                log.warning("post %s failed: %s", post["id"], exc)
                _set_post(post["id"], status="failed", error=str(exc))
    return done


async def publishing_limit() -> dict:
    async with IG() as ig:
        data = await ig.get(f"{ig.user_id}/content_publishing_limit", fields="quota_usage,config")
    d = (data.get("data") or [{}])[0]
    return {"used": d.get("quota_usage"), "total": (d.get("config") or {}).get("quota_total")}


# ================================================================ scheduler

_wake = asyncio.Event()


def wake_scheduler() -> None:
    _wake.set()


async def scheduler_loop(interval: int = 30) -> None:
    last_refresh_check = None
    while True:
        try:
            now = _utcnow()
            if last_refresh_check is None or now - last_refresh_check > timedelta(hours=1):
                last_refresh_check = now
                try:
                    if await refresh_token_if_needed():
                        log.info("access token refreshed")
                except IGError as exc:
                    log.warning("token refresh failed: %s", exc)
            if get_setting("access_token"):
                if get_setting("last_daily_sync_day") != now.date().isoformat():
                    # Mark the day first so a failing sync isn't retried every tick.
                    set_settings(last_daily_sync_day=now.date().isoformat())
                    try:
                        await sync_account()
                    except IGError as exc:
                        log.warning("daily sync failed: %s", exc)
                        set_settings(last_account_sync_errors=json.dumps({"sync": str(exc)}))
                await process_scheduled_posts()
                last = get_setting("last_media_snapshot")
                if not last or now - datetime.fromisoformat(last) >= timedelta(hours=SNAPSHOT_EVERY_HOURS):
                    set_settings(last_media_snapshot=now.isoformat(timespec="seconds"))
                    try:
                        await capture_media_snapshots()
                    except IGError as exc:
                        log.warning("media snapshot failed: %s", exc)
        except NotConnected:
            pass
        except Exception:  # keep the loop alive whatever happens
            log.exception("scheduler tick failed")
        _wake.clear()
        try:
            await asyncio.wait_for(_wake.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
