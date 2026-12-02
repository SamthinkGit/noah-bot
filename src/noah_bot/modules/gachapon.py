"""Gachapon: ecos por estar en VC, ruleta, gacha con banner y apuestas con bote común.

Todo se guarda en `gachapon.json`, por servidor:

- `config`: banner, rarezas, premios del gacha y de la ruleta, precios y probabilidades.
  Lo edita el admin desde el panel y cualquiera puede verlo con `.noah gachapon rules`.
- `users`: ecos, minutos en VC, pity, tiradas compradas e inventario de cada persona.
- `bets`: apuestas con su bote, estado y reportes.
- Recompensas (misiones) de cada persona: diarias de hoy (`daily`), rachas de la semana
  (`weekly`), escalones canjeados (`claimed`) y lo que miden las metas: máximo de ecos a
  la vez (`peak`), mayor apuesta al rojo (`max_red`) y apuestas abiertas que se pagaron con
  bastante gente (`bets_hosted`). Ver `gachapon_rewards`.
- `winners` y `banners`: ganadores del destacado y mensajes de banner publicados.

Aquí no hay nada de Discord: solo datos y reglas, para poder probarlo sin el bot.
"""

import copy
import json
import math
import os
import random
import re
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from noah_bot.modules import gachapon_rewards as rw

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
MAX_HISTORY = 200  # últimos resultados (ruleta, cinta y gacha) que se guardan por servidor
MAX_BUY = 100  # tiradas que se pueden comprar de una vez
MAX_BANNERS = 12  # banners por servidor que se mantienen al día
MAX_RARITIES = 8
MAX_REWARDS = 25  # límite de opciones de un desplegable de Discord
DEST_ID = "dest"
CONFIG_VERSION = 5  # 5: las monedas pasan a llamarse ecos
# Dentro de una rareza, parte de las tiradas que son cosmético (el resto, premio normal).
# Con los pesos por defecto: común ≈ 1 de cada 5 tiradas, raro 1/20, épico 1/80,
# legendario 1/400.
DEFAULT_COSMETIC_SHARE = 0.27

# Ruleta de casino: rueda europea (37 casillas). Rojo y negro pagan ×2 y el verde (0),
# ×36: todas las apuestas devuelven de media un 97,3 %, como en un casino.
CASINO_WHEEL = (0, 32, 15, 19, 4, 21, 2, 25, 17, 34, 6, 27, 13, 36, 11, 30, 8, 23, 10, 5, 24, 16, 33, 1, 20, 14, 31, 9, 22, 18, 29, 7, 28, 12, 35, 3, 26)
CASINO_RED = frozenset({1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36})
CASINO_BETS = (5, 10, 25, 50, 100, 250)
CASINO_GREEN_MULT = 36
CASINO_MAX_BET = 1000


def casino_color(number: int) -> str:
    if number == 0:
        return "green"
    return "red" if number in CASINO_RED else "black"

