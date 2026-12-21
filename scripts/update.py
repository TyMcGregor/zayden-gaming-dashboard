"""
Zayden Gaming dashboard updater.

Fetches channel numbers from YouTube, asks Claude for this week's quests and
pep talk, and renders index.html + data.json.

Runs on the home AI server on a timer (see deploy/). It can still run in
GitHub Actions too: with no analytics sign-in it falls back to the old
watch-hour estimate.

    python scripts/update.py                     # normal refresh
    python scripts/update.py --site-dir ~/site   # also copy the finished page there
    python scripts/update.py --demo              # no APIs, sample data (design preview)

Settings come from environment variables, or from a `.env` file in the
project folder (see .env.example).
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import shutil
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

TEMPLATE_DIR = ROOT / "templates"
OUT_HTML = ROOT / "index.html"
OUT_JSON = ROOT / "data.json"
WEEKLY_HISTORY = ROOT / "weekly_history.json"   # rolling snapshots for 7-day deltas
WEEKLY_HISTORY_CAP = 60                         # ~2 months of daily runs
PARENT_CHECKLIST = ROOT / "parent_checklist.json"
STATIC_FILES = ["style.css", "script.js"]
STATIC_DIRS = ["assets"]

DISPLAY_TZ = ZoneInfo("America/Los_Angeles")    # family is on Pacific time

# YouTube Partner Program rules (support.google.com/youtube/answer/72851 and
# /answer/12843009, checked 2026-12-21). New applicants from Feb 1, 2027 need
# double the watch hours / Shorts views. Channels already in YPP keep their spot.
YPP_CHANGE_DATE = date(2027, 2, 1)
YPP_TERMS_DEADLINE = date(2027, 1, 31)
YPP_SUBS = 1000
YPP_HOURS_OLD, YPP_HOURS_NEW = 4000, 8000
YPP_SHORTS_OLD, YPP_SHORTS_NEW = 10_000_000, 20_000_000
FAN_SUBS, FAN_HOURS, FAN_SHORTS = 500, 3000, 3_000_000
SHORT_MAX_SECONDS = 180   # YouTube Shorts can be up to 3 minutes


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def load_dotenv(path: Path) -> None:
    """Minimal .env reader: KEY=value lines, # comments. Real env vars win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), val)


def setting(name: str, default: str | None = None, required: bool = False) -> str | None:
    val = os.environ.get(name, default)
    if required and not val:
        sys.exit(f"Missing setting {name}. Put it in .env (see .env.example).")
    return val


# ---------------------------------------------------------------------------
# YouTube Data API (public numbers — just an API key)
# ---------------------------------------------------------------------------

def parse_duration(iso: str) -> int:
    """ISO-8601 duration like PT4M13S -> seconds."""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def fetch_channel_data(yt, channel_id: str) -> dict:
    ch_resp = yt.channels().list(id=channel_id, part="snippet,statistics,contentDetails").execute()
    if not ch_resp.get("items"):
        raise SystemExit(f"No channel found for CHANNEL_ID={channel_id}")
    ch = ch_resp["items"][0]
    uploads_playlist = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    stats = ch["statistics"]

    video_ids, page_token = [], None
    while True:
        pl = yt.playlistItems().list(playlistId=uploads_playlist, part="contentDetails",
                                     maxResults=50, pageToken=page_token).execute()
        video_ids += [it["contentDetails"]["videoId"] for it in pl.get("items", [])]
        page_token = pl.get("nextPageToken")
        if not page_token:
            break

    videos = []
    for i in range(0, len(video_ids), 50):
        v_resp = yt.videos().list(id=",".join(video_ids[i:i + 50]),
                                  part="snippet,statistics,contentDetails,status").execute()
        for v in v_resp.get("items", []):
            s, sn = v.get("statistics", {}), v.get("snippet", {})
            thumbs = sn.get("thumbnails", {})
            thumb = (thumbs.get("maxres") or thumbs.get("standard") or thumbs.get("high")
                     or thumbs.get("medium") or thumbs.get("default") or {"url": ""})["url"]
            secs = parse_duration(v.get("contentDetails", {}).get("duration", ""))
            videos.append({
                "id": v["id"],
                "title": sn.get("title", ""),
                "published": sn.get("publishedAt", ""),
                "thumbnail": thumb,
                "views": int(s.get("viewCount", 0)),
                "likes": int(s.get("likeCount", 0)),
                "comments": int(s.get("commentCount", 0)),
                "seconds": secs,
                "is_short": 0 < secs <= SHORT_MAX_SECONDS,
                "public": v.get("status", {}).get("privacyStatus") == "public",
            })

    return {
        "title": ch["snippet"]["title"],
        "subs": int(stats.get("subscriberCount", 0)),
        "views": int(stats.get("viewCount", 0)),
        "video_count": int(stats.get("videoCount", 0)),
        "videos": videos,
    }


