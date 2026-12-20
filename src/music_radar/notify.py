"""Optional notifications: ntfy.sh topic and/or a Slack/Discord-style webhook. Silent when neither is set."""

from __future__ import annotations

import logging
import os

import requests

logger = logging.getLogger(__name__)


def notify(title: str, body: str) -> bool:
    """Send to NTFY_TOPIC (https://ntfy.sh/<topic> or a full URL) and/or NOTIFY_WEBHOOK_URL. Returns True if any sent."""
    sent = False
    topic = os.getenv("NTFY_TOPIC", "").strip()
    if topic:
        url = topic if topic.startswith("http") else f"https://ntfy.sh/{topic}"
        try:
            requests.post(url, data=body[:4000].encode("utf-8"), headers={"Title": title[:200], "Markdown": "yes"}, timeout=10).raise_for_status()
            sent = True
        except requests.RequestException as exc:
            logger.warning("ntfy notification failed: %s", exc)
    hook = os.getenv("NOTIFY_WEBHOOK_URL", "").strip()
    if hook:
        text = f"**{title}**\n{body}"[:1900]
        try:
            # "content" is Discord's field, "text" is Slack's; each ignores the other.
            requests.post(hook, json={"content": text, "text": text}, timeout=10).raise_for_status()
            sent = True
        except requests.RequestException as exc:
            logger.warning("Webhook notification failed: %s", exc)
    return sent
