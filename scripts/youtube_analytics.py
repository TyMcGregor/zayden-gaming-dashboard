"""
Real channel numbers from the YouTube Analytics API.

The public Data API (what the dashboard used before) can't see watch time,
Shorts views, where viewers come from, or how long they keep watching. The
Analytics API can, but only with a sign-in from the Google account that owns
the channel. `authorize.py` does that sign-in once and saves a token file;
this module reads that token and pulls the numbers.

Everything here fails soft: if the token is missing or a query errors, the
caller gets None (or a partial result) and the dashboard falls back to the
old estimate instead of crashing.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

SCOPES = [
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    # Read-only channel info — only used so authorize.py can show which
    # channel you signed in as.
    "https://www.googleapis.com/auth/youtube.readonly",
]

# creatorContentType values that count toward YPP watch hours (long-form).
LONG_FORM_TYPES = {"VIDEO_ON_DEMAND", "LIVE_STREAM"}

TRAFFIC_LABELS = {
    "YT_SEARCH": "YouTube search",
    "SUBSCRIBER": "Subscribers' feeds",
    "RELATED_VIDEO": "Suggested next to other videos",
    "YT_CHANNEL": "His channel page",
    "BROWSE": "Home page & browse",
    "SHORTS": "Shorts feed",
    "EXT_URL": "Links from other sites",
    "NO_LINK_OTHER": "Direct or unknown",
    "PLAYLIST": "Playlists",
    "YT_OTHER_PAGE": "Other YouTube pages",
    "NOTIFICATION": "Notifications",
    "END_SCREEN": "End screens",
    "ANNOTATION": "Cards",
    "HASHTAGS": "Hashtag pages",
    "SOUND_PAGE": "Sound pages",
    "LIVE_REDIRECT": "Live redirects",
    "PRODUCT_PAGE": "Product pages",
    "CAMPAIGN_CARD": "Campaign cards",
    "VIDEO_REMIXES": "Remixes",
    "YT_PLAYLIST_PAGE": "Playlist pages",
    "IMMERSIVE_LIVE": "Live feed",
}


def warn(msg: str) -> None:
    print(f"WARN: {msg}", file=sys.stderr)


def load_credentials(token_path: Path):
    """Load the saved sign-in, refreshing it if needed. None if unavailable."""
    if not token_path.exists():
        return None
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
    except ImportError:
        warn("google-auth not installed — skipping real analytics")
        return None
    try:
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
        if not creds.valid:
            if creds.refresh_token:
                creds.refresh(Request())
                token_path.write_text(creds.to_json(), encoding="utf-8")
            else:
                warn("analytics token has no refresh token — re-run authorize.py")
                return None
        return creds
    except Exception as e:  # expired/revoked token, network, etc.
        warn(f"analytics sign-in failed ({e}) — re-run authorize.py")
        return None


def _query(svc, start: date, end: date, metrics: str, **kw) -> list[dict]:
    """Run one report and return rows as dicts keyed by column name."""
    resp = svc.reports().query(
        ids="channel==MINE",
        startDate=start.isoformat(),
        endDate=end.isoformat(),
        metrics=metrics,
        **kw,
    ).execute()
    cols = [h["name"] for h in resp.get("columnHeaders", [])]
    return [dict(zip(cols, row)) for row in resp.get("rows", []) or []]


def _safe(label: str, fn):
    try:
        return fn()
    except Exception as e:
        warn(f"analytics query '{label}' failed ({e})")
        return None


def fetch_analytics(token_path: Path, today: date) -> dict | None:
    creds = load_credentials(token_path)
    if creds is None:
        return None

    from googleapiclient.discovery import build

    svc = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)

    # Analytics data runs ~2 days behind; end the windows at yesterday.
    end = today - timedelta(days=1)
    d365 = end - timedelta(days=364)
    d90 = end - timedelta(days=89)
    d28 = end - timedelta(days=27)
    d56 = end - timedelta(days=55)

    out: dict = {"end_date": end.isoformat(), "window_28_start": d28.isoformat()}

    # --- Watch hours split by long-form vs Shorts (365 days) -------------
    rows = _safe("watch time by type 365d", lambda: _query(
        svc, d365, end, "views,estimatedMinutesWatched", dimensions="creatorContentType"))
    if rows:
        long_min = sum(float(r["estimatedMinutesWatched"]) for r in rows
                       if r["creatorContentType"] in LONG_FORM_TYPES)
        short_min = sum(float(r["estimatedMinutesWatched"]) for r in rows
                        if r["creatorContentType"] == "SHORTS")
        out["long_form_hours_365"] = round(long_min / 60, 1)
        out["shorts_hours_365"] = round(short_min / 60, 1)
        out["hours_split_known"] = True
    else:
        # Fallback: total watch time, Shorts included (over-counts a little).
        rows = _safe("watch time 365d", lambda: _query(
            svc, d365, end, "estimatedMinutesWatched"))
        if rows:
            out["long_form_hours_365"] = round(float(rows[0]["estimatedMinutesWatched"]) / 60, 1)
            out["hours_split_known"] = False

    # --- Shorts views (90 days) -------------------------------------------
    rows = _safe("views by type 90d", lambda: _query(
        svc, d90, end, "views", dimensions="creatorContentType"))
    if rows is not None:
        out["shorts_views_90"] = int(sum(float(r["views"]) for r in rows
                                         if r["creatorContentType"] == "SHORTS"))

    # --- Last 28 days headline numbers, plus the 28 days before for compare
    metrics_28 = ("views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
                  "subscribersGained,subscribersLost,likes,comments,shares")
    for key, s in (("last28", d28), ("prev28", d56)):
        e = end if key == "last28" else d28 - timedelta(days=1)
        rows = _safe(f"totals {key}", lambda s=s, e=e: _query(svc, s, e, metrics_28))
        if rows:
            r = rows[0]
            out[key] = {
                "views": int(float(r["views"])),
                "watch_hours": round(float(r["estimatedMinutesWatched"]) / 60, 1),
                "avg_view_seconds": int(float(r["averageViewDuration"])),
                "avg_view_pct": round(float(r["averageViewPercentage"]), 1),
                "subs_gained": int(float(r["subscribersGained"])),
                "subs_lost": int(float(r["subscribersLost"])),
                "likes": int(float(r["likes"])),
                "comments": int(float(r["comments"])),
                "shares": int(float(r["shares"])),
            }

    # --- Daily views + subs for the 28-day bar chart ------------------------
    rows = _safe("daily 28d", lambda: _query(
        svc, d28, end, "views,subscribersGained,estimatedMinutesWatched",
        dimensions="day", sort="day"))
    if rows:
        out["daily"] = [{
            "day": r["day"],
            "views": int(float(r["views"])),
            "subs": int(float(r["subscribersGained"])),
            "hours": round(float(r["estimatedMinutesWatched"]) / 60, 1),
        } for r in rows]

    # --- Where viewers came from (28 days) ---------------------------------
    rows = _safe("traffic sources 28d", lambda: _query(
        svc, d28, end, "views", dimensions="insightTrafficSourceType", sort="-views"))
    if rows:
        total = sum(float(r["views"]) for r in rows) or 1
        out["traffic"] = [{
            "source": TRAFFIC_LABELS.get(r["insightTrafficSourceType"],
                                         r["insightTrafficSourceType"].replace("_", " ").title()),
            "views": int(float(r["views"])),
            "pct": round(float(r["views"]) / total * 100, 1),
        } for r in rows[:6]]

    # --- Best videos of the last 28 days -----------------------------------
    rows = _safe("top videos 28d", lambda: _query(
        svc, d28, end,
        "views,estimatedMinutesWatched,averageViewPercentage,subscribersGained",
        dimensions="video", sort="-views", maxResults=5))
    if rows:
        out["top_videos_28"] = [{
            "id": r["video"],
            "views": int(float(r["views"])),
            "watch_hours": round(float(r["estimatedMinutesWatched"]) / 60, 1),
            "avg_view_pct": round(float(r["averageViewPercentage"]), 1),
            "subs_gained": int(float(r["subscribersGained"])),
        } for r in rows]

    if len(out) <= 2:
        return None  # every query failed
    return out
