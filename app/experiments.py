"""Posting-time and hashtag experiments.

Reels posted after an experiment starts are put in an "arm" (a time slot or a hashtag set), by
their post time / caption or by hand. Each reel is scored by its reach 24 hours after posting, so
old and pinned posts don't skew it. Arms are compared on log(reach): reach is skewed (one viral
reel shouldn't decide it), and log differences read as "x times more reach".
"""

import json
import math
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .db import connect
from . import services

KINDS = ("time", "hashtags")
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
HASHTAG_RE = re.compile(r"#[^\W]+", re.UNICODE)
SCORE_AGE = "24h"
MAX_USEFUL_POSTS = 30        # beyond this per arm, the test would take too long to settle
SMALL_GAP = 0.15             # under 15% more reach isn't worth planning around

# one-sided 95% t values (two-sided 90%) by degrees of freedom
T95 = {1: 6.314, 2: 2.920, 3: 2.353, 4: 2.132, 5: 2.015, 6: 1.943, 7: 1.895, 8: 1.860, 9: 1.833,
       10: 1.812, 12: 1.782, 15: 1.753, 20: 1.725, 30: 1.697}


def t95(df: int) -> float:
    if df <= 0:
        return math.inf
    for k in sorted(T95):
        if df <= k:
            return T95[k]
    return 1.645


def hashtags(caption: str | None) -> set[str]:
    return {t.lower() for t in HASHTAG_RE.findall(caption or "")}


# ---------------------------------------------------------------- config

