"""Sends free push notifications via ntfy.sh (zero API key or account needed)."""

from __future__ import annotations

import logging
import os

import requests

logger = logging.getLogger(__name__)


def send_ntfy(
    topic: str,
    title: str,
    message: str,
    priority: str = "default",
    tags: str = "clapper",
) -> bool:
    """Send a push notification to an ntfy.sh topic."""
    clean_topic = (os.environ.get("NTFY_TOPIC", "").strip() or topic or "").strip()
    if not clean_topic:
        return False

    url = f"https://ntfy.sh/{clean_topic}"
    headers = {
        "Title": title[:120],
        "Priority": priority,
        "Tags": tags,
    }
    try:
        resp = requests.post(url, data=message.encode("utf-8"), headers=headers, timeout=10)
        resp.raise_for_status()
        logger.info("Sent ntfy notification to topic '%s': %s", clean_topic, title)
        return True
    except requests.RequestException as exc:
        logger.warning("Failed to send ntfy notification: %s", exc)
        return False