TAG_RE = re.compile(r"<[^>]+>")


def clean_comment_text(raw: str, limit: int = 180) -> str:
    text = re.sub(r"\s+", " ", html.unescape(TAG_RE.sub("", raw or ""))).strip()
    return text[: limit - 1].rstrip() + "…" if len(text) > limit else text


def humanize_relative(iso_ts: str, now: datetime) -> str:
    try:
        ts = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    except ValueError:
        return ""
    secs = max(0, int((now - ts).total_seconds()))
    if secs < 60:
        return "just now"
    mins = secs // 60
    if mins < 60:
        return f"{mins} min ago"
    hrs = mins // 60
    if hrs < 24:
        return f"{hrs} hr{'s' if hrs != 1 else ''} ago"
    days = hrs // 24
    if days < 14:
        return f"{days} day{'s' if days != 1 else ''} ago"
    if days < 63:
        return f"{days // 7} wks ago"
    if days < 365:
        return f"{days // 30} mo ago"
    return f"{days // 365} yr ago"


def fetch_recent_comments(yt, videos: list[dict], now: datetime, n: int = 5) -> list[dict]:
    """Newest top-level comments across his 8 most recent videos."""
    from googleapiclient.errors import HttpError

    titles = {v["id"]: v["title"] for v in videos}
    newest = sorted(videos, key=lambda v: v.get("published", ""), reverse=True)[:8]
    items, seen = [], set()
    for v in newest:
        try:
            resp = yt.commentThreads().list(part="snippet", videoId=v["id"], order="time",
                                            maxResults=5, textFormat="html").execute()
        except HttpError as e:
            if b"commentsDisabled" not in (e.content or b""):
                print(f"WARN: comment fetch failed for {v['id']} ({e.resp.status})", file=sys.stderr)
            continue
        for it in resp.get("items", []):
            if it.get("id") not in seen:
                seen.add(it.get("id"))
                items.append(it)

    out = []
    for it in items:
        top = it.get("snippet", {}).get("topLevelComment", {})
        sn = top.get("snippet", {})
        vid, cid = sn.get("videoId", ""), top.get("id", "")
        out.append({
            "id": cid,
            "author": sn.get("authorDisplayName", "Viewer"),
            "text": clean_comment_text(sn.get("textDisplay", "")),
            "video_id": vid,
            "video_title": titles.get(vid, "a video"),
            "published": sn.get("publishedAt", ""),
            "relative": humanize_relative(sn.get("publishedAt", ""), now),
            "url": f"https://www.youtube.com/watch?v={vid}&lc={cid}" if vid else "#",
            "likes": int(sn.get("likeCount", 0)),
        })
    out.sort(key=lambda c: c["published"], reverse=True)
    return out[:n]


# ---------------------------------------------------------------------------
# Derived numbers
# ---------------------------------------------------------------------------

def compute_level(subs: int) -> tuple[int, int, float]:
    level = int(math.floor(math.sqrt(max(subs, 0)))) + 1
    cur, nxt = (level - 1) ** 2, level ** 2
    return level, nxt, max(0.0, min(100.0, (subs - cur) / max(nxt - cur, 1) * 100))


