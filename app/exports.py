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


# Dates in HTML exports follow the account's locale, e.g. "Dec 15, 2026 7:41 pm" (US),
# "15 Dec 2026, 19:41" (UK), or ISO "2026-12-15T19:41".
_MON = r"[A-Z][a-z]{2,8}\.?"
_TIME = r"(?:,?\s*(?:at\s+)?\d{1,2}[:.]\d{2}(?::\d{2})?\s*(?:[AaPp]\.?[Mm]\.?)?)?"
DATE_RE = re.compile(
    rf"({_MON}\s+\d{{1,2}},?\s+\d{{4}}{_TIME}"          # Dec 15, 2026 7:41 pm
    rf"|\d{{1,2}}\s+{_MON},?\s+\d{{4}}{_TIME}"          # 15 Dec 2026, 19:41
    rf"|\d{{4}}-\d{{2}}-\d{{2}}(?:[T ]\d{{2}}:\d{{2}}(?::\d{{2}})?)?"   # 2026-12-15T19:41
    rf"|\d{{1,2}}/\d{{1,2}}/\d{{4}}{_TIME})"             # 15/12/2026 19:41
)
DATE_FORMATS = [
    "%b %d %Y %I:%M %p", "%b %d %Y %H:%M", "%b %d %Y",
    "%B %d %Y %I:%M %p", "%B %d %Y %H:%M", "%B %d %Y",
    "%d %b %Y %H:%M", "%d %b %Y %I:%M %p", "%d %b %Y",
    "%d %B %Y %H:%M", "%d %B %Y %I:%M %p", "%d %B %Y",
    "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%d/%m/%Y %H:%M", "%d/%m/%Y %I:%M %p", "%d/%m/%Y",
]


def _parse_date(text: str) -> int | None:
    t = re.sub(r"\s+", " ", text.strip())
    t = re.sub(r"(?i)\b([ap])\.?m\.?", lambda m: m.group(1).upper() + "M", t)  # p.m. -> PM
    t = t.replace(",", " ").replace(" at ", " ").replace(".", ":") if not re.match(r"\d{4}-", t) else t
    t = re.sub(r"(?<=[A-Za-z]):", "", t)  # "Dec:" from "Dec." -> "Dec"
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"(?i)\bsept\b", "Sep", t)
    for fmt in DATE_FORMATS:
        try:
            return int(datetime.strptime(t, fmt).replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            continue
    return None


def _usernames_from_markup(text: str) -> list[tuple[str, int | None]]:
    """HTML/XML export: each account is a profile link, followed by the date it happened.

    The same profile URL often appears twice in a row (as href and as the link text), so
    consecutive matches for one username are merged before looking for the date after them.
    """
    groups: list[tuple[str, int]] = []   # (username, end of its last link)
    for m in PROFILE_LINK_RE.finditer(text):
        name = m.group(1).lower().rstrip(".")
        if not name or name in NOT_USERNAMES:
            continue
        if groups and groups[-1][0] == name:
            groups[-1] = (name, m.end())
        else:
            groups.append((name, m.end()))
    starts = [m.start() for m in PROFILE_LINK_RE.finditer(text)]
    found: dict[str, int | None] = {}
    for i, (name, end) in enumerate(groups):
        if name in found:
            continue
        nxt = next((st for st in starts if st > end), end + 400)
        d = DATE_RE.search(re.sub(r"<[^>]+>", " ", text[end:nxt]))
        found[name] = _parse_date(d.group(1)) if d else None
    return list(found.items())


def parse_export(zip_bytes: bytes) -> ParsedExport:
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise ExportError("That file isn't a valid zip. Upload the zip Instagram emailed you.") from exc

    # Exports also hold Threads followers/following (your_instagram_activity/threads/...):
    # use only the Instagram ones.
    names = [n for n in archive.namelist() if "threads/" not in n.lower()]
    preferred = [n for n in names if "followers_and_following/" in n.lower()]
    names = preferred or names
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
                for username, ts in _usernames_from_markup(text):
                    target.setdefault(username, ts)
    return result
