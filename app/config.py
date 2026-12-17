"""Settings from .env (see .env.example). Secrets never go in git."""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


IG_APP_ID = _get("IG_APP_ID")
IG_APP_SECRET = _get("IG_APP_SECRET")
# Common mix-ups: an access token pasted as the secret, or the Instagram account id as the app id.
if IG_APP_SECRET.startswith(("EAA", "IG")) or len(IG_APP_SECRET) > 64:
    print("WARNING: IG_APP_SECRET in .env looks like an access token. Use the App secret from "
          "App settings -> Basic, and paste access tokens in the dashboard's Settings instead.")
if IG_APP_ID.startswith("1784"):
    print("WARNING: IG_APP_ID in .env looks like an Instagram account id. Use the App ID from "
          "App settings -> Basic.")
# Must exactly match a redirect URI configured in the Meta app (Instagram Login requires HTTPS,
# e.g. a VS Code dev tunnel URL + /auth/callback). Optional: you can paste a token instead.
IG_REDIRECT_URI = _get("IG_REDIRECT_URI")
GRAPH_VERSION = _get("IG_GRAPH_VERSION", "v24.0")
GRAPH_BASE = _get("IG_GRAPH_BASE", "https://graph.instagram.com")
# Newer Meta apps ("Unified login") issue tokens for Facebook's Graph API instead.
FB_GRAPH_BASE = _get("FB_GRAPH_BASE", "https://graph.facebook.com")
OAUTH_BASE = _get("IG_OAUTH_BASE", "https://api.instagram.com")
AUTHORIZE_URL = _get("IG_AUTHORIZE_URL", "https://www.instagram.com/oauth/authorize")

# Public HTTPS address of this dashboard (e.g. a dev tunnel). Needed only to publish files
# uploaded from your PC, because Instagram fetches media from a public URL.
PUBLIC_BASE_URL = _get("PUBLIC_BASE_URL").rstrip("/")

SCOPES = [
    "instagram_business_basic",
    "instagram_business_manage_insights",
    "instagram_business_manage_comments",
    "instagram_business_content_publish",
]

UPLOAD_DIR = ROOT / "data" / "uploads"

# Other computers allowed to use the dashboard (comma-separated IPs), e.g. a second laptop on the
# home network. Empty = this PC only. When set, run.ps1 listens on the network.
ALLOWED_CLIENTS = {ip.strip() for ip in _get("ALLOWED_CLIENTS").split(",") if ip.strip()}
