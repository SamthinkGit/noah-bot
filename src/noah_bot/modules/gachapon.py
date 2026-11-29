"""Gachapon: monedas por estar en VC, ruleta, gacha con banner y apuestas con bote común.

Todo se guarda en `gachapon.json`, por servidor:

- `config`: banner, rarezas, premios del gacha y de la ruleta, precios y probabilidades.
  Lo edita el admin desde el panel y cualquiera puede verlo con `.noah gachapon rules`.
- `users`: monedas, minutos en VC, pity, tiradas compradas e inventario de cada persona.
- `bets`: apuestas con su bote, estado y reportes.
- `winners` y `banners`: ganadores del destacado y mensajes de banner publicados.

Aquí no hay nada de Discord: solo datos y reglas, para poder probarlo sin el bot.
"""

import copy
import json
import math
import os
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from zoneinfo import ZoneInfo

    LOCAL_TIMEZONE = ZoneInfo("Europe/Madrid")
except Exception:  # pragma: no cover - sin tzdata
    LOCAL_TIMEZONE = timezone.utc

PULL_PRICE = 10  # una tirada de gacha
PACK_SIZE = 12  # oferta: 12 tiradas...
PACK_PRICE = 100  # ...por 100
BET_MAX_HOURS = 24
BET_REVIEW_SECONDS = 3600  # tras resolver, 1 h para reportar antes de pagar
MAX_BET_OPTIONS = 4
MAX_INVENTORY = 60
MAX_WINNERS = 20
MAX_BANNERS = 12  # banners por servidor que se mantienen al día
MAX_RARITIES = 8
MAX_REWARDS = 25  # límite de opciones de un desplegable de Discord
DEST_ID = "dest"
REWARD_KINDS = ("coins", "spins", "gacha", "don", "item")
OPEN_STATES = ("open", "review", "frozen")


def today_key() -> str:
    return datetime.now(LOCAL_TIMEZONE).date().isoformat()


def _default_config() -> dict[str, Any]:
    return {
        "banner_name": "Rol Aurora",
        "banner_color": "#f5c451",
        "banner_role_id": None,
        "image_mode": "fondo",  # «fondo» del PNG o imagen «aparte» encima
        "has_image": False,
        "hours": 400,  # horas en VC que cuesta de media el destacado (sin pity)
        "hard_pity": 500,  # tiradas hasta que el destacado es seguro
        "daily_pity": 1.0,  # pity que suma apostar un día
        "spin_price": 10,
        "coins_per_hour": 10,
        "reports_to_freeze": 2,
        "next_id": 100,
        "rarities": [
            {"id": "c", "name": "Común", "color": "#c3c8d0", "stars": 2, "weight": 74},
            {"id": "r", "name": "Raro", "color": "#4ea1ff", "stars": 3, "weight": 20},
            {"id": "e", "name": "Épico", "color": "#b07cff", "stars": 4, "weight": 5},
            {"id": "l", "name": "Legendario", "color": "#ff9f43", "stars": 5, "weight": 1},
        ],
        "gacha": [
            {"id": 1, "rarity": "c", "icon": "🪙", "name": "2 monedas", "coins": 2},
            {"id": 2, "rarity": "c", "icon": "🪙", "name": "3 monedas", "coins": 3},
            {"id": 3, "rarity": "c", "icon": "🪙", "name": "4 monedas", "coins": 4},
            {"id": 4, "rarity": "r", "icon": "💰", "name": "12 monedas", "coins": 12},
            {"id": 5, "rarity": "r", "icon": "🌙", "name": "Reacción exclusiva", "coins": 0},
            {"id": 6, "rarity": "e", "icon": "🏷️", "name": "Título «Afortunado» · 7 d", "coins": 0},
            {"id": 7, "rarity": "e", "icon": "🎨", "name": "Color temporal · 3 d", "coins": 0},
            {"id": 8, "rarity": "l", "icon": "💎", "name": "Color de nombre · 30 d", "coins": 0},
            {"id": 9, "rarity": "l", "icon": "💰", "name": "150 monedas", "coins": 150},
        ],
        "roulette": [
            {"id": 11, "kind": "coins", "mult": 0.5, "weight": 50, "rarity": "c"},
            {"id": 12, "kind": "coins", "mult": 1, "weight": 22, "rarity": "c"},
            {"id": 13, "kind": "coins", "mult": 2, "weight": 12, "rarity": "r"},
            {"id": 14, "kind": "coins", "mult": 3, "weight": 3, "rarity": "e"},
            {"id": 15, "kind": "coins", "mult": 5, "weight": 1, "rarity": "l"},
            {"id": 16, "kind": "don", "weight": 6, "rarity": "e"},
            {"id": 17, "kind": "spins", "n": 1, "weight": 5, "rarity": "r"},
            {"id": 18, "kind": "gacha", "n": 12, "weight": 1, "rarity": DEST_ID},
        ],
    }


