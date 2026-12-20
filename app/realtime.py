from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

from fastapi import WebSocket

_SEND_BATCH = 64


class Hub:
    def __init__(self) -> None:
        self._rooms: dict[str, set[WebSocket]] = defaultdict(set)
        self._owners: dict[int, str] = {}
        self._lock = asyncio.Lock()

    async def connect_room(self, room: str, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._rooms[room].add(ws)
            self._owners[id(ws)] = room

    async def disconnect_room(self, ws: WebSocket) -> None:
        async with self._lock:
            self._drop_locked(ws)

    async def connect(self, user_id: str, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._rooms[user_id].add(ws)
            self._rooms["*"].add(ws)
            self._owners[id(ws)] = user_id

    async def disconnect(self, user_id: str, ws: WebSocket) -> None:
        async with self._lock:
            self._drop_locked(ws, user_id)

    def _drop_locked(self, ws: WebSocket, user_id: str | None = None) -> None:
        uid = user_id or self._owners.pop(id(ws), None)
        self._owners.pop(id(ws), None)
        if uid:
            room = self._rooms.get(uid)
            if room:
                room.discard(ws)
                if not room:
                    self._rooms.pop(uid, None)
        star = self._rooms.get("*")
        if star:
            star.discard(ws)

    async def send_user(self, user_id: str, payload: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._rooms.get(user_id, ()))
        await self._send_many(targets, payload)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._rooms.get("*", ()))
        await self._send_many(targets, payload)

    async def _send_many(self, sockets: list[WebSocket], payload: dict[str, Any]) -> None:
        if not sockets:
            return
        dead: list[WebSocket] = []
        for i in range(0, len(sockets), _SEND_BATCH):
            chunk = sockets[i : i + _SEND_BATCH]
            results = await asyncio.gather(
                *(self._safe_send(ws, payload) for ws in chunk),
                return_exceptions=True,
            )
            for ws, result in zip(chunk, results):
                if result is not True:
                    dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._drop_locked(ws)

    @staticmethod
    async def _safe_send(ws: WebSocket, payload: dict[str, Any]) -> bool:
        try:
            await ws.send_json(payload)
            return True
        except Exception:
            return False


hub = Hub()
