"""Cuántos mensajes se escriben, para las estadísticas y rankings de Noah AI.

Va en un fichero aparte (`message_activity.json`). Solo guarda números, nunca el contenido
ni los mensajes, y nunca de bots:
- por persona y día, y por canal y día (los días de hace más de `DAILY_KEEP_DAYS` se borran);
- por persona y canal, y por persona y hora del día / día de la semana (desde que empezó).
Los mensajes de un hilo cuentan en su canal. Empieza a contar el día que se activa.

Aparte, `historic` guarda cuántos mensajes ha escrito cada persona en TODO el servidor,
desde siempre: lo rellena una vez al día la búsqueda de Discord (ver
`refresh_historic_totals`) y entre medias se le suma cada mensaje nuevo.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from noah_bot.modules.ai_settings import LOCAL_TZ

DAILY_KEEP_DAYS = 120
SAVE_EVERY_SECONDS = 60


def _day(moment: datetime | None = None) -> str:
    return (moment or datetime.now(LOCAL_TZ)).astimezone(LOCAL_TZ).strftime("%Y-%m-%d")


class MessageActivityStore:
    def __init__(self, json_path: str = "message_activity.json") -> None:
        self.json_path = Path(json_path)
        self._state: dict[str, Any] = self._load()
        self._dirty = False
        self._last_save = time.monotonic()

    def _load(self) -> dict[str, Any]:
        state: dict[str, Any] = {"since": _day(), "guilds": {}}
        if not self.json_path.exists():
            return state
        try:
            with self.json_path.open("r", encoding="utf-8") as file:
                payload = json.load(file)
        except (OSError, json.JSONDecodeError):
            return state
        if isinstance(payload, dict) and isinstance(payload.get("guilds"), dict):
            state["guilds"] = payload["guilds"]
            state["since"] = payload.get("since") or state["since"]
        return state

    def save(self, force: bool = False) -> None:
        if not self._dirty and not force:
            return
        tmp_path = self.json_path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as file:
            json.dump(self._state, file, ensure_ascii=False)
        tmp_path.replace(self.json_path)
        self._dirty = False
        self._last_save = time.monotonic()

    @property
    def since(self) -> str:
        return str(self._state.get("since"))

    def _guild(self, guild_id: int) -> dict[str, Any]:
        guild = self._state["guilds"].setdefault(str(guild_id), {})
        for key in ("users", "channels", "user_channels", "hours", "weekdays", "historic"):
            guild.setdefault(key, {})
        return guild

    def record(
        self, guild_id: int, user_id: int, channel_id: int | None = None, moment: datetime | None = None
    ) -> None:
        """Suma un mensaje de la persona (en `channel_id`, en el momento `moment`)."""
        guild = self._guild(guild_id)
        local = (moment or datetime.now(LOCAL_TZ)).astimezone(LOCAL_TZ)
        day = _day(local)
        user_key = str(user_id)
        daily = guild["users"].setdefault(user_key, {})
        daily[day] = int(daily.get(day, 0)) + 1
        if channel_id is not None:
            channel_key = str(channel_id)
            channel_daily = guild["channels"].setdefault(channel_key, {})
            channel_daily[day] = int(channel_daily.get(day, 0)) + 1
            per_channel = guild["user_channels"].setdefault(user_key, {})
            per_channel[channel_key] = int(per_channel.get(channel_key, 0)) + 1
        hours = guild["hours"].setdefault(user_key, [0] * 24)
        hours[local.hour] = int(hours[local.hour]) + 1
        weekdays = guild["weekdays"].setdefault(user_key, [0] * 7)
        weekdays[local.weekday()] = int(weekdays[local.weekday()]) + 1
        if user_key in guild["historic"]:
            guild["historic"][user_key] = int(guild["historic"][user_key]) + 1
        self._dirty = True
        if time.monotonic() - self._last_save >= SAVE_EVERY_SECONDS:
            self._prune()
            self.save()

    def _prune(self) -> None:
        cutoff = _day(datetime.now(LOCAL_TZ) - timedelta(days=DAILY_KEEP_DAYS))
        for guild in self._state["guilds"].values():
            for section in ("users", "channels"):
                for daily in guild.get(section, {}).values():
                    for day in [day for day in daily if day < cutoff]:
                        del daily[day]

    def _window(self, guild_id: int, section: str, days: int) -> dict[int, int]:
        cutoff = _day(datetime.now(LOCAL_TZ) - timedelta(days=days - 1))
        rows = self._state["guilds"].get(str(guild_id), {}).get(section, {})
        totals: dict[int, int] = {}
        for key, daily in rows.items():
            count = sum(int(n) for day, n in daily.items() if day >= cutoff)
            if count > 0:
                totals[int(key)] = count
        return totals

    def totals(self, guild_id: int, days: int = 30) -> dict[int, int]:
        """Mensajes de cada persona en los últimos `days` días (hoy incluido)."""
        return self._window(guild_id, "users", days)

    def channel_totals(self, guild_id: int, days: int = 30) -> dict[int, int]:
        """Mensajes de cada canal en los últimos `days` días (hoy incluido)."""
        return self._window(guild_id, "channels", days)

    def daily_series(self, guild_id: int, days: int = 30, user_id: int | None = None) -> list[tuple[str, int]]:
        """Mensajes por día (de una persona o de todo el servidor), del más antiguo a hoy."""
        guild = self._state["guilds"].get(str(guild_id), {})
        if user_id is None:
            sources = list(guild.get("users", {}).values())
        else:
            sources = [guild.get("users", {}).get(str(user_id), {})]
        today = datetime.now(LOCAL_TZ)
        series = []
        for back in range(days - 1, -1, -1):
            day = _day(today - timedelta(days=back))
            series.append((day, sum(int(daily.get(day, 0)) for daily in sources)))
        return series

    def user_channels(self, guild_id: int, user_id: int) -> dict[int, int]:
        """En qué canales escribe la persona (desde que se cuenta)."""
        rows = self._state["guilds"].get(str(guild_id), {}).get("user_channels", {}).get(str(user_id), {})
        return {int(key): int(value) for key, value in rows.items() if int(value) > 0}

    def hours(self, guild_id: int, user_id: int | None = None) -> list[int]:
        """Mensajes por hora del día (0-23, hora de España), de una persona o de todos."""
        return self._buckets(guild_id, "hours", 24, user_id)

    def weekdays(self, guild_id: int, user_id: int | None = None) -> list[int]:
        """Mensajes por día de la semana (0 = lunes), de una persona o de todos."""
        return self._buckets(guild_id, "weekdays", 7, user_id)

    def _buckets(self, guild_id: int, section: str, size: int, user_id: int | None) -> list[int]:
        rows = self._state["guilds"].get(str(guild_id), {}).get(section, {})
        picked = rows.values() if user_id is None else [rows.get(str(user_id), [])]
        result = [0] * size
        for buckets in picked:
            for index, value in enumerate(list(buckets)[:size]):
                result[index] += int(value)
        return result

    def set_historic(self, guild_id: int, totals: dict[int, int]) -> None:
        """Guarda el recuento histórico de la búsqueda de Discord (sustituye al anterior)."""
        guild = self._guild(guild_id)
        guild["historic"] = {str(user_id): int(total) for user_id, total in totals.items()}
        guild["historic_at"] = int(time.time())
        self._dirty = True
        self.save()

    def historic(self, guild_id: int) -> tuple[dict[int, int], int | None]:
        """(mensajes de cada persona desde siempre, cuándo se contó por última vez)."""
        guild = self._state["guilds"].get(str(guild_id), {})
        rows = {int(key): int(value) for key, value in guild.get("historic", {}).items()}
        return rows, guild.get("historic_at")

    def tracked_days(self, days: int = 30) -> int:
        """Cuántos de esos `days` días hay registrados de verdad (desde `since`)."""
        since = datetime.strptime(self.since, "%Y-%m-%d").date()
        return max(1, min(days, (datetime.now(LOCAL_TZ).date() - since).days + 1))


HISTORIC_REFRESH_HOURS = 24
HISTORIC_SEARCH_PAUSE = 2.0  # segundos entre búsquedas, para no apretar la API de Discord


async def refresh_historic_totals(bot: Any, guild: Any, store: MessageActivityStore) -> int:
    """Cuenta con la búsqueda de Discord los mensajes de cada persona del servidor.

    Una búsqueda por persona, con pausa entre una y otra. Si la búsqueda no está
    disponible, no cambia nada. Devuelve a cuántas personas ha contado.
    """
    import asyncio

    from noah_bot.modules.noah_ai_tools import discord_search

    totals: dict[int, int] = {}
    for member in list(guild.members):
        if member.bot:
            continue
        found = await discord_search(bot, guild.id, [("author_id", member.id)])
        if found is None:
            if not totals:
                return 0  # la búsqueda no va: mejor no tocar lo que había
        else:
            totals[member.id] = found[1]
        await asyncio.sleep(HISTORIC_SEARCH_PAUSE)
    if totals:
        store.set_historic(guild.id, totals)
    return len(totals)
