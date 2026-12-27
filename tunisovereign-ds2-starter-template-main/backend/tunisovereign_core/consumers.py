"""Django Channels WebSocket consumer for real-time Baladiya-Trust telemetry & ZK events."""

from urllib.parse import parse_qs

from asgiref.sync import sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from rest_framework_simplejwt.authentication import JWTAuthentication

from .models import StakeholderUser
from .realtime import BALADIYA_STREAM_GROUP


@sync_to_async(thread_sensitive=True)
def _authenticate_ws_token(raw_token: str):
    if not raw_token:
        return None
    try:
        auth = JWTAuthentication()
        validated = auth.get_validated_token(raw_token)
        user = auth.get_user(validated)
        if user.role in StakeholderUser.Role.values:
            return user
    except Exception:
        return None
    return None


class BaladiyaStreamConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        query_params = parse_qs(self.scope.get("query_string", b"").decode("utf-8"))
        token = (query_params.get("token") or [""])[0]
        if not token:
            headers = dict(self.scope.get("headers", []))
            auth_header = headers.get(b"authorization", b"").decode("utf-8")
            if auth_header.lower().startswith("bearer "):
                token = auth_header.split(" ", 1)[1].strip()

        user = await _authenticate_ws_token(token)
        if user is None:
            await self.close(code=4401)
            return

        self.user = user
        await self.channel_layer.group_add(BALADIYA_STREAM_GROUP, self.channel_name)
        await self.accept()
        await self.send_json({
            "event_type": "connection_ack",
            "payload": {
                "username": user.username,
                "role": user.role,
                "municipality_id": user.municipality_id,
            },
        })

    async def disconnect(self, close_code):
        if hasattr(self, "user"):
            await self.channel_layer.group_discard(BALADIYA_STREAM_GROUP, self.channel_name)

    async def receive_json(self, content, **kwargs):
        if content.get("action") == "ping":
            await self.send_json({"event_type": "pong", "payload": {}})

    async def baladiya_event(self, event):
        await self.send_json({
            "event_type": event.get("event_type"),
            "payload": event.get("payload", {}),
        })
