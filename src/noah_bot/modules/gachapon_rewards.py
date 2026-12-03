"""Recompensas del gachapon: misiones que se completan solas y se canjean a mano.

- Diarias: cada día salen unas pocas al azar (las mismas para todo el servidor) de una
  lista larga. Dan de 15 a 35 ec según lo difíciles que sean. Se reinician a las 00:00
  (hora de Madrid) y lo que no se canjee ese día se pierde.
- Semanales: escalones que se cuentan de lunes a domingo (rachas de días, manos ganadas,
  tiradas…). El lunes a las 00:00 vuelven a cero y lo no canjeado se pierde.
- Metas: escalones de una sola vez (horas en VC, ecos ahorrados, cosméticos…).
- Temporada: el día que empieza la nueva temporada (lo fija el admin con
  `.nachapon season`), tirar a la ruleta, a la cinta y al gacha. Una vez por temporada;
  se completa ese día, pero se puede canjear hasta que empiece la siguiente.

Las misiones se completan con «eventos»: el almacén llama a `track(user, hoy, evento,
valor)` cada vez que pasa algo (una tirada al rojo, una mano ganada, ecos regalados…) y
aquí se suman en el contador del día y en el de la semana.

Aquí solo hay reglas y datos sobre el diccionario de cada persona (`user` en
`gachapon.json`); el almacén se encarga del bloqueo y de guardar.
"""

import hashlib
import random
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
    reward: int  # 15 fácil · 20-25 normal · 30-35 difícil
    event: str  # contador del día que la completa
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
    event: str = ""  # semanales: contador de la semana (o «run:<días>» para rachas)


GREET_HOURS = (5, 12)  # de 5:00 a 11:59
RUSH_HOURS = (19, 22)  # de 19:00 a 21:59
RUSH_MINUTES = 20
BET_PLAYERS = 3  # gente que tenía que entrar en una apuesta para «Corredor de apuestas» (archivada)
ALLIN_MIN = 10  # «All in» solo cuenta si apuestas al menos esto
DAILY_COUNT = 4  # diarias que salen cada día
DAILY_EASY_MAX = 15  # hasta aquí, fácil (sale una al día)
DAILY_HARD_MIN = 30  # desde aquí, difícil (sale una al día); lo de en medio, normal (salen dos)

