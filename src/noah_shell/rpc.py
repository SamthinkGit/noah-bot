"""Conexión con el servidor de Noah Shell (WebSocket + JSON)."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import platform
from typing import Any, Awaitable, Callable

import aiohttp

CLIENT_NAME = f"noah-shell/1 ({platform.system()})"
REQUEST_TIMEOUT = 45.0


class RpcError(Exception):
    """El servidor respondió con un error."""


class AuthError(Exception):
    """Token no válido, caducado o shell cerrada."""


class Disconnected(Exception):
    """Se perdió la conexión."""


def ws_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if "://" not in url:
        url = "https://" + url
    if url.startswith("https://"):
        url = "wss://" + url[len("https://") :]
    elif url.startswith("http://"):
        url = "ws://" + url[len("http://") :]
    return url if url.endswith("/ws") else url + "/ws"


class ShellClient:
    def __init__(self, url: str, token: str) -> None:
        self.url = ws_url(url)
        self.token = token
        self.on_event: Callable[[str, dict[str, Any]], Awaitable[None] | None] | None = None
        self.on_disconnect: Callable[[], Awaitable[None] | None] | None = None
        self.auth: dict[str, Any] = {}
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def connect(self) -> dict[str, Any]:
        await self.close()
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=20))
        try:
            self._ws = await self._session.ws_connect(self.url, heartbeat=25, max_msg_size=32 << 20)
        except aiohttp.WSServerHandshakeError as error:
            await self.close()
            raise Disconnected(f"el servidor respondió {error.status}") from error
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as error:
            await self.close()
            raise Disconnected(str(error) or error.__class__.__name__) from error

        await self._ws.send_str(json.dumps({"op": "auth", "token": self.token, "client": CLIENT_NAME}))
        try:
            reply = await self._ws.receive(timeout=20)
        except asyncio.TimeoutError as error:
            await self.close()
            raise Disconnected("el servidor no contestó") from error
        if reply.type != aiohttp.WSMsgType.TEXT:
            code = self._ws.close_code
            await self.close()
            if code == 4401:
                raise AuthError("Token no válido o caducado.")
            raise Disconnected("conexión cerrada al autenticar")
        payload = json.loads(reply.data)
        if not payload.get("ok"):
            await self.close()
            raise AuthError(payload.get("error") or "Token no válido.")
        self.auth = payload
        self._reader = asyncio.create_task(self._read())
        return payload

    async def _read(self) -> None:
        assert self._ws is not None
        ws = self._ws
        try:
            async for message in ws:
                if message.type != aiohttp.WSMsgType.TEXT:
                    continue
                with contextlib.suppress(ValueError):
                    payload = json.loads(message.data)
                    if "id" in payload and payload.get("id") in self._pending:
                        future = self._pending.pop(payload["id"])
                        if not future.done():
                            if payload.get("ok"):
                                future.set_result(payload.get("data"))
                            else:
                                future.set_exception(RpcError(payload.get("error") or "error"))
                    elif "event" in payload and self.on_event is not None:
                        result = self.on_event(payload["event"], payload.get("data") or {})
                        if asyncio.iscoroutine(result):
                            asyncio.create_task(result)
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(Disconnected("conexión perdida"))
            self._pending.clear()
            if self._ws is ws and self.on_disconnect is not None:
                result = self.on_disconnect()
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)

    async def request(self, op: str, timeout: float = REQUEST_TIMEOUT, **params: Any) -> Any:
        if not self.connected:
            raise Disconnected("sin conexión")
        assert self._ws is not None
        request_id = next(self._ids)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._ws.send_str(json.dumps({"id": request_id, "op": op, **params}))
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError as error:
            raise RpcError("el servidor tardó demasiado") from error
        except (ConnectionResetError, aiohttp.ClientError) as error:
            raise Disconnected(str(error)) from error
        finally:
            self._pending.pop(request_id, None)

    async def close(self) -> None:
        ws, self._ws = self._ws, None
        if self._reader is not None and self._reader is not asyncio.current_task():
            self._reader.cancel()
        self._reader = None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()
        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.close()
        self._session = None