def _new_user() -> dict[str, Any]:
    return {
        "coins": 0,
        "vc_minutes": 0,
        "carry": 0.0,
        "pity": 0.0,
        "r_tokens": 0,
        "g_tokens": 0,
        "free_day": None,
        "pity_day": None,
        "inventory": [],
        "won_banner": 0,
    }


# ---------------------------------------------------------------------------
# Rarezas y probabilidades (funciones puras sobre una config)


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    raw = str(value).strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    try:
        number = int(raw[:6], 16)
    except ValueError:
        number = 0xC3C8D0
    return (number >> 16 & 255, number >> 8 & 255, number & 255)


def valid_hex(value: str) -> str | None:
    raw = str(value).strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return None
    try:
        int(raw, 16)
    except ValueError:
        return None
    return f"#{raw.lower()}"


def destacado(cfg: dict[str, Any]) -> dict[str, Any]:
    top_stars = max((int(r["stars"]) for r in cfg["rarities"]), default=4)
    return {"id": DEST_ID, "name": "Destacado", "color": cfg["banner_color"], "stars": min(6, top_stars + 1), "weight": 0}


def levels(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Rarezas de menor a mayor, con el destacado al final."""
    return [*cfg["rarities"], destacado(cfg)]


def rarity(cfg: dict[str, Any], rarity_id: str) -> dict[str, Any]:
    if rarity_id == DEST_ID:
        return destacado(cfg)
    for item in cfg["rarities"]:
        if item["id"] == rarity_id:
            return item
    return cfg["rarities"][0]


def rarity_level(cfg: dict[str, Any], rarity_id: str) -> int:
    if rarity_id == DEST_ID:
        return len(cfg["rarities"])
    for index, item in enumerate(cfg["rarities"]):
        if item["id"] == rarity_id:
            return index
    return 0


def hours_per_pull(cfg: dict[str, Any]) -> float:
    return PULL_PRICE / max(1, cfg["coins_per_hour"])


def base_chance(cfg: dict[str, Any]) -> float:
    """Probabilidad del destacado por tirada sin pity: cuesta `hours` horas de media."""
    return min(1.0, hours_per_pull(cfg) / max(1.0, float(cfg["hours"])))


def chance_at(cfg: dict[str, Any], pity: float) -> float:
    """Desde el 75 % del pity la probabilidad sube en línea recta hasta ser segura."""
    p = base_chance(cfg)
    hard = max(1, int(cfg["hard_pity"]))
    soft = hard * 0.75
    if pity >= soft:
        p += (pity - soft) / max(1.0, hard - soft) * (1 - p)
    if pity >= hard:
        p = 1.0
    return max(0.0, min(1.0, p))


def expected_pulls(cfg: dict[str, Any]) -> float:
    survive, total = 1.0, 0.0
    for n in range(1, int(cfg["hard_pity"]) + 2):
        total += survive
        survive *= 1 - chance_at(cfg, n)
        if survive < 1e-9:
            break
    return total


def expected_hours(cfg: dict[str, Any]) -> float:
    return expected_pulls(cfg) * hours_per_pull(cfg)


def gacha_rarities(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Rarezas que pueden salir en el gacha: peso > 0 y al menos un premio."""
    used = {item["rarity"] for item in cfg["gacha"]}
    return [r for r in cfg["rarities"] if float(r.get("weight", 0)) > 0 and r["id"] in used]


def gacha_rarity_chance(cfg: dict[str, Any], rarity_id: str) -> float:
    if rarity_id == DEST_ID:
        return base_chance(cfg)
    pool = gacha_rarities(cfg)
    total = sum(float(r["weight"]) for r in pool)
    for item in pool:
        if item["id"] == rarity_id and total > 0:
            return (1 - base_chance(cfg)) * float(item["weight"]) / total
    return 0.0


def roulette_total(cfg: dict[str, Any]) -> float:
    return sum(max(0.0, float(r["weight"])) for r in cfg["roulette"]) or 1.0


def roulette_value(cfg: dict[str, Any], reward: dict[str, Any]) -> int:
    if reward["kind"] != "coins":
        return 0
    return max(1, round(float(reward["mult"]) * cfg["spin_price"]))


def roulette_minimum(cfg: dict[str, Any]) -> int:
    values = [roulette_value(cfg, r) for r in cfg["roulette"] if r["kind"] == "coins"]
    return min(values) if values else max(1, cfg["spin_price"] // 2)


def roulette_label(cfg: dict[str, Any], reward: dict[str, Any]) -> str:
    """Texto grande de la casilla de la cinta."""
    kind = reward["kind"]
    if kind == "coins":
        return str(roulette_value(cfg, reward))
    if kind in ("spins", "gacha"):
        return f"+{reward['n']}"
    if kind == "don":
        return "2×"
    return "?"


def roulette_caption(reward: dict[str, Any]) -> str:
    """Texto pequeño de la casilla de la cinta."""
    kind = reward["kind"]
    if kind == "coins":
        return "monedas"
    if kind == "spins":
        return "tirada" if reward["n"] == 1 else "tiradas"
    if kind == "gacha":
        return "gacha"
    if kind == "don":
        return "o mínimo"
    return str(reward.get("name", "premio"))[:12]


def roulette_name(cfg: dict[str, Any], reward: dict[str, Any]) -> str:
    kind = reward["kind"]
    if kind == "coins":
        return f"{roulette_value(cfg, reward)} monedas"
    if kind == "spins":
        n = reward["n"]
        return f"+{n} {'tirada' if n == 1 else 'tiradas'} de ruleta"
    if kind == "gacha":
        return f"{reward['n']} tiradas de gacha"
    if kind == "don":
        return "Doble o nada"
    return str(reward.get("name", "Premio"))


def is_rare(cfg: dict[str, Any], rarity_id: str) -> bool:
    """Las dos rarezas más altas (incluido el destacado) se anuncian y brillan en la cinta."""
    return rarity_level(cfg, rarity_id) >= len(cfg["rarities"]) - 1


def pack_price(kind: str, amount: int, cfg: dict[str, Any]) -> int:
    if kind == "r":
        return amount * cfg["spin_price"]
    if amount == PACK_SIZE:
        return PACK_PRICE
    return amount * PULL_PRICE


def bet_pools(bet: dict[str, Any]) -> list[int]:
    pools = [0] * len(bet["options"])
    for stakes in bet["stakes"].values():
        for option, amount in stakes.items():
            index = int(option)
            if 0 <= index < len(pools):
                pools[index] += int(amount)
    return pools


def bet_payouts(bet: dict[str, Any]) -> dict[str, int]:
    """Reparto del bote: quien acertó se lo lleva en proporción a lo que puso.
    Si nadie acertó, cada uno recupera lo suyo."""
    pools = bet_pools(bet)
    total = sum(pools)
    winner = bet.get("winner")
    if winner is None or not (0 <= winner < len(pools)) or pools[winner] == 0:
        return {uid: sum(int(v) for v in stakes.values()) for uid, stakes in bet["stakes"].items()}
    winners = {uid: int(stakes.get(str(winner), 0)) for uid, stakes in bet["stakes"].items()}
    winners = {uid: amount for uid, amount in winners.items() if amount > 0}
    payouts = {uid: math.floor(amount * total / pools[winner]) for uid, amount in winners.items()}
    leftover = total - sum(payouts.values())
    if leftover > 0 and payouts:
        biggest = max(winners, key=lambda uid: (winners[uid], uid))
        payouts[biggest] += leftover
    return payouts


# ---------------------------------------------------------------------------
# Almacén


class GachaponStore:
    def __init__(self, json_path: str = "gachapon.json", media_dir: str = "gachapon_media") -> None:
        self._path = Path(json_path)
        self.media_dir = Path(media_dir)
        self._lock = threading.RLock()
        self._state = self._load()

    # -- disco -------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        state: dict[str, Any] = {}
        if self._path.exists():
            try:
                state = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                state = {}
        state.setdefault("guilds", {})
        return state

    def _save(self) -> None:
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def _guild(self, guild_id: int) -> dict[str, Any]:
        guild = self._state["guilds"].setdefault(str(guild_id), {})
        if "config" not in guild:
            guild["config"] = _default_config()
        guild.setdefault("users", {})
        guild.setdefault("bets", {})
        guild.setdefault("next_bet", 1)
        guild.setdefault("winners", [])
        guild.setdefault("banners", [])
        return guild

    def _user(self, guild_id: int, user_id: int) -> dict[str, Any]:
        users = self._guild(guild_id)["users"]
        user = users.get(str(user_id))
        if user is None:
            user = users[str(user_id)] = _new_user()
        for key, value in _new_user().items():
            user.setdefault(key, copy.deepcopy(value))
        return user

    def guild_ids(self) -> list[int]:
        with self._lock:
            return [int(guild_id) for guild_id in self._state["guilds"]]

    # -- config ------------------------------------------------------------

    def config(self, guild_id: int) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._guild(guild_id)["config"])

    def update_config(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            cfg.update(fields)
            self._save()
            return copy.deepcopy(cfg)

    def _next_id(self, cfg: dict[str, Any]) -> int:
        value = int(cfg.get("next_id", 100))
        cfg["next_id"] = value + 1
        return value

    def image_path(self, guild_id: int) -> Path:
        return self.media_dir / f"{guild_id}.png"

    def save_image(self, guild_id: int, png: bytes) -> None:
        with self._lock:
            self.media_dir.mkdir(parents=True, exist_ok=True)
            self.image_path(guild_id).write_bytes(png)
            self._guild(guild_id)["config"]["has_image"] = True
            self._save()

    def remove_image(self, guild_id: int) -> None:
        with self._lock:
            path = self.image_path(guild_id)
            if path.exists():
                path.unlink()
            self._guild(guild_id)["config"]["has_image"] = False
            self._save()

    def image_bytes(self, guild_id: int) -> bytes | None:
        with self._lock:
            if not self._guild(guild_id)["config"].get("has_image"):
                return None
            path = self.image_path(guild_id)
            return path.read_bytes() if path.exists() else None

    # rarezas ---------------------------------------------------------------

    def save_rarity(self, guild_id: int, rarity_id: str | None, data: dict[str, Any]) -> str | None:
        """Crea o edita una rareza. Devuelve un error si no se puede."""
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            if rarity_id is None:
                if len(cfg["rarities"]) >= MAX_RARITIES:
                    return f"Como mucho puede haber {MAX_RARITIES} rarezas."
                cfg["rarities"].append({"id": f"x{self._next_id(cfg)}", **data})
            else:
                target = next((r for r in cfg["rarities"] if r["id"] == rarity_id), None)
                if target is None:
                    return "Esa rareza ya no existe."
                target.update(data)
            self._save()
            return None

    def delete_rarity(self, guild_id: int, rarity_id: str) -> str | None:
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            target = next((r for r in cfg["rarities"] if r["id"] == rarity_id), None)
            if target is None:
                return "Esa rareza ya no existe."
            if len(cfg["rarities"]) <= 1:
                return "Tiene que quedar al menos una rareza."
            used = any(g["rarity"] == rarity_id for g in cfg["gacha"]) or any(
                r["rarity"] == rarity_id for r in cfg["roulette"]
            )
            if used:
                return f"«{target['name']}» tiene recompensas. Pásalas a otra rareza antes de borrarla."
            cfg["rarities"].remove(target)
            self._save()
            return None

    def move_rarity(self, guild_id: int, rarity_id: str, step: int) -> None:
        with self._lock:
            rarities = self._guild(guild_id)["config"]["rarities"]
            index = next((i for i, r in enumerate(rarities) if r["id"] == rarity_id), None)
            if index is None:
                return
            other = index + step
            if 0 <= other < len(rarities):
                rarities[index], rarities[other] = rarities[other], rarities[index]
                self._save()

    # premios del gacha y de la ruleta ---------------------------------------

    def save_reward(self, guild_id: int, table: str, reward_id: int | None, data: dict[str, Any]) -> str | None:
        """`table` es «gacha» o «roulette»."""
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            rows = cfg[table]
            if reward_id is None:
                if len(rows) >= MAX_REWARDS:
                    return f"Como mucho puede haber {MAX_REWARDS} recompensas."
                rows.append({"id": self._next_id(cfg), **data})
            else:
                target = next((r for r in rows if r["id"] == reward_id), None)
                if target is None:
                    return "Esa recompensa ya no existe."
                for key in ("mult", "n", "name", "icon", "coins"):
                    target.pop(key, None)
                target.update(data)
            self._save()
            return None

    def delete_reward(self, guild_id: int, table: str, reward_id: int) -> str | None:
        with self._lock:
            rows = self._guild(guild_id)["config"][table]
            target = next((r for r in rows if r["id"] == reward_id), None)
            if target is None:
                return "Esa recompensa ya no existe."
            minimum = 2 if table == "roulette" else 1
            if len(rows) <= minimum:
                return "La ruleta necesita al menos dos recompensas." if table == "roulette" else "El gacha necesita al menos una recompensa."
            rows.remove(target)
            self._save()
            return None

    # -- usuarios y monedas --------------------------------------------------

    def user(self, guild_id: int, user_id: int) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._user(guild_id, user_id))

    def top(self, guild_id: int, limit: int = 10) -> list[tuple[int, int]]:
        with self._lock:
            users = self._guild(guild_id)["users"]
            ranked = sorted(((int(uid), int(u.get("coins", 0))) for uid, u in users.items()), key=lambda x: -x[1])
            return [row for row in ranked if row[1] > 0][:limit]

    def add_vc_minute(self, guild_id: int, user_ids: list[int]) -> None:
        """Un minuto en VC para cada uno. Las monedas se acumulan con decimales."""
        if not user_ids:
            return
        with self._lock:
            # `carry` cuenta en sesentavos de moneda: con enteros, 60 min dan justo `coins_per_hour`.
            rate = int(self._guild(guild_id)["config"]["coins_per_hour"])
            for user_id in user_ids:
                user = self._user(guild_id, user_id)
                user["vc_minutes"] += 1
                user["carry"] = int(user["carry"]) + rate
                whole, user["carry"] = divmod(user["carry"], 60)
                user["coins"] += whole
            self._save()

    def add_coins(self, guild_id: int, user_id: int, amount: int) -> int:
        with self._lock:
            user = self._user(guild_id, user_id)
            user["coins"] = max(0, user["coins"] + int(amount))
            self._save()
            return user["coins"]

    def transfer(self, guild_id: int, sender: int, receiver: int, amount: int) -> str | None:
        with self._lock:
            if amount <= 0:
                return "La cantidad tiene que ser mayor que 0."
            if sender == receiver:
                return "No puedes pasarte monedas a ti mismo."
            source = self._user(guild_id, sender)
            if source["coins"] < amount:
                return f"No tienes {amount}p. Tienes {source['coins']}p."
            source["coins"] -= amount
            self._user(guild_id, receiver)["coins"] += amount
            self._save()
            return None

    def buy(self, guild_id: int, user_id: int, kind: str, amount: int) -> str | None:
        """Compra tiradas de ruleta (`r`) o de gacha (`g`)."""
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            price = pack_price(kind, amount, cfg)
            user = self._user(guild_id, user_id)
            if user["coins"] < price:
                return f"Te faltan {price - user['coins']}p."
            user["coins"] -= price
            user["r_tokens" if kind == "r" else "g_tokens"] += amount
            self._save()
            return None

    def claim_free_spin(self, guild_id: int, user_id: int) -> bool:
        """La primera tirada de ruleta del día es gratis."""
        with self._lock:
            user = self._user(guild_id, user_id)
            today = today_key()
            if user["free_day"] == today:
                return False
            user["free_day"] = today
            user["r_tokens"] += 1
            self._save()
            return True

    def claim_daily_pity(self, guild_id: int, user_id: int) -> float:
        """Apostar un día (ruleta o apuesta) suma un poco de pity. Devuelve lo sumado."""
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            user = self._user(guild_id, user_id)
            today = today_key()
            amount = float(cfg["daily_pity"])
            if user["pity_day"] == today or amount <= 0:
                return 0.0
            user["pity_day"] = today
            user["pity"] = min(float(cfg["hard_pity"]), float(user["pity"]) + amount)
            self._save()
            return amount

    def take_token(self, guild_id: int, user_id: int, kind: str) -> bool:
        with self._lock:
            user = self._user(guild_id, user_id)
            key = "r_tokens" if kind == "r" else "g_tokens"
            if user[key] <= 0:
                return False
            user[key] -= 1
            self._save()
            return True

    def _add_inventory(self, user: dict[str, Any], name: str, rarity_id: str) -> None:
        user["inventory"].insert(0, {"name": name, "rarity": rarity_id, "at": int(time.time())})
        del user["inventory"][MAX_INVENTORY:]

    # -- ruleta --------------------------------------------------------------

    def roll_roulette(self, guild_id: int, user_id: int, rng: random.Random | None = None) -> dict[str, Any]:
        """Elige un premio y lo aplica (salvo doble o nada, que espera a que la persona
        decida). Devuelve el premio y la config del momento para dibujarlo."""
        rng = rng or random.Random()
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            rewards = cfg["roulette"]
            pick = rng.random() * roulette_total(cfg)
            reward = rewards[0]
            for row in rewards:
                pick -= max(0.0, float(row["weight"]))
                if pick < 0:
                    reward = row
                    break
            user = self._user(guild_id, user_id)
            kind = reward["kind"]
            if kind == "coins":
                user["coins"] += roulette_value(cfg, reward)
            elif kind == "spins":
                user["r_tokens"] += int(reward["n"])
            elif kind == "gacha":
                user["g_tokens"] += int(reward["n"])
            elif kind == "item":
                self._add_inventory(user, str(reward.get("name", "Premio")), reward["rarity"])
            self._save()
            return {"reward": copy.deepcopy(reward), "config": copy.deepcopy(cfg)}

    def settle_double(self, guild_id: int, user_id: int, flip: bool, rng: random.Random | None = None) -> tuple[bool, int]:
        """Doble o nada: cobrar el precio de la tirada o lanzar la moneda (doble o el
        premio mínimo, nunca 0). Devuelve (ganó, monedas)."""
        rng = rng or random.Random()
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            user = self._user(guild_id, user_id)
            if not flip:
                amount, won = cfg["spin_price"], True
            else:
                won = rng.random() < 0.5
                amount = cfg["spin_price"] * 2 if won else roulette_minimum(cfg)
            user["coins"] += amount
            self._save()
            return won, amount

    # -- gacha ---------------------------------------------------------------

    def roll_gacha(self, guild_id: int, user_id: int, rng: random.Random | None = None) -> dict[str, Any]:
        rng = rng or random.Random()
        with self._lock:
            guild = self._guild(guild_id)
            cfg = guild["config"]
            user = self._user(guild_id, user_id)
            pity = float(user["pity"]) + 1
            result: dict[str, Any]
            if rng.random() < chance_at(cfg, pity) or not gacha_rarities(cfg):
                result = {"rarity": DEST_ID, "icon": "✦", "name": cfg["banner_name"], "coins": 0}
                user["pity"] = 0.0
                user["won_banner"] += 1
                guild["winners"].insert(0, {"user_id": user_id, "at": int(time.time()), "prize": cfg["banner_name"]})
                del guild["winners"][MAX_WINNERS:]
            else:
                pool = gacha_rarities(cfg)
                pick = rng.random() * sum(float(r["weight"]) for r in pool)
                chosen = pool[-1]
                for row in pool:
                    pick -= float(row["weight"])
                    if pick < 0:
                        chosen = row
                        break
                item = rng.choice([g for g in cfg["gacha"] if g["rarity"] == chosen["id"]])
                result = {"rarity": chosen["id"], "icon": item.get("icon", "◆"), "name": item["name"], "coins": int(item.get("coins", 0))}
                user["pity"] = pity
                user["coins"] += result["coins"]
            if rarity_level(cfg, result["rarity"]) >= 2 or result["rarity"] == DEST_ID:
                self._add_inventory(user, result["name"], result["rarity"])
            self._save()
            return {**result, "pity": user["pity"], "config": copy.deepcopy(cfg)}

    def winners(self, guild_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._guild(guild_id)["winners"])

    # -- banners publicados --------------------------------------------------

    def add_banner(self, guild_id: int, channel_id: int, message_id: int) -> None:
        with self._lock:
            banners = self._guild(guild_id)["banners"]
            banners.append({"channel_id": channel_id, "message_id": message_id})
            del banners[:-MAX_BANNERS]
            self._save()

    def remove_banner(self, guild_id: int, message_id: int) -> None:
        with self._lock:
            banners = self._guild(guild_id)["banners"]
            kept = [b for b in banners if b["message_id"] != message_id]
            if len(kept) != len(banners):
                self._guild(guild_id)["banners"] = kept
                self._save()

    def banners(self, guild_id: int) -> list[dict[str, int]]:
        with self._lock:
            return copy.deepcopy(self._guild(guild_id)["banners"])

    def is_banner(self, guild_id: int, message_id: int) -> bool:
        with self._lock:
            return any(b["message_id"] == message_id for b in self._guild(guild_id)["banners"])

    # -- apuestas ------------------------------------------------------------

    def bet(self, guild_id: int, bet_id: int) -> dict[str, Any] | None:
        with self._lock:
            bet = self._guild(guild_id)["bets"].get(str(bet_id))
            return copy.deepcopy(bet) if bet else None

    def bets(self, guild_id: int, states: tuple[str, ...] = OPEN_STATES) -> list[dict[str, Any]]:
        with self._lock:
            rows = [b for b in self._guild(guild_id)["bets"].values() if b["state"] in states]
            return copy.deepcopy(sorted(rows, key=lambda b: b["id"]))

    def create_bet(self, guild_id: int, creator_id: int, title: str, options: list[str], hours: int) -> dict[str, Any]:
        with self._lock:
            guild = self._guild(guild_id)
            bet_id = guild["next_bet"]
            guild["next_bet"] += 1
            now = int(time.time())
            bet = {
                "id": bet_id,
                "title": title,
                "creator_id": creator_id,
                "options": options,
                "stakes": {},
                "state": "open",
                "created_at": now,
                "deadline": now + min(BET_MAX_HOURS, max(1, hours)) * 3600,
                "winner": None,
                "review_until": None,
                "reports": [],
                "prev_state": None,
                "payouts": {},
                "channel_id": None,
                "message_id": None,
            }
            guild["bets"][str(bet_id)] = bet
            self._save()
            return copy.deepcopy(bet)

    def set_bet_message(self, guild_id: int, bet_id: int, channel_id: int, message_id: int) -> None:
        with self._lock:
            bet = self._guild(guild_id)["bets"].get(str(bet_id))
            if bet is not None:
                bet["channel_id"], bet["message_id"] = channel_id, message_id
                self._save()

    def place_bet(self, guild_id: int, bet_id: int, user_id: int, option: int, amount: int) -> str | None:
        with self._lock:
            bet = self._guild(guild_id)["bets"].get(str(bet_id))
            if bet is None:
                return "Esa apuesta ya no existe."
            if bet["state"] != "open" or time.time() >= bet["deadline"]:
                return "Esta apuesta ya no admite más dinero."
            if user_id == bet["creator_id"]:
                return "Quien abre la apuesta no puede apostar en ella."
            if not 0 <= option < len(bet["options"]):
                return "Esa opción no existe."
            if amount <= 0:
                return "La cantidad tiene que ser mayor que 0."
            user = self._user(guild_id, user_id)
            if user["coins"] < amount:
                return f"Tienes {user['coins']}p."
            user["coins"] -= amount
            stakes = bet["stakes"].setdefault(str(user_id), {})
            stakes[str(option)] = int(stakes.get(str(option), 0)) + amount
            self._save()
            return None

    def resolve_bet(self, guild_id: int, bet_id: int, user_id: int, option: int) -> str | None:
        with self._lock:
            bet = self._guild(guild_id)["bets"].get(str(bet_id))
            if bet is None:
                return "Esa apuesta ya no existe."
            if user_id != bet["creator_id"]:
                return "Solo quien abrió la apuesta puede resolverla."
            if bet["state"] != "open":
                return "Esta apuesta ya no está abierta."
            if not 0 <= option < len(bet["options"]):
                return "Esa opción no existe."
            bet["state"] = "review"
            bet["winner"] = option
            bet["review_until"] = int(time.time()) + BET_REVIEW_SECONDS
            self._save()
            return None

    def _refund(self, guild_id: int, bet: dict[str, Any]) -> dict[str, int]:
        refunds: dict[str, int] = {}
        for uid, stakes in bet["stakes"].items():
            amount = sum(int(v) for v in stakes.values())
            if amount:
                self._user(guild_id, int(uid))["coins"] += amount
                refunds[uid] = amount
        bet["payouts"] = refunds
        return refunds

    def cancel_bet(self, guild_id: int, bet_id: int, user_id: int) -> str | None:
        with self._lock:
            bet = self._guild(guild_id)["bets"].get(str(bet_id))
            if bet is None:
                return "Esa apuesta ya no existe."
            if user_id != bet["creator_id"]:
                return "Solo quien abrió la apuesta puede cancelarla."
            if bet["state"] != "open":
                return "Solo se puede cancelar mientras está abierta."
            self._refund(guild_id, bet)
            bet["state"] = "cancelled"
            self._save()
            return None

    def report_bet(self, guild_id: int, bet_id: int, user_id: int) -> tuple[str | None, bool]:
        """Devuelve (error, se ha bloqueado ahora)."""
        with self._lock:
            guild = self._guild(guild_id)
            bet = guild["bets"].get(str(bet_id))
            if bet is None:
                return "Esa apuesta ya no existe.", False
            if bet["state"] not in ("open", "review"):
                return "Esta apuesta ya no se puede reportar.", False
            if user_id == bet["creator_id"]:
                return "No puedes reportar tu propia apuesta.", False
            if user_id in bet["reports"]:
                return "Ya la has reportado.", False
            bet["reports"].append(user_id)
            frozen = len(bet["reports"]) >= int(guild["config"]["reports_to_freeze"])
            if frozen:
                bet["prev_state"] = bet["state"]
                bet["state"] = "frozen"
            self._save()
            return None, frozen

    def unlock_bet(self, guild_id: int, bet_id: int) -> str | None:
        with self._lock:
            bet = self._guild(guild_id)["bets"].get(str(bet_id))
            if bet is None or bet["state"] != "frozen":
                return "Esta apuesta no está bloqueada."
            bet["state"] = bet.get("prev_state") or "open"
            bet["reports"] = []
            if bet["state"] == "review":
                # El admin ya la ha revisado: se paga sin esperar más.
                bet["review_until"] = int(time.time())
            self._save()
            return None

    def refund_bet(self, guild_id: int, bet_id: int) -> str | None:
        with self._lock:
            bet = self._guild(guild_id)["bets"].get(str(bet_id))
            if bet is None or bet["state"] not in OPEN_STATES:
                return "Esta apuesta ya está cerrada."
            self._refund(guild_id, bet)
            bet["state"] = "refunded"
            self._save()
            return None

    def settle_due_bets(self, guild_id: int, now: float | None = None) -> list[dict[str, Any]]:
        """Paga las apuestas cuya revisión terminó y devuelve el dinero de las que
        caducaron sin resolver. Devuelve las apuestas que han cambiado."""
        now = time.time() if now is None else now
        changed: list[dict[str, Any]] = []
        with self._lock:
            for bet in self._guild(guild_id)["bets"].values():
                if bet["state"] == "open" and now >= bet["deadline"]:
                    self._refund(guild_id, bet)
                    bet["state"] = "expired"
                    changed.append(bet)
                elif bet["state"] == "review" and bet["review_until"] is not None and now >= bet["review_until"]:
                    payouts = bet_payouts(bet)
                    for uid, amount in payouts.items():
                        self._user(guild_id, int(uid))["coins"] += amount
                    bet["payouts"] = payouts
                    bet["state"] = "paid"
                    changed.append(bet)
            if changed:
                self._save()
            return copy.deepcopy(changed)