DAILY_POOL = (
    # Por estar por el server
    Daily("greet", "☀️", "Buenos días", "Saluda en cualquier canal entre las 5:00 y las 12:00.", 15, "greet", 1),
    Daily("rush", "🌆", "Hora punta", f"Pasa {RUSH_MINUTES} min en VC con alguien entre las 19:00 y las 22:00.", 20, "rush", RUSH_MINUTES, "min"),
    Daily("vc60", "🎙️", "Charlatán", "Pasa 45 min en VC con alguien.", 20, "vc", 45, "min"),
    Daily("vc180", "🎧", "Maratón de VC", "Pasa 2 h en VC con alguien.", 35, "vc", 120, "min"),
    Daily("give20", "🤝", "Generoso", "Dale 10 ec o más a un compañero de una vez.", 20, "give_max", 10, "ec"),
    Daily("give50", "💝", "Mecenas", "Dale 30 ec o más a un compañero de una vez.", 30, "give_max", 30, "ec"),
    Daily("equip", "🪞", "Presumido", "Cambia algo de tu perfil (Personalizar).", 15, "equip", 1),
    # Ruleta
    Daily("allin", "💀", "All in", f"Apuesta todo tu dinero (mínimo {ALLIN_MIN} ec) en la ruleta o el blackjack.", 35, "allin", 1),
    Daily("red3", "🔴", "Fiel al rojo", "Apuesta 2 veces al rojo en la ruleta.", 15, "red", 2, "veces"),
    Daily("red10", "🩸", "Rojo hasta la muerte", "Apuesta 6 veces al rojo en la ruleta.", 25, "red", 6, "veces"),
    Daily("black5", "⚫", "Lado oscuro", "Apuesta 3 veces al negro en la ruleta.", 20, "black", 3, "veces"),
    Daily("green", "🟢", "Fe ciega", "Apuesta al verde en la ruleta.", 15, "green", 1),
    Daily("greenwin", "🍀", "Milagro verde", "Acierta el verde en la ruleta.", 35, "green_win", 1),
    Daily("casino3", "🎰", "Racha", "Gana 2 tiradas de ruleta.", 20, "casino_win", 2, "veces"),
    Daily("lose50", "😭", "Mal día", "Pierde 30 ec en la ruleta o el blackjack (premio de consolación).", 15, "lose", 30, "ec"),
    # Gacha
    Daily("rare", "💙", "Nada mal", "Saca algo raro o mejor en el gacha.", 15, "gacha_rare", 1),
    Daily("epic", "💜", "Algo bueno", "Saca al menos un épico en el gacha.", 30, "gacha_epic", 1),
    Daily("multi", "✨", "Tirada ×5", "Haz una tirada ×5 en el gacha.", 20, "gacha_multi", 1),
    Daily("pack", "🛒", "La oferta", "Compra la oferta de 12 tiradas del gacha.", 25, "buy_pack", 1),
    Daily("buy5", "🛍️", "Compra compulsiva", "Compra 3 tiradas de gacha o más del tirón.", 20, "buy_g_max", 3, "tiradas"),
    Daily("new", "🎨", "Estreno", "Consigue un cosmético, una etiqueta o un objeto nuevo.", 20, "new_item", 1),
    Daily("spend100", "💸", "Derrochador", "Gasta 60 ec en tiradas.", 20, "spend", 60, "ec"),
    # Cinta
    Daily("reel5", "🎞️", "Cinéfilo", "Tira 3 veces a la cinta.", 15, "reel", 3, "tiradas"),
    Daily("reel15", "📽️", "Maratón de cinta", "Tira 10 veces a la cinta.", 25, "reel", 10, "tiradas"),
    Daily("boost", "🚀", "Empujón", "Que te salga un Boost en la cinta.", 25, "boost", 1),
    # Blackjack
    Daily("bj5", "🃏", "Tahúr", "Juega 3 manos de blackjack.", 15, "bj_hand", 3, "manos"),
    Daily("bjwin3", "♠️", "Mano caliente", "Gana 2 manos de blackjack.", 20, "bj_win", 2, "manos"),
    Daily("bjnat", "🂡", "Blackjack", "Saca un blackjack (as y figura de salida).", 30, "bj_natural", 1),
    Daily("bjdouble", "✌️", "Doblar y ganar", "Dobla en el blackjack y gana la mano.", 25, "bj_double_win", 1),
    Daily("bj21", "🎯", "Al límite", "Gana una mano con 21 justos y 3 cartas o más.", 25, "bj_21", 1),
    # Variado
    Daily("games3", "🎲", "De todo un poco", "Juega hoy a 2 juegos distintos (ruleta, cinta, gacha o blackjack).", 20, "games", 2, "juegos"),
)
DAILY_IDS = {d.id: d for d in DAILY_POOL}
# Compatibilidad: diarias de antes que alguien pudo tener a medias hoy.
DAILIES = DAILY_POOL

WEEKLIES = (
    Ladder("stalker", "👀", "Stalker", "Entra en VC con alguien {goal} días seguidos esta semana.", "días", (3, 5, 7), 15, True, "run:vc"),
    Ladder("gamble", "🎲", "Gambleador", "Juega al nachapon {goal} días seguidos esta semana.", "días", (3, 5, 7), 15, True, "run:play"),
    Ladder("early", "🌅", "Madrugador", "Saluda por la mañana {goal} días esta semana.", "días", (3, 5, 7), 15, True, "days:greet"),
    Ladder("wbj", "🃏", "Crupier en apuros", "Gana {goal} manos de blackjack esta semana.", "manos", (10, 25, 50), 20, True, "bj_win"),
    Ladder("wreel", "🎞️", "Cinéfilo", "Tira {goal} veces a la cinta esta semana.", "tiradas", (25, 60, 120), 15, True, "reel"),
    Ladder("wcasino", "🎰", "Ruletero", "Juega {goal} tiradas de ruleta esta semana.", "tiradas", (20, 50, 100), 15, True, "casino"),
    Ladder("wgacha", "✦", "Gachero", "Tira {goal} veces al gacha esta semana.", "tiradas", (15, 40, 80), 20, True, "gacha"),
    Ladder("wnew", "🧩", "Coleccionista", "Consigue {goal} cosas nuevas esta semana (cosméticos, etiquetas u objetos).", "", (3, 6, 10), 25, True, "new_item"),
    Ladder("wgive", "🤲", "Buen compañero", "Regala {goal} ec en total esta semana.", "ec", (50, 150, 300), 20, True, "give"),
    Ladder("wdaily", "📋", "Cumplidor", "Canjea {goal} diarias esta semana.", "diarias", (5, 12, 20), 25, True, "daily_done"),
)
MILESTONES = (
    Ladder("vc", "🎙️", "Horas en VC", "Acumula {goal} h en VC.", "h", (10, 50, 100, 200, 300), 100),
    Ladder("eco", "🪙", "Ahorro", "Llega a tener {goal} ec a la vez.", "ec", (50, 100, 300, 500, 1000), 50),
    Ladder("col", "🎨", "Coleccionista", "Consigue {goal} cosméticos.", "cosméticos", (5, 10, 20, 40), 25),
    Ladder("obj", "🗃️", "Museo", "Consigue {goal} objetos distintos.", "objetos", (5, 15, 30, 60, 100), 40),
    Ladder("red", "🔴", "Todo al rojo", "Apuesta {goal} ec o más al rojo en una sola tirada de la ruleta.", "ec", (100, 300, 500), 35),
    Ladder("nat", "🂡", "Natural", "Saca {goal} blackjacks.", "blackjacks", (5, 15, 40), 30),
)
LADDERS = (*WEEKLIES, *MILESTONES)
# «Corredor de apuestas» se quedó con las apuestas archivadas: no sale, pero lo canjeado se respeta.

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