# Cosméticos del perfil. Cada ranura tiene uno de serie (que todos tienen y no sale en
# el gacha). Fondos, marcos, efectos y arquitecturas se dibujan en código; colores y
# títulos los puede crear también el admin.
SLOTS = (
    ("arch", "Arquitectura"),
    ("color", "Color"),
    ("bg", "Fondo"),
    ("frame", "Marco"),
    ("title", "Título"),
    ("fx", "Efecto"),
)
SLOT_NAMES = dict(SLOTS)
CUSTOM_SLOTS = ("color", "title")
DUPLICATE_COINS = (2, 5, 15, 40, 80, 150)  # ecos por repetido según el nivel de rareza
MAX_COSMETICS = 80
_DEFAULT_COSMETICS: tuple[tuple[str, str, str, str, str | None, bool], ...] = (
    # (id, ranura, nombre, rareza, valor, de serie)
    ("arch-cred", "arch", "Credencial", "c", None, True),
    ("arch-vit", "arch", "Vitrina", "r", None, False),
    ("arch-carta", "arch", "Carta", "e", None, False),
    ("col-grafito", "color", "Grafito", "c", "#aab1bd", True),
    ("col-cielo", "color", "Cielo", "c", "#5fb4ff", False),
    ("col-menta", "color", "Menta", "c", "#3fe0a8", False),
    ("col-coral", "color", "Coral", "r", "#ff7a6b", False),
    ("col-lila", "color", "Lila", "r", "#b98cff", False),
    ("col-oro", "color", "Oro", "e", "#f5c451", False),
    ("col-arcoiris", "color", "Arcoíris", "l", "rainbow", False),
    ("bg-liso", "bg", "Liso", "c", None, True),
    ("bg-degradado", "bg", "Degradado", "c", None, False),
    ("bg-estrellas", "bg", "Estrellas", "r", None, False),
    ("bg-reticula", "bg", "Retícula neón", "r", None, False),
    ("bg-aurora", "bg", "Aurora", "e", None, False),
    ("bg-nebulosa", "bg", "Nebulosa", "l", None, False),
    ("fr-aro", "frame", "Aro", "c", None, True),
    ("fr-doble", "frame", "Doble aro", "c", None, False),
    ("fr-orbita", "frame", "Órbita", "r", None, False),
    ("fr-laurel", "frame", "Laurel", "e", None, False),
    ("fr-llamas", "frame", "Llamas", "e", None, False),
    ("fr-corona", "frame", "Corona", "l", None, False),
    ("ti-novato", "title", "Novato", "c", None, True),
    ("ti-charlatan", "title", "Charlatán", "c", None, False),
    ("ti-noct", "title", "Noctámbulo", "r", None, False),
    ("ti-ballena", "title", "Ballena", "e", None, False),
    ("ti-leyenda", "title", "Leyenda del VC", "l", None, False),
    ("fx-none", "fx", "Ninguno", "c", None, True),
    ("fx-brillo", "fx", "Brillo", "r", None, False),
    ("fx-chispas", "fx", "Chispas", "e", None, False),
    ("fx-holo", "fx", "Holográfico", "l", None, False),
)
DEFAULT_LOOK = {slot: cid for cid, slot, _n, _r, _v, default in _DEFAULT_COSMETICS if default}


def _default_cosmetics() -> list[dict[str, Any]]:
    return [
        {"id": cid, "slot": slot, "name": name, "rarity": rarity_id, "value": value, "default": default, "gacha": not default, "custom": False}
        for cid, slot, name, rarity_id, value, default in _DEFAULT_COSMETICS
    ]
REWARD_KINDS = ("coins", "spins", "gacha", "don", "item")
OPEN_STATES = ("open", "review", "frozen")


def today_key() -> str:
    return datetime.now(LOCAL_TIMEZONE).date().isoformat()


def _default_config() -> dict[str, Any]:
    return {
        "banner_name": "Rol Aurora",
        "banner_color": "#f5c451",
        "banner_desc": "",  # texto bajo el nombre del premio en el banner (lo escribe el admin)
        "banner_role_id": None,
        "image_mode": "fondo",  # «fondo» del PNG o imagen «aparte» encima
        "has_image": False,
        "hours": 400,  # horas en VC que cuesta de media el destacado (sin pity)
        "hard_pity": 500,  # tiradas hasta que el destacado es seguro
        "daily_pity": 1.0,  # pity que suma apostar un día
        "spin_price": 3,
        "coins_per_hour": 10,
        "reports_to_freeze": 2,
        "season_start": None,  # «2026-12-14»: día en que empieza la nueva temporada (lo fija el admin)
        "next_id": 100,
        "version": CONFIG_VERSION,
        "rarities": [
            {"id": "c", "name": "Común", "color": "#c3c8d0", "stars": 2, "weight": 74},
            {"id": "r", "name": "Raro", "color": "#4ea1ff", "stars": 3, "weight": 20},
            {"id": "e", "name": "Épico", "color": "#b07cff", "stars": 4, "weight": 5},
            {"id": "l", "name": "Legendario", "color": "#ff9f43", "stars": 5, "weight": 1},
        ],
        "gacha": [
            {"id": 1, "rarity": "c", "icon": "🪙", "name": "2 ecos", "coins": 2},
            {"id": 2, "rarity": "c", "icon": "🪙", "name": "3 ecos", "coins": 3},
            {"id": 3, "rarity": "c", "icon": "🪙", "name": "4 ecos", "coins": 4},
            {"id": 4, "rarity": "r", "icon": "💰", "name": "12 ecos", "coins": 12},
            {"id": 6, "rarity": "e", "icon": "💰", "name": "40 ecos", "coins": 40},
            {"id": 9, "rarity": "l", "icon": "💰", "name": "150 ecos", "coins": 150},
        ],
        "roulette": _default_roulette(),
        "cosmetics": _default_cosmetics(),
        "cosmetic_share": DEFAULT_COSMETIC_SHARE,
    }


