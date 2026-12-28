import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

from . import config
from .db import connect, get_setting, init_db, set_settings
from .exports import ExportError, parse_export
from .routes_ig import router as ig_router
from .services import scheduler_loop

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
# httpx logs every request URL at INFO, and Graph API URLs carry the access token. Never log them.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    task = asyncio.create_task(scheduler_loop())
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


app = FastAPI(title="Instagram Growth Dashboard", lifespan=lifespan)
init_db()
app.include_router(ig_router)

PUBLIC_HOST = urlparse(config.PUBLIC_BASE_URL).hostname if config.PUBLIC_BASE_URL else None
PUBLIC_PATHS = ("/uploads/", "/auth/callback")


@app.middleware("http")
async def local_only(request: Request, call_next):
    """The dashboard controls your account, so only media files and the OAuth callback may be
    reached through a public tunnel. Everything else answers to this PC only."""
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(":")[0]
    external = bool(request.headers.get("x-forwarded-for")) or (PUBLIC_HOST and host == PUBLIC_HOST)
    client = request.client.host if request.client else ""
    allowed = {"127.0.0.1", "::1", "localhost", "testclient"} | config.ALLOWED_CLIENTS
    if (external or client not in allowed) \
            and not request.url.path.startswith(PUBLIC_PATHS):
        return PlainTextResponse("Not available remotely.", status_code=403)
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"  # always pick up new versions after git pull
    return response


# ---------------------------------------------------------------- snapshots

def _members(conn, snapshot_id: int, kind: str) -> set[str]:
    rows = conn.execute(
        "SELECT username FROM snapshot_members WHERE snapshot_id = ? AND kind = ?",
        (snapshot_id, kind),
    )
    return {r["username"] for r in rows}


def _sync_outreach(conn) -> int:
    """Update outreach statuses from the latest snapshot. Returns rows changed."""
    latest = conn.execute("SELECT id FROM snapshots ORDER BY taken_at DESC, id DESC LIMIT 1").fetchone()
    if not latest:
        return 0
    followers = _members(conn, latest["id"], "follower")
    changed = 0
    for row in conn.execute("SELECT id, username, status FROM outreach").fetchall():
        new = row["status"]
        if row["status"] in ("pending", "no_response") and row["username"] in followers:
            new = "followed_back"
        elif row["status"] == "followed_back" and row["username"] not in followers:
            new = "unfollowed"
        elif row["status"] == "unfollowed" and row["username"] in followers:
            new = "followed_back"
        if new != row["status"]:
            conn.execute("UPDATE outreach SET status = ? WHERE id = ?", (new, row["id"]))
            changed += 1
    return changed


def _latest_snapshot(conn):
    return conn.execute("SELECT * FROM snapshots ORDER BY taken_at DESC, id DESC LIMIT 1").fetchone()


def _marked_follows_me(conn, snapshot_id: int) -> set[str]:
    """Accounts marked 'follows me' against this export (marks against older exports have lapsed)."""
    return {r["username"] for r in conn.execute("SELECT username FROM follows_me WHERE snapshot_id = ?", (snapshot_id,))}


STALE_AFTER_DAYS = 2
GRACE_DAYS = 3   # follows this close to the export had too little time to be followed back


def _export_ts(snap) -> float:
    dt = datetime.fromisoformat(snap["taken_at"])
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _grace_cutoff(snap) -> float:
    """Only follows before this count as 'not followed back': 3 days before the export, and 2+ days ago."""
    now = datetime.now(timezone.utc).timestamp()
    return min(now - 48 * 3600, _export_ts(snap) - GRACE_DAYS * 86400)


def _export_day(snap) -> str:
    """The day the export was made. taken_at is when it was uploaded, which can be days later, so
    use the date in Instagram's file name (instagram-<user>-2026-12-28-xxxx.zip) when it's earlier."""
    days = [snap["taken_at"][:10]]
    for text in re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", snap["label"] or ""):
        try:
            days.append(date.fromisoformat(text).isoformat())
        except ValueError:
            pass
    return min(days)


