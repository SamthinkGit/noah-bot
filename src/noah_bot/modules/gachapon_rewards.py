"""Recompensas del gachapon: misiones que se completan solas y se canjean a mano.

- Diarias: se reinician a las 00:00 (hora de Madrid). Lo que no se canjee ese día se pierde.
- Escalones: metas de una sola vez (horas en VC, ecos ahorrados). Cada escalón se canjea
  una vez; se puede canjear cualquiera que ya se haya alcanzado.

Aquí solo hay reglas y datos sobre el diccionario de cada persona (`user` en
`gachapon.json`); el almacén se encarga del bloqueo y de guardar.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class Daily:
    id: str
    icon: str
    name: str
    desc: str
    reward: int
    goal: int
    unit: str = ""


@dataclass(frozen=True)
class Ladder:
    id: str
    icon: str
    name: str
    desc: str  # «{goal}» se cambia por la meta del escalón
    unit: str
    tiers: tuple[int, ...]
    reward: int


GREET_HOURS = (5, 12)  # de 5:00 a 11:59
RUSH_HOURS = (19, 22)  # de 19:00 a 21:59
RUSH_MINUTES = 30

DAILIES = (
    Daily("greet", "☀️", "Buenos días", "Saluda en cualquier canal entre las 5:00 y las 12:00.", 3, 1),
    Daily("rush", "🌆", "Hora punta", f"Pasa {RUSH_MINUTES} min en VC con alguien entre las 19:00 y las 22:00.", 3, RUSH_MINUTES, "min"),
)
LADDERS = (
    Ladder("vc", "🎙️", "Horas en VC", "Acumula {goal} h en VC.", "h", (10, 50, 100, 200, 300), 100),
    Ladder("eco", "🪙", "Ahorro", "Llega a tener {goal} ec a la vez.", "ec", (50, 100, 300, 500, 1000), 50),
)

# «hola», «buenos días», «wenas», «holiii», «días», «good morning»… sin tildes ni mayúsculas.
GREETING = re.compile(
    r"\b(?:bue+n[oa]?s?\s+dia+s?|bue+na+s+|we+na+s+|hola+s*|holi+s*|ola+s*|dia+s+|bon\s*dia|"
    r"hello+|he+y+|hi+|good\s+morning|gm|ohayo\w*)\b"
)


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def is_greeting(text: str) -> bool:
    return bool(GREETING.search(_plain(text)))


def in_greet_window(now: datetime) -> bool:
    return GREET_HOURS[0] <= now.hour < GREET_HOURS[1]


def in_rush_window(now: datetime) -> bool:
    return RUSH_HOURS[0] <= now.hour < RUSH_HOURS[1]


# ---------------------------------------------------------------------------
# Estado de cada persona


def new_daily(day: str | None = None) -> dict[str, Any]:
    return {"day": day, "greet": 0, "rush": 0, "claimed": []}


def daily(user: dict[str, Any], today: str) -> dict[str, Any]:
    """Las diarias de hoy. Si son de otro día, se empieza de cero."""
    state = user.get("daily")
    if not isinstance(state, dict) or state.get("day") != today:
        state = user["daily"] = new_daily(today)
    return state


def ladder_progress(user: dict[str, Any], ladder: Ladder) -> int:
    if ladder.id == "vc":
        return int(user.get("vc_minutes", 0)) // 60
    if ladder.id == "eco":
        return max(int(user.get("peak", 0)), int(user.get("coins", 0)))
    return 0


def tier_id(ladder: Ladder, goal: int) -> str:
    return f"{ladder.id}-{goal}"


def entries(user: dict[str, Any], today: str) -> list[dict[str, Any]]:
    """Una fila por misión diaria y otra por escalera (su siguiente escalón sin canjear).
    No cambia nada: si las diarias son de otro día, se enseñan a cero."""
    state = user.get("daily") if isinstance(user.get("daily"), dict) and user["daily"].get("day") == today else new_daily(today)
    rows: list[dict[str, Any]] = []
    for item in DAILIES:
        progress = min(item.goal, int(state.get(item.id, 0)))
        rows.append({
            "id": item.id, "kind": "daily", "icon": item.icon, "name": item.name, "desc": item.desc,
            "reward": item.reward, "goal": item.goal, "progress": progress, "unit": item.unit,
            "claimed": item.id in state.get("claimed", []), "ready": progress >= item.goal,
        })
    claimed = set(user.get("claimed", []))
    for ladder in LADDERS:
        progress = ladder_progress(user, ladder)
        pending = [g for g in ladder.tiers if tier_id(ladder, g) not in claimed]
        goal = pending[0] if pending else ladder.tiers[-1]
        ready = [g for g in pending if progress >= g]
        rows.append({
            "id": tier_id(ladder, goal), "kind": "ladder", "icon": ladder.icon, "name": ladder.name,
            "desc": ladder.desc.format(goal=f"{goal:,}".replace(",", ".")), "reward": ladder.reward,
            "goal": goal, "progress": min(progress, goal), "unit": ladder.unit,
            "claimed": not pending, "ready": bool(ready), "ready_count": len(ready),
            "step": len(ladder.tiers) - len(pending) + (1 if pending else 0), "steps": len(ladder.tiers),
        })
    return rows


def claimable(user: dict[str, Any], today: str) -> list[tuple[str, int]]:
    """Todo lo que se puede canjear ahora: (id, ecos)."""
    out: list[tuple[str, int]] = []
    state = user.get("daily") if isinstance(user.get("daily"), dict) and user["daily"].get("day") == today else new_daily(today)
    for item in DAILIES:
        if int(state.get(item.id, 0)) >= item.goal and item.id not in state.get("claimed", []):
            out.append((item.id, item.reward))
    claimed = set(user.get("claimed", []))
    for ladder in LADDERS:
        progress = ladder_progress(user, ladder)
        for goal in ladder.tiers:
            if progress >= goal and tier_id(ladder, goal) not in claimed:
                out.append((tier_id(ladder, goal), ladder.reward))
    return out


def claim(user: dict[str, Any], reward_id: str, today: str) -> tuple[str | None, int]:
    """Marca como canjeada una recompensa y devuelve (error, ecos). No suma los ecos."""
    for item in DAILIES:
        if item.id == reward_id:
            state = daily(user, today)
            if item.id in state["claimed"]:
                return "Ya la has canjeado hoy.", 0
            if int(state.get(item.id, 0)) < item.goal:
                return "Todavía no la has completado.", 0
            state["claimed"].append(item.id)
            return None, item.reward
    for ladder in LADDERS:
        for goal in ladder.tiers:
            if tier_id(ladder, goal) == reward_id:
                if reward_id in user["claimed"]:
                    return "Ya la has canjeado.", 0
                if ladder_progress(user, ladder) < goal:
                    return "Todavía no la has completado.", 0
                user["claimed"].append(reward_id)
                return None, ladder.reward
    return "Esa recompensa ya no existe.", 0