def _default_roulette() -> list[dict[str, Any]]:
    """Ruleta a 3 ec: de media devuelve ~2,6 ec por tirada (un 86 %) y nunca da 0."""
    return [
        {"id": 11, "kind": "coins", "mult": 0.34, "weight": 40, "rarity": "c"},  # 1 ec
        {"id": 12, "kind": "coins", "mult": 0.67, "weight": 25, "rarity": "c"},  # 2 ec
        {"id": 13, "kind": "coins", "mult": 1, "weight": 15, "rarity": "c"},  # 3 ec
        {"id": 14, "kind": "coins", "mult": 2, "weight": 8, "rarity": "r"},  # 6 ec
        {"id": 15, "kind": "coins", "mult": 4, "weight": 2.5, "rarity": "e"},  # 12 ec
        {"id": 16, "kind": "coins", "mult": 10, "weight": 0.5, "rarity": "l"},  # 30 ec
        {"id": 17, "kind": "don", "weight": 4, "rarity": "e"},
        {"id": 18, "kind": "spins", "n": 1, "weight": 4.5, "rarity": "r"},
        {"id": 19, "kind": "gacha", "n": 1, "weight": 0.5, "rarity": DEST_ID},
    ]


# Ruleta por defecto de la versión 1 (tirada a 10 ec): si un servidor la sigue teniendo
# sin tocar, se cambia por la nueva al cargar.
_V1_ROULETTE_IDS = [11, 12, 13, 14, 15, 16, 17, 18]


def _to_ecos(text: str) -> str:
    """«150 monedas» → «150 ecos»: nombres guardados de antes de llamar ecos a las monedas."""
    for old, new in (("Monedas", "Ecos"), ("monedas", "ecos"), ("Moneda", "Eco"), ("moneda", "eco")):
        text = re.sub(rf"\b{old}\b", new, text)
    return re.sub(r"\b(\d+)p\b", r"\1 ec", text)


def _migrate_config(cfg: dict[str, Any]) -> bool:
    """Pone al día configs guardadas con versiones anteriores. Devuelve si cambió algo."""
    version = int(cfg.get("version", 1))
    if version >= CONFIG_VERSION:
        return False
    if version < 2 and cfg.get("spin_price") == 10 and [r.get("id") for r in cfg.get("roulette", [])] == _V1_ROULETTE_IDS:
        cfg["spin_price"] = 3
        cfg["roulette"] = _default_roulette()
    if version < 3 and "cosmetics" not in cfg:
        cfg["cosmetics"] = _default_cosmetics()
    if version < 4:
        cfg.setdefault("cosmetic_share", DEFAULT_COSMETIC_SHARE)
    if version < 5:
        for row in [*cfg.get("gacha", []), *cfg.get("roulette", [])]:
            if "name" in row:
                row["name"] = _to_ecos(str(row["name"]))
    cfg["version"] = CONFIG_VERSION
    return True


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
        "cosmetics": [],  # ids conseguidos (los de serie no hace falta guardarlos)
        "equipped": {},  # ranura -> id
        "peak": 0,  # máximo de ecos que ha tenido a la vez (misión de ahorro)
        "claimed": [],  # escalones de recompensas ya canjeados
        "daily": rw.new_daily(),  # misiones diarias de hoy
        "weekly": rw.new_weekly(),  # rachas de esta semana
        "season": rw.new_season(),  # misión de nueva temporada
        "max_red": 0,  # mayor apuesta al rojo en una tirada de la ruleta
        "bets_hosted": 0,  # apuestas abiertas por esta persona que se pagaron con gente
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


def gacha_pool(cfg: dict[str, Any], rarity_id: str) -> list[dict[str, Any]]:
    """Premios de una rareza: los del gacha y los cosméticos que el admin ha metido."""
    prizes = [{"type": "prize", **g} for g in cfg["gacha"] if g["rarity"] == rarity_id]
    looks = [{"type": "cosmetic", **c} for c in cfg.get("cosmetics", []) if c.get("gacha") and not c.get("default") and c["rarity"] == rarity_id]
    return prizes + looks


