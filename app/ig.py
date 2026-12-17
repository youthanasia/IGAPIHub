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
        "never_expires": bool(get_setting("token_never_expires")),
        "api": "Facebook Graph API" if get_setting("graph_host") == "facebook" else "Instagram API",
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


def _host_base(host: str | None) -> str:
    return config.FB_GRAPH_BASE if host == "facebook" else config.GRAPH_BASE


async def _identify(http: httpx.AsyncClient, token: str, account_id: str = "") -> dict:
    """Work out which API the token is for and which Instagram account it controls.

    1. Instagram Login token (graph.instagram.com) - older apps.
    2. Facebook Graph API token (Unified login), trying in turn: an account id given by the user,
       the token's own "me" (when it is the Instagram account), Instagram accounts in the user's
       business portfolios, and Instagram accounts linked to their Facebook Pages.
    """
    errors = []
    if not account_id:
        try:
            me = _raise_for(await http.get(f"{config.GRAPH_BASE}/{config.GRAPH_VERSION}/me", params={
                "fields": "user_id,username,account_type", "access_token": token}))
            return {"host": "instagram", "user_id": me.get("user_id") or me.get("id"),
                    "username": me.get("username"), "account_type": me.get("account_type")}
        except IGError as exc:
            errors.append(f"Instagram API: {exc}")

    fb = f"{config.FB_GRAPH_BASE}/{config.GRAPH_VERSION}"

    async def fb_get(path, **params):
        return _raise_for(await http.get(f"{fb}/{path}", params={**params, "access_token": token}))

    async def as_ig_account(ig_id: str, how: str) -> dict | None:
        try:
            acct = await fb_get(ig_id, fields="id,username")
        except IGError as exc:
            errors.append(f"Facebook API ({how}): {exc}")
            return None
        if acct.get("username"):
            return {"host": "facebook", "user_id": acct["id"], "username": acct["username"],
                    "account_type": "PROFESSIONAL"}
        return None

    if account_id:
        found = await as_ig_account(account_id.strip(), "account id")
        if found:
            return found
        raise IGError("; ".join(errors) or "That account id isn't an Instagram account this token can access.")

    me_id = None
    try:
        me = await fb_get("me", fields="id")
        me_id = me.get("id")
    except IGError as exc:
        errors.append(f"Facebook API: {exc}")
    if me_id:
        found = await as_ig_account(me_id, "token owner")
        if found:
            return found
        errors.pop()  # expected to fail for a Facebook user; not worth reporting

    for path, fields, key in (
        ("me/businesses", "name,owned_instagram_accounts{id,username},instagram_business_accounts{id,username}", None),
        ("me/accounts", "name,instagram_business_account{id,username}", "instagram_business_account"),
    ):
        try:
            for item in (await fb_get(path, fields=fields)).get("data", []):
                candidates = [item[key]] if key and item.get(key) else [
                    a for k in ("owned_instagram_accounts", "instagram_business_accounts")
                    for a in (item.get(k) or {}).get("data", [])]
                for a in candidates:
                    if a.get("id"):
                        return {"host": "facebook", "user_id": a["id"], "username": a.get("username"),
                                "account_type": f"PROFESSIONAL (via {item.get('name')})"}
        except IGError:
            pass  # permission not granted for this lookup: try the next one
    errors.append("Facebook API: token works, but the Instagram account couldn't be found automatically. "
                  "Enter the Instagram account ID (the number under your username on the Meta token page) and save again")
    raise IGError("; ".join(errors))


async def _facebook_expiry(http: httpx.AsyncClient, token: str) -> int | None:
    """Unix expiry of a Facebook-API token: 0 = never expires, None = unknown."""
    try:
        data, _ = await _debug_token(http, token)
        return int((data.get("data") or {}).get("expires_at", 0))
    except (IGError, ValueError):
        return None


async def _debug_token(http: httpx.AsyncClient, token: str) -> tuple[dict, str | None]:
    """Ask Meta about a token. Uses the app's ID|secret when set, falling back to the token itself
    (e.g. when .env holds the Instagram app ID rather than the main App ID). Returns the
    response and any error from the app credentials."""
    url = f"{config.FB_GRAPH_BASE}/{config.GRAPH_VERSION}/debug_token"
    app_error = None
    if config.IG_APP_ID and config.IG_APP_SECRET:
        try:
            return _raise_for(await http.get(url, params={
                "input_token": token, "access_token": f"{config.IG_APP_ID}|{config.IG_APP_SECRET}"})), None
        except IGError as exc:
            app_error = str(exc)
    try:
        return _raise_for(await http.get(url, params={"input_token": token, "access_token": token})), app_error
    except IGError as exc:
        if app_error:
            raise IGError(f"{exc}. The app credentials in .env were also rejected: {app_error}. "
                          "Use the App ID and App secret from App settings → Basic in the Meta app, then restart.") from exc
        if not (config.IG_APP_ID and config.IG_APP_SECRET):
            raise IGError(f"{exc}. Add IG_APP_ID and IG_APP_SECRET (App settings → Basic) to .env and restart.") from exc
        raise


