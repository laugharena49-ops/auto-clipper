"""One-time helper to generate a YouTube OAuth refresh token for GitHub Secrets.

Usage:
  1. Download OAuth Desktop credentials JSON from Google Cloud Console as `client_secret.json`
  2. Run: python scripts/get_yt_token.py
  3. Copy YT_CLIENT_ID, YT_CLIENT_SECRET, and YT_REFRESH_TOKEN into GitHub Repo Secrets.
"""

from __future__ import annotations

import json
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def main() -> None:
    secret_file = Path("client_secret.json")
    if not secret_file.exists():
        raise FileNotFoundError("Place your Google OAuth Desktop 'client_secret.json' in the project root.")

    flow = InstalledAppFlow.from_client_secrets_file(str(secret_file), SCOPES)
    creds = flow.run_local_server(port=0)

    raw = json.loads(secret_file.read_text(encoding="utf-8"))
    client_info = raw.get("installed") or raw.get("web") or {}

    print("\n=== Add these 3 values to GitHub -> Settings -> Secrets -> Actions ===")
    print(f"YT_CLIENT_ID={client_info.get('client_id', '')}")
    print(f"YT_CLIENT_SECRET={client_info.get('client_secret', '')}")
    print(f"YT_REFRESH_TOKEN={creds.refresh_token}")


if __name__ == "__main__":
    main()
