"""Shared Django Channels broadcast and outbound n8n webhook dispatcher."""

import logging
import os

from asgiref.sync import async_to_sync
import requests

LOGGER = logging.getLogger("baladiya.realtime")
BALADIYA_STREAM_GROUP = "baladiya_live"


def broadcast_live_event(event_type: str, payload: dict) -> None:
    """Broadcast a JSON event to all connected WebSocket/SSE clients via Channels Redis."""
    try:
        from channels.layers import get_channel_layer

        channel_layer = get_channel_layer()
        if channel_layer is None:
            return
        async_to_sync(channel_layer.group_send)(
            BALADIYA_STREAM_GROUP,
            {
                "type": "baladiya.event",
                "event_type": event_type,
                "payload": payload,
            },
        )
    except Exception as exc:
        LOGGER.warning("Channels broadcast failed for %s: %s", event_type, exc, exc_info=True)


def notify_n8n_boundary(event_type: str, payload: dict) -> bool:
    """Emit an asynchronous-safe outbound webhook to the self-hosted n8n boundary."""
    webhook_url = os.getenv("N8N_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return False
    try:
        response = requests.post(
            webhook_url,
            json={"event_type": event_type, **payload},
            timeout=2.0,
        )
        if not 200 <= response.status_code < 300:
            LOGGER.warning(
                "n8n webhook dispatch for %s returned HTTP %s",
                event_type,
                response.status_code,
            )
            return False
        return True
    except requests.RequestException as exc:
        LOGGER.warning("n8n webhook dispatch failed for %s: %s", event_type, exc)
        return False