def delta(current: float, week_ago: float | None, unit: str = "") -> tuple[str, str]:
    if week_ago is None:
        return "new baseline", "zero"
    diff = current - week_ago
    if abs(diff) < 1e-9:
        return f"±0{unit} this week", "zero"
    sign = "+" if diff > 0 else "−"
    return f"{sign}{abs(diff):,.0f}{unit} this week", "" if diff > 0 else "neg"


def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"WARN: {path.name} unreadable ({e})", file=sys.stderr)
        return default


def find_week_ago_snapshot(history: list[dict], now: datetime) -> dict | None:
    """Snapshot closest to 7 days ago, but at least 5 days old."""
    target, best = now - timedelta(days=7), None
    for s in history:
        try:
            ts = datetime.fromisoformat(s["generated_at"].replace("Z", "+00:00"))
        except Exception:
            continue
        if now - ts >= timedelta(days=5):
            gap = abs((ts - target).total_seconds())
            if best is None or gap < best[0]:
                best = (gap, s)
    return best[1] if best else None


SUB_MILESTONES = [25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000, 1000000]
VIEW_MILESTONES = [1000, 5000, 10000, 25000, 50000, 100000, 250000, 500000, 1000000, 5000000, 10000000]


def next_milestone(value: int, ladder: list[int]) -> int:
    return next((m for m in ladder if value < m), ladder[-1])


def fmt_int(n: float) -> str:
    n = int(n)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1_000:
        return f"{n / 1_000:.1f}K".replace(".0K", "K")
    return f"{n:,}"


def pct(cur: float, target: float) -> float:
    return round(min(100.0, cur / target * 100), 1) if target else 100.0