def _freshness(conn, snap) -> dict:
    """How old the export is and how many followers the live API shows since then."""
    age = (datetime.now(timezone.utc).timestamp() - _export_ts(snap)) / 86400
    live = conn.execute("SELECT day, followers FROM account_daily WHERE followers IS NOT NULL "
                        "ORDER BY day DESC LIMIT 1").fetchone()
    gained = live["followers"] - snap["followers"] if live and live["day"] >= snap["taken_at"][:10] else None
    return {
        "export_at": snap["taken_at"],
        "age_days": round(age, 1),
        "stale": age >= STALE_AFTER_DAYS,
        "export_followers": snap["followers"],
        "live_followers": live["followers"] if live else None,
        "gained_since": gained,
        "grace_cutoff": int(_grace_cutoff(snap)),
    }


def _with_since(conn, snapshot_id: int, kind: str, usernames: set[str]) -> list[dict]:
    """Usernames with the date the relationship started (newest first), from the export."""
    since = {r["username"]: r["since"] for r in conn.execute(
        "SELECT username, since FROM snapshot_members WHERE snapshot_id = ? AND kind = ?", (snapshot_id, kind))}
    rows = [{"username": u, "since": since.get(u)} for u in usernames]
    return sorted(rows, key=lambda r: (r["since"] or 0, r["username"]), reverse=True)


@app.post("/api/snapshots")
async def upload_snapshot(file: UploadFile = File(...), label: str = Form("")):
    try:
        parsed = parse_export(await file.read())
    except ExportError as exc:
        raise HTTPException(400, str(exc))
    own = (get_setting("username") or "").lower()
    if own:  # HTML exports can link to your own profile in the page header
        parsed.followers.pop(own, None)
        parsed.following.pop(own, None)

    # Exports carry no generation date, so upload time is the best "as of" we have.
    taken_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO snapshots (label, taken_at, followers, following) VALUES (?, ?, ?, ?)",
            (label or file.filename, taken_at, len(parsed.followers), len(parsed.following)),
        )
        sid = cur.lastrowid
        conn.executemany(
            "INSERT INTO snapshot_members (snapshot_id, kind, username, since) VALUES (?, ?, ?, ?)",
            [(sid, "follower", u, t) for u, t in parsed.followers.items()]
            + [(sid, "following", u, t) for u, t in parsed.following.items()],
        )
        updated = _sync_outreach(conn)

    return {
        "id": sid,
        "followers": len(parsed.followers),
        "following": len(parsed.following),
        "outreach_updated": updated,
        "following_with_dates": sum(1 for t in parsed.following.values() if t),
    }


@app.get("/api/snapshots")
def list_snapshots():
    with connect() as conn:
        rows = conn.execute("SELECT * FROM snapshots ORDER BY taken_at DESC, id DESC").fetchall()
    return [dict(r) for r in rows]


@app.delete("/api/snapshots/{sid}")
def delete_snapshot(sid: int):
    with connect() as conn:
        conn.execute("DELETE FROM snapshots WHERE id = ?", (sid,))
    return {"ok": True}


@app.get("/api/changes")
def changes(older: int | None = None, newer: int | None = None):
    with connect() as conn:
        snaps = conn.execute("SELECT id FROM snapshots ORDER BY taken_at DESC, id DESC").fetchall()
        if not snaps:
            return {"snapshots": 0}
        newer = newer or snaps[0]["id"]
        if older is None and len(snaps) > 1:
            older = snaps[1]["id"]

        f_new = _members(conn, newer, "follower")
        g_new = _members(conn, newer, "following")
        latest = _latest_snapshot(conn)
        marked = _marked_follows_me(conn, newer) if newer == latest["id"] else set()
        result = {
            "snapshots": len(snaps),
            "newer": newer,
            "older": older,
            "not_following_back": _with_since(conn, newer, "following", g_new - f_new - marked),
            "marked_follows_me": sorted(marked & (g_new - f_new)),
            "fans": sorted(f_new - g_new),
            "freshness": _freshness(conn, conn.execute("SELECT * FROM snapshots WHERE id = ?", (newer,)).fetchone()),
        }
        if older:
            f_old = _members(conn, older, "follower")
            g_old = _members(conn, older, "following")
            contacted = {
                r["username"] for r in conn.execute("SELECT DISTINCT username FROM outreach")
            }
            lost = sorted(f_old - f_new)
            result.update(
                unfollowed=[{"username": u, "from_outreach": u in contacted} for u in lost],
                new_followers=sorted(f_new - f_old),
                you_unfollowed=sorted(g_old - g_new),
                you_followed=sorted(g_new - g_old),
            )
    return result


