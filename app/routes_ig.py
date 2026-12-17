import json
import secrets
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, field_validator

from . import config, experiments, ig, services
from .db import connect, get_setting, set_settings

router = APIRouter()


def _wrap(exc: Exception) -> HTTPException:
    if isinstance(exc, ig.NotConnected):
        return HTTPException(409, str(exc))
    if isinstance(exc, ig.IGError):
        return HTTPException(502, f"Instagram: {exc}")
    return HTTPException(500, str(exc))


# ------------------------------------------------------------ #984 auth / token

class TokenIn(BaseModel):
    token: str
    account_id: str = ""   # Instagram account id, when it can't be found automatically


@router.get("/api/ig/status")
def status():
    return ig.token_status()


@router.post("/api/ig/token")
async def set_token(body: TokenIn):
    try:
        username = await ig.save_token(body.token, body.account_id)
    except ig.IGError as exc:
        raise HTTPException(400, f"Couldn't connect: {exc}")
    services.wake_scheduler()
    return {"username": username}


@router.post("/api/ig/token/refresh")
async def refresh_token():
    try:
        refreshed = await ig.refresh_token_if_needed(force=True)
    except ig.IGError as exc:
        raise _wrap(exc)
    if not refreshed:
        st = ig.token_status()
        if st["never_expires"]:
            raise HTTPException(400, "This token never expires, so it doesn't need refreshing.")
        raise HTTPException(400, "Tokens can only be refreshed once they are at least 24 hours old.")
    return ig.token_status()


@router.get("/api/ig/token/info")
async def token_info():
    try:
        return await ig.token_info()
    except Exception as exc:
        raise _wrap(exc)


@router.delete("/api/ig/token")
def disconnect():
    ig.disconnect()
    return {"ok": True}


@router.get("/auth/login")
def oauth_login():
    if not ig.token_status()["oauth_available"]:
        raise HTTPException(400, "Set IG_APP_ID, IG_APP_SECRET and IG_REDIRECT_URI in .env to use Instagram login.")
    state = secrets.token_urlsafe(16)
    set_settings(oauth_state=state)
    return RedirectResponse(ig.authorize_url(state))


@router.get("/auth/callback")
async def oauth_callback(code: str = "", state: str = "", error_description: str = ""):
    if error_description:
        return HTMLResponse(f"<p>Instagram login failed: {error_description}</p>", 400)
    if not code or not state or state != get_setting("oauth_state"):
        return HTMLResponse("<p>Login link expired or invalid. Start again from the dashboard.</p>", 400)
    set_settings(oauth_state=None)
    try:
        username = await ig.exchange_code(code)
    except ig.IGError as exc:
        return HTMLResponse(f"<p>Couldn't get a token: {exc}</p>", 400)
    services.wake_scheduler()
    return HTMLResponse(f"<p>Connected as @{username}. You can close this tab and go back to the dashboard "
                        f"(http://localhost:8000).</p>")


# ------------------------------------------------------------ #985 insights

@router.post("/api/ig/sync")
async def sync(days: int = 30):
    try:
        return await services.sync_account(min(max(days, 1), 30))
    except Exception as exc:
        raise _wrap(exc)


@router.get("/api/ig/history")
def history(days: int = 90):
    return services.account_history(days)


# ------------------------------------------------------------ #986 content

@router.get("/api/ig/media")
async def media(limit: int = 50, refresh: bool = False):
    try:
        return await services.content_ranking(min(limit, 200), refresh)
    except Exception as exc:
        raise _wrap(exc)


@router.post("/api/ig/media/{mid}/trial")
def trial_media(mid: str, trial: bool = True):
    services.set_trial(mid, trial)
    return {"ok": True}


@router.get("/api/ig/audience")
async def audience(refresh: bool = False):
    try:
        return await services.audience(refresh)
    except Exception as exc:
        raise _wrap(exc)


# ------------------------------------------------------------ experiments

class ExperimentIn(BaseModel):
    kind: str
    config: dict


