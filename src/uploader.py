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
    publish_at: str | None = None,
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

    status_body: dict[str, object] = {
        "privacyStatus": "private" if publish_at else privacy_status,
        "selfDeclaredMadeForKids": False,
    }
    if publish_at:
        status_body["publishAt"] = publish_at

    body = {
        "snippet": {
            "title": safe_title,
            "description": description[:4900],
            "tags": tags[:15],
            "categoryId": "24",  # Entertainment
        },
        "status": status_body,
    }

    def _do_upload(upload_body: dict[str, object]) -> str | None:
        media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype="video/mp4")
        request = youtube.videos().insert(part="snippet,status", body=upload_body, media_body=media)
        response = None
        while response is None:
            _, response = request.next_chunk()
        return response.get("id")

    try:
        video_id = _do_upload(body)
    except Exception as exc:
        if publish_at:
            logger.warning("Scheduled publishAt (%s) rejected by YouTube API (%s); retrying as private.", publish_at, exc)
            body["status"] = {"privacyStatus": "private", "selfDeclaredMadeForKids": False}
            video_id = _do_upload(body)
        else:
            raise

    logger.info(
        "Uploaded %s -> https://youtube.com/shorts/%s (%s%s)",
        video_path.name,
        video_id,
        body["status"]["privacyStatus"],
        f", scheduled {publish_at}" if publish_at and "publishAt" in body["status"] else "",
    )
    return video_id
