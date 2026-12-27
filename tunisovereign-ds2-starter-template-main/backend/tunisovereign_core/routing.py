"""WebSocket URL routing for Baladiya-Trust Channels."""

from django.urls import path

from .consumers import BaladiyaStreamConsumer

websocket_urlpatterns = [
    path("ws/baladiya/stream/", BaladiyaStreamConsumer.as_asgi()),
]
