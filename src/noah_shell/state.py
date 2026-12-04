"""Estado local del cliente: último mensaje leído de cada canal y última vista."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def _path() -> Path:
    base = os.getenv("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(base) / "noah-shell" / "state.json"


class LocalState:
    def __init__(self) -> None:
        self.path = _path()
        self.data: dict[str, Any] = {"last_read": {}, "last_channel": {}, "last_guild": None}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data), encoding="utf-8")
        except OSError:
            pass

    def last_read(self, channel_id: str) -> int | None:
        value = self.data["last_read"].get(channel_id)
        return int(value) if value else None

    def mark_read(self, channel_id: str, message_id: str | int) -> None:
        current = self.last_read(channel_id) or 0
        if int(message_id) > current:
            self.data["last_read"][channel_id] = str(message_id)

    def remember(self, guild_id: str, channel_id: str | None = None) -> None:
        self.data["last_guild"] = guild_id
        if channel_id:
            self.data["last_channel"][guild_id] = channel_id

    def last_channel(self, guild_id: str) -> str | None:
        return self.data["last_channel"].get(guild_id)
