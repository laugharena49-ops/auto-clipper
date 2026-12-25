"""Main orchestrator for the $0 GitHub Actions Auto-Clipper pipeline."""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from src.clipper import download_segment, render_vertical_short
from src.detector import (
    detect_sequential_segments,
    detect_viral_segments,
    fetch_video_metadata,
)
from src.monitor import CandidateVideo, fetch_playlist_videos, find_new_videos
from src.uploader import upload_short

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("auto-clipper")

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT_DIR / "config.yaml"
DEFAULT_STATE = ROOT_DIR / "state" / "processed.json"
OUTPUT_DIR = ROOT_DIR / "output"
TEMP_DIR = ROOT_DIR / "temp"


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"processed_videos": {}}
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("processed_videos", {})
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def _slugify(text: str, max_len: int = 40) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", text).strip("_")
    return (cleaned or "clip")[:max_len]


def build_short_metadata(
    meta_title: str,
    video: CandidateVideo,
    clip_idx: int,
    total_clips: int,
    default_tags: list[str],
) -> tuple[str, str, list[str]]:
    """Build a catchy Shorts title, reference-rich description with disclaimer, and tags."""
    clean_title = re.sub(r"\s+", " ", meta_title).strip()
    suffix = f" (Part {clip_idx})" if total_clips > 1 else ""
    base_title = f"{clean_title[:65].rstrip()}{suffix} | {video.channel_name}"

    cat_tag = "#Gaming" if video.category == "gaming" else "#Podcast"
    hashtags = f"#PodCutDesi #Shorts {cat_tag} #Viral #India #Pakistan"

    description = (
        f"{clean_title}\n\n"
        f"🎥 Original Creator: {video.channel_name}\n"
        f"🔗 Watch Full Video: {video.url}\n\n"
        f"📌 Disclaimer & Credits:\n"
        f"This clip is edited for entertainment, highlights, and commentary purposes under Fair Use. "
        f"All rights and full credit belong to the original creator ({video.channel_name}). "
        f"If you are the copyright owner and want this clip removed, please contact us and we will remove it immediately.\n\n"
        f"{hashtags}"
    )

    tags = list(dict.fromkeys([*default_tags, video.channel_name, video.category, "PodCutDesi"]))
    return base_title, description, tags