def build_monetization(subs: int, hours: float, hours_real: bool, shorts_views: int | None,
                       videos: list[dict], today: date, parent: dict) -> dict:
    """Everything the 'Road to Monetization' section needs."""
    before_change = today < YPP_CHANGE_DATE
    hours_goal = YPP_HOURS_OLD if before_change else YPP_HOURS_NEW
    shorts_goal = YPP_SHORTS_OLD if before_change else YPP_SHORTS_NEW
    days_left = (YPP_CHANGE_DATE - today).days

    # Uploads in the last 90 days (public only), split long vs Short by length.
    cutoff = today - timedelta(days=90)
    recent = [v for v in videos if v.get("public", True) and v.get("published", "")[:10] >= cutoff.isoformat()]
    long_90 = sum(1 for v in recent if not v.get("is_short"))
    shorts_90 = sum(1 for v in recent if v.get("is_short"))

    hours_left = max(0.0, hours_goal - hours)
    per_day = round(hours_left / days_left, 1) if before_change and days_left > 0 else None

    subs_ok = subs >= YPP_SUBS
    hours_ok = hours >= hours_goal or (shorts_views or 0) >= shorts_goal
    active_ok = long_90 >= 2 or shorts_90 >= 5
    in_ypp = bool(parent.get("in_ypp"))

    def item(key, label, done, detail, who):
        return {"key": key, "label": label, "done": bool(done), "detail": detail, "who": who}

    hours_word = "" if hours_real else " (estimate)"
    checklist = [
        item("subs", f"{YPP_SUBS:,} subscribers", subs_ok,
             f"{subs:,} now" + ("" if subs_ok else f" — {YPP_SUBS - subs:,} to go"), "Zayden"),
        item("hours", f"{hours_goal:,} watch hours on long videos (last 12 months)", hours >= hours_goal,
             f"{hours:,.0f}{hours_word} — {hours_left:,.0f} to go" if hours < hours_goal else f"{hours:,.0f}{hours_word}",
             "Zayden"),
        item("active", "Keep uploading: 2 long videos or 5 Shorts every 90 days", active_ok,
             f"Last 90 days: {long_90} long, {shorts_90} Shorts", "Zayden"),
        item("strikes", "No Community Guidelines strikes", parent.get("no_active_strikes"),
             "Dad checks in YouTube Studio → Earn", "Dad"),
        item("2sv", "2-Step Verification on the Google account", parent.get("two_step_verification"),
             "Dad turns on at myaccount.google.com → Security", "Dad"),
        item("advanced", "Advanced features turned on", parent.get("advanced_features"),
             "YouTube Studio → Settings → Channel → Feature eligibility", "Dad"),
        item("adsense", "AdSense account linked (where the money goes)", parent.get("adsense_linked"),
             "Dad sets up in YouTube Studio → Earn", "Dad"),
        item("applied", "Applied in YouTube Studio → Earn", parent.get("applied_for_ypp") or in_ypp,
             "YouTube reviews it in about a month", "Dad"),
    ]
    if in_ypp and today <= YPP_TERMS_DEADLINE:
        checklist.append(item("terms", "Accept the new 2027 YPP terms in Studio by Jan 31, 2027",
                              parent.get("accepted_2027_terms"),
                              "Needed to keep earning from Feb 1, 2027", "Dad"))

    return {
        "in_ypp": in_ypp,
        "before_change": before_change,
        "days_left": max(0, days_left),
        "change_date_label": f"{YPP_CHANGE_DATE:%B} {YPP_CHANGE_DATE.day}, {YPP_CHANGE_DATE.year}",
        "hours": round(hours, 1),
        "hours_real": hours_real,
        "hours_goal": hours_goal,
        "hours_pct": pct(hours, hours_goal),
        "hours_left": round(hours_left, 1),
        "hours_new_goal": YPP_HOURS_NEW,
        "per_day_needed": per_day,
        "subs": subs,
        "subs_pct": pct(subs, YPP_SUBS),
        "shorts_views": shorts_views,
        "shorts_goal": shorts_goal,
        "shorts_pct": pct(shorts_views or 0, shorts_goal),
        "fan": {
            "subs_ok": subs >= FAN_SUBS,
            "hours_ok": hours >= FAN_HOURS or (shorts_views or 0) >= FAN_SHORTS,
            "hours_pct": pct(hours, FAN_HOURS),
            "unlocked": subs >= FAN_SUBS and (hours >= FAN_HOURS or (shorts_views or 0) >= FAN_SHORTS),
        },
        "uploads_90": {"long": long_90, "shorts": shorts_90},
        "checklist": checklist,
        "zayden_done": sum(1 for c in checklist if c["who"] == "Zayden" and c["done"]),
        "zayden_total": sum(1 for c in checklist if c["who"] == "Zayden"),
        "dad_done": sum(1 for c in checklist if c["who"] == "Dad" and c["done"]),
        "dad_total": sum(1 for c in checklist if c["who"] == "Dad"),
        "all_done": all(c["done"] for c in checklist),
        "requirements_ready": subs_ok and hours_ok,
    }


def build_achievements(subs: int, views: int, best_views: int) -> list[dict]:
    return [
        {"icon": "🎬", "name": "First Upload", "unlocked": True, "progress": "UNLOCKED"},
        {"icon": "👣", "name": "First 10 Subs", "unlocked": subs >= 10, "progress": f"{min(subs, 10)}/10"},
        {"icon": "🥉", "name": "1,000 Total Views", "unlocked": views >= 1000, "progress": f"{min(views, 1000):,}/1,000"},
        {"icon": "🥈", "name": "10,000 Total Views", "unlocked": views >= 10000, "progress": f"{min(views, 10000):,}/10,000"},
        {"icon": "🥇", "name": "100,000 Total Views", "unlocked": views >= 100000, "progress": f"{min(views, 100000):,}/100,000"},
        {"icon": "🚀", "name": "First Breakout Hit", "unlocked": best_views >= 10000, "progress": f"Best: {best_views:,}"},
        {"icon": "💎", "name": "1,000 Subs Club", "unlocked": subs >= 1000, "progress": f"{min(subs, 1000):,}/1,000"},
        {"icon": "👑", "name": "10,000 Subs Legend", "unlocked": subs >= 10000, "progress": f"{min(subs, 10000):,}/10,000"},
    ]


# ---------------------------------------------------------------------------
# Claude coaching
# ---------------------------------------------------------------------------