def clean_config(kind: str, config: dict) -> dict:
    if kind not in KINDS:
        raise ValueError("kind must be time or hashtags")
    arms = config.get("arms") or []
    if len(arms) < 2:
        raise ValueError("An experiment needs at least 2 options to compare.")
    if kind == "time":
        tz = config.get("timezone") or "UTC"
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"Unknown time zone {tz!r}")
        out = []
        for a in arms:
            wd, hour, minute = int(a["weekday"]), int(a["hour"]), int(a.get("minute", 0))
            if not (0 <= wd <= 6 and 0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError("Slots need a day, an hour (0-23) and minutes (0-59).")
            out.append({"weekday": wd, "hour": hour, "minute": minute,
                        "label": f"{WEEKDAYS[wd]} {hour:02d}:{minute:02d}"})
        if len({(a["weekday"], a["hour"], a["minute"]) for a in out}) < len(out):
            raise ValueError("Two slots are the same.")
        return {"arms": out, "timezone": tz, "window_minutes": int(config.get("window_minutes") or 60)}
    ignore = sorted(hashtags(" ".join(config.get("ignore") or [])))
    out = []
    for i, a in enumerate(arms):
        tags = sorted(hashtags(" ".join(a.get("tags") or [])) - set(ignore))
        out.append({"label": (a.get("label") or "").strip() or f"Set {chr(65 + i)}", "tags": tags})
    if len({tuple(a["tags"]) for a in out}) < len(out):
        raise ValueError("Two hashtag sets are the same (after leaving out the always-used tags).")
    return {"arms": out, "ignore": ignore}


def create(kind: str, config: dict) -> int:
    config = clean_config(kind, config)
    with connect() as conn:
        if conn.execute("SELECT 1 FROM experiments WHERE kind = ? AND ended_on IS NULL", (kind,)).fetchone():
            raise ValueError(f"A {'posting-time' if kind == 'time' else 'hashtag'} experiment is already running. End it first.")
        cur = conn.execute("INSERT INTO experiments (kind, config, started_on) VALUES (?, ?, ?)",
                           (kind, json.dumps(config), datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return cur.lastrowid


def end(exp_id: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE experiments SET ended_on = ? WHERE id = ? AND ended_on IS NULL",
                     (datetime.now(timezone.utc).isoformat(timespec="seconds"), exp_id))


def delete(exp_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM experiments WHERE id = ?", (exp_id,))


def assign(exp_id: int, media_id: str, arm: int | None) -> None:
    with connect() as conn:
        if arm is None:
            conn.execute("DELETE FROM experiment_posts WHERE experiment_id = ? AND media_id = ?", (exp_id, media_id))
        else:
            conn.execute("INSERT INTO experiment_posts (experiment_id, media_id, arm) VALUES (?, ?, ?) "
                         "ON CONFLICT(experiment_id, media_id) DO UPDATE SET arm = excluded.arm", (exp_id, media_id, arm))


# ---------------------------------------------------------------- matching

def _posted(m: dict) -> datetime:
    return datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00"))


def match_arm(kind: str, config: dict, m: dict) -> int | None:
    """Which arm a reel belongs to from its post time or caption (None = outside the experiment)."""
    if kind == "time":
        local = _posted(m).astimezone(ZoneInfo(config["timezone"]))
        window = config.get("window_minutes", 60)
        for i, a in enumerate(config["arms"]):
            slot = local.replace(hour=a["hour"], minute=a["minute"], second=0, microsecond=0)
            # compare against the slot on the same day, and the neighbouring days (a 23:30 slot vs 00:10)
            for shift in (-1, 0, 1):
                s = slot + timedelta(days=shift)
                if s.weekday() == a["weekday"] and abs((local - s).total_seconds()) <= window * 60:
                    return i
        return None
    tags = hashtags(m.get("caption")) - set(config.get("ignore", []))
    for i, a in enumerate(config["arms"]):
        if tags == set(a["tags"]):
            return i
    return None


# ---------------------------------------------------------------- results

def _stats(arms: list[dict], scores: dict[int, list[float]]) -> tuple[list[dict], dict]:
    logs = {i: [math.log1p(v) for v in vals] for i, vals in scores.items()}
    # pooled spread across arms (each reel's distance from its arm's mean)
    ss = sum(sum((x - sum(v) / len(v)) ** 2 for x in v) for v in logs.values() if len(v) > 1)
    df = sum(len(v) - 1 for v in logs.values() if len(v) > 1)
    sp = math.sqrt(ss / df) if df > 0 else None
    rows = []
    for i, a in enumerate(arms):
        v = logs.get(i, [])
        row = {"arm": i, "label": a["label"], "posts": len(v), "expected": None, "low": None, "high": None}
        if v:
            mean = sum(v) / len(v)
            row["expected"] = round(math.expm1(mean))
            row["mean_log"] = mean
            if sp is not None:
                half = t95(df) * sp / math.sqrt(len(v))
                row["low"], row["high"] = round(math.expm1(mean - half)), round(math.expm1(mean + half))
        rows.append(row)

    ranked = sorted((r for r in rows if r["posts"]), key=lambda r: r["mean_log"], reverse=True)
    verdict = {"state": "collecting", "text": ""}
    if len(ranked) < 2 or ranked[0]["posts"] < 2 or ranked[1]["posts"] < 2 or sp is None or df < 2:
        need = sum(max(0, 2 - r["posts"]) for r in rows)
        verdict["text"] = f"Collecting: every option needs at least 2 reels with a 24-hour figure ({need} more to go)."
    else:
        best, second = ranked[0], ranked[1]
        diff = best["mean_log"] - second["mean_log"]
        se = sp * math.sqrt(1 / best["posts"] + 1 / second["posts"])
        times = math.exp(diff)
        if se and diff / se > t95(df):
            verdict = {"state": "clear", "best": best["arm"],
                       "text": f"{best['label']} is clearly ahead: about {times:.1f}× the reach of {second['label']}, "
                               f"more than the normal swing between reels."}
        else:
            # posts per option for an 80% chance of telling them apart, if the gap is real
            needed = math.ceil(2 * ((t95(df) + 0.84) * sp / diff) ** 2) if diff > 0 else None
            if times < 1 + SMALL_GAP:
                verdict = {"state": "no_difference",
                           "text": f"No real difference: {best['label']} leads by only {(times - 1) * 100:.0f}%. "
                                   f"Pick whichever slot suits you."}
            elif needed is None or needed > MAX_USEFUL_POSTS:
                verdict = {"state": "noisy", "best": best["arm"],
                           "text": f"Too early to call: {best['label']} leads by {(times - 1) * 100:.0f}%, but your reels vary so much "
                                   f"that chance could explain it. Keep going: it would take {MAX_USEFUL_POSTS}+ reels in each "
                                   f"to be sure, so treat a lead that holds over the next few weeks as a good sign."}
            else:
                more = max(0, needed - min(best["posts"], second["posts"]))
                verdict = {"state": "leaning", "best": best["arm"], "needed": needed,
                           "text": f"{best['label']} is ahead ({times:.1f}× {second['label']}), but it could still be chance. "
                                   f"About {more} more reel{'s' if more != 1 else ''} in each of these would settle it."}
    # an option that is clearly behind the leader can be dropped, even if the top two are still close
    if len(ranked) >= 3 and sp is not None and df >= 2 and ranked[-1]["posts"] >= 2 and ranked[0]["posts"] >= 2:
        worst, top = ranked[-1], ranked[0]
        se = sp * math.sqrt(1 / worst["posts"] + 1 / top["posts"])
        if se and (top["mean_log"] - worst["mean_log"]) / se > t95(df):
            verdict["behind"] = worst["arm"]
            verdict["text"] += f" {worst['label']} is clearly behind {top['label']}: you could drop it."
    for r in rows:
        r.pop("mean_log", None)
    return rows, verdict


def _next_slot_time(arm: dict, tz: str) -> datetime:
    now = datetime.now(ZoneInfo(tz))
    for d in range(8):
        day = now + timedelta(days=d)
        if day.weekday() == arm["weekday"]:
            t = day.replace(hour=arm["hour"], minute=arm["minute"], second=0, microsecond=0)
            if t > now:
                return t
    return now + timedelta(days=7)


async def results(exp_id: int) -> dict:
    with connect() as conn:
        e = conn.execute("SELECT * FROM experiments WHERE id = ?", (exp_id,)).fetchone()
        if not e:
            raise ValueError("No such experiment")
        e = dict(e)
        manual = {r["media_id"]: r["arm"] for r in conn.execute(
            "SELECT media_id, arm FROM experiment_posts WHERE experiment_id = ?", (exp_id,))}
    config = json.loads(e["config"])
    arms = config["arms"]
    ranking = await services.content_ranking(50)     # served from cache when fresh
    start = datetime.fromisoformat(e["started_on"])
    stop = datetime.fromisoformat(e["ended_on"]) if e["ended_on"] else None
    now = datetime.now(timezone.utc)

    posts, scores = [], {}
    for m in ranking["media"]:
        if m.get("media_product_type") != "REELS" or m.get("trial"):
            continue
        t = _posted(m)
        if t < start or (stop and t > stop):
            continue
        auto = match_arm(e["kind"], config, m)
        arm = manual.get(m["id"], auto)
        reach24 = (m.get("at_ages") or {}).get("reach", {}).get(SCORE_AGE)
        age_h = (now - t).total_seconds() / 3600
        state = ("left out" if arm == -1 or m.get("excluded") else "outside" if arm is None
                 else "counted" if reach24 is not None else "waiting" if age_h < 36 else "missed")
        if state == "counted":
            scores.setdefault(arm, []).append(reach24)
        posts.append({"id": m["id"], "caption": (m.get("caption") or "")[:80], "permalink": m.get("permalink"),
                      "thumbnail_url": m.get("thumbnail_url") or m.get("media_url"), "timestamp": m["timestamp"],
                      "arm": arm, "auto_arm": auto, "manual": m["id"] in manual, "reach_24h": reach24,
                      "state": state, "tags": sorted(hashtags(m.get("caption")) - set(config.get("ignore", [])))})
    rows, verdict = _stats(arms, scores)

    # next: the option with the fewest reels so far (counted or waiting), soonest slot first
    pending = {i: sum(1 for p in posts if p["arm"] == i and p["state"] in ("counted", "waiting")) for i in range(len(arms))}
    if e["kind"] == "time":
        nxt = min(range(len(arms)), key=lambda i: (pending[i], _next_slot_time(arms[i], config["timezone"])))
        suggestion = {"arm": nxt, "label": arms[nxt]["label"],
                      "at": _next_slot_time(arms[nxt], config["timezone"]).isoformat()}
    else:
        nxt = min(range(len(arms)), key=lambda i: (pending[i], i))
        suggestion = {"arm": nxt, "label": arms[nxt]["label"], "tags": arms[nxt]["tags"]}
    return {"id": exp_id, "kind": e["kind"], "config": config, "started_on": e["started_on"], "ended_on": e["ended_on"],
            "arms": rows, "verdict": verdict, "posts": posts, "next": None if e["ended_on"] else suggestion,
            "fetched_at": ranking.get("fetched_at")}


def list_all() -> list[dict]:
    with connect() as conn:
        return [{**dict(r), "config": json.loads(r["config"])} for r in conn.execute(
            "SELECT * FROM experiments ORDER BY ended_on IS NOT NULL, id DESC")]