async def _exchange(http: httpx.AsyncClient, host: str, token: str) -> tuple[str, int | None] | None:
    """Swap a short-lived token for a long-lived one, if the app secret is configured."""
    if not config.IG_APP_SECRET:
        return None
    try:
        if host == "instagram":
            data = _raise_for(await http.get(f"{config.GRAPH_BASE}/access_token", params={
                "grant_type": "ig_exchange_token", "client_secret": config.IG_APP_SECRET, "access_token": token}))
        else:
            if not config.IG_APP_ID:
                return None
            data = _raise_for(await http.get(f"{config.FB_GRAPH_BASE}/{config.GRAPH_VERSION}/oauth/access_token", params={
                "grant_type": "fb_exchange_token", "client_id": config.IG_APP_ID,
                "client_secret": config.IG_APP_SECRET, "fb_exchange_token": token}))
        return data["access_token"], data.get("expires_in")
    except (IGError, KeyError):
        return None  # already long-lived, or exchange not allowed: keep the token as given


async def save_token(token: str, account_id: str = "") -> str:
    """Store a pasted or OAuth token, whichever API it belongs to."""
    token = "".join(token.split()).strip("\"'")  # drop stray spaces/newlines/quotes from copying
    async with httpx.AsyncClient(timeout=30) as http:
        who = await _identify(http, token, account_id)
        host = who["host"]
        expires_at: datetime | None
        never = False
        if host == "instagram":
            swapped = await _exchange(http, host, token)
            if swapped:
                token = swapped[0]
            expires_at = _now() + timedelta(seconds=int((swapped and swapped[1]) or 60 * 86400))
        else:
            exp = await _facebook_expiry(http, token)
            if exp and exp - _now().timestamp() < 2 * 86400:  # short-lived: try to extend
                swapped = await _exchange(http, host, token)
                if swapped:
                    token = swapped[0]
                    exp = await _facebook_expiry(http, token)
            never = exp == 0
            expires_at = None if never else (
                datetime.fromtimestamp(exp, timezone.utc) if exp else _now() + timedelta(days=60))

    now = _now()
    set_settings(
        access_token=token,
        graph_host=host,
        token_issued_at=now.isoformat(timespec="seconds"),
        token_expires_at=expires_at.isoformat(timespec="seconds") if expires_at else None,
        token_never_expires="1" if never else None,
        ig_user_id=who["user_id"],
        username=who["username"],
        account_type=who["account_type"],
        last_refresh_error=None,
    )
    return who["username"] or ""


async def refresh_token_if_needed(force: bool = False) -> bool:
    token = get_setting("access_token")
    if not token or get_setting("token_never_expires"):
        return False
    host = get_setting("graph_host") or "instagram"
    expires = datetime.fromisoformat(get_setting("token_expires_at") or _now().isoformat())
    issued = datetime.fromisoformat(get_setting("token_issued_at") or _now().isoformat())
    if not force and expires - _now() > timedelta(days=REFRESH_WHEN_DAYS_LEFT):
        return False
    if host == "instagram" and _now() - issued < MIN_AGE_FOR_REFRESH:
        return False
    async with httpx.AsyncClient(timeout=30) as http:
        try:
            if host == "instagram":
                data = _raise_for(await http.get(f"{config.GRAPH_BASE}/refresh_access_token", params={
                    "grant_type": "ig_refresh_token", "access_token": token}))
                new_token, expires_in = data["access_token"], data.get("expires_in", 60 * 86400)
            else:
                swapped = await _exchange(http, host, token)
                if not swapped:
                    raise IGError("Couldn't extend the token: set IG_APP_ID and IG_APP_SECRET in .env, "
                                  "or generate a new token and paste it in Settings.")
                new_token, expires_in = swapped[0], swapped[1] or 60 * 86400
        except IGError as exc:
            set_settings(last_refresh_error=f"{_now():%Y-%m-%d %H:%M} {exc}")
            raise
    now = _now()
    set_settings(
        access_token=new_token,
        token_issued_at=now.isoformat(timespec="seconds"),
        token_expires_at=(now + timedelta(seconds=int(expires_in))).isoformat(timespec="seconds"),
        last_refresh_error=None,
    )
    return True


async def token_info() -> dict:
    """What Meta says about the stored token: permissions granted, type, expiry (Facebook API tokens)."""
    token = get_setting("access_token")
    if not token:
        raise NotConnected("Not connected.")
    if get_setting("graph_host") != "facebook":
        return {"supported": False}
    async with httpx.AsyncClient(timeout=30) as http:
        data, app_error = await _debug_token(http, token)
    d = data.get("data") or {}
    return {"supported": True, "app_credentials_error": app_error, "valid": d.get("is_valid"), "type": d.get("type"),
            "scopes": sorted(d.get("scopes") or []), "expires_at": d.get("expires_at"),
            "granular_scopes": d.get("granular_scopes") or []}


def disconnect() -> None:
    set_settings(access_token=None, token_expires_at=None, token_issued_at=None, graph_host=None,
                 token_never_expires=None, ig_user_id=None, username=None, account_type=None,
                 last_refresh_error=None)


# ------------------------------------------------------------------ client

class IG:
    """Thin async wrapper. Use as: async with IG() as ig: await ig.get("me", fields=...)"""

    def __init__(self):
        self.token = get_setting("access_token")
        self.user_id = get_setting("ig_user_id")
        if not self.token:
            raise NotConnected("Not connected to Instagram yet. Add an access token in Settings.")
        self.base = f"{_host_base(get_setting('graph_host'))}/{config.GRAPH_VERSION}"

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