@app.get("/api/analysis")
def analysis(snapshot: int | None = None):
    """Outreach analysis from the follow dates in an export (latest by default)."""
    import statistics
    from datetime import timedelta

    with connect() as conn:
        snaps = conn.execute("SELECT id, taken_at FROM snapshots ORDER BY taken_at DESC, id DESC").fetchall()
        if not snaps:
            return {"available": False}
        sid = snapshot or snaps[0]["id"]

        def members(snapshot_id, kind):
            return {r["username"]: r["since"] for r in conn.execute(
                "SELECT username, since FROM snapshot_members WHERE snapshot_id = ? AND kind = ?", (snapshot_id, kind))}

        F, G = members(sid, "follower"), members(sid, "following")
        # Compare with the newest earlier export that actually differs: re-uploads of the
        # same zip would otherwise make "retention" meaningless.
        taken = next(x["taken_at"] for x in snaps if x["id"] == sid)
        F_old = G_old = None
        for s_ in snaps:
            if s_["id"] == sid or s_["taken_at"] > taken:
                continue
            f_o, g_o = members(s_["id"], "follower"), members(s_["id"], "following")
            if f_o.keys() != F.keys() or g_o.keys() != G.keys():
                F_old, G_old = f_o, g_o
                break
        # Everyone you followed first, from every export so far: {(username, followed at): followed back}.
        # The latest export alone leaves out accounts you've since unfollowed, mostly ones that never
        # followed back, which made older weeks look far better than they were.
        followed: dict[tuple[str, int], bool] = {}
        they_were_first: set[tuple[str, int]] = set()
        for s_ in snaps:
            if s_["taken_at"] > taken:
                continue
            f_s = members(s_["id"], "follower")
            for u, gt in members(s_["id"], "following").items():
                if not gt:
                    continue
                if f_s.get(u) and f_s[u] < gt:
                    they_were_first.add((u, gt))
                else:
                    followed[u, gt] = followed.get((u, gt), False) or u in f_s

    dated = sum(1 for t in F.values() if t) + sum(1 for t in G.values() if t)
    if not dated:
        return {"available": False, "reason": "This export has no follow dates. Upload a newer export."}

    now = datetime.now(timezone.utc).timestamp()
    you_first, they_first, fans = [], [], []
    for u, ft in F.items():
        gt = G.get(u)
        if gt is None:
            fans.append({"username": u, "since": ft})
        elif gt and ft and gt < ft:
            you_first.append((u, (ft - gt) / 3600))
        else:
            they_first.append(u)
    hours = [h for _, h in you_first]

    def week_start(ts):
        d = datetime.fromtimestamp(ts, timezone.utc).date()
        return (d - timedelta(days=d.weekday())).isoformat()

    cohorts: dict[str, list[int]] = {}
    for (u, gt), back in followed.items():
        if (u, gt) in they_were_first:
            continue  # they followed first: not outreach
        c = cohorts.setdefault(week_start(gt), [0, 0])
        c[0] += 1
        c[1] += back
    no_follow_back = [{"username": u, "since": gt, "hours": round((now - gt) / 3600, 1)}
                      for u, gt in G.items() if gt and u not in F]
    new_per_week: dict[str, int] = {}
    for t in F.values():
        if t:
            new_per_week[week_start(t)] = new_per_week.get(week_start(t), 0) + 1

    retention = None
    if F_old is not None:
        def kept(group):
            group = [u for u in group if u in F_old]
            return {"was": len(group), "still": sum(1 for u in group if u in F)}
        old_you_first = [u for u, ft in F_old.items() if G_old.get(u) and ft and G_old[u] < ft]
        old_they_first = [u for u, ft in F_old.items() if G_old.get(u) and ft and G_old[u] >= ft]
        old_fans = [u for u in F_old if u not in G_old]
        retention = {"you_followed_first": kept(old_you_first), "they_followed_first": kept(old_they_first),
                     "you_dont_follow": kept(old_fans)}

    return {
        "available": True,
        "snapshot": sid,
        "counts": {"followers": len(F), "following": len(G), "you_followed_first": len(you_first),
                   "they_followed_first": len(they_first), "fans": len(fans)},
        "follow_back_hours": {
            "median": round(statistics.median(hours), 1) if hours else None,
            "within_24h": round(100 * sum(h <= 24 for h in hours) / len(hours)) if hours else None,
            "within_72h": round(100 * sum(h <= 72 for h in hours) / len(hours)) if hours else None,
        },
        "weeks": [{"day": w, "followed": c[0], "followed_back": c[1], "rate": round(100 * c[1] / c[0])}
                  for w, c in sorted(cohorts.items())],
        "new_followers_per_week": [{"day": w, "new_followers": n} for w, n in sorted(new_per_week.items())],
        "fans": sorted(fans, key=lambda r: r["since"] or 0, reverse=True),
        "no_follow_back_48h": sorted([r for r in no_follow_back if r["hours"] >= 48], key=lambda r: r["since"]),
        "retention": retention,
        # when each current follower followed (unix time): the page buckets these by local hour/day
        "follow_times": sorted(t for t in F.values() if t),
    }