class AssignIn(BaseModel):
    media_id: str
    arm: int | None = None      # None = back to automatic, -1 = leave out


@router.get("/api/experiments")
def list_experiments():
    return experiments.list_all()


@router.post("/api/experiments")
def create_experiment(body: ExperimentIn):
    try:
        return {"id": experiments.create(body.kind, body.config)}
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/experiments/{eid}")
async def experiment_results(eid: int):
    try:
        return await experiments.results(eid)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except Exception as exc:
        raise _wrap(exc)


@router.post("/api/experiments/{eid}/end")
def end_experiment(eid: int):
    experiments.end(eid)
    return {"ok": True}


@router.delete("/api/experiments/{eid}")
def delete_experiment(eid: int):
    experiments.delete(eid)
    return {"ok": True}


@router.post("/api/experiments/{eid}/assign")
def assign_post(eid: int, body: AssignIn):
    experiments.assign(eid, body.media_id, body.arm)
    return {"ok": True}


# ------------------------------------------------------------ hashtag research

class TagIn(BaseModel):
    tag: str
    refresh: bool = False


class PagesIn(BaseModel):
    usernames: list[str]
    refresh: bool = False


@router.get("/api/ig/hashtags")
def researched_hashtags():
    return services.researched_hashtags()


@router.post("/api/ig/hashtags")
async def research_hashtag(body: TagIn):
    try:
        return await services.hashtag_research(body.tag, body.refresh)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise _wrap(exc)


@router.post("/api/ig/page-hashtags")
async def page_hashtags(body: PagesIn):
    try:
        return await services.page_hashtags(body.usernames, body.refresh)
    except Exception as exc:
        raise _wrap(exc)


@router.post("/api/ig/media/{mid}/exclude")
def exclude_media(mid: str, excluded: bool = True):
    services.set_excluded(mid, excluded)
    return {"ok": True}


class LookupIn(BaseModel):
    usernames: list[str]


@router.post("/api/ig/lookup")
async def lookup(body: LookupIn):
    if len(body.usernames) > 50:
        raise HTTPException(400, "Look up at most 50 accounts per request.")
    try:
        return await services.lookup_accounts(body.usernames)
    except Exception as exc:
        raise _wrap(exc)


@router.get("/api/ig/lookup")
def lookup_cached(usernames: str = ""):
    return services.cached_lookups([u for u in usernames.split(",") if u])


# ------------------------------------------------------------ #987 comments

class ReplyIn(BaseModel):
    message: str

    @field_validator("message")
    @classmethod
    def not_empty(cls, v):
        if not v.strip():
            raise ValueError("Reply can't be empty")
        return v.strip()


@router.get("/api/ig/comments")
async def comments(media_limit: int = 25, refresh: bool = False):
    try:
        return await services.comment_inbox(min(media_limit, 100), refresh)
    except Exception as exc:
        raise _wrap(exc)


@router.post("/api/ig/comments/{cid}/reply")
async def reply(cid: str, body: ReplyIn):
    try:
        return await services.reply_to_comment(cid, body.message)
    except Exception as exc:
        raise _wrap(exc)


@router.post("/api/ig/comments/{cid}/hide")
async def hide(cid: str, hide: bool = True):
    try:
        return await services.hide_comment(cid, hide)
    except Exception as exc:
        raise _wrap(exc)


@router.delete("/api/ig/comments/{cid}")
async def delete_comment(cid: str):
    try:
        return await services.delete_comment(cid)
    except Exception as exc:
        raise _wrap(exc)


@router.post("/api/ig/comments/{cid}/handled")
def handled(cid: str, handled: bool = True):
    services.mark_comment(cid, handled)
    return {"ok": True}


# ------------------------------------------------------------ #988 publishing

KINDS = {"IMAGE", "CAROUSEL", "REELS", "STORIES"}


