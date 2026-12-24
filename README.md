# Auto-Clipper ($0 Budget GitHub Actions Pipeline)

Automated YouTube Shorts / Reels clipper built to run for **$0** on GitHub Actions.

## Features
- **Zero-Cost Monitoring:** Tracks YouTube channels via public RSS feeds (`src/monitor.py`) — no API quota used.
- **Viral Moment Detection:** Uses YouTube's **"Most Replayed" heatmap** (`src/detector.py`) to find top viral peaks (with chapter/midpoint fallback).
- **Bandwidth-Smart Download:** Downloads only the 45-second viral segment via `yt-dlp --download-sections`.
- **9:16 Face-Tracking + Auto-Captions:** Crops around the speaker's face (`OpenCV`) and burns in Hormozi-style captions using local `faster-whisper` (`src/clipper.py`).
- **Auto-Upload (Optional):** Uploads to YouTube via Data API v3 (`src/uploader.py`), or saves rendered `.mp4` files as downloadable GitHub Actions Artifacts.

## Setup (5 Minutes)

1. **Create a Public GitHub Repository** (public repos get unlimited free GitHub Actions minutes) and push this folder.
2. **Add Target Channels:** Edit [`config.yaml`](config.yaml) and add the `channel_id`s (starts with `UC...`) of India/Pakistan podcasts, gaming, or creators who allow clipping.
3. **Test Without YouTube API First:**
   - Go to **GitHub -> Actions -> Auto Clipper ($0 Pipeline) -> Run workflow**.
   - Optionally paste any YouTube `video_url` to test.
   - Download your rendered 9:16 `.mp4` Shorts from the workflow run's **Artifacts** section.
4. **Enable YouTube Auto-Upload (Optional):**
   - Enable **YouTube Data API v3** in Google Cloud Console and create **OAuth Desktop** credentials (`client_secret.json`).
   - Run `python scripts/get_yt_token.py` locally to get your `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, and `YT_REFRESH_TOKEN`.
   - Add those 3 as **Repository Secrets** in GitHub (**Settings -> Secrets and variables -> Actions**).
   - Set `upload.enabled: true` in `config.yaml`.

> **Note on YouTube API:** Unverified Google Cloud OAuth apps upload videos as **Private** by default. You can publish them from YouTube Studio or apply for Google's API audit.