# ---------------------------------------------------------------- outreach

STATUSES = {"pending", "followed_back", "no_response", "unfollowed"}


class OutreachIn(BaseModel):
    username: str
    contacted_on: date | None = None
    action: str = "followed"
    source: str | None = None
    notes: str | None = None

    @field_validator("username")
    @classmethod
    def clean_username(cls, v: str) -> str:
        v = v.strip().lstrip("@").lower()
        if "instagram.com/" in v:
            v = v.split("instagram.com/")[1].split("/")[0].split("?")[0]
        if not v:
            raise ValueError("username is required")
        return v


class OutreachPatch(BaseModel):
    status: str | None = None
    notes: str | None = None
    source: str | None = None


@app.get("/api/outreach")
def list_outreach():
    with connect() as conn:
        rows = conn.execute("SELECT * FROM outreach ORDER BY contacted_on DESC, id DESC").fetchall()
        items = [dict(r) for r in rows]
    total = len(items)
    counts = {s: sum(1 for i in items if i["status"] == s) for s in STATUSES}
    gained = counts["followed_back"] + counts["unfollowed"]
    return {
        "items": items,
        "stats": {
            "total": total,
            **counts,
            "follow_back_rate": round(100 * gained / total, 1) if total else 0,
            "retention_rate": round(100 * counts["followed_back"] / gained, 1) if gained else 0,
        },
    }


@app.post("/api/outreach")
def add_outreach(entry: OutreachIn):
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO outreach (username, contacted_on, action, source, notes) VALUES (?, ?, ?, ?, ?)",
            (
                entry.username,
                (entry.contacted_on or date.today()).isoformat(),
                entry.action,
                entry.source,
                entry.notes,
            ),
        )
        _sync_outreach(conn)
    return {"id": cur.lastrowid}