COACH_SYSTEM = """You are Boost, a YouTube growth coach for a 12-year-old creator
named Zayden. His channel is "Zayden Gaming" — mostly Gmod (Star Wars, FNAF and
silly challenge maps are his hits), plus Brick Rigs, BeamNG, Forza Horizon 5,
MechWarrior 5, Wobbly Life, Stray, Portal, Retro Rewind and The Last Caretaker.

Voice: encouraging, fun, a little gamer slang but not cringey, no adult jargon.
Every tip says WHY it helps in one sentence a kid understands.

Hard rules:
- Never suggest showing his face, his voice being changed for strangers, his
  location, school, real name or any personal detail.
- Never suggest misleading clickbait, fear-based thumbnails, buying views or
  subs, sub-for-sub, or anything against YouTube's rules.
- Only use numbers that appear in the JSON. Don't invent stats.
- Watch-hour numbers marked as estimates are rough; don't quote them as fact.
- If the monetization deadline is close and he's short on watch hours, make
  at least one quest about longer videos people watch to the end (that's what
  earns watch hours). Shorts barely count toward watch hours.
- Use the traffic-source and percent-watched data when it's there: point at
  what's working, and at the one thing most worth fixing.

pep_talk: ONE upbeat sentence, max 20 words, celebrating whichever number moved
most. At most one exclamation mark. If nothing moved, gentle encouragement
about consistency.
tagline: one motivating line under his name, under 80 characters.
quests: 3 or 4, icons from 🎯 ⚡ 🎮 🏆 🚀 💡 🔥 🎬 🧠, titles in CAPS."""

