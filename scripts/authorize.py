"""
One-time Google sign-in for the real YouTube numbers.

Run this on a computer WITH a web browser (your Windows PC), not on the
headless server:

    python scripts/authorize.py

It opens a Google sign-in page. Sign in with the Google account that owns
Zayden's channel and allow read-only access. It then saves
secrets/analytics_token.json, which you copy to the server once.

The token only lets the dashboard READ statistics. It can't upload, delete,
comment or change anything on the channel.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from youtube_analytics import SCOPES  # noqa: E402

SECRETS = ROOT / "secrets"
CLIENT_FILE = SECRETS / "client_secret.json"
TOKEN_FILE = SECRETS / "analytics_token.json"


def main() -> None:
    if not CLIENT_FILE.exists():
        sys.exit(
            f"Can't find {CLIENT_FILE}.\n"
            "Download the OAuth client file from Google Cloud (see SETUP-HOME-SERVER.md, Part 2) "
            "and save it there with that exact name."
        )

    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_FILE), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")

    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    items = yt.channels().list(mine=True, part="snippet,statistics").execute().get("items", [])
    if not items:
        sys.exit("Signed in, but that Google account has no YouTube channel. "
                 "Run this again and pick the account that owns Zayden's channel.")
    ch = items[0]

    SECRETS.mkdir(exist_ok=True)
    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")

    print()
    print(f"Signed in as channel: {ch['snippet']['title']}  (id {ch['id']})")
    print(f"Subscribers: {int(ch['statistics'].get('subscriberCount', 0)):,}")
    print(f"Saved: {TOKEN_FILE}")
    print("If that's Zayden's channel, you're done here — copy that file to the server.")


if __name__ == "__main__":
    main()