@app.patch("/api/outreach/{oid}")
def update_outreach(oid: int, patch: OutreachPatch):
    fields = patch.model_dump(exclude_none=True)
    if "status" in fields and fields["status"] not in STATUSES:
        raise HTTPException(400, f"status must be one of {sorted(STATUSES)}")
    if not fields:
        return {"ok": True}
    with connect() as conn:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE outreach SET {sets} WHERE id = ?", (*fields.values(), oid))
    return {"ok": True}


@app.delete("/api/outreach/{oid}")
def delete_outreach(oid: int):
    with connect() as conn:
        conn.execute("DELETE FROM outreach WHERE id = ?", (oid,))
    return {"ok": True}


# ---------------------------------------------------------------- daily unfollow list

DEFAULT_UNFOLLOWS_PER_DAY = 30
BIG_ACCOUNT = 10_000     # accounts this big rarely follow back: suggest them first


class UnfollowMark(BaseModel):
    status: str | None = None     # done | keep | None (clear)


class PerDay(BaseModel):
    per_day: int


def _unfollows_per_day() -> int:
    return int(get_setting("unfollow_per_day") or DEFAULT_UNFOLLOWS_PER_DAY)


@app.get("/api/unfollow")
def unfollow_list():
    """Today's batch from 'not following you back': big accounts first, then the ones you followed
    longest ago. Leaves out follows from the 3 days before the export (no time to follow back yet)
    and accounts marked 'follows me'. Done ones stay ticked for the day, then drop out, but come back
    if an export made on a later day shows you still follow them."""
    today = date.today().isoformat()
    per_day = _unfollows_per_day()
    with connect() as conn:
        snap = _latest_snapshot(conn)
        if not snap:
            return {"available": False, "per_day": per_day}
        followers = _members(conn, snap["id"], "follower") | _marked_follows_me(conn, snap["id"])
        following = {r["username"]: r["since"] for r in conn.execute(
            "SELECT username, since FROM snapshot_members WHERE snapshot_id = ? AND kind = 'following'", (snap["id"],))}
        marks = {r["username"]: dict(r) for r in conn.execute("SELECT * FROM unfollow_list")}
        lookups = {r["username"]: dict(r) for r in conn.execute("SELECT * FROM account_lookup")}
        freshness = _freshness(conn, snap)
        export_day = _export_day(snap)
    cutoff = freshness["grace_cutoff"]
    not_back = [u for u in following if u not in followers]
    candidates = [u for u in not_back if not following[u] or following[u] <= cutoff]

    # Ticked done on a day before the export was made, yet still followed in it: suggest again.
    # A tick on the export's own day may have come after it, so that one waits for the next export.
    returned = {u: marks.pop(u)["marked_on"] for u in candidates
                if u in marks and marks[u]["status"] == "done" and marks[u]["marked_on"] < export_day}

    def followed_again(u):
        since = following.get(u)
        return bool(since) and date.fromtimestamp(since).isoformat() > returned[u]

    def row(u):
        lk = lookups.get(u) or {}
        return {"username": u, "since": following.get(u), "followers": lk.get("followers"),
                "name": lk.get("name"), "personal": lk.get("status") == "personal",
                "status": (marks.get(u) or {}).get("status"),
                "done_before": returned.get(u), "followed_again": u in returned and followed_again(u)}

    def priority(u):
        f = (lookups.get(u) or {}).get("followers") or 0
        return (0 if f >= BIG_ACCOUNT else 1, -f if f >= BIG_ACCOUNT else 0, following.get(u) or 0)

    done_today = [u for u in candidates if marks.get(u, {}).get("status") == "done" and marks[u]["marked_on"] == today]
    open_ = sorted((u for u in candidates if u not in marks), key=priority)
    batch = done_today + open_[:max(0, per_day - len(done_today))]
    return {
        "available": True,
        "per_day": per_day,
        "done_today": len(done_today),
        "items": [row(u) for u in batch],
        "left_after_today": max(0, len(open_) - max(0, per_day - len(done_today))),
        "done_total": sum(1 for m in marks.values() if m["status"] == "done"),
        "returned": len(returned),                    # ticked done, but the export shows you still follow them
        "waiting": len(not_back) - len(candidates),   # followed too close to the export to judge
        "freshness": freshness,
        "kept": sorted((row(u) for u in candidates if marks.get(u, {}).get("status") == "keep"),
                       key=lambda r: r["username"]),
    }


