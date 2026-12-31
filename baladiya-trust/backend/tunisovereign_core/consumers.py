"""Django Channels WebSocket consumer for real-time Baladiya-Trust telemetry & commitment events."""

import logging
from urllib.parse import parse_qs

from asgiref.sync import sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from .models import StakeholderUser
from .realtime import BALADIYA_STREAM_GROUP

LOGGER = logging.getLogger("baladiya.ws")


@sync_to_async(thread_sensitive=True)
def _authenticate_ws_token(raw_token: str):
    if not raw_token:
        return None
    try:
        auth = JWTAuthentication()
        validated = auth.get_validated_token(raw_token)
        user = auth.get_user(validated)
        if user.role in StakeholderUser.Role.values:
            user._ws_municipality_code = (
                user.municipality.code
                if user.municipality_id and getattr(user, "municipality", None)
                else None
            )
            return user
    except (InvalidToken, TokenError, AuthenticationFailed) as exc:
        LOGGER.info("Rejected WebSocket token: %s", exc)
        return None
    except Exception:
        LOGGER.exception("Unexpected error while validating WebSocket token")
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
        self.municipality_code = getattr(user, "_ws_municipality_code", None)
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

    def _can_receive(self, payload: dict) -> bool:
        if self.user.role == StakeholderUser.Role.NATIONAL_ADMIN:
            return True
        # Citizen-owned execution events are only delivered to their owner,
        # matching policies.visible_executions().
        payload_owner = payload.get("requested_by_id")
        if self.user.role == StakeholderUser.Role.COOP_MEMBER and payload_owner is not None:
            if int(payload_owner) != int(self.user.pk):
                return False
        event_muni = payload.get("municipality_code")
        if event_muni and self.municipality_code:
            return str(event_muni).lower() == str(self.municipality_code).lower()
        event_muni_id = payload.get("municipality_id")
        if event_muni_id is not None:
            return int(event_muni_id) == int(self.user.municipality_id or 0)
        # Events without municipality metadata are not broadcast to scoped users.
        return False

    async def baladiya_event(self, event):
        payload = event.get("payload", {})
        if not self._can_receive(payload):
            return
        await self.send_json({
            "event_type": event.get("event_type"),
            "payload": payload,
        })
