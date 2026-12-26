"""Consejo temporal: datos y utilidades (sin nada de Discord).

Cada servidor tiene una configuración (rol del consejo, canal fijo del consejo,
categoría donde se crea si no existe y canal de actas) y los consejos abiertos, cada
uno con sus excluidos y sus polls. Un consejo se identifica por el id de su canal: el
primero usa el canal fijo y los demás, canales temporales numerados. Los votos se guardan con el id de quien vota para que los
admins puedan ver quién votó qué; al finalizar el consejo se borra todo.
"""

import json
import re
import secrets
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

POLL_OPTIONS_MIN = 2
POLL_OPTIONS_MAX = 4
OPTION_MAX_LENGTH = 80
QUESTION_MAX_LENGTH = 200

_OPTION_PREFIX = re.compile(r"^(?:[-•*·]|\d+[.)-])\s*")

VOTE_OK = "ok"
VOTE_CHANGED = "changed"
VOTE_SAME = "same"
VOTE_ALREADY = "already"
VOTE_CLOSED = "closed"
VOTE_MISSING = "missing"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_options(text: str) -> list[str]:
    """Opciones del poll, una por línea (se quitan viñetas como «-» o «1.»).

    Lanza `ValueError` con un mensaje para el usuario si no son válidas.
    """
    options: list[str] = []
    seen: set[str] = set()
    for line in (text or "").splitlines():
        option = _OPTION_PREFIX.sub("", " ".join(line.split())).strip()
        if not option:
            continue
        if len(option) > OPTION_MAX_LENGTH:
            raise ValueError(f"Cada opción puede tener como mucho {OPTION_MAX_LENGTH} caracteres.")
        key = option.casefold()
        if key in seen:
            raise ValueError(f"La opción «{option}» está repetida.")
        seen.add(key)
        options.append(option)
    if len(options) < POLL_OPTIONS_MIN:
        raise ValueError("Escribe al menos 2 opciones, una por línea.")
    if len(options) > POLL_OPTIONS_MAX:
        raise ValueError("Como mucho 4 opciones.")
    return options


def poll_votes(poll: dict[str, Any]) -> dict[int, int]:
    """Votos del poll como {id de usuario: índice de la opción}."""
    options = poll.get("options") or []
    votes = poll.get("votes")
    if not isinstance(votes, dict):
        return {}
    result: dict[int, int] = {}
    for user_key, index in votes.items():
        try:
            user_id, option = int(user_key), int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= option < len(options):
            result[user_id] = option
    return result


def tally(poll: dict[str, Any]) -> list[int]:
    counts = [0] * len(poll.get("options") or [])
    for option in poll_votes(poll).values():
        counts[option] += 1
    return counts


def winners(poll: dict[str, Any]) -> list[int]:
    """Índices de las opciones con más votos (varias si hay empate, ninguna sin votos)."""
    counts = tally(poll)
    best = max(counts, default=0)
    if best == 0:
        return []
    return [index for index, count in enumerate(counts) if count == best]


def roman(number: int) -> str:
    result = ""
    for value, symbol in ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while number >= value:
            result += symbol
            number -= value
    return result


# Letras con estilo de Unicode (𝐂, 𝑪, 𝗖…): alfabetos seguidos de 52 letras, A-Z y a-z.
_STYLED_FIRST = 0x1D400
_STYLED_LAST = 0x1D6A3


def _styled(text: str, alphabet: int) -> str:
    start = _STYLED_FIRST + 52 * alphabet
    return "".join(chr(start + ord(letter) - ord("A")) for letter in text)