def gacha_rarities(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Rarezas que pueden salir en el gacha: peso > 0 y al menos un premio."""
    return [r for r in cfg["rarities"] if float(r.get("weight", 0)) > 0 and gacha_pool(cfg, r["id"])]


def cosmetic_share(cfg: dict[str, Any], rarity_id: str) -> float:
    """Parte de las tiradas de una rareza que son cosmético. Si la rareza solo tiene
    cosméticos (o solo premios), es 1 (o 0)."""
    pool = gacha_pool(cfg, rarity_id)
    looks = sum(1 for p in pool if p["type"] == "cosmetic")
    if looks == 0:
        return 0.0
    if looks == len(pool):
        return 1.0
    return max(0.0, min(1.0, float(cfg.get("cosmetic_share", DEFAULT_COSMETIC_SHARE))))


def item_chance(cfg: dict[str, Any], rarity_id: str, kind: str) -> float:
    """Probabilidad por tirada de sacar algo de esa rareza: `kind` «cosmetic» o «prize»
    (la suma de todos los de ese tipo, no de uno en concreto)."""
    share = cosmetic_share(cfg, rarity_id)
    chance = gacha_rarity_chance(cfg, rarity_id)
    return chance * (share if kind == "cosmetic" else 1 - share)


def one_in(chance: float) -> str:
    """«1 de cada 5 tiradas»."""
    if chance <= 0:
        return "nunca"
    n = 1 / chance
    return f"1 de cada {round(n):,}".replace(",", ".") + (" tirada" if round(n) == 1 else " tiradas")


def cosmetic(cfg: dict[str, Any], cosmetic_id: str) -> dict[str, Any] | None:
    return next((c for c in cfg.get("cosmetics", []) if c["id"] == cosmetic_id), None)


def cosmetic_title(item: dict[str, Any]) -> str:
    """«Marco Laurel», «Color Oro»… El título es el propio texto."""
    if item["slot"] == "title":
        return f"Título «{item['name']}»"
    return f"{SLOT_NAMES[item['slot']]} {item['name']}"


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c) and (c.isalnum() or c.isspace())).split())


def find_cosmetics(cfg: dict[str, Any], query: str) -> list[dict[str, Any]]:
    """Busca por nombre («laurel», «Marco Laurel», «titulo noctambulo») sin importar
    tildes ni mayúsculas. Si hay uno exacto, solo ese."""
    wanted = _plain(query)
    if not wanted:
        return []
    items = cfg.get("cosmetics", [])
    exact = [c for c in items if wanted in (_plain(c["name"]), _plain(cosmetic_title(c)), c["id"])]
    if exact:
        return exact
    return [c for c in items if wanted in _plain(cosmetic_title(c))]


def owned_cosmetics(cfg: dict[str, Any], user: dict[str, Any]) -> list[dict[str, Any]]:
    mine = set(user.get("cosmetics", []))
    return [c for c in cfg.get("cosmetics", []) if c.get("default") or c["id"] in mine]


def resolve_look(cfg: dict[str, Any], user: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Lo que lleva equipado en cada ranura. Si falta o ya no existe, el de serie."""
    owned = {c["id"]: c for c in owned_cosmetics(cfg, user)}
    look: dict[str, dict[str, Any]] = {}
    for slot, _label in SLOTS:
        chosen = owned.get(user.get("equipped", {}).get(slot, ""))
        if chosen is None or chosen["slot"] != slot:
            chosen = owned.get(DEFAULT_LOOK[slot]) or next((c for c in owned.values() if c["slot"] == slot), None)
        if chosen is None:
            chosen = {"id": DEFAULT_LOOK[slot], "slot": slot, "name": SLOT_NAMES[slot], "rarity": "c", "value": None}
        look[slot] = chosen
    return look


def duplicate_coins(cfg: dict[str, Any], rarity_id: str) -> int:
    return DUPLICATE_COINS[min(rarity_level(cfg, rarity_id), len(DUPLICATE_COINS) - 1)]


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


def roulette_caption(reward: dict[str, Any], value: int | None = None) -> str:
    """Texto pequeño de la casilla de la cinta."""
    kind = reward["kind"]
    if kind == "coins":
        return "eco" if value == 1 else "ecos"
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
        value = roulette_value(cfg, reward)
        return f"{value} {'eco' if value == 1 else 'ecos'}"
    if kind == "spins":
        n = reward["n"]
        return f"+{n} {'tirada' if n == 1 else 'tiradas'} de cinta"
    if kind == "gacha":
        n = reward["n"]
        return f"{n} {'tirada' if n == 1 else 'tiradas'} de gacha"
    if kind == "don":
        return "Doble o nada"
    return str(reward.get("name", "Premio"))


def is_rare(cfg: dict[str, Any], rarity_id: str) -> bool:
    """Las dos rarezas más altas (incluido el destacado) se anuncian y brillan en la cinta."""
    return rarity_level(cfg, rarity_id) >= len(cfg["rarities"]) - 1


def pack_price(kind: str, amount: int, cfg: dict[str, Any]) -> int:
    if kind == "r":
        return amount * cfg["spin_price"]
    # En el gacha, cada bloque de 12 va a precio de oferta y el resto, sueltas.
    return (amount // PACK_SIZE) * PACK_PRICE + (amount % PACK_SIZE) * PULL_PRICE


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
        # El máximo de ecos de cada uno se apunta aquí: así cuenta venga de donde venga.
        for guild in self._state["guilds"].values():
            for user in guild.get("users", {}).values():
                coins = int(user.get("coins", 0))
                if coins > int(user.get("peak", 0)):
                    user["peak"] = coins
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def _guild(self, guild_id: int) -> dict[str, Any]:
        guild = self._state["guilds"].setdefault(str(guild_id), {})
        if "config" not in guild:
            guild["config"] = _default_config()
        elif _migrate_config(guild["config"]):
            self._save()
        guild.setdefault("users", {})
        guild.setdefault("bets", {})
        guild.setdefault("next_bet", 1)
        guild.setdefault("winners", [])
        guild.setdefault("banners", [])
        guild.setdefault("history", [])
        if not guild.get("ecos"):
            # Una vez por servidor: los premios ya ganados y el historial también hablan de ecos.
            for user in guild["users"].values():
                for row in user.get("inventory", []):
                    row["name"] = _to_ecos(str(row["name"]))
            for row in guild["history"]:
                row["text"] = _to_ecos(str(row["text"]))
            guild["ecos"] = True
            self._save()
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
            used = (
                any(g["rarity"] == rarity_id for g in cfg["gacha"])
                or any(r["rarity"] == rarity_id for r in cfg["roulette"])
                or any(c["rarity"] == rarity_id for c in cfg.get("cosmetics", []))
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

    # -- usuarios y ecos --------------------------------------------------

    def user(self, guild_id: int, user_id: int) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._user(guild_id, user_id))

    def top(self, guild_id: int, limit: int = 10) -> list[tuple[int, int]]:
        with self._lock:
            users = self._guild(guild_id)["users"]
            ranked = sorted(((int(uid), int(u.get("coins", 0))) for uid, u in users.items()), key=lambda x: -x[1])
            return [row for row in ranked if row[1] > 0][:limit]

    def add_vc_minute(self, guild_id: int, user_ids: list[int]) -> None:
        """Un minuto en VC para cada uno. Los ecos se acumulan con decimales."""
        if not user_ids:
            return
        with self._lock:
            # `carry` cuenta en sesentavos de eco: con enteros, 60 min dan justo `coins_per_hour`.
            rate = int(self._guild(guild_id)["config"]["coins_per_hour"])
            now = datetime.now(LOCAL_TIMEZONE)
            rush = rw.in_rush_window(now)
            today = now.date().isoformat()
            for user_id in user_ids:
                user = self._user(guild_id, user_id)
                user["vc_minutes"] += 1
                if rush:
                    rw.daily(user, today)["rush"] += 1
                rw.mark_day(user, today, "vc")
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

    def adjust_coins(self, guild_id: int, user_id: int, op: str, amount: int) -> tuple[int, int]:
        """Ajuste manual de un admin: `op` es «+», «-» o «=». Nunca baja de 0.
        Devuelve (antes, después)."""
        with self._lock:
            user = self._user(guild_id, user_id)
            before = user["coins"]
            if op == "=":
                user["coins"] = max(0, amount)
            elif op == "-":
                user["coins"] = max(0, before - amount)
            else:
                user["coins"] = before + amount
            self._save()
            return before, user["coins"]

    def transfer(self, guild_id: int, sender: int, receiver: int, amount: int) -> str | None:
        with self._lock:
            if amount <= 0:
                return "La cantidad tiene que ser mayor que 0."
            if sender == receiver:
                return "No puedes pasarte ecos a ti mismo."
            source = self._user(guild_id, sender)
            if source["coins"] < amount:
                return f"No tienes {amount} ec. Tienes {source['coins']} ec."
            source["coins"] -= amount
            self._user(guild_id, receiver)["coins"] += amount
            self._save()
            return None

    def buy(self, guild_id: int, user_id: int, kind: str, amount: int) -> str | None:
        """Compra tiradas de ruleta (`r`) o de gacha (`g`)."""
        if kind not in ("r", "g") or not 1 <= amount <= MAX_BUY:
            return f"Puedes comprar de 1 a {MAX_BUY} tiradas de una vez."
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            price = pack_price(kind, amount, cfg)
            user = self._user(guild_id, user_id)
            if user["coins"] < price:
                return f"Te faltan {price - user['coins']} ec."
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

    # -- recompensas -----------------------------------------------------------

    def mark_greeting(self, guild_id: int, user_id: int, now: datetime | None = None) -> bool:
        """Misión «Buenos días». Devuelve True si se acaba de completar."""
        now = now or datetime.now(LOCAL_TIMEZONE)
        if not rw.in_greet_window(now):
            return False
        with self._lock:
            state = rw.daily(self._user(guild_id, user_id), now.date().isoformat())
            if state["greet"]:
                return False
            state["greet"] = 1
            self._save()
            return True

    def season(self, guild_id: int) -> str | None:
        """Día en que empieza la nueva temporada («2026-12-14»), o None."""
        with self._lock:
            return self._guild(guild_id)["config"].get("season_start") or None

    def set_season(self, guild_id: int, day: str | None) -> None:
        with self._lock:
            self._guild(guild_id)["config"]["season_start"] = day
            self._save()

    def _mark_season(self, guild_id: int, user: dict[str, Any], game: str) -> None:
        rw.mark_season(user, today_key(), self._guild(guild_id)["config"].get("season_start"), game)

    def rewards(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return rw.entries(self._user(guild_id, user_id), today_key(), self.season(guild_id))

    def claimable_rewards(self, guild_id: int, user_id: int) -> int:
        with self._lock:
            return len(rw.claimable(self._user(guild_id, user_id), today_key(), self.season(guild_id)))

    def claim_reward(self, guild_id: int, user_id: int, reward_id: str) -> tuple[str | None, int]:
        """Canjea una recompensa. Devuelve (error, ecos cobrados)."""
        with self._lock:
            user = self._user(guild_id, user_id)
            error, amount = rw.claim(user, reward_id, today_key(), self.season(guild_id))
            if error is None:
                user["coins"] += amount
                self._save()
            return error, amount

    def claim_all_rewards(self, guild_id: int, user_id: int) -> tuple[int, int]:
        """Canjea todo lo que esté listo. Devuelve (cuántas, ecos cobrados)."""
        with self._lock:
            user = self._user(guild_id, user_id)
            today, season = today_key(), self.season(guild_id)
            count = total = 0
            for reward_id, _amount in rw.claimable(user, today, season):
                error, amount = rw.claim(user, reward_id, today, season)
                if error is None:
                    count += 1
                    total += amount
            if count:
                user["coins"] += total
                self._save()
            return count, total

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
            rw.mark_day(user, today_key(), "play")
            self._mark_season(guild_id, user, "reel")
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
        premio mínimo, nunca 0). Devuelve (ganó, ecos)."""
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

    # -- ruleta de casino ----------------------------------------------------

    def play_casino(self, guild_id: int, user_id: int, color: str, amount: int, rng: random.Random | None = None) -> dict[str, Any]:
        """Apuesta `amount` a «red», «black» o «green». Cobra, gira y paga al momento."""
        rng = rng or random.Random()
        with self._lock:
            if color not in ("red", "black", "green"):
                return {"error": "Esa apuesta no existe."}
            if amount <= 0:
                return {"error": "La apuesta tiene que ser mayor que 0."}
            if amount > CASINO_MAX_BET:
                return {"error": f"Como mucho se pueden apostar {CASINO_MAX_BET} ec por tirada."}
            user = self._user(guild_id, user_id)
            if user["coins"] < amount:
                return {"error": f"No tienes {amount} ec. Tienes {user['coins']} ec."}
            user["coins"] -= amount
            rw.mark_day(user, today_key(), "play")
            self._mark_season(guild_id, user, "casino")
            if color == "red":
                user["max_red"] = max(int(user["max_red"]), amount)
            number = rng.choice(CASINO_WHEEL)
            landed = casino_color(number)
            won = landed == color
            payout = amount * (CASINO_GREEN_MULT if color == "green" else 2) if won else 0
            user["coins"] += payout
            self._save()
            return {"number": number, "color": landed, "won": won, "payout": payout, "amount": amount, "bet": color}

    # -- gacha ---------------------------------------------------------------

    def roll_gacha(self, guild_id: int, user_id: int, rng: random.Random | None = None) -> dict[str, Any]:
        rng = rng or random.Random()
        with self._lock:
            guild = self._guild(guild_id)
            cfg = guild["config"]
            user = self._user(guild_id, user_id)
            rw.mark_day(user, today_key(), "play")
            self._mark_season(guild_id, user, "gacha")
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
                pool = gacha_pool(cfg, chosen["id"])
                kind = "cosmetic" if rng.random() < cosmetic_share(cfg, chosen["id"]) else "prize"
                item = rng.choice([p for p in pool if p["type"] == kind])
                user["pity"] = pity
                if item["type"] == "cosmetic":
                    # Cosmético: si es nuevo se guarda; si ya lo tenía, se convierte en ecos.
                    is_new = item["id"] not in user["cosmetics"]
                    coins = 0 if is_new else duplicate_coins(cfg, chosen["id"])
                    if is_new:
                        user["cosmetics"].append(item["id"])
                    result = {
                        "rarity": chosen["id"], "icon": "🎨", "name": cosmetic_title(item), "coins": coins,
                        "cosmetic": item["id"], "slot": item["slot"], "new": is_new,
                    }
                else:
                    result = {"rarity": chosen["id"], "icon": item.get("icon", "◆"), "name": item["name"], "coins": int(item.get("coins", 0))}
                user["coins"] += result["coins"]
            keep = rarity_level(cfg, result["rarity"]) >= 2 or result["rarity"] == DEST_ID
            if keep and not (result.get("cosmetic") and not result.get("new")):
                self._add_inventory(user, result["name"], result["rarity"])
            self._save()
            return {**result, "pity": user["pity"], "config": copy.deepcopy(cfg)}

    # -- historial -----------------------------------------------------------

    def add_history(self, guild_id: int, user_id: int, game: str, text: str) -> None:
        """Apunta un resultado. `game` es «casino», «reel» o «gacha»."""
        with self._lock:
            history = self._guild(guild_id)["history"]
            history.insert(0, {"user_id": user_id, "game": game, "text": text, "at": int(time.time())})
            del history[MAX_HISTORY:]
            self._save()

    def history(self, guild_id: int, user_id: int | None = None, limit: int = 12) -> list[dict[str, Any]]:
        """Lo último que ha salido, de todo el mundo o de una persona."""
        with self._lock:
            rows = self._guild(guild_id)["history"]
            if user_id is not None:
                rows = [row for row in rows if row["user_id"] == user_id]
            return copy.deepcopy(rows[:limit])

    def winners(self, guild_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._guild(guild_id)["winners"])

    # -- cosméticos ----------------------------------------------------------

    def equip(self, guild_id: int, user_id: int, slot: str, cosmetic_id: str) -> str | None:
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            user = self._user(guild_id, user_id)
            item = cosmetic(cfg, cosmetic_id)
            if item is None or item["slot"] != slot:
                return "Ese cosmético ya no existe."
            if not item.get("default") and cosmetic_id not in user["cosmetics"]:
                return "Todavía no lo tienes. Sale en el gacha."
            user["equipped"][slot] = cosmetic_id
            self._save()
            return None

    def grant_cosmetic(self, guild_id: int, user_id: int, cosmetic_id: str, give: bool) -> str | None:
        """Un admin da (`give`) o quita un cosmético. Si se lo quita y lo llevaba, vuelve al de serie."""
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            item = cosmetic(cfg, cosmetic_id)
            if item is None:
                return "Ese cosmético no existe."
            if item.get("default"):
                return "Los de serie los tiene todo el mundo: no se pueden dar ni quitar."
            user = self._user(guild_id, user_id)
            owned = cosmetic_id in user["cosmetics"]
            if give:
                if owned:
                    return "Ya lo tiene."
                user["cosmetics"].append(cosmetic_id)
            else:
                if not owned:
                    return "No lo tiene."
                user["cosmetics"].remove(cosmetic_id)
                if user["equipped"].get(item["slot"]) == cosmetic_id:
                    del user["equipped"][item["slot"]]
            self._save()
            return None

    def update_cosmetic(self, guild_id: int, cosmetic_id: str, **fields: Any) -> str | None:
        """El admin cambia la rareza o si entra en el gacha. Los de serie no salen nunca."""
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            item = cosmetic(cfg, cosmetic_id)
            if item is None:
                return "Ese cosmético ya no existe."
            if fields.get("gacha") and item.get("default"):
                return "Los cosméticos de serie los tiene todo el mundo: no pueden salir en el gacha."
            if "rarity" in fields and not any(r["id"] == fields["rarity"] for r in cfg["rarities"]):
                return "Esa rareza no existe."
            item.update(fields)
            self._save()
            return None

    def add_cosmetic(self, guild_id: int, slot: str, name: str, rarity_id: str, value: str | None) -> str | None:
        """Colores y títulos nuevos creados por el admin. Entran directamente en el gacha."""
        with self._lock:
            cfg = self._guild(guild_id)["config"]
            if slot not in CUSTOM_SLOTS:
                return "Solo se pueden crear colores y títulos."
            if len(cfg["cosmetics"]) >= MAX_COSMETICS:
                return f"Como mucho puede haber {MAX_COSMETICS} cosméticos."
            if not any(r["id"] == rarity_id for r in cfg["rarities"]):
                return "Esa rareza no existe."
            if any(c["slot"] == slot and c["name"].lower() == name.lower() for c in cfg["cosmetics"]):
                return f"Ya hay un {SLOT_NAMES[slot].lower()} que se llama así."
            prefix = "col" if slot == "color" else "ti"
            cfg["cosmetics"].append({
                "id": f"{prefix}-x{self._next_id(cfg)}", "slot": slot, "name": name, "rarity": rarity_id,
                "value": value, "default": False, "gacha": True, "custom": True,
            })
            self._save()
            return None

    def delete_cosmetic(self, guild_id: int, cosmetic_id: str) -> str | None:
        """Solo los creados por el admin. Quien lo llevaba vuelve al de serie."""
        with self._lock:
            guild = self._guild(guild_id)
            cfg = guild["config"]
            item = cosmetic(cfg, cosmetic_id)
            if item is None:
                return "Ese cosmético ya no existe."
            if not item.get("custom"):
                return "Los cosméticos del bot no se borran: sácalo del gacha si no quieres que salga."
            cfg["cosmetics"].remove(item)
            for user in guild["users"].values():
                if cosmetic_id in user.get("cosmetics", []):
                    user["cosmetics"].remove(cosmetic_id)
                if user.get("equipped", {}).get(item["slot"]) == cosmetic_id:
                    del user["equipped"][item["slot"]]
            self._save()
            return None

    def coin_rank(self, guild_id: int, user_id: int) -> int | None:
        with self._lock:
            users = self._guild(guild_id)["users"]
            ranked = sorted(users.items(), key=lambda kv: -int(kv[1].get("coins", 0)))
            for index, (uid, data) in enumerate(ranked, start=1):
                if int(uid) == user_id:
                    return index if data.get("coins", 0) > 0 else None
            return None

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
                return f"Tienes {user['coins']} ec."
            user["coins"] -= amount
            rw.mark_day(user, today_key(), "play")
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
                    players = sum(1 for stakes in bet["stakes"].values() if sum(int(v) for v in stakes.values()) > 0)
                    if players >= rw.BET_PLAYERS:
                        self._user(guild_id, int(bet["creator_id"]))["bets_hosted"] += 1
                    changed.append(bet)
            if changed:
                self._save()
            return copy.deepcopy(changed)