class PostIn(BaseModel):
    kind: str
    media_urls: list[str]
    caption: str = ""
    publish_at: datetime | None = None   # None = now
    trial: bool = False
    graduation: str = "MANUAL"
    share_to_feed: bool = True

    @field_validator("kind")
    @classmethod
    def valid_kind(cls, v):
        v = v.upper()
        if v not in KINDS:
            raise ValueError(f"kind must be one of {sorted(KINDS)}")
        return v

    @field_validator("media_urls")
    @classmethod
    def valid_urls(cls, v):
        v = [u.strip() for u in v if u.strip()]
        if not v:
            raise ValueError("Add at least one media URL")
        for u in v:
            if not u.startswith("https://"):
                raise ValueError(f"Instagram needs public https:// URLs (got {u[:60]})")
        return v

    @field_validator("graduation")
    @classmethod
    def valid_graduation(cls, v):
        if v not in ("MANUAL", "SS_PERFORMANCE"):
            raise ValueError("graduation must be MANUAL or SS_PERFORMANCE")
        return v


@router.post("/api/ig/posts")
def create_post(p: PostIn):
    if p.kind == "CAROUSEL" and not 2 <= len(p.media_urls) <= 10:
        raise HTTPException(400, "A carousel needs 2 to 10 items.")
    if p.kind != "CAROUSEL" and len(p.media_urls) != 1:
        raise HTTPException(400, f"A {p.kind.lower()} post takes exactly one media URL.")
    if p.trial and p.kind != "REELS":
        raise HTTPException(400, "Only reels can be trial reels.")
    when = p.publish_at or datetime.now(timezone.utc)
    if when.tzinfo is None:
        raise HTTPException(400, "publish_at must include a timezone.")
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO scheduled_posts (kind, media_urls, caption, trial, graduation, share_to_feed, publish_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (p.kind, json.dumps(p.media_urls), p.caption, int(p.trial), p.graduation if p.trial else None,
             int(p.share_to_feed), when.astimezone(timezone.utc).isoformat(timespec="seconds")))
    services.wake_scheduler()
    return {"id": cur.lastrowid}


@router.get("/api/ig/posts")
def list_posts():
    with connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM scheduled_posts ORDER BY publish_at DESC")]
    for r in rows:
        r["media_urls"] = json.loads(r["media_urls"])
    return rows


@router.post("/api/ig/posts/{pid}/cancel")
def cancel_post(pid: int):
    with connect() as conn:
        cur = conn.execute("UPDATE scheduled_posts SET status = 'cancelled' WHERE id = ? AND status = 'scheduled'", (pid,))
    if not cur.rowcount:
        raise HTTPException(400, "Only posts that haven't started publishing can be cancelled.")
    return {"ok": True}


@router.post("/api/ig/posts/{pid}/retry")
def retry_post(pid: int):
    with connect() as conn:
        conn.execute("UPDATE scheduled_posts SET status = 'scheduled', error = NULL, container_id = NULL "
                     "WHERE id = ? AND status = 'failed'", (pid,))
    services.wake_scheduler()
    return {"ok": True}


@router.get("/api/ig/publishing-limit")
async def limit():
    try:
        return await services.publishing_limit()
    except Exception as exc:
        raise _wrap(exc)


ALLOWED_UPLOAD = {".jpg", ".jpeg", ".png", ".mp4", ".mov"}


@router.post("/api/ig/uploads")
async def upload(file: UploadFile = File(...)):
    if not config.PUBLIC_BASE_URL:
        raise HTTPException(400, "Set PUBLIC_BASE_URL in .env (e.g. a VS Code dev tunnel address) to publish files "
                                 "from your PC, or paste a public https:// media URL instead.")
    ext = "." + (file.filename or "").rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_UPLOAD:
        raise HTTPException(400, f"Allowed file types: {', '.join(sorted(ALLOWED_UPLOAD))}")
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{ext}"
    (config.UPLOAD_DIR / name).write_bytes(await file.read())
    return {"url": f"{config.PUBLIC_BASE_URL}/uploads/{name}"}
