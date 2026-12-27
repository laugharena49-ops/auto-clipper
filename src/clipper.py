"""Downloads viral segments, crops to 9:16 vertical, and burns in auto-captions."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _run_cmd(cmd: list[str], desc: str, timeout_sec: int = 300) -> None:
    """Run a subprocess command with a timeout and raise a clear error on failure."""
    logger.debug("Running (%s): %s", desc, " ".join(cmd))
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout_sec)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{desc} timed out after {timeout_sec}s") from exc
    if result.returncode != 0:
        raise RuntimeError(f"{desc} failed (exit {result.returncode}): {result.stderr[-800:]}")


def _build_yt_dlp_cmd(
    video_url: str,
    section: str,
    out_path: Path,
    use_cookies: bool,
) -> list[str]:
    cmd = [
        "yt-dlp",
        "--no-playlist",
        "--remote-components",
        "ejs:github",
        "--extractor-args",
        "youtube:player_client=mweb,tv,web_safari,android_vr",
        "--extractor-args",
        "youtubepot-bgutilhttp:base_url=http://127.0.0.1:4416",
        "--download-sections",
        section,
        "--force-keyframes-at-cuts",
        "-f",
        "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*+ba/b",
        "--merge-output-format",
        "mp4",
    ]
    if use_cookies:
        cookies_file = os.environ.get("YT_COOKIES_FILE", "").strip()
        if cookies_file and Path(cookies_file).exists():
            cmd.extend(["--cookies", cookies_file])
    cmd.extend(["-o", str(out_path), video_url])
    return cmd


def _download_with_pytubefix(video_url: str, start_sec: float, end_sec: float, out_path: Path) -> bool:
    """Fallback downloader using pytubefix + ffmpeg trim when yt-dlp fails."""
    from pytubefix import YouTube

    yt = YouTube(video_url)
    stream = yt.streams.filter(progressive=True, file_extension="mp4").order_by("resolution").desc().first()
    if not stream:
        stream = yt.streams.filter(file_extension="mp4").order_by("resolution").desc().first()
    if not stream:
        return False

    full_tmp = out_path.with_name(f"{out_path.stem}_full.mp4")
    try:
        stream.download(output_path=str(out_path.parent), filename=full_tmp.name)
        duration = max(1.0, end_sec - start_sec)
        _run_cmd(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{start_sec:.2f}",
                "-i",
                str(full_tmp),
                "-t",
                f"{duration:.2f}",
                "-c",
                "copy",
                str(out_path),
            ],
            "ffmpeg pytubefix segment trim",
        )
        return out_path.exists() and out_path.stat().st_size > 10_000
    finally:
        if full_tmp.exists():
            full_tmp.unlink(missing_ok=True)


def download_segment(video_url: str, start_sec: float, end_sec: float, out_path: Path) -> Path:
    """Download only [start_sec, end_sec] using yt-dlp (with cookie-free PO-Token & pytubefix fallbacks)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    section = f"*{start_sec:.2f}-{end_sec:.2f}"
    has_cookies = bool(os.environ.get("YT_COOKIES_FILE", "").strip() and Path(os.environ["YT_COOKIES_FILE"].strip()).exists())

    last_err: Exception | None = None
    attempts = [True, False] if has_cookies else [False]
    for use_cookies in attempts:
        try:
            _run_cmd(_build_yt_dlp_cmd(video_url, section, out_path, use_cookies), "yt-dlp segment download")
            if out_path.exists() and out_path.stat().st_size > 10_000:
                return out_path
        except Exception as exc:
            last_err = exc
            logger.warning("yt-dlp download attempt (cookies=%s) failed: %s", use_cookies, exc)

    try:
        if _download_with_pytubefix(video_url, start_sec, end_sec, out_path):
            return out_path
    except Exception as exc:
        logger.warning("pytubefix fallback download failed: %s", exc)

    raise RuntimeError(f"All download methods failed for {video_url}: {last_err}")


