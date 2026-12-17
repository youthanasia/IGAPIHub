"""Parse Instagram's "Download your information" export (JSON format).

The export layout has changed over time, so this searches the whole zip for
followers_*.json and following.json rather than relying on fixed paths, and
reads usernames from whichever field holds them (value, title or href).
"""

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone

FOLLOWERS_RE = re.compile(r"(^|/)followers(_\d+)?\.(json|html?|xml)$", re.IGNORECASE)
FOLLOWING_RE = re.compile(r"(^|/)following\.(json|html?|xml)$", re.IGNORECASE)
# In HTML/XML exports each account is a link to its profile.
PROFILE_LINK_RE = re.compile(r"instagram\.com/(?:_u/)?([A-Za-z0-9._]{1,30})/?(?=[\"'<?#\s])", re.IGNORECASE)
NOT_USERNAMES = {"accounts", "explore", "p", "reel", "reels", "stories", "direct", "about", "legal", "_u"}


class ExportError(ValueError):
    pass


@dataclass
class ParsedExport:
    followers: dict[str, int | None] = field(default_factory=dict)  # username -> followed-at timestamp
    following: dict[str, int | None] = field(default_factory=dict)

    @property
    def newest_timestamp(self) -> datetime | None:
        stamps = [t for t in (*self.followers.values(), *self.following.values()) if t]
        return datetime.fromtimestamp(max(stamps), tz=timezone.utc) if stamps else None


def _username_from_entry(entry: dict) -> tuple[str | None, int | None]:
    items = entry.get("string_list_data") or [{}]
    item = items[0] if items else {}
    name = item.get("value") or entry.get("title")
    if not name and item.get("href"):
        name = item["href"].rstrip("/").split("/")[-1]
    if name:
        name = name.strip().lstrip("@").lower()
    return (name or None), item.get("timestamp")


def _entries(data) -> list[dict]:
    """Return the list of relationship entries, whatever the wrapping key is."""
    if isinstance(data, list):
        return [e for e in data if isinstance(e, dict)]
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list):
                return [e for e in value if isinstance(e, dict)]
    return []


def _usernames_from_markup(text: str) -> list[str]:
    """HTML/XML export: collect profile links (each followed/following account is one link)."""
    seen = []
    for m in PROFILE_LINK_RE.finditer(text):
        name = m.group(1).lower().rstrip(".")
        if name and name not in NOT_USERNAMES and name not in seen:
            seen.append(name)
    return seen


def parse_export(zip_bytes: bytes) -> ParsedExport:
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise ExportError("That file isn't a valid zip. Upload the zip Instagram emailed you.") from exc

    names = archive.namelist()
    follower_files = [n for n in names if FOLLOWERS_RE.search(n)]
    following_files = [n for n in names if FOLLOWING_RE.search(n)]

    if not follower_files and not following_files:
        raise ExportError(
            "No followers/following files found. When requesting the export, include "
            "'Followers and following' (JSON or HTML format)."
        )

    result = ParsedExport()
    for target, files in ((result.followers, follower_files), (result.following, following_files)):
        for name in files:
            try:
                text = archive.read(name).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ExportError(f"Couldn't read {name} from the export.") from exc
            if name.lower().endswith(".json"):
                try:
                    data = json.loads(text)
                except json.JSONDecodeError as exc:
                    raise ExportError(f"Couldn't read {name} from the export.") from exc
                for entry in _entries(data):
                    username, ts = _username_from_entry(entry)
                    if username:
                        target[username] = ts
            else:
                for username in _usernames_from_markup(text):
                    target.setdefault(username, None)
    return result