COACH_SCHEMA = {
    "type": "object",
    "properties": {
        "tagline": {"type": "string"},
        "pep_talk": {"type": "string"},
        "quests": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "icon": {"type": "string"},
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["icon", "title", "body", "why"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["tagline", "pep_talk", "quests"],
    "additionalProperties": False,
}

FALLBACK_COACH = {
    "tagline": "Gamer · Creator · Level up every week",
    "pep_talk": "Every upload is a level-up — keep showing up and the numbers will follow.",
    "quests": [
        {"icon": "🎯", "title": "LONG-RUN MISSION",
         "body": "Make one 10+ minute Gmod video this week that keeps the action going the whole way.",
         "why": "Long videos people finish are what fill up the watch-hour bar."},
        {"icon": "⚡", "title": "POWER-UP INTRO",
         "body": "Jump straight into the action in the first 15 seconds.",
         "why": "People decide in the first few seconds whether to keep watching."},
        {"icon": "🎮", "title": "FAN SERVICE",
         "body": "Reply to every comment this week, even just with an emoji.",
         "why": "Fans who feel noticed come back for the next video."},
    ],
}


def coach_with_claude(model: str, context: dict) -> dict:
    import anthropic

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    resp = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low",
                       "format": {"type": "json_schema", "schema": COACH_SCHEMA}},
        system=COACH_SYSTEM,
        messages=[{"role": "user", "content":
                   "Channel snapshot JSON:\n\n" + json.dumps(context, indent=2)
                   + "\n\nWrite this week's dashboard content."}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined the request")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    return json.loads(text)


# ---------------------------------------------------------------------------
# Demo data (design preview with no APIs)
# ---------------------------------------------------------------------------

def demo_inputs(today: date) -> tuple[dict, list[dict], dict]:
    snap = load_json(OUT_JSON, {})
    subs, views = snap.get("subs", 1350), snap.get("views", 81315)
    titles = ["We Tried Escaping the World's DUMBEST Escape Room! (Gmod)",
              "FNAF but EVERYTHING is a Car (Gmod)", "Star Wars Clone Wars Battle (Gmod)",
              "BeamNG Mega Ramp Challenge", "Brick Rigs Tank Wars", "Forza Horizon 5 Hoonigan Race",
              "MechWarrior 5 First Mission", "Portal is SO Confusing", "Wobbly Life Jobs Speedrun",
              "Retro Rewind Store Tour"]
    videos = []
    for i, t in enumerate(titles):
        pub = datetime.combine(today - timedelta(days=4 + i * 7), datetime.min.time(), timezone.utc)
        videos.append({"id": f"demo{i}", "title": t, "published": pub.isoformat().replace("+00:00", "Z"),
                       "thumbnail": "assets/logo.png", "views": 29640 // (i + 1), "likes": 400 // (i + 1),
                       "comments": 120 // (i + 1), "seconds": 60 if i in (3, 7) else 720,
                       "is_short": i in (3, 7), "public": True})
    data = {"title": "Zayden Gaming", "subs": subs, "views": views, "video_count": snap.get("video_count", 137),
            "videos": videos}
    days = [today - timedelta(days=28 - d) for d in range(28)]
    analytics = {
        "demo": True,
        "long_form_hours_365": 3120.4, "shorts_hours_365": 210.5, "hours_split_known": True,
        "shorts_views_90": 412000,
        "last28": {"views": 21840, "watch_hours": 1105.2, "avg_view_seconds": 262, "avg_view_pct": 38.4,
                   "subs_gained": 690, "subs_lost": 31, "likes": 2110, "comments": 540, "shares": 96},
        "prev28": {"views": 14200, "watch_hours": 702.0, "avg_view_seconds": 240, "avg_view_pct": 35.1,
                   "subs_gained": 310, "subs_lost": 18, "likes": 1300, "comments": 300, "shares": 51},
        "daily": [{"day": d.isoformat(), "views": 500 + (i * 37 % 400) + i * 18, "subs": 10 + i % 9,
                   "hours": 25 + i % 15} for i, d in enumerate(days)],
        "traffic": [{"source": "Suggested next to other videos", "views": 9100, "pct": 41.7},
                    {"source": "Home page & browse", "views": 6200, "pct": 28.4},
                    {"source": "YouTube search", "views": 3100, "pct": 14.2},
                    {"source": "Shorts feed", "views": 1900, "pct": 8.7},
                    {"source": "Subscribers' feeds", "views": 1000, "pct": 4.6},
                    {"source": "Links from other sites", "views": 540, "pct": 2.5}],
        "top_videos_28": [{"id": f"demo{i}", "views": 8000 // (i + 1), "watch_hours": 400.0 / (i + 1),
                           "avg_view_pct": 44.0 - i * 3, "subs_gained": 220 // (i + 1)} for i in range(5)],
    }
    comments = snap.get("recent_comments", [])
    return data, comments, analytics


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def format_updated(now_utc: datetime) -> str:
    local = now_utc.astimezone(DISPLAY_TZ)
    hour = local.strftime("%I").lstrip("0")
    return local.strftime(f"%a %b %d · {hour}:%M %p %Z")


def publish_site(site_dir: Path) -> None:
    site_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(OUT_HTML, site_dir / "index.html")
    for f in STATIC_FILES:
        shutil.copy2(ROOT / f, site_dir / f)
    for d in STATIC_DIRS:
        shutil.copytree(ROOT / d, site_dir / d, dirs_exist_ok=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true", help="sample data, no API calls, nothing saved but the page")
    ap.add_argument("--site-dir", type=Path, help="copy the finished page and its files here")
    args = ap.parse_args()

    load_dotenv(ROOT / ".env")
    now_utc = datetime.now(timezone.utc)
    today = now_utc.astimezone(DISPLAY_TZ).date()
    parent = load_json(PARENT_CHECKLIST, {})

    if args.demo:
        data, recent_comments, analytics = demo_inputs(today)
    else:
        from googleapiclient.discovery import build
        from youtube_analytics import fetch_analytics

        yt = build("youtube", "v3", developerKey=setting("YOUTUBE_API_KEY", required=True),
                   cache_discovery=False)
        data = fetch_channel_data(yt, setting("CHANNEL_ID", required=True))
        recent_comments = fetch_recent_comments(yt, data["videos"], now_utc)
        token = Path(setting("ANALYTICS_TOKEN_FILE", str(ROOT / "secrets" / "analytics_token.json")))
        if not token.is_absolute():
            token = ROOT / token
        analytics = fetch_analytics(token, today)
        print(f"INFO: real analytics {'ON' if analytics else 'OFF (using estimate)'}", file=sys.stderr)

    videos = data["videos"]
    by_views = sorted(videos, key=lambda v: v["views"], reverse=True)
    by_date = sorted(videos, key=lambda v: v["published"], reverse=True)
    top_video = by_views[0] if by_views else None
    newest50 = by_date[:50]
    top_recent_video = max(newest50, key=lambda v: v["views"]) if newest50 else None
    title_of = {v["id"]: v for v in videos}

    # Watch hours: real if we have the sign-in, otherwise the old rough estimate.
    if analytics and analytics.get("long_form_hours_365") is not None:
        watch_hours, hours_real = analytics["long_form_hours_365"], True
    else:
        watch_hours, hours_real = round(data["views"] * 0.033, 1), False
    shorts_views = analytics.get("shorts_views_90") if analytics else None

    # Attach titles/thumbnails to the analytics top-videos list.
    if analytics and analytics.get("top_videos_28"):
        for tv in analytics["top_videos_28"]:
            v = title_of.get(tv["id"], {})
            tv["title"] = v.get("title", "A video")
            tv["thumbnail"] = v.get("thumbnail", "")
    if analytics and analytics.get("daily"):
        peak = max((d["views"] for d in analytics["daily"]), default=0) or 1
        for d in analytics["daily"]:
            d["pct"] = round(d["views"] / peak * 100, 1)
            d["label"] = datetime.fromisoformat(d["day"]).strftime("%a %b %d")

    history = load_json(WEEKLY_HISTORY, [])
    week_ago = find_week_ago_snapshot(history, now_utc)
    wa = (lambda k: week_ago.get(k) if week_ago else None)
    dsubs = delta(data["subs"], wa("subs"))
    dviews = delta(data["views"], wa("views"))
    dvid = delta(data["video_count"], wa("video_count"))
    # Only compare hours against a snapshot of the same kind (real vs estimate).
    dwatch = delta(watch_hours, wa("watch_hours") if week_ago and week_ago.get("hours_real", False) == hours_real
                   else None, unit=" hrs")

    level, next_level_subs, xp_pct = compute_level(data["subs"])
    monetization = build_monetization(data["subs"], watch_hours, hours_real, shorts_views, videos, today, parent)
    sub_goal = next_milestone(data["subs"], SUB_MILESTONES)
    view_goal = next_milestone(data["views"], VIEW_MILESTONES)
    milestones = {
        "sub_goal_label": fmt_int(sub_goal), "subs_to_go": max(0, sub_goal - data["subs"]),
        "subs_pct": pct(data["subs"], sub_goal),
        "view_goal_label": fmt_int(view_goal), "views_to_go": max(0, view_goal - data["views"]),
        "views_pct": pct(data["views"], view_goal),
    }

    coach_context = {
        "subs": data["subs"], "total_views": data["views"], "video_count": data["video_count"],
        "subs_change_7d": data["subs"] - week_ago["subs"] if week_ago else None,
        "views_change_7d": data["views"] - week_ago["views"] if week_ago else None,
        "top_5_videos": [{"title": v["title"], "views": v["views"]} for v in by_views[:5]],
        "most_recent_5": [{"title": v["title"], "views": v["views"], "minutes": round(v["seconds"] / 60, 1),
                           "short": v["is_short"]} for v in by_date[:5]],
        "monetization": {
            "subscribers_needed": YPP_SUBS, "watch_hours_needed": monetization["hours_goal"],
            "watch_hours_now": watch_hours, "watch_hours_is_estimate": not hours_real,
            "days_until_rules_double": monetization["days_left"] if monetization["before_change"] else None,
            "hours_per_day_needed_before_deadline": monetization["per_day_needed"],
            "uploads_last_90_days": monetization["uploads_90"],
        },
        "last_28_days": analytics.get("last28") if analytics else None,
        "previous_28_days": analytics.get("prev28") if analytics else None,
        "traffic_sources_28d": analytics.get("traffic") if analytics else None,
        "top_videos_28d": [{"title": t["title"], "views": t["views"], "avg_percent_watched": t["avg_view_pct"],
                            "subs_gained": t["subs_gained"]} for t in (analytics or {}).get("top_videos_28") or []],
    }
    if args.demo:
        coach = FALLBACK_COACH
    else:
        try:
            coach = coach_with_claude(setting("CLAUDE_MODEL", "claude-opus-5-5"), coach_context)
        except Exception as e:
            print(f"WARN: Claude coaching failed ({e}) — using fallback quests", file=sys.stderr)
            coach = FALLBACK_COACH

    l28, p28 = (analytics or {}).get("last28"), (analytics or {}).get("prev28")

    def change(key):
        if not (l28 and p28) or not p28.get(key):
            return None
        return round((l28[key] - p28[key]) / p28[key] * 100)

    context = {
        "last_updated": format_updated(now_utc),
        "demo": args.demo,
        "tagline": coach["tagline"], "pep_talk": coach["pep_talk"], "quests": coach["quests"],
        "subs": data["subs"], "views": data["views"], "video_count": data["video_count"],
        "watch_hours": watch_hours, "hours_real": hours_real,
        "level": level, "next_level_subs": next_level_subs, "xp_percent": round(xp_pct, 1),
        "delta_subs_text": dsubs[0], "delta_subs_class": dsubs[1],
        "delta_views_text": dviews[0], "delta_views_class": dviews[1],
        "delta_videos_text": dvid[0], "delta_videos_class": dvid[1],
        "delta_watch_text": dwatch[0], "delta_watch_class": dwatch[1],
        "top_video": top_video, "top_recent_video": top_recent_video,
        "recent_window": min(50, len(videos)), "recent_videos": by_date[:10],
        "achievements": build_achievements(data["subs"], data["views"], top_video["views"] if top_video else 0),
        "monetization": monetization, "milestones": milestones,
        "recent_comments": recent_comments,
        "analytics": analytics,
        "change": {k: change(k) for k in ("views", "watch_hours", "subs_gained", "avg_view_pct")},
    }

    env = Environment(loader=FileSystemLoader(str(TEMPLATE_DIR)), autoescape=select_autoescape(["html", "j2"]))
    env.filters["commas"] = lambda n: f"{int(n):,}"
    env.filters["mmss"] = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}"
    page = env.get_template("index.html.j2").render(**context)

    if args.demo:
        demo_dir = args.site_dir or (ROOT / "_demo")
        demo_dir.mkdir(parents=True, exist_ok=True)
        (demo_dir / "index.html").write_text(page, encoding="utf-8")
        for f in STATIC_FILES:
            shutil.copy2(ROOT / f, demo_dir / f)
        for d in STATIC_DIRS:
            shutil.copytree(ROOT / d, demo_dir / d, dirs_exist_ok=True)
        print(f"Demo page written to {demo_dir / 'index.html'}")
        return

    OUT_HTML.write_text(page, encoding="utf-8")
    OUT_JSON.write_text(json.dumps({
        "generated_at": now_utc.isoformat(),
        "subs": data["subs"], "views": data["views"], "video_count": data["video_count"],
        "watch_hours": watch_hours, "hours_real": hours_real,
        "top_video_id": top_video["id"] if top_video else None,
        "monetization": monetization, "milestones": milestones,
        "pep_talk": coach["pep_talk"], "recent_comments": recent_comments,
        "analytics": analytics,
    }, indent=2), encoding="utf-8")

    history.append({"generated_at": now_utc.isoformat(), "subs": data["subs"], "views": data["views"],
                    "video_count": data["video_count"], "watch_hours": watch_hours, "hours_real": hours_real})
    WEEKLY_HISTORY.write_text(json.dumps(history[-WEEKLY_HISTORY_CAP:], indent=2), encoding="utf-8")

    if args.site_dir:
        publish_site(args.site_dir.expanduser())

    print(f"OK — subs={data['subs']} views={data['views']} watch_hours={watch_hours} "
          f"({'real' if hours_real else 'estimate'}) level={level}")


if __name__ == "__main__":
    main()