def todays_dailies(guild_key: str, today: str) -> tuple[Daily, ...]:
    """Las diarias de hoy en un servidor: una fácil, dos normales y una difícil, al azar
    pero iguales para todos (la semilla es el servidor y el día)."""
    seed = int(hashlib.sha1(f"{guild_key}:{today}".encode()).hexdigest()[:12], 16)
    rng = random.Random(seed)
    easy = [d for d in DAILY_POOL if d.reward <= DAILY_EASY_MAX]
    normal = [d for d in DAILY_POOL if DAILY_EASY_MAX < d.reward < DAILY_HARD_MIN]
    hard = [d for d in DAILY_POOL if d.reward >= DAILY_HARD_MIN]
    picked = [rng.choice(easy), *rng.sample(normal, 2), rng.choice(hard)]
    # Que no salgan dos del mismo contador (p. ej. «Fiel al rojo» y «Rojo hasta la muerte»).
    seen: set[str] = set()
    out: list[Daily] = []
    for item in picked:
        if item.event in seen:
            options = [d for d in normal if d.event not in seen and d not in out]
            if not options:
                continue
            item = rng.choice(options)
        seen.add(item.event)
        out.append(item)
    return tuple(out[:DAILY_COUNT])


# ---------------------------------------------------------------------------
# Estado de cada persona


def new_daily(day: str | None = None) -> dict[str, Any]:
    return {"day": day, "ev": {}, "games": [], "claimed": []}


def new_weekly(week: str | None = None) -> dict[str, Any]:
    return {"week": week, "vc": [], "play": [], "greet": [], "ev": {}, "claimed": []}


def new_season(season: str | None = None) -> dict[str, Any]:
    return {"season": season, "played": [], "claimed": False}


def daily(user: dict[str, Any], today: str) -> dict[str, Any]:
    """Las diarias de hoy. Si son de otro día, se empieza de cero."""
    state = user.get("daily")
    if not isinstance(state, dict) or state.get("day") != today:
        state = user["daily"] = new_daily(today)
    ev = state.setdefault("ev", {})
    # Formato antiguo: «greet» y «rush» sueltos.
    for old in ("greet", "rush"):
        if old in state and not isinstance(state[old], dict):
            ev[old] = max(int(ev.get(old, 0)), int(state.pop(old) or 0))
    state.setdefault("games", [])
    state.setdefault("claimed", [])
    return state


def weekly(user: dict[str, Any], today: str) -> dict[str, Any]:
    """Lo de esta semana. Si es de otra semana, se empieza de cero."""
    week = week_key(today)
    state = user.get("weekly")
    if not isinstance(state, dict) or state.get("week") != week:
        state = user["weekly"] = new_weekly(week)
    for key, value in new_weekly(week).items():
        state.setdefault(key, value)
    return state


def mark_day(user: dict[str, Any], today: str, kind: str) -> bool:
    """Apunta que hoy ha estado en VC (`vc`), ha jugado (`play`) o ha saludado (`greet`)."""
    days = weekly(user, today)[kind]
    if today in days:
        return False
    days.append(today)
    return True


