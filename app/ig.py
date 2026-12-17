"""Instagram API (Instagram Login) client and token management.

Docs: https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login
Endpoints here follow those docs as of 2025-2026; Meta changes metrics often, so callers
treat individual metric failures as non-fatal.
"""

from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from . import config
from .db import get_setting, set_settings

REFRESH_WHEN_DAYS_LEFT = 10   # refresh long-lived tokens when this close to expiry
MIN_AGE_FOR_REFRESH = timedelta(hours=24)  # Meta refuses to refresh tokens under 24h old


class IGError(Exception):
    def __init__(self, message: str, code: int | None = None, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status


class NotConnected(IGError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _raise_for(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if resp.is_error or "error" in data:
        err = data.get("error") or {}
        msg = err.get("error_user_msg") or err.get("message") or data.get("error_message") or resp.text[:300]
        raise IGError(msg, err.get("code"), resp.status_code)
    return data


# ------------------------------------------------------------------ tokens

def token_status() -> dict:
    token = get_setting("access_token")
    expires = get_setting("token_expires_at")
    return {
        "connected": bool(token),
        "username": get_setting("username"),
        "user_id": get_setting("ig_user_id"),
        "account_type": get_setting("account_type"),
        "expires_at": expires,
        "issued_at": get_setting("token_issued_at"),
        "last_refresh_error": get_setting("last_refresh_error"),
        "oauth_available": bool(config.IG_APP_ID and config.IG_APP_SECRET and config.IG_REDIRECT_URI),
        "can_exchange": bool(config.IG_APP_SECRET),
        "public_base_url": config.PUBLIC_BASE_URL or None,
    }


def authorize_url(state: str) -> str:
    return config.AUTHORIZE_URL + "?" + urlencode({
        "client_id": config.IG_APP_ID,
        "redirect_uri": config.IG_REDIRECT_URI,
        "response_type": "code",
        "scope": ",".join(config.SCOPES),
        "state": state,
    })


async def exchange_code(code: str) -> str:
    """OAuth callback: code -> short-lived token -> long-lived token."""
    async with httpx.AsyncClient(timeout=30) as http:
        data = _raise_for(await http.post(f"{config.OAUTH_BASE}/oauth/access_token", data={
            "client_id": config.IG_APP_ID,
            "client_secret": config.IG_APP_SECRET,
            "grant_type": "authorization_code",
            "redirect_uri": config.IG_REDIRECT_URI,
            "code": code.removesuffix("#_"),
        }))
    short = data.get("access_token") or (data.get("data") or [{}])[0].get("access_token")
    if not short:
        raise IGError("Instagram didn't return an access token.")
    return await save_token(short)


async def save_token(token: str) -> str:
    """Store a pasted or OAuth token. Short-lived tokens are upgraded when the app secret is set."""
    token = token.strip()
    expires_in = None
    if config.IG_APP_SECRET:
        async with httpx.AsyncClient(timeout=30) as http:
            resp = await http.get(f"{config.GRAPH_BASE}/access_token", params={
                "grant_type": "ig_exchange_token",
                "client_secret": config.IG_APP_SECRET,
                "access_token": token,
            })
        try:
            data = _raise_for(resp)
            token, expires_in = data["access_token"], data.get("expires_in")
        except IGError:
            pass  # already long-lived (or exchange not allowed): keep the token as given

    # Validate it and learn who it belongs to.
    async with httpx.AsyncClient(timeout=30) as http:
        me = _raise_for(await http.get(f"{config.GRAPH_BASE}/{config.GRAPH_VERSION}/me", params={
            "fields": "user_id,username,account_type", "access_token": token,
        }))

    now = _now()
    set_settings(
        access_token=token,
        token_issued_at=now.isoformat(timespec="seconds"),
        # Unknown lifetime for pasted tokens: assume a long-lived token's 60 days.
        token_expires_at=(now + timedelta(seconds=int(expires_in or 60 * 86400))).isoformat(timespec="seconds"),
        ig_user_id=me.get("user_id") or me.get("id"),
        username=me.get("username"),
        account_type=me.get("account_type"),
        last_refresh_error=None,
    )
    return me.get("username") or ""


async def refresh_token_if_needed(force: bool = False) -> bool:
    token = get_setting("access_token")
    if not token:
        return False
    expires = datetime.fromisoformat(get_setting("token_expires_at") or _now().isoformat())
    issued = datetime.fromisoformat(get_setting("token_issued_at") or _now().isoformat())
    if not force and expires - _now() > timedelta(days=REFRESH_WHEN_DAYS_LEFT):
        return False
    if _now() - issued < MIN_AGE_FOR_REFRESH:
        return False
    async with httpx.AsyncClient(timeout=30) as http:
        resp = await http.get(f"{config.GRAPH_BASE}/refresh_access_token", params={
            "grant_type": "ig_refresh_token", "access_token": token,
        })
    try:
        data = _raise_for(resp)
    except IGError as exc:
        set_settings(last_refresh_error=f"{_now():%Y-%m-%d %H:%M} {exc}")
        raise
    now = _now()
    set_settings(
        access_token=data["access_token"],
        token_issued_at=now.isoformat(timespec="seconds"),
        token_expires_at=(now + timedelta(seconds=int(data.get("expires_in", 60 * 86400)))).isoformat(timespec="seconds"),
        last_refresh_error=None,
    )
    return True


def disconnect() -> None:
    set_settings(access_token=None, token_expires_at=None, token_issued_at=None,
                 ig_user_id=None, username=None, account_type=None, last_refresh_error=None)


# ------------------------------------------------------------------ client

class IG:
    """Thin async wrapper. Use as: async with IG() as ig: await ig.get("me", fields=...)"""

    def __init__(self):
        self.token = get_setting("access_token")
        self.user_id = get_setting("ig_user_id")
        if not self.token:
            raise NotConnected("Not connected to Instagram yet. Add an access token in Settings.")
        self.base = f"{config.GRAPH_BASE}/{config.GRAPH_VERSION}"

    async def __aenter__(self):
        self.http = httpx.AsyncClient(timeout=60)
        return self

    async def __aexit__(self, *exc):
        await self.http.aclose()

    async def get(self, path: str, **params) -> dict:
        params["access_token"] = self.token
        return _raise_for(await self.http.get(f"{self.base}/{path}", params=params))

    async def post(self, path: str, **params) -> dict:
        params["access_token"] = self.token
        return _raise_for(await self.http.post(f"{self.base}/{path}", data=params))

    async def delete(self, path: str) -> dict:
        return _raise_for(await self.http.delete(f"{self.base}/{path}", params={"access_token": self.token}))

    async def paged(self, path: str, limit: int, **params) -> list[dict]:
        """Follow paging.next until `limit` items are collected."""
        params.setdefault("limit", min(limit, 50))
        page = await self.get(path, **params)
        items = list(page.get("data", []))
        while len(items) < limit and (nxt := (page.get("paging") or {}).get("next")):
            page = _raise_for(await self.http.get(nxt))
            items.extend(page.get("data", []))
        return items[:limit]
