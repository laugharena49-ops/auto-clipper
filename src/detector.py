"""Detects viral moments in YouTube videos using Most Replayed heatmap data."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

import yt_dlp

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ClipSegment:
    start_sec: float
    end_sec: float
    score: float
    reason: str


@dataclass(frozen=True)
class VideoMetadata:
    video_id: str
    title: str
    duration_sec: float
    is_live: bool
    heatmap: list[dict[str, Any]]
    chapters: list[dict[str, Any]]


def _extract_yt_dlp(video_url: str, use_cookies: bool) -> dict[str, Any] | None:
    """Run yt-dlp metadata extraction with optional cookies and PO-Token provider."""
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": False,
        "ignore_no_formats_error": True,
        "remote_components": ["ejs:github"],
        "extractor_args": {
            "youtube": {"player_client": ["mweb", "tv", "web_safari", "android_vr"]},
            "youtubepot-bgutilhttp": {"base_url": ["http://127.0.0.1:4416"]},
        },
    }
    if use_cookies:
        cookies_file = os.environ.get("YT_COOKIES_FILE", "").strip()
        if cookies_file and os.path.exists(cookies_file):
            ydl_opts["cookiefile"] = cookies_file
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            return ydl.extract_info(video_url, download=False)
    except Exception as exc:
        logger.warning("yt-dlp metadata extraction failed (cookies=%s) for %s: %s", use_cookies, video_url, exc)
        return None


def fetch_video_metadata(video_url: str) -> VideoMetadata | None:
    """Fetch video metadata (duration, live status, heatmap) with cookie-free & pytubefix fallbacks."""
    has_cookies = bool(os.environ.get("YT_COOKIES_FILE", "").strip())
    info = _extract_yt_dlp(video_url, use_cookies=True) if has_cookies else None

    # If cookies failed or returned 0s duration (e.g. expired cookies), retry cookie-free via PO-Token
    if not info or float(info.get("duration") or 0.0) <= 0:
        info_no_cookie = _extract_yt_dlp(video_url, use_cookies=False)
        if info_no_cookie and float(info_no_cookie.get("duration") or 0.0) > 0:
            info = info_no_cookie

    if info and float(info.get("duration") or 0.0) > 0:
        live_status = str(info.get("live_status") or "")
        is_live = bool(info.get("is_live", False)) or live_status in {"is_live", "is_upcoming"}
        return VideoMetadata(
            video_id=str(info.get("id", "")),
            title=str(info.get("title", "Untitled")),
            duration_sec=float(info.get("duration") or 0.0),
            is_live=is_live,
            heatmap=list(info.get("heatmap") or []),
            chapters=list(info.get("chapters") or []),
        )

    # Final fallback: pytubefix
    try:
        from pytubefix import YouTube

        yt = YouTube(video_url)
        dur = float(yt.length or 0.0)
        if dur > 0:
            return VideoMetadata(
                video_id=str(yt.video_id or ""),
                title=str(yt.title or "Untitled"),
                duration_sec=dur,
                is_live=False,
                heatmap=[],
                chapters=[],
            )
    except Exception as exc:
        logger.warning("pytubefix metadata fallback failed for %s: %s", video_url, exc)

    return None


def _clamp_window(peak_time: float, clip_duration: float, total_duration: float) -> tuple[float, float]:
    """Center a clip window slightly after the peak lead-in, clamped to video bounds."""
    lead_in = clip_duration * 0.25
    start = max(0.0, peak_time - lead_in)
    end = start + clip_duration
    if end > total_duration:
        end = total_duration
        start = max(0.0, end - clip_duration)
    return round(start, 2), round(end, 2)


def _overlaps_existing(start: float, end: float, selected: list[ClipSegment], min_gap: float) -> bool:
    """Check whether a candidate window overlaps or is too close to already selected clips."""
    for seg in selected:
        if not (end + min_gap <= seg.start_sec or start - min_gap >= seg.end_sec):
            return True
    return False


def detect_viral_segments(
    meta: VideoMetadata,
    clips_per_video: int = 2,
    clip_duration_sec: int = 45,
    min_gap_sec: int = 60,
) -> list[ClipSegment]:
    """Select top non-overlapping viral moments from heatmap, chapters, or fallback."""
    if meta.duration_sec <= clip_duration_sec:
        return [ClipSegment(0.0, meta.duration_sec, 1.0, "full_short_video")]

    selected: list[ClipSegment] = []

    # 1. Primary: YouTube "Most Replayed" heatmap peaks
    if meta.heatmap:
        # Sort heatmap buckets by replay intensity descending, skip first 15s intro
        ranked = sorted(
            (b for b in meta.heatmap if float(b.get("start_time", 0)) >= 15.0),
            key=lambda b: float(b.get("value", 0.0)),
            reverse=True,
        )
        for bucket in ranked:
            if len(selected) >= clips_per_video:
                break
            b_start = float(bucket.get("start_time", 0.0))
            b_end = float(bucket.get("end_time", b_start))
            peak_center = (b_start + b_end) / 2.0
            start, end = _clamp_window(peak_center, float(clip_duration_sec), meta.duration_sec)
            if not _overlaps_existing(start, end, selected, float(min_gap_sec)):
                selected.append(
                    ClipSegment(
                        start_sec=start,
                        end_sec=end,
                        score=round(float(bucket.get("value", 0.0)), 3),
                        reason="youtube_heatmap_peak",
                    )
                )

    # 2. Fallback: Chapters (common in podcasts) or evenly spaced highlights
    if len(selected) < clips_per_video and meta.chapters:
        for ch in meta.chapters[1:]:  # Skip intro chapter
            if len(selected) >= clips_per_video:
                break
            ch_start = float(ch.get("start_time", 0.0))
            start, end = _clamp_window(ch_start + 10.0, float(clip_duration_sec), meta.duration_sec)
            if not _overlaps_existing(start, end, selected, float(min_gap_sec)):
                selected.append(ClipSegment(start, end, 0.5, "chapter_highlight"))

    if len(selected) < clips_per_video:
        for frac in (0.20, 0.50, 0.75):
            if len(selected) >= clips_per_video:
                break
            anchor = meta.duration_sec * frac
            start, end = _clamp_window(anchor, float(clip_duration_sec), meta.duration_sec)
            if not _overlaps_existing(start, end, selected, float(min_gap_sec)):
                selected.append(ClipSegment(start, end, 0.3, "fallback_midpoint"))

    selected.sort(key=lambda s: s.start_sec)
    return selected


def detect_sequential_segments(
    total_duration_sec: float,
    clip_duration_sec: int = 58,
) -> list[ClipSegment]:
    """Split an entire video sequentially into ~58s parts from start to finish."""
    if total_duration_sec <= 0:
        return []
    step = float(max(10, clip_duration_sec))
    segments: list[ClipSegment] = []
    start = 0.0
    while start < total_duration_sec:
        end = min(total_duration_sec, start + step)
        # Skip tiny trailing fragments (< 8s)
        if end - start < 8.0 and segments:
            break
        segments.append(ClipSegment(round(start, 2), round(end, 2), 1.0, "sequential_series"))
        start += step
    return segments
