"""Monitors YouTube channels via public RSS feeds (zero API quota cost)."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

logger = logging.getLogger(__name__)

RSS_URL_TEMPLATE = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}


@dataclass(frozen=True)
class CandidateVideo:
    video_id: str
    url: str
    title: str
    channel_name: str
    channel_id: str
    category: str
    published_at: datetime


def fetch_channel_rss(channel_id: str, timeout: int = 15) -> str | None:
    """Fetch raw XML RSS feed for a YouTube channel."""
    url = RSS_URL_TEMPLATE.format(channel_id=channel_id)
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "AutoClipper/1.0"})
        resp.raise_for_status()
        return resp.text
    except requests.RequestException as exc:
        logger.warning("Failed to fetch RSS for channel %s: %s", channel_id, exc)
        return None


def parse_rss_entries(
    xml_text: str,
    channel_cfg: dict[str, Any],
    max_age_days: int,
) -> list[CandidateVideo]:
    """Parse Atom XML entries and filter by age."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("Failed to parse RSS XML for %s: %s", channel_cfg.get("channel_id"), exc)
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    candidates: list[CandidateVideo] = []

    for entry in root.findall("atom:entry", ATOM_NS):
        vid_el = entry.find("yt:videoId", ATOM_NS)
        title_el = entry.find("atom:title", ATOM_NS)
        pub_el = entry.find("atom:published", ATOM_NS)

        if vid_el is None or not vid_el.text or pub_el is None or not pub_el.text:
            continue

        video_id = vid_el.text.strip()
        title = (title_el.text or "Untitled").strip() if title_el is not None else "Untitled"

        try:
            published_at = datetime.fromisoformat(pub_el.text.strip().replace("Z", "+00:00"))
        except ValueError:
            continue

        if published_at < cutoff:
            continue

        candidates.append(
            CandidateVideo(
                video_id=video_id,
                url=f"https://www.youtube.com/watch?v={video_id}",
                title=title,
                channel_name=str(channel_cfg.get("name", "Creator")),
                channel_id=str(channel_cfg["channel_id"]),
                category=str(channel_cfg.get("category", "general")),
                published_at=published_at,
            )
        )

    return candidates


def find_new_videos(
    channels: list[dict[str, Any]],
    processed_ids: set[str],
    max_age_days: int = 7,
) -> list[CandidateVideo]:
    """Return unprocessed candidate videos sorted newest-first."""
    all_candidates: list[CandidateVideo] = []

    for ch in channels:
        channel_id = ch.get("channel_id")
        if not channel_id:
            continue
        xml_text = fetch_channel_rss(channel_id)
        if not xml_text:
            continue
        entries = parse_rss_entries(xml_text, ch, max_age_days=max_age_days)
        for item in entries:
            if item.video_id not in processed_ids:
                all_candidates.append(item)

    all_candidates.sort(key=lambda v: v.published_at, reverse=True)
    return all_candidates


def fetch_playlist_videos(
    playlist_url: str,
    creator: str,
    category: str = "gaming",
    processed_ids: set[str] | None = None,
    order: str = "oldest_first",
) -> list[CandidateVideo]:
    """Fetch episode videos from a YouTube playlist for sequential series clipping."""
    import yt_dlp

    ydl_opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(playlist_url, download=False)
    except Exception as exc:
        logger.warning("Failed to fetch playlist %s: %s", playlist_url, exc)
        return []

    entries = list((info or {}).get("entries") or [])
    if order == "oldest_first":
        entries.reverse()

    skip_ids = processed_ids or set()
    videos: list[CandidateVideo] = []
    for entry in entries:
        vid_id = str(entry.get("id") or "").strip()
        if not vid_id or vid_id in skip_ids:
            continue
        videos.append(
            CandidateVideo(
                video_id=vid_id,
                url=f"https://www.youtube.com/watch?v={vid_id}",
                title=str(entry.get("title") or "Episode").strip(),
                channel_name=creator,
                channel_id="playlist",
                category=category,
                published_at=datetime.now(timezone.utc),
            )
        )
    return videos