def track(user: dict[str, Any], today: str, event: str, value: int = 1, *, how: str = "add") -> None:
    """Suma (`add`) o guarda el máximo (`max`) de un contador del día y de la semana.
    `games` cuenta juegos distintos: `value` es el nombre del juego."""
    day = daily(user, today)
    week = weekly(user, today)
    if event == "games":
        if value not in day["games"]:
            day["games"].append(value)
        day["ev"]["games"] = len(day["games"])
        return
    value = int(value)
    for ev in (day["ev"], week["ev"]):
        if how == "max":
            ev[event] = max(int(ev.get(event, 0)), value)
        else:
            ev[event] = int(ev.get(event, 0)) + value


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
    if not isinstance(state, dict) or state.get("day") != today:
        return new_daily(today)
    view = dict(state)
    ev = dict(state.get("ev", {}))
    for old in ("greet", "rush"):
        if old in state and not isinstance(state[old], dict):
            ev[old] = max(int(ev.get(old, 0)), int(state[old] or 0))
    view["ev"] = ev
    view.setdefault("claimed", [])
    return view


def _weekly_view(user: dict[str, Any], today: str) -> dict[str, Any]:
    state = user.get("weekly")
    week = week_key(today)
    if not isinstance(state, dict) or state.get("week") != week:
        return new_weekly(week)
    return {**new_weekly(week), **state}


def _daily_progress(state: dict[str, Any], item: Daily) -> int:
    return int(state["ev"].get(item.event, 0))


def ladder_progress(user: dict[str, Any], ladder: Ladder, today: str) -> int:
    if ladder.id == "vc":
        return int(user.get("vc_minutes", 0)) // 60
    if ladder.id == "eco":
        return max(int(user.get("peak", 0)), int(user.get("coins", 0)))
    if ladder.id == "col":
        return len(user.get("cosmetics", []))
    if ladder.id == "obj":
        return len(user.get("objects", []))
    if ladder.id == "red":
        return int(user.get("max_red", 0))
    if ladder.id == "host":
        return int(user.get("bets_hosted", 0))
    if ladder.id == "nat":
        return int(user.get("bj_naturals", 0))
    if ladder.weekly:
        state = _weekly_view(user, today)
        if ladder.event.startswith("run:"):
            return longest_run(state[ladder.event[4:]])
        if ladder.event.startswith("days:"):
            return len(set(state[ladder.event[5:]]))
        return int(state["ev"].get(ladder.event, 0))
    return 0


def _claimed(user: dict[str, Any], ladder: Ladder, today: str) -> list[str]:
    return _weekly_view(user, today)["claimed"] if ladder.weekly else user.get("claimed", [])


def tier_id(ladder: Ladder, goal: int) -> str:
    return f"{ladder.id}-{goal}"


def entries(user: dict[str, Any], today: str, season: str | None = None, guild_key: str = "") -> list[dict[str, Any]]:
    """Una fila por diaria de hoy, otra por escalera (su siguiente escalón sin canjear) y
    la de temporada. `kind` es «daily», «weekly», «once» o «season». No cambia nada."""
    state = _daily_view(user, today)
    rows: list[dict[str, Any]] = []
    for item in todays_dailies(guild_key, today):
        progress = min(item.goal, _daily_progress(state, item))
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


def claimable(user: dict[str, Any], today: str, season: str | None = None, guild_key: str = "") -> list[tuple[str, int]]:
    """Todo lo que se puede canjear ahora: (id, ecos)."""
    out: list[tuple[str, int]] = []
    state = _daily_view(user, today)
    for item in todays_dailies(guild_key, today):
        if _daily_progress(state, item) >= item.goal and item.id not in state.get("claimed", []):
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


def claim(user: dict[str, Any], reward_id: str, today: str, season: str | None = None, guild_key: str = "") -> tuple[str | None, int]:
    """Marca como canjeada una recompensa y devuelve (error, ecos). No suma los ecos."""
    if reward_id == SEASON_ID:
        if not _season_done(user, season):
            return "Todavía no la has completado.", 0
        state = user["season"]
        if state["claimed"]:
            return "Ya la has canjeado esta temporada.", 0
        state["claimed"] = True
        return None, SEASON_REWARD
    if reward_id in DAILY_IDS:
        item = DAILY_IDS[reward_id]
        if item not in todays_dailies(guild_key, today):
            return "Esa diaria no es de hoy.", 0
        state = daily(user, today)
        if item.id in state["claimed"]:
            return "Ya la has canjeado hoy.", 0
        if _daily_progress(state, item) < item.goal:
            return "Todavía no la has completado.", 0
        state["claimed"].append(item.id)
        weekly(user, today)["ev"]["daily_done"] = int(weekly(user, today)["ev"].get("daily_done", 0)) + 1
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
