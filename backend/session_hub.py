"""In-memory asyncio pub/sub hub connecting live calls to browser monitors & 1930 Operator Desk."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

from fastapi import WebSocket


class SessionEventHub:
    def __init__(self) -> None:
        self._monitors: dict[str, set[WebSocket]] = defaultdict(set)
        self._global_monitors: set[WebSocket] = set()
        self._operator_clients: set[WebSocket] = set()
        self.latest_telephony_session_id: str | None = None
        self.active_sessions: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    async def register_monitor(self, session_id: str, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            if session_id == "latest":
                self._global_monitors.add(ws)
            else:
                self._monitors[session_id].add(ws)

    async def unregister_monitor(self, session_id: str, ws: WebSocket) -> None:
        async with self._lock:
            if session_id == "latest":
                self._global_monitors.discard(ws)
            else:
                self._monitors[session_id].discard(ws)

    async def register_operator(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._operator_clients.add(ws)

    async def unregister_operator(self, ws: WebSocket) -> None:
        async with self._lock:
            self._operator_clients.discard(ws)

    async def broadcast_session(self, session_id: str, event: dict[str, Any]) -> None:
        payload = {"session_id": session_id, **event}
        async with self._lock:
            targets = list(self._monitors.get(session_id, set())) + list(self._global_monitors)
        dead: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._monitors[session_id].discard(ws)
                    self._global_monitors.discard(ws)

    async def broadcast_operator(self, event: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._operator_clients)
        dead: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(event)
            except Exception:
                dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._operator_clients.discard(ws)


hub = SessionEventHub()