@app.post("/api/unfollow/{username}")
def mark_unfollow(username: str, body: UnfollowMark):
    username = username.strip().lstrip("@").lower()
    with connect() as conn:
        if body.status is None:
            conn.execute("DELETE FROM unfollow_list WHERE username = ?", (username,))
        elif body.status in ("done", "keep"):
            conn.execute("INSERT INTO unfollow_list (username, status, marked_on) VALUES (?, ?, ?) "
                         "ON CONFLICT(username) DO UPDATE SET status = excluded.status, marked_on = excluded.marked_on",
                         (username, body.status, date.today().isoformat()))
        else:
            raise HTTPException(400, "status must be done, keep or null")
    return {"ok": True}


class FollowsMe(BaseModel):
    follows: bool = True


@app.post("/api/follows-me/{username}")
def mark_follows_me(username: str, body: FollowsMe):
    """You checked on Instagram that this account follows you: hide it until the next export."""
    username = username.strip().lstrip("@").lower()
    with connect() as conn:
        if not body.follows:
            conn.execute("DELETE FROM follows_me WHERE username = ?", (username,))
            return {"ok": True}
        snap = _latest_snapshot(conn)
        if not snap:
            raise HTTPException(400, "Upload an export first.")
        conn.execute("INSERT INTO follows_me (username, snapshot_id, marked_on) VALUES (?, ?, ?) "
                     "ON CONFLICT(username) DO UPDATE SET snapshot_id = excluded.snapshot_id, marked_on = excluded.marked_on",
                     (username, snap["id"], date.today().isoformat()))
    return {"ok": True}


@app.post("/api/unfollow-settings")
def set_unfollow_settings(body: PerDay):
    if not 1 <= body.per_day <= 200:
        raise HTTPException(400, "Pick between 1 and 200 a day.")
    set_settings(unfollow_per_day=body.per_day)
    return {"ok": True}


# ---------------------------------------------------------------- pages to research

@app.get("/api/page-suggestions")
def page_suggestions(min_followers: int = 10_000):
    """Big Business/Creator pages you follow (from the latest export + follower lookups), biggest first."""
    with connect() as conn:
        snap = conn.execute("SELECT id FROM snapshots ORDER BY taken_at DESC, id DESC LIMIT 1").fetchone()
        if not snap:
            return []
        rows = conn.execute(
            "SELECT l.username, l.followers, l.name FROM account_lookup l JOIN snapshot_members m "
            "ON m.username = l.username AND m.snapshot_id = ? AND m.kind = 'following' "
            "WHERE l.status = 'ok' AND l.followers >= ? ORDER BY l.followers DESC LIMIT 60",
            (snap["id"], min_followers)).fetchall()
    return [dict(r) for r in rows]


class PageList(BaseModel):
    name: str
    usernames: list[str]


@app.get("/api/page-lists")
def page_lists():
    """Named lists of pages to research, e.g. "Car pages", "AI music creators"."""
    return json.loads(get_setting("page_lists") or "{}")


@app.post("/api/page-lists")
def save_page_list(body: PageList):
    name = body.name.strip()[:60]
    if not name:
        raise HTTPException(400, "Give the list a name.")
    users = list(dict.fromkeys(u.strip().lstrip("@").lower() for u in body.usernames if u.strip()))[:30]
    lists = page_lists()
    lists[name] = users
    set_settings(page_lists=json.dumps(lists))
    return lists


@app.delete("/api/page-lists/{name}")
def delete_page_list(name: str):
    lists = page_lists()
    lists.pop(name, None)
    set_settings(page_lists=json.dumps(lists))
    return lists


# ---------------------------------------------------------------- saved replies

