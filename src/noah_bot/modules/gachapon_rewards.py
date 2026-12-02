"""Recompensas del gachapon: misiones que se completan solas y se canjean a mano.

- Diarias: se reinician a las 00:00 (hora de Madrid). Lo que no se canjee ese día se pierde.
- Semanales: rachas de días seguidos dentro de la semana (de lunes a domingo). El lunes
  a las 00:00 vuelven a cero, y lo que no se haya canjeado se pierde.
- Metas: escalones de una sola vez (horas en VC, ecos ahorrados, cosméticos…).
- Temporada: el día que empieza la nueva temporada (lo fija el admin con
  `.nachapon season`), tirar a la ruleta, a la cinta y al gacha. Una vez por temporada;
  se completa ese día, pero se puede canjear hasta que empiece la siguiente.

Cada escalón se canjea una vez (por semana, en las semanales) y se puede canjear
cualquiera que ya se haya alcanzado.

Aquí solo hay reglas y datos sobre el diccionario de cada persona (`user` en
`gachapon.json`); el almacén se encarga del bloqueo y de guardar.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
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
    weekly: bool = False  # True: el progreso y lo canjeado vuelven a cero cada lunes


GREET_HOURS = (5, 12)  # de 5:00 a 11:59
RUSH_HOURS = (19, 22)  # de 19:00 a 21:59
RUSH_MINUTES = 30
BET_PLAYERS = 3  # gente que tiene que entrar en una apuesta para «Corredor de apuestas»

DAILIES = (
    Daily("greet", "☀️", "Buenos días", "Saluda en cualquier canal entre las 5:00 y las 12:00.", 3, 1),
    Daily("rush", "🌆", "Hora punta", f"Pasa {RUSH_MINUTES} min en VC con alguien entre las 19:00 y las 22:00.", 3, RUSH_MINUTES, "min"),
)
WEEKLIES = (
    Ladder("stalker", "👀", "Stalker", "Entra en VC con alguien {goal} días seguidos esta semana.", "días", (3, 5, 7), 3, weekly=True),
    Ladder("gamble", "🎲", "Gambleador", "Juega al nachapon {goal} días seguidos esta semana.", "días", (3, 5, 7), 3, weekly=True),
)
MILESTONES = (
    Ladder("vc", "🎙️", "Horas en VC", "Acumula {goal} h en VC.", "h", (10, 50, 100, 200, 300), 100),
    Ladder("eco", "🪙", "Ahorro", "Llega a tener {goal} ec a la vez.", "ec", (50, 100, 300, 500, 1000), 50),
    Ladder("col", "🎨", "Coleccionista", "Consigue {goal} cosméticos.", "cosméticos", (5, 10, 20), 25),
    Ladder("red", "🔴", "Todo al rojo", "Apuesta {goal} ec o más al rojo en una sola tirada de la ruleta.", "ec", (100, 300, 500), 35),
    Ladder("host", "📢", "Corredor de apuestas", f"Abre una apuesta que se pague con {BET_PLAYERS} o más participantes.", "", (1,), 20),
)
LADDERS = (*WEEKLIES, *MILESTONES)

SEASON_ID = "season"
SEASON_ICON = "🌅"
SEASON_NAME = "Nueva temporada"
SEASON_REWARD = 100
SEASON_GAMES = (("casino", "🎰", "Ruleta"), ("reel", "🎞️", "Cinta"), ("gacha", "✦", "Gacha"))
SEASON_DESC = "El día que empieza la nueva temporada, tira a la ruleta, a la cinta y al gacha."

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


def week_key(today: str) -> str:
    """«2026-W49»: la semana (lunes a domingo) de un día «2026-12-02»."""
    year, week, _ = date.fromisoformat(today).isocalendar()
    return f"{year}-W{week:02d}"


def longest_run(days: list[str]) -> int:
    """Días seguidos más largos de una lista de fechas «2026-12-02»."""
    dates = sorted({date.fromisoformat(d) for d in days})
    best = run = 0
    previous: date | None = None
    for current in dates:
        run = run + 1 if previous is not None and current - previous == timedelta(days=1) else 1
        best = max(best, run)
        previous = current
    return best


# ---------------------------------------------------------------------------
# Estado de cada persona


def new_daily(day: str | None = None) -> dict[str, Any]:
    return {"day": day, "greet": 0, "rush": 0, "claimed": []}


def new_weekly(week: str | None = None) -> dict[str, Any]:
    return {"week": week, "vc": [], "play": [], "claimed": []}


def new_season(season: str | None = None) -> dict[str, Any]:
    return {"season": season, "played": [], "claimed": False}


def daily(user: dict[str, Any], today: str) -> dict[str, Any]:
    """Las diarias de hoy. Si son de otro día, se empieza de cero."""
    state = user.get("daily")
    if not isinstance(state, dict) or state.get("day") != today:
        state = user["daily"] = new_daily(today)
    return state


def weekly(user: dict[str, Any], today: str) -> dict[str, Any]:
    """Las rachas de esta semana. Si son de otra semana, se empieza de cero."""
    week = week_key(today)
    state = user.get("weekly")
    if not isinstance(state, dict) or state.get("week") != week:
        state = user["weekly"] = new_weekly(week)
    return state


def mark_day(user: dict[str, Any], today: str, kind: str) -> bool:
    """Apunta que hoy ha estado en VC (`vc`) o ha jugado (`play`). True si es nuevo."""
    days = weekly(user, today)[kind]
    if today in days:
        return False
    days.append(today)
    return True


def mark_season(user: dict[str, Any], today: str, season: str | None, game: str) -> bool:
    """Apunta una tirada (`casino`, `reel` o `gacha`) si hoy empieza la temporada. True si es nueva."""
    if not season or today != season:
        return False
    state = user.get("season")
    if not isinstance(state, dict) or state.get("season") != season:
        state = user["season"] = new_season(season)
    if game in state["played"]:
        return False
    state["played"].append(game)
    return True


def _season_view(user: dict[str, Any], season: str | None) -> dict[str, Any]:
    state = user.get("season")
    return state if isinstance(state, dict) and season and state.get("season") == season else new_season(season)


def _season_done(user: dict[str, Any], season: str | None) -> bool:
    played = _season_view(user, season)["played"]
    return bool(season) and all(game in played for game, *_ in SEASON_GAMES)


def season_label(season: str) -> str:
    """«2026-12-14» → «14/12/2026»."""
    return date.fromisoformat(season).strftime("%d/%m/%Y")


def _season_entry(user: dict[str, Any], today: str, season: str | None) -> dict[str, Any]:
    state = _season_view(user, season)
    played = state["played"] if season else []
    done = _season_done(user, season)
    games = " · ".join(f"{icon} {name} {'✅' if game in played else '▫️'}" for game, icon, name in SEASON_GAMES)
    if not season:
        note = "Todavía no hay fecha de nueva temporada."
    elif today < season:
        note = f"Empieza el {season_label(season)}."
    elif today > season and not done:
        note = f"⌛ La temporada empezó el {season_label(season)} y no hiciste las tres tiradas."
    else:
        note = ""
    return {
        "id": SEASON_ID, "kind": "season", "icon": SEASON_ICON, "name": SEASON_NAME,
        "desc": f"{SEASON_DESC}\n{games}", "reward": SEASON_REWARD, "goal": len(SEASON_GAMES),
        "progress": len([g for g, *_ in SEASON_GAMES if g in played]), "unit": "tiradas",
        "claimed": bool(state["claimed"]) and bool(season), "ready": done and not state["claimed"],
        "step": 1, "steps": 1, "note": note,
    }


def _daily_view(user: dict[str, Any], today: str) -> dict[str, Any]:
    state = user.get("daily")
    return state if isinstance(state, dict) and state.get("day") == today else new_daily(today)


def _weekly_view(user: dict[str, Any], today: str) -> dict[str, Any]:
    state = user.get("weekly")
    return state if isinstance(state, dict) and state.get("week") == week_key(today) else new_weekly(week_key(today))


def ladder_progress(user: dict[str, Any], ladder: Ladder, today: str) -> int:
    if ladder.id == "vc":
        return int(user.get("vc_minutes", 0)) // 60
    if ladder.id == "eco":
        return max(int(user.get("peak", 0)), int(user.get("coins", 0)))
    if ladder.id == "col":
        return len(user.get("cosmetics", []))
    if ladder.id == "red":
        return int(user.get("max_red", 0))
    if ladder.id == "host":
        return int(user.get("bets_hosted", 0))
    if ladder.id == "stalker":
        return longest_run(_weekly_view(user, today)["vc"])
    if ladder.id == "gamble":
        return longest_run(_weekly_view(user, today)["play"])
    return 0


def _claimed(user: dict[str, Any], ladder: Ladder, today: str) -> list[str]:
    return _weekly_view(user, today)["claimed"] if ladder.weekly else user.get("claimed", [])


def tier_id(ladder: Ladder, goal: int) -> str:
    return f"{ladder.id}-{goal}"


def entries(user: dict[str, Any], today: str, season: str | None = None) -> list[dict[str, Any]]:
    """Una fila por misión diaria, otra por escalera (su siguiente escalón sin canjear) y
    la de temporada. `kind` es «daily», «weekly», «once» o «season». No cambia nada."""
    state = _daily_view(user, today)
    rows: list[dict[str, Any]] = []
    for item in DAILIES:
        progress = min(item.goal, int(state.get(item.id, 0)))
        rows.append({
            "id": item.id, "kind": "daily", "icon": item.icon, "name": item.name, "desc": item.desc,
            "reward": item.reward, "goal": item.goal, "progress": progress, "unit": item.unit,
            "claimed": item.id in state.get("claimed", []), "ready": progress >= item.goal,
        })
    for ladder in LADDERS:
        claimed = set(_claimed(user, ladder, today))
        progress = ladder_progress(user, ladder, today)
        pending = [g for g in ladder.tiers if tier_id(ladder, g) not in claimed]
        goal = pending[0] if pending else ladder.tiers[-1]
        ready = [g for g in pending if progress >= g]
        rows.append({
            "id": tier_id(ladder, goal), "kind": "weekly" if ladder.weekly else "once", "icon": ladder.icon,
            "name": ladder.name, "desc": ladder.desc.format(goal=f"{goal:,}".replace(",", ".")),
            "reward": ladder.reward, "goal": goal, "progress": min(progress, goal), "unit": ladder.unit,
            "claimed": not pending, "ready": bool(ready), "ready_count": len(ready),
            "step": len(ladder.tiers) - len(pending) + (1 if pending else 0), "steps": len(ladder.tiers),
        })
    rows.append(_season_entry(user, today, season))
    return rows


def claimable(user: dict[str, Any], today: str, season: str | None = None) -> list[tuple[str, int]]:
    """Todo lo que se puede canjear ahora: (id, ecos)."""
    out: list[tuple[str, int]] = []
    state = _daily_view(user, today)
    for item in DAILIES:
        if int(state.get(item.id, 0)) >= item.goal and item.id not in state.get("claimed", []):
            out.append((item.id, item.reward))
    for ladder in LADDERS:
        claimed = set(_claimed(user, ladder, today))
        progress = ladder_progress(user, ladder, today)
        for goal in ladder.tiers:
            if progress >= goal and tier_id(ladder, goal) not in claimed:
                out.append((tier_id(ladder, goal), ladder.reward))
    if _season_done(user, season) and not _season_view(user, season)["claimed"]:
        out.append((SEASON_ID, SEASON_REWARD))
    return out


def claim(user: dict[str, Any], reward_id: str, today: str, season: str | None = None) -> tuple[str | None, int]:
    """Marca como canjeada una recompensa y devuelve (error, ecos). No suma los ecos."""
    if reward_id == SEASON_ID:
        if not _season_done(user, season):
            return "Todavía no la has completado.", 0
        state = user["season"]
        if state["claimed"]:
            return "Ya la has canjeado esta temporada.", 0
        state["claimed"] = True
        return None, SEASON_REWARD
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
            if tier_id(ladder, goal) != reward_id:
                continue
            claimed = weekly(user, today)["claimed"] if ladder.weekly else user.setdefault("claimed", [])
            if reward_id in claimed:
                return "Ya la has canjeado esta semana." if ladder.weekly else "Ya la has canjeado.", 0
            if ladder_progress(user, ladder, today) < goal:
                return "Todavía no la has completado.", 0
            claimed.append(reward_id)
            return None, ladder.reward
    return "Esa recompensa ya no existe.", 0