def detect_crop_x_center(video_path: Path) -> float:
    """Sample frames to find the median face X-center (normalized 0.0-1.0); fallback 0.5."""
    try:
        import cv2
    except Exception as exc:
        logger.warning("OpenCV unavailable, using center crop: %s", exc)
        return 0.5

    if not hasattr(cv2, "CascadeClassifier") or not hasattr(cv2, "data"):
        logger.warning("OpenCV CascadeClassifier unavailable, using center crop.")
        return 0.5

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return 0.5

    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    width = float(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    if total_frames <= 0 or width <= 0:
        cap.release()
        return 0.5

    cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    face_cascade = cv2.CascadeClassifier(cascade_path)

    sample_count = min(12, total_frames)
    step = max(1, total_frames // sample_count)
    x_centers: list[float] = []

    for idx in range(0, total_frames, step):
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok or frame is None:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(40, 40))
        if len(faces) > 0:
            # Pick the largest detected face
            fx, _, fw, _ = max(faces, key=lambda b: b[2] * b[3])
            x_centers.append((fx + fw / 2.0) / width)

    cap.release()
    if not x_centers:
        return 0.5

    x_centers.sort()
    return x_centers[len(x_centers) // 2]


def _format_ass_time(seconds: float) -> str:
    """Format seconds into ASS timestamp H:MM:SS.cc."""
    cs = max(0, int(round(seconds * 100)))
    h = cs // 360000
    cs %= 360000
    m = cs // 6000
    cs %= 6000
    s = cs // 100
    c = cs % 100
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def generate_ass_subtitles(
    video_path: Path,
    ass_path: Path,
    model_size: str = "base",
    language: str | None = None,
    font_name: str = "Arial",
    font_size: int = 16,
    max_words_per_line: int = 3,
    margin_v: int = 280,
) -> bool:
    """Transcribe clip audio with faster-whisper and write styled .ass subtitles."""
    from faster_whisper import WhisperModel

    wav_path = ass_path.with_suffix(".wav")
    _run_cmd(
        ["ffmpeg", "-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", str(wav_path)],
        "extract audio for whisper",
    )

    try:
        model = WhisperModel(model_size, device="cpu", compute_type="int8")
        segments, _ = model.transcribe(
            str(wav_path),
            language=language,
            word_timestamps=True,
            vad_filter=True,
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            initial_prompt="Hindi, Urdu, English gaming and podcast commentary.",
        )

        dialogue_lines: list[str] = []
        for seg in segments:
            words = list(seg.words or [])
            if not words:
                text = (seg.text or "").strip()
                if text:
                    dialogue_lines.append(
                        f"Dialogue: 0,{_format_ass_time(seg.start)},{_format_ass_time(seg.end)},Default,,0,0,0,,{text.upper()}"
                    )
                continue

            for i in range(0, len(words), max_words_per_line):
                chunk = [w for w in words[i : i + max_words_per_line] if w.word.strip()]
                if not chunk:
                    continue
                # Fast word-by-word active highlight (Hormozi-style, no box)
                for active_idx, active_word in enumerate(chunk):
                    w_start = _format_ass_time(active_word.start)
                    next_start = chunk[active_idx + 1].start if active_idx + 1 < len(chunk) else active_word.end
                    w_end = _format_ass_time(max(active_word.end, next_start))
                    parts: list[str] = []
                    for j, w in enumerate(chunk):
                        token = w.word.strip().upper()
                        if j == active_idx:
                            parts.append(r"{\c&H0000FFFF&\fscx108\fscy108}" + token + r"{\c&H00FFFFFF&\fscx100\fscy100}")
                        else:
                            parts.append(token)
                    line_text = " ".join(parts)
                    dialogue_lines.append(f"Dialogue: 0,{w_start},{w_end},Default,,0,0,0,,{line_text}")

        if not dialogue_lines:
            return False

        header = (
            "[Script Info]\n"
            "ScriptType: v4.00+\n"
            "PlayResX: 1080\n"
            "PlayResY: 1920\n\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Default,{font_name},{font_size * 4},&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,"
            f"-1,0,0,0,100,100,0,0,1,6,3,2,60,60,{margin_v},1\n\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )
        ass_path.write_text(header + "\n".join(dialogue_lines) + "\n", encoding="utf-8")
        return True
    finally:
        if wav_path.exists():
            wav_path.unlink(missing_ok=True)


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape path for FFmpeg libass filter (handles Windows drive colons and backslashes)."""
    s = path.resolve().as_posix()
    return s.replace(":", r"\:")


def _facecam_crop_expr(corner: str) -> str:
    """Return FFmpeg crop filter for the streamer's facecam corner."""
    positions = {
        "bottom_left": "0:ih*0.70",
        "bottom_right": "iw*0.76:ih*0.70",
        "top_left": "0:0",
        "top_right": "iw*0.76:0",
    }
    pos = positions.get(corner, "0:ih*0.70")
    return f"crop=iw*0.24:ih*0.30:{pos}"


def detect_gaming_facecam_corner(video_path: Path) -> str | None:
    """Detect whether a facecam exists in bottom_left or bottom_right; return None if none found."""
    try:
        import cv2
    except Exception:
        return None

    if not hasattr(cv2, "CascadeClassifier") or not hasattr(cv2, "data"):
        return None

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None

    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    if total_frames <= 0 or h <= 0 or w <= 0:
        cap.release()
        return None

    face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    sample_count = min(8, total_frames)
    step = max(1, total_frames // sample_count)

    counts = {"bottom_left": 0, "bottom_right": 0}
    for idx in range(0, total_frames, step):
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok or frame is None:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        y0 = int(h * 0.65)
        bl_roi = gray[y0:h, 0 : int(w * 0.30)]
        br_roi = gray[y0:h, int(w * 0.70) : w]
        if len(face_cascade.detectMultiScale(bl_roi, 1.15, 4, minSize=(30, 30))) > 0:
            counts["bottom_left"] += 1
        if len(face_cascade.detectMultiScale(br_roi, 1.15, 4, minSize=(30, 30))) > 0:
            counts["bottom_right"] += 1

    cap.release()
    best_corner, hits = max(counts.items(), key=lambda kv: kv[1])
    return best_corner if hits >= 2 else None


def detect_fullscreen_face(video_path: Path) -> bool:
    """Return True if clip is a full-screen talking-head/intro (large central face)."""
    try:
        import cv2
    except Exception:
        return False

    if not hasattr(cv2, "CascadeClassifier") or not hasattr(cv2, "data"):
        return False

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return False

    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    if total_frames <= 0 or w <= 0:
        cap.release()
        return False

    face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    sample_count = min(8, total_frames)
    step = max(1, total_frames // sample_count)
    hits = 0

    for idx in range(0, total_frames, step):
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok or frame is None:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = face_cascade.detectMultiScale(gray, 1.15, 5, minSize=(int(w * 0.10), int(w * 0.10)))
        if len(faces) > 0:
            fx, _, fw, _ = max(faces, key=lambda b: b[2] * b[3])
            center_x = (fx + fw / 2.0) / w
            if 0.22 <= center_x <= 0.78:
                hits += 1

    cap.release()
    return hits >= 2


def render_vertical_short(
    raw_clip: Path,
    output_path: Path,
    clipper_cfg: dict[str, Any],
    captions_cfg: dict[str, Any],
    temp_dir: Path,
    category: str = "general",
) -> Path:
    """Crop raw clip to 9:16 (split top-gameplay/bottom-facecam for gaming), burn captions, and encode."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    target_w = int(clipper_cfg.get("target_width", 1080))
    target_h = int(clipper_cfg.get("target_height", 1920))

    use_gaming_split = category == "gaming" and clipper_cfg.get("gaming_layout", "split") == "split"
    detected_corner = detect_gaming_facecam_corner(raw_clip) if use_gaming_split else None
    is_fullscreen_talking = (
        category == "gaming" and not detected_corner and detect_fullscreen_face(raw_clip)
    )

    caption_margin_v = 650 if (use_gaming_split and detected_corner) else 280
    ass_path = temp_dir / f"{output_path.stem}.ass"
    has_subs = False
    if captions_cfg.get("enabled", True):
        try:
            has_subs = generate_ass_subtitles(
                video_path=raw_clip,
                ass_path=ass_path,
                model_size=str(captions_cfg.get("model_size", "base")),
                language=captions_cfg.get("language"),
                font_name=str(captions_cfg.get("font_name", "Arial")),
                font_size=int(captions_cfg.get("font_size", 16)),
                max_words_per_line=int(captions_cfg.get("max_words_per_line", 3)),
                margin_v=caption_margin_v,
            )
        except Exception as exc:
            logger.warning("Caption generation failed, continuing without captions: %s", exc)

    if use_gaming_split and detected_corner:
        top_h = int(target_h * 0.64)  # 1228 px gameplay
        bot_h = target_h - top_h       # 692 px facecam
        cam_crop = _facecam_crop_expr(detected_corner)
        logger.info("Using split gaming layout with detected facecam at %s", detected_corner)

        filter_steps = [
            "[0:v]split=2[vtop][vbot]",
            f"[vtop]crop='ih*{target_w}/{top_h}':ih:'(iw-ih*{target_w}/{top_h})/2':0,scale={target_w}:{top_h}:flags=lanczos[top]",
            f"[vbot]{cam_crop},scale={target_w}:{bot_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={target_w}:{bot_h}[bot]",
            "[top][bot]vstack=inputs=2[stacked]",
        ]
        if has_subs and ass_path.exists():
            filter_steps.append(f"[stacked]ass='{_escape_ffmpeg_filter_path(ass_path)}'[vout]")
        else:
            filter_steps.append("[stacked]null[vout]")

        vf_args = ["-filter_complex", ";".join(filter_steps), "-map", "[vout]", "-map", "0:a?"]
    elif category == "gaming" and not is_fullscreen_talking:
        # No corner facecam detected (e.g. full-screen intro or sponsor overlay) -> crisp 16:9 + blurred 9:16 background
        logger.info("No corner facecam detected; using 16:9 + blurred background gaming layout.")
        # Blur at 1/4 resolution then upscale -> identical look, ~10x faster on CPU
        filter_steps = [
            "[0:v]split=2[vbg][vfg]",
            "[vbg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=8:2,scale="
            f"{target_w}:{target_h}:flags=bilinear[bg]",
            f"[vfg]scale={target_w}:-2:flags=lanczos[fg]",
            "[bg][fg]overlay=(W-w)/2:(H-h)/2[comp]",
        ]
        if has_subs and ass_path.exists():
            filter_steps.append(f"[comp]ass='{_escape_ffmpeg_filter_path(ass_path)}'[vout]")
        else:
            filter_steps.append("[comp]null[vout]")

        vf_args = ["-filter_complex", ";".join(filter_steps), "-map", "[vout]", "-map", "0:a?"]
    else:
        x_center = 0.5
        if clipper_cfg.get("face_tracking", True):
            try:
                x_center = detect_crop_x_center(raw_clip)
                logger.info("Face-tracking crop X-center: %.2f", x_center)
            except Exception as exc:
                logger.warning("Face-tracking failed, falling back to center crop: %s", exc)

        crop_w_expr = "ih*9/16"
        crop_x_expr = f"'max(0,min(iw-{crop_w_expr},iw*{x_center:.4f}-({crop_w_expr})/2))'"
        vf_chain = [
            f"crop={crop_w_expr}:ih:{crop_x_expr}:0",
            f"scale={target_w}:{target_h}:flags=lanczos",
        ]
        if has_subs and ass_path.exists():
            vf_chain.append(f"ass='{_escape_ffmpeg_filter_path(ass_path)}'")
        vf_args = ["-vf", ",".join(vf_chain)]

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(raw_clip),
        *vf_args,
        "-r",
        "30",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    _run_cmd(cmd, "ffmpeg vertical render")
    if not output_path.exists() or output_path.stat().st_size < 10_000:
        raise RuntimeError(f"FFmpeg produced an empty or corrupt output file: {output_path}")
    return output_path
