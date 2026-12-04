"""Actividad para Noah Shell: mensajes por hora y uso de cada canal de voz.

Se registra siempre (aunque la shell esté apagada) para que al conectarse haya
historia: cuándo fue la última conexión a cada canal de voz, cuánto duró, quién
estaba y cuánta gente hubo como mucho. Es aparte de `voice_stats.json` y no
afecta a los niveles.

`shell_activity.json`:
- `messages[guild][hora]`: mensajes por hora (hora = epoch // 3600), 7 días.
- `voice[canal]`: `open` (periodo en curso: hay alguien dentro), `periods`
  (periodos cerrados, de más reciente a más antiguo) y `sessions` (entradas y
  salidas de cada persona, de más reciente a más antigua).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterable

HOURS_KEPT = 7 * 24
PERIODS_KEPT = 40
SESSIONS_KEPT = 80
SAVE_EVERY = 30.0


def _now() -> float:
    return time.time()


class ShellActivityStore:
    def __init__(self, json_path: str = "shell_activity.json") -> None:
        self.json_path = Path(json_path)
        self._state = self._load()
        self._dirty = False
        self._last_save = 0.0

    # -- persistencia -------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        data: Any = None
        if self.json_path.exists():
            try:
                data = json.loads(self.json_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = None
        if not isinstance(data, dict):
            data = {}
        data.setdefault("messages", {})
        data.setdefault("voice", {})
        return data

    def save(self, force: bool = False) -> None:
        if not self._dirty:
            return
        now = _now()
        if not force and now - self._last_save < SAVE_EVERY:
            return
        tmp = self.json_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self._state, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.json_path)
        except OSError:
            return
        self._dirty = False
        self._last_save = now

    def _touch(self, force: bool = False) -> None:
        self._dirty = True
        self.save(force)

    # -- mensajes -----------------------------------------------------------------

    def record_message(self, guild_id: int, at: float | None = None) -> None:
        hour = int((at or _now()) // 3600)
        buckets = self._state["messages"].setdefault(str(guild_id), {})
        buckets[str(hour)] = int(buckets.get(str(hour), 0)) + 1
        if len(buckets) > HOURS_KEPT + 2:
            oldest = hour - HOURS_KEPT
            for key in [key for key in buckets if int(key) <= oldest]:
                buckets.pop(key, None)
        self._touch()

    def hourly_messages(self, guild_id: int, hours: int = 24) -> list[int]:
        """Mensajes por hora, de la más antigua a la actual."""
        buckets = self._state["messages"].get(str(guild_id), {})
        current = int(_now() // 3600)
        return [int(buckets.get(str(hour), 0)) for hour in range(current - hours + 1, current + 1)]

    def daily_messages(self, guild_id: int, days: int = 7) -> list[int]:
        hourly = self.hourly_messages(guild_id, days * 24)
        return [sum(hourly[index : index + 24]) for index in range(0, len(hourly), 24)]

    # -- voz ----------------------------------------------------------------------

    def _channel(self, channel_id: int, guild_id: int, name: str) -> dict[str, Any]:
        entry = self._state["voice"].setdefault(
            str(channel_id), {"guild_id": guild_id, "open": None, "periods": [], "sessions": []}
        )
        entry["guild_id"] = guild_id
        entry["name"] = name
        return entry

    def voice_join(
        self, guild_id: int, channel_id: int, channel_name: str, user_id: int, user_name: str, present: int
    ) -> None:
        now = _now()
        entry = self._channel(channel_id, guild_id, channel_name)
        period = entry.get("open")
        if not isinstance(period, dict):
            period = {"start": now, "peak": 0, "users": {}, "joined": {}}
            entry["open"] = period
        period["users"][str(user_id)] = user_name
        period["joined"][str(user_id)] = now
        period["peak"] = max(int(period.get("peak", 0)), present)
        self._touch(force=True)

    def voice_leave(
        self, guild_id: int, channel_id: int, channel_name: str, user_id: int, user_name: str, remaining: int
    ) -> None:
        now = _now()
        entry = self._channel(channel_id, guild_id, channel_name)
        period = entry.get("open")
        joined = None
        if isinstance(period, dict):
            joined = period.get("joined", {}).pop(str(user_id), None)
        approx = joined is None or bool(isinstance(period, dict) and period.get("approx"))
        if joined is None and isinstance(period, dict):
            joined = period.get("start")
        entry["sessions"].insert(
            0,
            {"user_id": user_id, "name": user_name, "joined": joined, "left": now, "approx": approx},
        )
        del entry["sessions"][SESSIONS_KEPT:]
        if remaining <= 0 and isinstance(period, dict):
            self._close(entry, now, last_out=user_name)
        self._touch(force=True)

    def _close(self, entry: dict[str, Any], end: float, last_out: str | None, approx: bool = False) -> None:
        period = entry.get("open")
        entry["open"] = None
        if not isinstance(period, dict):
            return
        entry["periods"].insert(
            0,
            {
                "start": period.get("start"),
                "end": end,
                "peak": int(period.get("peak", 0)),
                "users": list(dict(period.get("users", {})).values()),
                "last_out": last_out,
                "approx": bool(approx or period.get("approx")),
            },
        )
        del entry["periods"][PERIODS_KEPT:]

    def sync(self, rooms: Iterable[tuple[int, int, str, list[tuple[int, str]]]]) -> None:
        """Al arrancar: cuadra los periodos abiertos con quién está realmente en voz.

        `rooms` = (guild_id, channel_id, nombre, [(user_id, nombre), ...]) de cada canal de voz.
        """
        now = _now()
        seen: set[str] = set()
        for guild_id, channel_id, name, members in rooms:
            key = str(channel_id)
            seen.add(key)
            entry = self._channel(channel_id, guild_id, name)
            period = entry.get("open")
            if members and not isinstance(period, dict):
                entry["open"] = {
                    "start": now,
                    "peak": len(members),
                    "users": {str(uid): uname for uid, uname in members},
                    "joined": {str(uid): now for uid, _ in members},
                    "approx": True,
                }
            elif members and isinstance(period, dict):
                for uid, uname in members:
                    period["users"].setdefault(str(uid), uname)
                    period["joined"].setdefault(str(uid), now)
                period["peak"] = max(int(period.get("peak", 0)), len(members))
            elif not members and isinstance(period, dict):
                self._close(entry, now, last_out=None, approx=True)
        for key, entry in self._state["voice"].items():
            if key not in seen and isinstance(entry.get("open"), dict):
                self._close(entry, now, last_out=None, approx=True)
        self._touch(force=True)

    def voice_channel(self, channel_id: int) -> dict[str, Any] | None:
        return self._state["voice"].get(str(channel_id))

    def occupancy(self, channel_id: int, hours: int = 24) -> list[float]:
        """Fracción de cada hora (de la más antigua a la actual) con alguien dentro."""
        entry = self.voice_channel(channel_id) or {}
        now = _now()
        current = int(now // 3600)
        first = current - hours + 1
        spans = [(p.get("start"), p.get("end")) for p in entry.get("periods", [])]
        if isinstance(entry.get("open"), dict):
            spans.append((entry["open"].get("start"), now))
        result = [0.0] * hours
        for start, end in spans:
            if start is None or end is None:
                continue
            for index in range(hours):
                lo = (first + index) * 3600
                hi = min(lo + 3600, now)
                overlap = min(end, hi) - max(start, lo)
                if overlap > 0:
                    result[index] += overlap / max(1.0, hi - lo)
        return [min(1.0, value) for value in result]

    def seconds_in(self, channel_id: int, days: int = 7) -> int:
        entry = self.voice_channel(channel_id) or {}
        now = _now()
        since = now - days * 86400
        total = 0.0
        spans = [(p.get("start"), p.get("end")) for p in entry.get("periods", [])]
        if isinstance(entry.get("open"), dict):
            spans.append((entry["open"].get("start"), now))
        for start, end in spans:
            if start is None or end is None:
                continue
            total += max(0.0, min(end, now) - max(start, since))
        return int(total)