def process_video(
    video: CandidateVideo,
    cfg: dict[str, Any],
    existing_state: dict[str, Any] | None = None,
    dry_run: bool = False,
    skip_upload: bool = False,
    sequential: bool = False,
) -> dict[str, Any]:
    """Detect viral clips (or sequential full-episode parts) and render/upload the next pending Part."""
    monitor_cfg = cfg.get("monitor", {})
    clipper_cfg = cfg.get("clipper", {})
    captions_cfg = cfg.get("captions", {})
    upload_cfg = cfg.get("upload", {})

    meta = fetch_video_metadata(video.url)
    if not meta:
        return {"status": "metadata_failed"}

    if meta.is_live:
        logger.info("Skipping active live stream: %s (%s)", meta.title, video.video_id)
        return {"status": "skipped_live"}

    min_dur = float(monitor_cfg.get("min_video_duration_sec", 180))
    if meta.duration_sec < min_dur:
        logger.info("Skipping short video (%.0fs < %.0fs): %s", meta.duration_sec, min_dur, meta.title)
        return {"status": "skipped_too_short", "duration_sec": meta.duration_sec}

    clip_len = int(clipper_cfg.get("clip_duration_sec", 58))
    if sequential:
        segments = detect_sequential_segments(meta.duration_sec, clip_duration_sec=clip_len)
    else:
        # Short videos (< 15 min) get 1 clip; longer videos get up to clips_per_video parts
        max_parts = int(clipper_cfg.get("clips_per_video", 3)) if meta.duration_sec >= 900 else 1
        segments = detect_viral_segments(
            meta,
            clips_per_video=max_parts,
            clip_duration_sec=clip_len,
            min_gap_sec=int(clipper_cfg.get("min_gap_between_clips_sec", 60)),
        )

    total_parts = len(segments)
    next_idx = int((existing_state or {}).get("next_part_index", 0))
    if next_idx >= total_parts:
        return {"status": "processed", "title": meta.title, "next_part_index": total_parts, "total_parts": total_parts}

    seg = segments[next_idx]
    part_num = next_idx + 1
    logger.info(
        "Selected Part %d/%d for '%s': %s",
        part_num,
        total_parts,
        meta.title,
        seg,
    )

    if dry_run:
        sample_title, sample_desc, _ = build_short_metadata(
            meta.title, video, part_num, total_parts, list(upload_cfg.get("default_tags", ["Shorts", "Viral"]))
        )
        return {
            "status": "dry_run",
            "part": f"{part_num}/{total_parts}",
            "sample_title": sample_title,
            "sample_description": sample_desc,
            "segment": seg.__dict__,
        }

    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    base_name = f"{video.video_id}_part{part_num}_{_slugify(meta.title)}"
    raw_path = TEMP_DIR / f"{base_name}_raw.mp4"
    out_path = OUTPUT_DIR / f"{base_name}.mp4"

    download_segment(video.url, seg.start_sec, seg.end_sec, raw_path)
    render_vertical_short(
        raw_path,
        out_path,
        clipper_cfg,
        captions_cfg,
        TEMP_DIR,
        category=video.category,
    )

    uploaded_ids = list((existing_state or {}).get("uploaded_ids", []))
    rendered_files = list((existing_state or {}).get("rendered_files", []))
    rendered_files.append(out_path.name)

    if upload_cfg.get("enabled", False) and not skip_upload:
        default_tags = list(upload_cfg.get("default_tags", ["Shorts", "Viral"]))
        title, desc, tags = build_short_metadata(
            meta.title, video, part_num, total_parts, default_tags
        )
        yt_id = upload_short(
            video_path=out_path,
            title=title,
            description=desc,
            tags=tags,
            privacy_status=str(upload_cfg.get("privacy_status", "private")),
        )
        if yt_id:
            uploaded_ids.append(yt_id)

    new_next_idx = part_num
    final_status = "processed" if new_next_idx >= total_parts else "in_progress"
    return {
        "status": final_status,
        "title": meta.title,
        "next_part_index": new_next_idx,
        "total_parts": total_parts,
        "rendered_files": rendered_files,
        "uploaded_ids": uploaded_ids,
        "processed_at": datetime.now(timezone.utc).isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Zero-budget Auto-Clipper pipeline")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--dry-run", action="store_true", help="Detect moments without downloading/rendering")
    parser.add_argument("--skip-upload", action="store_true", help="Render clips locally without YouTube upload")
    parser.add_argument("--max-videos", type=int, default=None, help="Override monitor.max_videos_per_run")
    parser.add_argument("--video-url", type=str, default=None, help="Process a single specific YouTube URL")
    parser.add_argument("--sequential", action="store_true", help="Clip entire video sequentially in 58s parts")
    args = parser.parse_args()

    cfg = load_config(args.config)
    state = load_state(args.state)
    processed_map = state["processed_videos"]
    completed_ids = {
        vid
        for vid, info in processed_map.items()
        if isinstance(info, dict) and info.get("status") != "in_progress"
    }
    completed_titles = {
        _slugify(str(info.get("title", "")), max_len=80).lower()
        for info in processed_map.values()
        if isinstance(info, dict) and info.get("status") == "processed" and info.get("title")
    }

    if args.video_url:
        vid_match = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", args.video_url)
        vid_id = vid_match.group(1) if vid_match else "manual"
        candidates = [
            CandidateVideo(
                video_id=vid_id,
                url=args.video_url,
                title="Manual Video",
                channel_name="Creator",
                channel_id="manual",
                category="gaming" if args.sequential else "general",
                published_at=datetime.now(timezone.utc),
            )
        ]
    elif args.sequential and (cfg.get("series_playlists") or cfg.get("series_queue")):
        candidates = []
        for pl in cfg.get("series_playlists", []):
            pl_url = str(pl.get("url", "")).strip()
            if not pl_url:
                continue
            candidates.extend(
                fetch_playlist_videos(
                    playlist_url=pl_url,
                    creator=str(pl.get("creator", "Creator")),
                    category=str(pl.get("category", "gaming")),
                    processed_ids=completed_ids,
                    order=str(pl.get("order", "oldest_first")),
                )
            )
        for item in cfg.get("series_queue", []):
            u = str(item.get("url", "")).strip()
            m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", u)
            if not u or not m or m.group(1) in completed_ids:
                continue
            candidates.append(
                CandidateVideo(
                    video_id=m.group(1),
                    url=u,
                    title=str(item.get("title", "Episode")),
                    channel_name=str(item.get("creator", "Creator")),
                    channel_id="series",
                    category=str(item.get("category", "gaming")),
                    published_at=datetime.now(timezone.utc),
                )
            )
    else:
        monitor_cfg = cfg.get("monitor", {})
        candidates = find_new_videos(
            channels=cfg.get("channels", []),
            processed_ids=completed_ids,
            max_age_days=int(monitor_cfg.get("max_video_age_days", 7)),
        )

    # Prioritize continuing an in-progress multi-part series before starting a brand-new video
    candidates.sort(
        key=lambda v: (0 if (processed_map.get(v.video_id) or {}).get("status") == "in_progress" else 1)
    )

    max_videos = args.max_videos or int(cfg.get("monitor", {}).get("max_videos_per_run", 1))
    logger.info("Found %d candidate(s); target=%d processed video(s) in this run.", len(candidates), max_videos)

    processed_count = 0
    try:
        for video in candidates:
            if processed_count >= max_videos:
                break
            existing_state = processed_map.get(video.video_id)
            norm_title = _slugify(video.title, max_len=80).lower()
            if not existing_state and norm_title in completed_titles:
                logger.info("Skipping duplicate title already processed: %s (%s)", video.title, video.video_id)
                continue
            try:
                result = process_video(
                    video,
                    cfg,
                    existing_state=existing_state,
                    dry_run=args.dry_run,
                    skip_upload=args.skip_upload,
                    sequential=args.sequential,
                )
            except Exception as exc:
                logger.warning("Failed to process %s (%s), trying next candidate: %s", video.video_id, video.url, exc)
                continue
            status = result.get("status")
            # Do not mark active live streams or failed metadata lookups as permanently processed
            if not args.dry_run and status not in {"skipped_live", "metadata_failed"}:
                state["processed_videos"][video.video_id] = result
                save_state(args.state, state)
            if status in {"processed", "in_progress", "dry_run"}:
                processed_count += 1
    finally:
        if TEMP_DIR.exists():
            shutil.rmtree(TEMP_DIR, ignore_errors=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
