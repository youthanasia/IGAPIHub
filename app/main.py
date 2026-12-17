import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

from . import config
from .db import connect, get_setting, init_db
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
        result = {
            "snapshots": len(snaps),
            "newer": newer,
            "older": older,
            "not_following_back": _with_since(conn, newer, "following", g_new - f_new),
            "fans": sorted(f_new - g_new),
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


# ---------------------------------------------------------------- frontend

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=config.UPLOAD_DIR), name="uploads")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")
