"""Filtros de búsqueda al estilo de Discord: `de:mora en:#general tiene:imagen texto`."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

TOKEN = re.compile(r'(?<!\S)([a-záéíóúñ]+):("[^"]*"|\S*)', re.IGNORECASE)

KEYS = {
    "de": "de", "from": "de",
    "en": "en", "in": "en",
    "menciona": "menciona", "mentions": "menciona",
    "tiene": "tiene", "has": "tiene",
    "antes": "antes", "before": "antes",
    "después": "después", "despues": "después", "after": "después",
    "durante": "durante", "during": "durante", "on": "durante",
    "fijado": "fijado", "pinned": "fijado",
}

KEY_HELP = [
    ("de:", "mensajes de un usuario"),
    ("en:", "en un canal"),
    ("menciona:", "que mencionen a alguien"),
    ("tiene:", "imagen, enlace, archivo, vídeo, embed…"),
    ("antes:", "antes de un día (hoy, ayer, 2026-12-01)"),
    ("después:", "después de un día"),
    ("durante:", "ese día"),
    ("fijado:", "sí o no"),
]

HAS = {
    "imagen": "image", "image": "image", "foto": "image",
    "enlace": "link", "link": "link",
    "archivo": "file", "file": "file",
    "embed": "embed",
    "video": "video", "vídeo": "video",
    "sonido": "sound", "audio": "sound", "sound": "sound",
    "sticker": "sticker",
    "encuesta": "poll", "poll": "poll",
    "reenviado": "snapshot",
}
HAS_LABELS = ["imagen", "enlace", "archivo", "vídeo", "embed", "sonido", "sticker", "encuesta", "reenviado"]


@dataclass
class Query:
    content: str = ""
    users: list[str] = field(default_factory=list)
    channels: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)
    has: list[str] = field(default_factory=list)
    before: datetime | None = None
    after: datetime | None = None
    pinned: bool | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (
            self.content or self.users or self.channels or self.mentions or self.has
            or self.before or self.after or self.pinned is not None
        )


def parse_day(value: str) -> datetime | None:
    value = value.strip().lower()
    today = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    if value in ("hoy", "today"):
        return today
    if value in ("ayer", "yesterday"):
        return today - timedelta(days=1)
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(value, fmt).astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        except ValueError:
            continue
    return None


def parse(text: str) -> Query:
    query = Query()
    rest = []
    position = 0
    for match in TOKEN.finditer(text):
        key = KEYS.get(match.group(1).lower())
        if key is None:
            continue
        rest.append(text[position : match.start()])
        position = match.end()
        value = match.group(2).strip('"')
        if not value:
            continue
        if key == "de":
            query.users.append(value.lstrip("@"))
        elif key == "menciona":
            query.mentions.append(value.lstrip("@"))
        elif key == "en":
            query.channels.append(value.lstrip("#"))
        elif key == "tiene":
            mapped = HAS.get(value.lower())
            if mapped:
                query.has.append(mapped)
            else:
                query.errors.append(f"tiene:{value} no existe")
        elif key in ("antes", "después", "durante"):
            day = parse_day(value)
            if day is None:
                query.errors.append(f"fecha no válida: {value}")
            elif key == "antes":
                query.before = day
            elif key == "después":
                query.after = day + timedelta(days=1)
            else:
                query.after, query.before = day, day + timedelta(days=1)
        elif key == "fijado":
            query.pinned = value.lower() in ("sí", "si", "yes", "true", "1")
    rest.append(text[position:])
    query.content = " ".join(" ".join(rest).split())
    return query


def current_token(text: str) -> tuple[str | None, str]:
    """(clave, valor parcial) del último token que se está escribiendo."""
    if not text or text.endswith(" "):
        return None, ""
    last = text.split(" ")[-1]
    if ":" in last:
        key, _, value = last.partition(":")
        return KEYS.get(key.lower(), key.lower()), value
    return "", last


def replace_token(text: str, replacement: str) -> str:
    head = text.rsplit(" ", 1)[0] + " " if " " in text else ""
    return f"{head}{replacement} "
