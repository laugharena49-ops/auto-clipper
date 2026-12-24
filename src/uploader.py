"""Uploads rendered Shorts to YouTube via Data API v3 using OAuth refresh token."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

logger = logging.getLogger(__name__)

TOKEN_URI = "https://oauth2.googleapis.com/token"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def has_youtube_credentials() -> bool:
    """Return True if all required YouTube OAuth env vars are present."""
    return all(
        bool(os.environ.get(k, "").strip())
        for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")
    )


def upload_short(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    privacy_status: str = "private",
) -> str | None:
    """Upload an MP4 file to YouTube and return the uploaded video ID, or None if skipped."""
    if not has_youtube_credentials():
        logger.info("YouTube OAuth secrets not configured; skipping upload for %s", video_path.name)
        return None

    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"].strip(),
        token_uri=TOKEN_URI,
        client_id=os.environ["YT_CLIENT_ID"].strip(),
        client_secret=os.environ["YT_CLIENT_SECRET"].strip(),
        scopes=SCOPES,
    )
    creds.refresh(Request())

    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)

    safe_title = title[:92].strip()
    if "#shorts" not in safe_title.lower():
        safe_title = f"{safe_title} #Shorts"[:100]

    body = {
        "snippet": {
            "title": safe_title,
            "description": description[:4900],
            "tags": tags[:15],
            "categoryId": "24",  # Entertainment
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()

    video_id = response.get("id")
    logger.info("Uploaded %s -> https://youtube.com/shorts/%s (%s)", video_path.name, video_id, privacy_status)
    return video_id