def numbered_name(base: str, number: int) -> str:
    """El mismo nombre de canal con el número en romanos y su mismo tipo de letra.

    Discord pasa a minúsculas las letras normales de los canales de texto, así que si el
    nombre no usa letras con estilo el número va en negrita para que siga en mayúsculas.
    """
    if number <= 1:
        return base
    numeral = roman(number)
    suffix = _styled(numeral, 0)
    for letter in reversed(base):
        if _STYLED_FIRST <= ord(letter) <= _STYLED_LAST:
            candidate = _styled(numeral, (ord(letter) - _STYLED_FIRST) // 52)
            # A algunos alfabetos les faltan letras en ese rango.
            if all(unicodedata.category(char) != "Cn" for char in candidate):
                suffix = candidate
            break
    return f"{base[: 99 - len(suffix)]}-{suffix}"


def excluded_ids(council: dict[str, Any]) -> set[int]:
    ids = (_as_int(user_id) for user_id in council.get("excluded") or [])
    return {user_id for user_id in ids if user_id is not None}


def council_key(council: dict[str, Any]) -> int:
    """El id de un consejo es el de su canal."""
    return _as_int(council.get("channel_id")) or 0


def council_label(council: dict[str, Any]) -> str:
    """«Consejo», «Consejo II», «Consejo III»…"""
    number = _as_int(council.get("number")) or 1
    return "Consejo" if number <= 1 else f"Consejo {roman(number)}"


class CouncilStore:
    """Consejo por servidor: configuración y los consejos abiertos con sus polls."""

    def __init__(self, json_path: str = "council.json") -> None:
        self.json_path = Path(json_path)
        self._guilds: dict[str, dict[str, Any]] = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.json_path.exists():
            return {}
        try:
            with self.json_path.open("r", encoding="utf-8") as file:
                payload = json.load(file)
        except (OSError, json.JSONDecodeError):
            return {}

        guilds = payload.get("guilds") if isinstance(payload, dict) else None
        if not isinstance(guilds, dict):
            return {}
        result = {
            str(guild_key): guild_data
            for guild_key, guild_data in guilds.items()
            if isinstance(guild_data, dict)
        }
        for guild_data in result.values():
            # Antes solo podía haber un consejo, guardado en «active».
            active = guild_data.pop("active", None)
            if isinstance(active, dict):
                guild_data.setdefault("councils", {})[str(council_key(active))] = active
        return result

    def _save(self) -> None:
        with self.json_path.open("w", encoding="utf-8") as file:
            json.dump({"guilds": self._guilds}, file, indent=2, ensure_ascii=False)

    def _guild_data(self, guild_id: int) -> dict[str, Any]:
        return self._guilds.setdefault(str(guild_id), {})

    def _get_int(self, guild_id: int, key: str) -> int | None:
        guild_data = self._guilds.get(str(guild_id))
        if not isinstance(guild_data, dict):
            return None
        try:
            return int(guild_data[key])
        except (KeyError, TypeError, ValueError):
            return None

    def _set_int(self, guild_id: int, key: str, value: int | None) -> None:
        guild_data = self._guild_data(guild_id)
        if value is None:
            guild_data.pop(key, None)
        else:
            guild_data[key] = int(value)
        self._save()

    def guild_ids(self) -> list[int]:
        guild_ids: list[int] = []
        for guild_key in self._guilds:
            try:
                guild_ids.append(int(guild_key))
            except ValueError:
                continue
        return guild_ids

    # -- Configuración ------------------------------------------------------

    def get_role_id(self, guild_id: int) -> int | None:
        return self._get_int(guild_id, "role_id")

    def set_role(self, guild_id: int, role_id: int | None) -> None:
        self._set_int(guild_id, "role_id", role_id)

    def get_category_id(self, guild_id: int) -> int | None:
        return self._get_int(guild_id, "category_id")

    def set_category(self, guild_id: int, category_id: int | None) -> None:
        self._set_int(guild_id, "category_id", category_id)

    def get_channel_id(self, guild_id: int) -> int | None:
        """Canal fijo del consejo: existe siempre y entre consejos queda oculto y vacío."""
        return self._get_int(guild_id, "channel_id")

    def set_channel(self, guild_id: int, channel_id: int | None) -> None:
        self._set_int(guild_id, "channel_id", channel_id)

    def get_log_channel_id(self, guild_id: int) -> int | None:
        return self._get_int(guild_id, "log_channel_id")

    def set_log_channel(self, guild_id: int, channel_id: int | None) -> None:
        self._set_int(guild_id, "log_channel_id", channel_id)

    # -- Consejos abiertos --------------------------------------------------

    def _councils(self, guild_id: int) -> dict[str, dict[str, Any]]:
        guild_data = self._guilds.get(str(guild_id))
        councils = guild_data.get("councils") if isinstance(guild_data, dict) else None
        return councils if isinstance(councils, dict) else {}

    def list_councils(self, guild_id: int) -> list[dict[str, Any]]:
        councils = [item for item in self._councils(guild_id).values() if isinstance(item, dict)]
        return sorted(councils, key=lambda item: _as_int(item.get("number")) or 1)

    def get_council(self, guild_id: int, channel_id: int | None) -> dict[str, Any] | None:
        council = self._councils(guild_id).get(str(channel_id))
        return council if isinstance(council, dict) else None

    def council_of_poll(self, guild_id: int, poll_id: str) -> dict[str, Any] | None:
        for council in self.list_councils(guild_id):
            if poll_id in self._polls(council):
                return council
        return None

    def next_extra_number(self, guild_id: int) -> int:
        """Primer número libre a partir del II (el I es siempre el del canal fijo)."""
        used = {_as_int(item.get("number")) for item in self.list_councils(guild_id)}
        number = 2
        while number in used:
            number += 1
        return number

    def start(
        self,
        guild_id: int,
        *,
        channel_id: int,
        topic: str,
        description: str,
        opened_by: int,
        excluded: list[int],
        number: int = 1,
        temporary: bool = False,
    ) -> dict[str, Any]:
        council = {
            "channel_id": int(channel_id),
            "number": int(number),
            "temporary": bool(temporary),
            "header_message_id": None,
            "topic": topic,
            "description": description,
            "opened_by": int(opened_by),
            "opened_at": _now_iso(),
            "met_at": None,
            "excluded": sorted({int(user_id) for user_id in excluded}),
            "polls": {},
        }
        self._guild_data(guild_id).setdefault("councils", {})[str(int(channel_id))] = council
        self._save()
        return council

    def set_header(self, guild_id: int, channel_id: int, message_id: int | None) -> None:
        council = self.get_council(guild_id, channel_id)
        if council is not None:
            council["header_message_id"] = message_id
            self._save()

    def mark_met(self, guild_id: int, channel_id: int) -> None:
        council = self.get_council(guild_id, channel_id)
        if council is not None and not council.get("met_at"):
            council["met_at"] = _now_iso()
            self._save()

    def set_excluded(self, guild_id: int, channel_id: int, user_ids: set[int]) -> list[str]:
        """Guarda los excluidos y quita sus votos de los polls abiertos.

        Devuelve los ids de los polls en los que se ha quitado algún voto.
        """
        council = self.get_council(guild_id, channel_id)
        if council is None:
            return []
        council["excluded"] = sorted(int(user_id) for user_id in user_ids)
        touched: list[str] = []
        for poll_id, poll in self._polls(council).items():
            if poll.get("closed"):
                continue
            votes = poll.get("votes")
            if not isinstance(votes, dict):
                continue
            removed = [key for key in votes if _as_int(key) in user_ids]
            for key in removed:
                votes.pop(key, None)
            if removed:
                touched.append(poll_id)
        self._save()
        return touched

    def end(self, guild_id: int, channel_id: int) -> dict[str, Any] | None:
        council = self._councils(guild_id).pop(str(channel_id), None)
        self._save()
        return council if isinstance(council, dict) else None

    # -- Polls --------------------------------------------------------------

    @staticmethod
    def _polls(council: dict[str, Any]) -> dict[str, dict[str, Any]]:
        polls = council.get("polls")
        if not isinstance(polls, dict):
            polls = {}
            council["polls"] = polls
        return polls

    def list_polls(self, council: dict[str, Any]) -> list[dict[str, Any]]:
        polls = [poll for poll in self._polls(council).values() if isinstance(poll, dict)]
        return sorted(polls, key=lambda poll: poll.get("created_at") or "")

    def get_poll(self, guild_id: int, poll_id: str) -> dict[str, Any] | None:
        council = self.council_of_poll(guild_id, poll_id)
        if council is None:
            return None
        poll = self._polls(council).get(poll_id)
        return poll if isinstance(poll, dict) else None

    def add_poll(
        self,
        guild_id: int,
        channel_id: int,
        *,
        question: str,
        options: list[str],
        live: bool,
        created_by: int,
    ) -> dict[str, Any] | None:
        council = self.get_council(guild_id, channel_id)
        if council is None:
            return None
        polls = self._polls(council)
        poll_id = secrets.token_hex(4)
        while self.council_of_poll(guild_id, poll_id) is not None:
            poll_id = secrets.token_hex(4)
        poll = {
            "id": poll_id,
            "question": question,
            "options": list(options),
            "live": bool(live),
            "closed": False,
            "message_id": None,
            "created_by": int(created_by),
            "created_at": _now_iso(),
            "closed_at": None,
            "votes": {},
        }
        polls[poll_id] = poll
        self._save()
        return poll

    def set_poll_message(self, guild_id: int, poll_id: str, message_id: int) -> None:
        poll = self.get_poll(guild_id, poll_id)
        if poll is not None:
            poll["message_id"] = int(message_id)
            self._save()

    def remove_poll(self, guild_id: int, poll_id: str) -> None:
        council = self.council_of_poll(guild_id, poll_id)
        if council is not None and self._polls(council).pop(poll_id, None) is not None:
            self._save()

    def set_poll_live(self, guild_id: int, poll_id: str, live: bool) -> None:
        poll = self.get_poll(guild_id, poll_id)
        if poll is not None:
            poll["live"] = bool(live)
            self._save()

    def vote(
        self, guild_id: int, poll_id: str, user_id: int, option: int, *, change: bool = False
    ) -> tuple[str, int | None]:
        """Registra el voto. Cada persona tiene un solo voto; con `change` lo corrige
        (solo mientras el poll esté abierto).

        Devuelve el resultado y la opción: la votada o, si ya había votado y no se
        pide cambiarlo, la que eligió.
        """
        poll = self.get_poll(guild_id, poll_id)
        if poll is None or not 0 <= option < len(poll.get("options") or []):
            return VOTE_MISSING, None
        if poll.get("closed"):
            return VOTE_CLOSED, None
        previous = poll_votes(poll).get(int(user_id))
        if previous is not None and not change:
            return VOTE_ALREADY, previous
        if previous == option:
            return VOTE_SAME, option
        votes = poll.get("votes")
        if not isinstance(votes, dict):
            votes = {}
            poll["votes"] = votes
        votes[str(int(user_id))] = int(option)
        self._save()
        return (VOTE_CHANGED if previous is not None else VOTE_OK), option

    def close_poll(self, guild_id: int, poll_id: str) -> bool:
        poll = self.get_poll(guild_id, poll_id)
        if poll is None or poll.get("closed"):
            return False
        poll["closed"] = True
        poll["closed_at"] = _now_iso()
        self._save()
        return True

    def close_all_polls(self, council: dict[str, Any]) -> list[dict[str, Any]]:
        closed: list[dict[str, Any]] = []
        for poll in self.list_polls(council):
            if not poll.get("closed"):
                poll["closed"] = True
                poll["closed_at"] = _now_iso()
                closed.append(poll)
        if closed:
            self._save()
        return closed


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