class ReplyTemplate(BaseModel):
    text: str


@app.get("/api/replies")
def list_replies():
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT id, text FROM reply_templates ORDER BY id")]


@app.post("/api/replies")
def add_reply(body: ReplyTemplate):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Write the reply first.")
    with connect() as conn:
        cur = conn.execute("INSERT INTO reply_templates (text) VALUES (?)", (text[:2000],))
    return {"id": cur.lastrowid}


@app.delete("/api/replies/{rid}")
def delete_reply(rid: int):
    with connect() as conn:
        conn.execute("DELETE FROM reply_templates WHERE id = ?", (rid,))
    return {"ok": True}


# ---------------------------------------------------------------- weekly summary

@app.get("/api/summary")
def weekly_summary():
    """This week (last 7 full days) against the week before. Uses stored data only: no Instagram calls."""
    from datetime import timedelta

    today = date.today()
    weeks = [(today - timedelta(days=7), today - timedelta(days=1)),
             (today - timedelta(days=14), today - timedelta(days=8))]
    with connect() as conn:
        def totals(a, b):
            r = conn.execute("SELECT SUM(new_follows) f, SUM(unfollows) u, SUM(reach) r, SUM(views) v, COUNT(*) n "
                             "FROM account_daily WHERE day BETWEEN ? AND ?", (a.isoformat(), b.isoformat())).fetchone()
            return {"follows": r["f"], "unfollows": r["u"], "reach": r["r"], "views": r["v"], "days": r["n"]}
        this, last = totals(*weeks[0]), totals(*weeks[1])
        fol = conn.execute("SELECT followers FROM account_daily WHERE followers IS NOT NULL ORDER BY day DESC LIMIT 1").fetchone()
        cache = {r["key"]: (json.loads(r["data"]), r["fetched_at"]) for r in conn.execute(
            "SELECT * FROM api_cache WHERE key IN ('media:50', 'comments:25')")}
        insights = {r["media_id"]: json.loads(r["data"]).get("insights", {}) for r in conn.execute("SELECT * FROM media_cache")}
        handled = {r["comment_id"] for r in conn.execute("SELECT comment_id FROM comment_state WHERE handled = 1")}
        snap = conn.execute("SELECT taken_at FROM snapshots ORDER BY taken_at DESC LIMIT 1").fetchone()

    best = None
    if "media:50" in cache:
        since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        recent = [m for m in cache["media:50"][0]
                  if m["timestamp"].replace("+0000", "+00:00") >= since]
        for m in recent:
            reach = (insights.get(m["id"]) or {}).get("reach")
            if best is None or (reach or 0) > (best["reach"] or 0):
                best = {"id": m["id"], "caption": (m.get("caption") or "")[:80], "permalink": m.get("permalink"),
                        "thumbnail_url": m.get("thumbnail_url") or m.get("media_url"), "reach": reach,
                        "timestamp": m["timestamp"]}
        best = {"post": best, "posts_this_week": len(recent)}

    comments = None
    if "comments:25" in cache:
        items, fetched = cache["comments:25"]
        comments = {"waiting": sum(1 for c in items if not c.get("answered") and not c.get("hidden")
                                   and c["id"] not in handled), "fetched_at": fetched}

    a = analysis()
    rates = [w for w in a.get("weeks", []) if w["followed"] >= 5] if a.get("available") else []
    return {
        "followers": fol["followers"] if fol else None,
        "this_week": this, "last_week": last,
        "range": [weeks[0][0].isoformat(), weeks[0][1].isoformat()],
        "best_post": best,
        "comments": comments,
        "follow_back": {"latest": rates[-1] if rates else None, "previous": rates[-2] if len(rates) > 1 else None},
        "unfollow": {"done_today": unfollow_list().get("done_today", 0), "per_day": _unfollows_per_day()},
        "last_export": snap["taken_at"] if snap else None,
    }


# ---------------------------------------------------------------- frontend

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=config.UPLOAD_DIR), name="uploads")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")
