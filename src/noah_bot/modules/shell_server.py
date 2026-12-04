"""Servidor de Noah Shell: WebSocket de solo lectura para el cliente de terminal.

Protocolo (JSON por WebSocket en `/ws`):

- El primer mensaje del cliente es `{"op": "auth", "token": "..."}`. Si el token
  no vale se cierra con el código 4401.
- Peticiones: `{"id": 1, "op": "history", ...}` → `{"id": 1, "ok": true, "data": ...}`
  o `{"id": 1, "ok": false, "error": "..."}`.
- Eventos en directo: `{"event": "message_create", "data": {...}}`.

Nada de lo que expone escribe en Discord.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import secrets
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import discord
from aiohttp import WSMsgType, web
from discord.ext import commands

from noah_bot.modules.shell_activity import ShellActivityStore
from noah_bot.modules.shell_serialize import (
    channel_dict,
    channels_tree,
    color_hex,
    iso,
    member_dict,
    message_dict,
    user_dict,
)
from noah_bot.modules.shell_tunnel import Tunnel, TunnelInfo

log = logging.getLogger(__name__)

PROTOCOL = 1
DEFAULT_PORT = int(os.getenv("NOAH_SHELL_PORT", "8765"))
DEFAULT_HOURS = 24
MAX_HOURS = 24 * 7
AUTH_TIMEOUT = 10.0
TUNNEL_CHECK = 30.0
HISTORY_MAX = 100
SEARCH_PAGE = 25
SCAN_PER_CHANNEL = 200
COUNTS_TTL = 60.0
SEARCH_HAS = {"image", "link", "file", "embed", "video", "sound", "sticker", "poll", "snapshot"}


class ShellError(Exception):
    """Error que se le enseña tal cual al cliente."""


@dataclass(slots=True, eq=False)
class ShellSession:
    ws: web.WebSocketResponse
    remote: str
    client: str
    connected_at: float = field(default_factory=time.time)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, payload: dict[str, Any]) -> None:
        if self.ws.closed:
            return
        async with self.send_lock:
            with contextlib.suppress(ConnectionResetError, RuntimeError):
                await self.ws.send_str(json.dumps(payload, ensure_ascii=False, default=str))


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def _ts(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


class ShellServer:
    def __init__(self, bot: commands.Bot, activity: ShellActivityStore, voice_manager: Any) -> None:
        self.bot = bot
        self.activity = activity
        self.voice_manager = voice_manager
        self.token: str | None = None
        self.expires_at: float = 0.0
        self.started_at: float = 0.0
        self.port: int = DEFAULT_PORT
        self.sessions: set[ShellSession] = set()
        self.tunnel = Tunnel()
        self.on_connect: Callable[[ShellSession], Awaitable[None]] | None = None
        self.on_new_url: Callable[[TunnelInfo], Awaitable[None]] | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._expiry_task: asyncio.Task | None = None
        self._counts: dict[int, tuple[float, int | None, int | None]] = {}
        self._ops: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "ping": self.op_ping,
            "guilds": self.op_guilds,
            "guild": self.op_guild,
            "channels": self.op_channels,
            "history": self.op_history,
            "message": self.op_message,
            "search": self.op_search,
            "members": self.op_members,
            "voice": self.op_voice,
        }

    # -- ciclo de vida --------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._runner is not None

    @property
    def url(self) -> str | None:
        return self.tunnel.info.url if self.tunnel.info else None

    @property
    def tunnel_info(self) -> TunnelInfo | None:
        return self.tunnel.info

    async def start(self, hours: float = DEFAULT_HOURS) -> TunnelInfo:
        if self.running:
            raise ShellError("La shell ya está abierta.")
        hours = max(0.25, min(float(hours), MAX_HOURS))
        app = web.Application()
        app.router.add_get("/", self._index)
        app.router.add_get("/ws", self._websocket)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        try:
            await self._bind(Tunnel.bind_host())
            info = await self.tunnel.start(self.port)
            if info.bind_host != Tunnel.bind_host():
                await self._bind(info.bind_host)
        except Exception:
            await self.stop()
            raise
        self.token = secrets.token_urlsafe(24)
        self.started_at = time.time()
        self.expires_at = self.started_at + hours * 3600
        self._expiry_task = asyncio.create_task(self._expire())
        return info

    async def _bind(self, host: str) -> None:
        assert self._runner is not None
        if self._site is not None:
            await self._site.stop()
            self._site = None
        last_error: OSError | None = None
        for port in range(DEFAULT_PORT, DEFAULT_PORT + 10):
            site = web.TCPSite(self._runner, host, port)
            try:
                await site.start()
            except OSError as error:
                last_error = error
                continue
            self._site = site
            self.port = port
            return
        raise ShellError(f"No hay ningún puerto libre desde el {DEFAULT_PORT}: {last_error}")

    async def _expire(self) -> None:
        """Cierra al caducar y, mientras tanto, reabre el túnel si se cae."""
        with contextlib.suppress(asyncio.CancelledError):
            while time.time() < self.expires_at:
                await asyncio.sleep(min(TUNNEL_CHECK, max(0.0, self.expires_at - time.time())))
                if time.time() < self.expires_at and not self.tunnel.alive:
                    await self._restart_tunnel()
            await self.stop("La sesión de Noah Shell ha caducado.")

    async def _restart_tunnel(self) -> None:
        log.warning("noah shell: el túnel se ha caído, reabriendo")
        await self.tunnel.stop()
        try:
            info = await self.tunnel.start(self.port)
        except Exception:  # noqa: BLE001
            log.exception("noah shell: no se pudo reabrir el túnel")
            return
        if self.on_new_url is not None:
            with contextlib.suppress(Exception):
                await self.on_new_url(info)

    async def stop(self, reason: str = "Noah Shell se ha cerrado.") -> None:
        task, self._expiry_task = self._expiry_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        self.token = None
        for session in list(self.sessions):
            await session.send({"event": "closing", "data": {"reason": reason}})
            with contextlib.suppress(Exception):
                await session.ws.close(code=4000, message=b"stopped")
        self.sessions.clear()
        await self.tunnel.stop()
        if self._runner is not None:
            with contextlib.suppress(Exception):
                await self._runner.cleanup()
        self._runner = None
        self._site = None

    # -- HTTP / WebSocket -----------------------------------------------------------

    async def _index(self, request: web.Request) -> web.Response:
        _ = request
        return web.Response(text="Noah Shell. Conéctate con el cliente: uv run noah-shell <url> --token <token>\n")

    @staticmethod
    def _remote(request: web.Request) -> str:
        for header in ("CF-Connecting-IP", "X-Forwarded-For", "X-Real-IP"):
            value = request.headers.get(header)
            if value:
                return value.split(",")[0].strip()
        return request.remote or "?"

    async def _websocket(self, request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=1 << 20)
        await ws.prepare(request)
        try:
            first = await ws.receive(timeout=AUTH_TIMEOUT)
        except asyncio.TimeoutError:
            await ws.close(code=4401, message=b"auth timeout")
            return ws
        payload: dict[str, Any] = {}
        if first.type == WSMsgType.TEXT:
            with contextlib.suppress(ValueError):
                payload = json.loads(first.data)
        token = str(payload.get("token") or "") if isinstance(payload, dict) else ""
        if (
            not self.token
            or payload.get("op") != "auth"
            or not hmac.compare_digest(token.encode(), self.token.encode())
            or time.time() > self.expires_at
        ):
            await asyncio.sleep(1.0)
            await ws.send_str(json.dumps({"op": "auth", "ok": False, "error": "Token no válido o caducado."}))
            await ws.close(code=4401, message=b"unauthorized")
            return ws

        session = ShellSession(ws=ws, remote=self._remote(request), client=str(payload.get("client") or "?")[:60])
        self.sessions.add(session)
        me = self.bot.user
        await session.send(
            {
                "op": "auth",
                "ok": True,
                "protocol": PROTOCOL,
                "bot": user_dict(me) if me else None,
                "expires_at": self.expires_at,
                "server_time": time.time(),
            }
        )
        if self.on_connect is not None:
            asyncio.create_task(self.on_connect(session))

        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                try:
                    request_data = json.loads(message.data)
                except ValueError:
                    continue
                if isinstance(request_data, dict):
                    asyncio.create_task(self._handle(session, request_data))
        finally:
            self.sessions.discard(session)
        return ws

    async def _handle(self, session: ShellSession, request: dict[str, Any]) -> None:
        request_id = request.get("id")
        handler = self._ops.get(str(request.get("op")))
        if handler is None:
            await session.send({"id": request_id, "ok": False, "error": "Operación desconocida."})
            return
        try:
            data = await handler(request)
        except ShellError as error:
            await session.send({"id": request_id, "ok": False, "error": str(error)})
        except discord.Forbidden:
            await session.send({"id": request_id, "ok": False, "error": "Noah no tiene permiso para eso."})
        except discord.HTTPException as error:
            await session.send({"id": request_id, "ok": False, "error": f"Discord: {error.text or error.status}"})
        except Exception as error:  # noqa: BLE001
            log.exception("noah shell: fallo en %s", request.get("op"))
            await session.send({"id": request_id, "ok": False, "error": f"Error interno: {error}"})
        else:
            await session.send({"id": request_id, "ok": True, "data": data})

    async def broadcast(self, event: str, data: dict[str, Any]) -> None:
        if not self.sessions:
            return
        payload = {"event": event, "data": data}
        await asyncio.gather(*(session.send(payload) for session in list(self.sessions)), return_exceptions=True)

    # -- helpers --------------------------------------------------------------------

    def _guild(self, request: dict[str, Any]) -> discord.Guild:
        try:
            guild = self.bot.get_guild(int(request.get("guild_id")))
        except (TypeError, ValueError):
            guild = None
        if guild is None:
            raise ShellError("Servidor no encontrado.")
        return guild

    def _channel(self, request: dict[str, Any], key: str = "channel_id") -> Any:
        try:
            channel = self.bot.get_channel(int(request.get(key)))
        except (TypeError, ValueError):
            channel = None
        if channel is None:
            raise ShellError("Canal no encontrado.")
        if not hasattr(channel, "history"):
            raise ShellError("Ese canal no tiene mensajes.")
        return channel

    async def _presence(self, guild: discord.Guild) -> tuple[int | None, int | None]:
        cached = self._counts.get(guild.id)
        if cached and time.time() - cached[0] < COUNTS_TTL:
            return cached[1], cached[2]
        members = online = None
        with contextlib.suppress(discord.HTTPException):
            fetched = await self.bot.fetch_guild(guild.id, with_counts=True)
            members = fetched.approximate_member_count
            online = fetched.approximate_presence_count
        self._counts[guild.id] = (time.time(), members, online)
        return members, online

    async def _guild_summary(self, guild: discord.Guild) -> dict[str, Any]:
        members, online = await self._presence(guild)
        voice_now = sum(len(c.members) for c in guild.voice_channels + guild.stage_channels)
        return {
            "id": str(guild.id),
            "name": guild.name,
            "icon": str(guild.icon.url) if guild.icon else None,
            "description": guild.description,
            "member_count": guild.member_count or members,
            "online": online,
            "bots": sum(1 for m in guild.members if m.bot),
            "text_channels": len(guild.text_channels),
            "voice_channels": len(guild.voice_channels) + len(guild.stage_channels),
            "categories": len(guild.categories),
            "roles": max(0, len(guild.roles) - 1),
            "emojis": len(guild.emojis),
            "boost_level": guild.premium_tier,
            "boosts": guild.premium_subscription_count,
            "owner": guild.owner.display_name if guild.owner else None,
            "created_at": iso(guild.created_at),
            "in_voice": voice_now,
            "messages_24h": self.activity.hourly_messages(guild.id, 24),
            "messages_7d": self.activity.daily_messages(guild.id, 7),
        }

    # -- operaciones -----------------------------------------------------------------

    async def op_ping(self, request: dict[str, Any]) -> Any:
        _ = request
        latency = self.bot.latency
        return {"server_time": time.time(), "discord_ms": round(latency * 1000) if latency == latency else None}

    async def op_guilds(self, request: dict[str, Any]) -> Any:
        _ = request
        guilds = sorted(self.bot.guilds, key=lambda g: (-(g.member_count or 0), g.name.casefold()))
        return await asyncio.gather(*(self._guild_summary(g) for g in guilds))

    async def op_guild(self, request: dict[str, Any]) -> Any:
        return await self._guild_summary(self._guild(request))

    async def op_channels(self, request: dict[str, Any]) -> Any:
        guild = self._guild(request)
        tree = channels_tree(guild)
        for category in tree:
            for channel in category["channels"]:
                if channel["kind"] in ("voice", "stage"):
                    channel["voice"] = self._voice_brief(int(channel["id"]))
        return tree

    async def op_history(self, request: dict[str, Any]) -> Any:
        channel = self._channel(request)
        limit = max(1, min(int(request.get("limit") or 50), HISTORY_MAX))
        kwargs: dict[str, Any] = {"limit": limit}
        for key in ("before", "after", "around"):
            value = request.get(key)
            if value:
                kwargs[key] = discord.Object(id=int(value))
        if "around" in kwargs:
            kwargs["limit"] = min(limit, 101)
        messages = [m async for m in channel.history(**kwargs)]
        messages.sort(key=lambda m: m.id)
        return {
            "channel": channel_dict(channel),
            "messages": [message_dict(m) for m in messages],
            "has_more": len(messages) >= kwargs["limit"],
        }

    async def op_message(self, request: dict[str, Any]) -> Any:
        channel = self._channel(request)
        message = await channel.fetch_message(int(request.get("message_id")))
        return message_dict(message)

    async def op_members(self, request: dict[str, Any]) -> Any:
        guild = self._guild(request)
        query = _fold(str(request.get("query") or "")).lstrip("@")
        limit = max(1, min(int(request.get("limit") or 20), 50))
        scored: list[tuple[int, str, discord.Member]] = []
        for member in guild.members:
            names = [_fold(member.display_name), _fold(member.name), _fold(member.global_name or "")]
            if not query:
                score = 3
            elif any(n == query for n in names):
                score = 0
            elif any(n.startswith(query) for n in names):
                score = 1
            elif any(query in n for n in names):
                score = 2
            else:
                continue
            scored.append((score + (1 if member.bot else 0), _fold(member.display_name), member))
        scored.sort(key=lambda item: (item[0], item[1]))
        return {"total": len(scored), "members": [member_dict(m) for _, _, m in scored[:limit]]}

    async def op_search(self, request: dict[str, Any]) -> Any:
        from noah_bot.modules.noah_ai_tools import discord_search

        guild = self._guild(request)
        offset = max(0, int(request.get("offset") or 0))
        newest_first = request.get("sort") != "asc"
        params: list[tuple[str, Any]] = [
            ("sort_by", "timestamp"),
            ("sort_order", "desc" if newest_first else "asc"),
            ("limit", SEARCH_PAGE),
            ("offset", offset),
            ("include_nsfw", "true"),
        ]
        content = str(request.get("content") or "").strip()
        if content:
            params.append(("content", content[:200]))
        for author in request.get("author_ids") or []:
            params.append(("author_id", str(int(author))))
        for mention in request.get("mentions") or []:
            params.append(("mentions", str(int(mention))))
        for channel_id in request.get("channel_ids") or []:
            params.append(("channel_id", str(int(channel_id))))
        has = [h for h in (request.get("has") or []) if h in SEARCH_HAS]
        for value in has:
            params.append(("has", value))
        if request.get("pinned") is not None:
            params.append(("pinned", "true" if request.get("pinned") else "false"))
        min_ts, max_ts = _ts(request.get("after_ts")), _ts(request.get("before_ts"))
        if min_ts is not None:
            params.append(("min_id", str(discord.utils.time_snowflake(datetime.fromtimestamp(min_ts, timezone.utc)))))
        if max_ts is not None:
            params.append(("max_id", str(discord.utils.time_snowflake(datetime.fromtimestamp(max_ts, timezone.utc)))))

        result = await discord_search(self.bot, guild.id, params)
        if result is not None:
            raws, total = result
            messages = []
            for raw in raws:
                channel = guild.get_channel_or_thread(int(raw.get("channel_id", 0)))
                if channel is None:
                    continue
                with contextlib.suppress(Exception):
                    messages.append(message_dict(discord.Message(state=self.bot._connection, channel=channel, data=raw)))
            return {"total": total, "messages": messages, "offset": offset, "indexed": True}

        return await self._scan_search(guild, request, content, has, min_ts, max_ts, newest_first, offset)

    async def _scan_search(
        self,
        guild: discord.Guild,
        request: dict[str, Any],
        content: str,
        has: list[str],
        min_ts: float | None,
        max_ts: float | None,
        newest_first: bool,
        offset: int,
    ) -> Any:
        """Respaldo si Discord no deja buscar: revisa el historial reciente de cada canal."""
        authors = {int(a) for a in request.get("author_ids") or []}
        mentions = {int(m) for m in request.get("mentions") or []}
        channel_ids = {int(c) for c in request.get("channel_ids") or []}
        wanted = _fold(content)
        pinned = request.get("pinned")
        after = datetime.fromtimestamp(min_ts, timezone.utc) if min_ts else None
        before = datetime.fromtimestamp(max_ts, timezone.utc) if max_ts else None
        channels = [c for c in guild.text_channels if not channel_ids or c.id in channel_ids]

        def keep(message: discord.Message) -> bool:
            if authors and message.author.id not in authors:
                return False
            if mentions and not mentions & {u.id for u in message.mentions}:
                return False
            if wanted and wanted not in _fold(message.content):
                return False
            if pinned is not None and bool(message.pinned) != bool(pinned):
                return False
            for value in has:
                if value == "image" and not any((a.content_type or "").startswith("image") for a in message.attachments):
                    return False
                if value == "file" and not message.attachments:
                    return False
                if value == "embed" and not message.embeds:
                    return False
                if value == "link" and "http" not in message.content:
                    return False
                if value == "video" and not any((a.content_type or "").startswith("video") for a in message.attachments):
                    return False
                if value == "sticker" and not message.stickers:
                    return False
            return True

        semaphore = asyncio.Semaphore(6)

        async def one(channel: discord.TextChannel) -> list[discord.Message]:
            found = []
            async with semaphore:
                with contextlib.suppress(discord.HTTPException):
                    async for message in channel.history(limit=SCAN_PER_CHANNEL, after=after, before=before):
                        if keep(message):
                            found.append(message)
            return found

        batches = await asyncio.gather(*(one(c) for c in channels))
        found = sorted((m for batch in batches for m in batch), key=lambda m: m.id, reverse=newest_first)
        page = found[offset : offset + SEARCH_PAGE]
        return {"total": len(found), "messages": [message_dict(m) for m in page], "offset": offset, "indexed": False}

    def _voice_brief(self, channel_id: int) -> dict[str, Any]:
        entry = self.activity.voice_channel(channel_id) or {}
        period = entry.get("open") if isinstance(entry.get("open"), dict) else None
        last = (entry.get("periods") or [None])[0]
        if last is None:
            fallback = self.voice_manager.last_leave_in_channel(channel_id)
            if fallback:
                last = {
                    "start": _ts(fallback.get("joined_at")),
                    "end": _ts(fallback.get("left_at")),
                    "last_out": fallback.get("display_name"),
                    "peak": None,
                    "approx": True,
                }
        return {"live_since": period.get("start") if period else None, "last": last}

    async def op_voice(self, request: dict[str, Any]) -> Any:
        guild = self._guild(request)
        active = {
            int(s["user_id"]): _ts(s.get("started_at"))
            for s in self.voice_manager.get_active_sessions(guild_id=guild.id)
            if s.get("user_id") is not None
        }
        result = []
        channels = sorted(guild.voice_channels + guild.stage_channels, key=lambda c: (c.position, c.id))
        for channel in channels:
            entry = self.activity.voice_channel(channel.id) or {}
            brief = self._voice_brief(channel.id)
            members = [
                {
                    "id": str(m.id),
                    "name": m.display_name,
                    "color": color_hex(m.color),
                    "since": active.get(m.id),
                    "muted": bool(m.voice and (m.voice.self_mute or m.voice.mute)),
                    "deafened": bool(m.voice and (m.voice.self_deaf or m.voice.deaf)),
                    "streaming": bool(m.voice and m.voice.self_stream),
                    "video": bool(m.voice and m.voice.self_video),
                    "bot": m.bot,
                }
                for m in channel.members
            ]
            live_since = brief["live_since"]
            starts = [m["since"] for m in members if m["since"]]
            if members and starts and (live_since is None or min(starts) < live_since):
                live_since = min(starts)
            periods = list(entry.get("periods") or [])
            result.append(
                {
                    "id": str(channel.id),
                    "name": channel.name,
                    "kind": "stage" if channel.type == discord.ChannelType.stage_voice else "voice",
                    "category": channel.category.name if channel.category else None,
                    "user_limit": channel.user_limit,
                    "bitrate": channel.bitrate,
                    "members": members,
                    "live_since": live_since if members else None,
                    "peak_now": int((entry.get("open") or {}).get("peak", 0)) if isinstance(entry.get("open"), dict) else 0,
                    "last": brief["last"],
                    "periods": periods[:10],
                    "sessions": list(entry.get("sessions") or [])[:30],
                    "occupancy_24h": self.activity.occupancy(channel.id, 24),
                    "seconds_7d": self.activity.seconds_in(channel.id, 7),
                    "tracked": bool(entry),
                }
            )
        return result
