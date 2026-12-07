"""Objetos coleccionables del gachapon y etiquetas generadas.

Objetos
-------
Cosas frikis (personajes de anime, agentes de Valorant, objetos de Dark Souls…) que salen
en el gacha y se guardan en la colección de cada persona. Si te vuelve a tocar uno que ya
tienes, se cambia por ecos.

Las imágenes no van en el repositorio: cada objeto dice de dónde sacarla (`src`) y el bot
la descarga la primera vez y la guarda en `gachapon_media/objects/<id>.png`. Fuentes:

- `pokemon:<n>`: arte oficial de la PokéAPI (por número de la Pokédex).
- `valorant:<agente>` y `valorant-weapon:<arma>`: valorant-api.com.
- `lol:<campeón>`: Data Dragon de League of Legends.
- `jikan:<personaje>`: MyAnimeList a través de Jikan (el más popular con ese nombre).
- `fandom:<wiki>:<página>`: imagen principal de una página de una wiki de Fandom.
- `wiki:<página>`: imagen principal de un artículo de la Wikipedia en inglés.
- `url:<dirección>`: una imagen directa (también la que pone un admin a mano).

Si una imagen no se puede bajar, el objeto se dibuja con su inicial y el admin puede
ponerle otra dirección desde el panel.

Etiquetas generadas
-------------------
Etiquetas del perfil hechas al vuelo con nombres de gente y canales del servidor:
«Aniquila-miaws», «El rey de la cartelera»… Ver `generate_tag`.
"""

import io
import json
import logging
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

USER_AGENT = "noah-bot-gachapon/1.0 (bot de Discord)"
IMAGE_SIZE = 256
DUPLICATE_OBJECT_COINS = (3, 8, 20, 50, 100, 200)  # ecos por objeto repetido según el nivel de rareza

# (id, nombre, colección, rareza, fuente)
_CATALOG: tuple[tuple[str, str, str, str, str], ...] = (
    # Pokémon
    ("pkm-129", "Magikarp", "Pokémon", "c", "pokemon:129"),
    ("pkm-54", "Psyduck", "Pokémon", "c", "pokemon:54"),
    ("pkm-132", "Ditto", "Pokémon", "c", "pokemon:132"),
    ("pkm-133", "Eevee", "Pokémon", "c", "pokemon:133"),
    ("pkm-1", "Bulbasaur", "Pokémon", "c", "pokemon:1"),
    ("pkm-25", "Pikachu", "Pokémon", "r", "pokemon:25"),
    ("pkm-143", "Snorlax", "Pokémon", "r", "pokemon:143"),
    ("pkm-94", "Gengar", "Pokémon", "r", "pokemon:94"),
    ("pkm-448", "Lucario", "Pokémon", "r", "pokemon:448"),
    ("pkm-6", "Charizard", "Pokémon", "e", "pokemon:6"),
    ("pkm-130", "Gyarados", "Pokémon", "e", "pokemon:130"),
    ("pkm-778", "Mimikyu", "Pokémon", "e", "pokemon:778"),
    ("pkm-150", "Mewtwo", "Pokémon", "l", "pokemon:150"),
    ("pkm-384", "Rayquaza", "Pokémon", "l", "pokemon:384"),
    # Valorant
    ("val-sage", "Sage", "Valorant", "c", "valorant:Sage"),
    ("val-phoenix", "Phoenix", "Valorant", "c", "valorant:Phoenix"),
    ("val-sova", "Sova", "Valorant", "c", "valorant:Sova"),
    ("val-brim", "Brimstone", "Valorant", "c", "valorant:Brimstone"),
    ("val-cypher", "Cypher", "Valorant", "c", "valorant:Cypher"),
    ("val-jett", "Jett", "Valorant", "r", "valorant:Jett"),
    ("val-omen", "Omen", "Valorant", "r", "valorant:Omen"),
    ("val-raze", "Raze", "Valorant", "r", "valorant:Raze"),
    ("val-killjoy", "Killjoy", "Valorant", "r", "valorant:Killjoy"),
    ("val-neon", "Neon", "Valorant", "r", "valorant:Neon"),
    ("val-reyna", "Reyna", "Valorant", "e", "valorant:Reyna"),
    ("val-viper", "Viper", "Valorant", "e", "valorant:Viper"),
    ("val-chamber", "Chamber", "Valorant", "e", "valorant:Chamber"),
    ("val-classic", "Classic", "Valorant", "c", "valorant-weapon:Classic"),
    ("val-sheriff", "Sheriff", "Valorant", "r", "valorant-weapon:Sheriff"),
    ("val-vandal", "Vandal", "Valorant", "e", "valorant-weapon:Vandal"),
    ("val-phantom", "Phantom", "Valorant", "e", "valorant-weapon:Phantom"),
    ("val-operator", "Operator", "Valorant", "l", "valorant-weapon:Operator"),
    # League of Legends
    ("lol-teemo", "Teemo", "League of Legends", "c", "lol:Teemo"),
    ("lol-yasuo", "Yasuo", "League of Legends", "r", "lol:Yasuo"),
    ("lol-ahri", "Ahri", "League of Legends", "r", "lol:Ahri"),
    ("lol-thresh", "Thresh", "League of Legends", "r", "lol:Thresh"),
    ("lol-jinx", "Jinx", "League of Legends", "e", "lol:Jinx"),
    # Genshin Impact
    ("gi-paimon", "Paimon", "Genshin Impact", "c", "fandom:genshin-impact:Paimon"),
    ("gi-primo", "Protogema", "Genshin Impact", "c", "fandom:genshin-impact:Primogem"),
    ("gi-qiqi", "Qiqi", "Genshin Impact", "c", "fandom:genshin-impact:Qiqi"),
    ("gi-fate", "Destino entrelazado", "Genshin Impact", "r", "fandom:genshin-impact:Intertwined Fate"),
    ("gi-klee", "Klee", "Genshin Impact", "r", "fandom:genshin-impact:Klee"),
    ("gi-keqing", "Keqing", "Genshin Impact", "r", "fandom:genshin-impact:Keqing"),
    ("gi-diluc", "Diluc", "Genshin Impact", "r", "fandom:genshin-impact:Diluc"),
    ("gi-hutao", "Hu Tao", "Genshin Impact", "e", "fandom:genshin-impact:Hu Tao"),
    ("gi-ganyu", "Ganyu", "Genshin Impact", "e", "fandom:genshin-impact:Ganyu"),
    ("gi-venti", "Venti", "Genshin Impact", "e", "fandom:genshin-impact:Venti"),
    ("gi-xiao", "Xiao", "Genshin Impact", "e", "fandom:genshin-impact:Xiao"),
    ("gi-ayaka", "Kamisato Ayaka", "Genshin Impact", "e", "fandom:genshin-impact:Kamisato Ayaka"),
    ("gi-zhongli", "Zhongli", "Genshin Impact", "l", "fandom:genshin-impact:Zhongli"),
    ("gi-raiden", "Raiden Shogun", "Genshin Impact", "l", "fandom:genshin-impact:Raiden Shogun"),
    ("gi-furina", "Furina", "Genshin Impact", "l", "fandom:genshin-impact:Furina"),
    # Dark Souls
    ("ds-estus", "Frasco de Estus", "Dark Souls", "c", "fandom:darksouls:Estus Flask"),
    ("ds-humanity", "Humanidad", "Dark Souls", "c", "fandom:darksouls:Humanity"),
    ("ds-mimic", "Mímico", "Dark Souls", "c", "fandom:darksouls:Mimic"),
    ("ds-siegmeyer", "Siegmeyer de Catarina", "Dark Souls", "r", "fandom:darksouls:Siegmeyer of Catarina"),
    ("ds-havel", "Havel la Roca", "Dark Souls", "r", "fandom:darksouls:Havel the Rock"),
    ("ds-zwei", "Zweihander", "Dark Souls", "r", "fandom:darksouls:Zweihander"),
    ("ds-blackknight", "Caballero Negro", "Dark Souls", "r", "fandom:darksouls:Black Knight"),
    ("ds-solaire", "Solaire de Astora", "Dark Souls", "e", "fandom:darksouls:Solaire of Astora"),
    ("ds-ornstein", "Ornstein", "Dark Souls", "e", "fandom:darksouls:Dragon Slayer Ornstein"),
    ("ds-artorias", "Artorias", "Dark Souls", "l", "fandom:darksouls:Knight Artorias"),
    ("ds-gwyn", "Gwyn, Señor de la Ceniza", "Dark Souls", "l", "fandom:darksouls:Gwyn, Lord of Cinder"),
    # Elden Ring
    ("er-torrent", "Torrentera", "Elden Ring", "r", "fandom:eldenring:Torrent"),
    ("er-patches", "Patches", "Elden Ring", "r", "fandom:eldenring:Patches"),
    ("er-margit", "Margit", "Elden Ring", "r", "fandom:eldenring:Margit, the Fell Omen"),
    ("er-moonveil", "Velo Lunar", "Elden Ring", "e", "fandom:eldenring:Moonveil"),
    ("er-rivers", "Ríos de Sangre", "Elden Ring", "e", "fandom:eldenring:Rivers of Blood"),
    ("er-ranni", "Ranni la Bruja", "Elden Ring", "e", "fandom:eldenring:Ranni the Witch"),
    ("er-malenia", "Malenia", "Elden Ring", "l", "fandom:eldenring:Malenia, Blade of Miquella"),
    # Zelda
    ("zl-korok", "Korok", "Zelda", "c", "fandom:zelda:Korok"),
    ("zl-navi", "Navi", "Zelda", "c", "fandom:zelda:Navi"),
    ("zl-link", "Link", "Zelda", "e", "fandom:zelda:Link"),
    ("zl-triforce", "Trifuerza", "Zelda", "e", "fandom:zelda:Triforce"),
    ("zl-master", "Espada Maestra", "Zelda", "l", "fandom:zelda:Master Sword"),
    # Hollow Knight
    ("hk-zote", "Zote el Poderoso", "Hollow Knight", "c", "fandom:hollowknight:Zote the Mighty"),
    ("hk-knight", "El Caballero", "Hollow Knight", "r", "fandom:hollowknight:The Knight"),
    ("hk-hornet", "Hornet", "Hollow Knight", "e", "fandom:hollowknight:Hornet"),
    ("hk-grimm", "Grimm", "Hollow Knight", "e", "fandom:hollowknight:Grimm"),
    # Minecraft
    ("mc-creeper", "Creeper", "Minecraft", "c", "wiki:Creeper (Minecraft)"),
    ("mc-steve", "Steve", "Minecraft", "c", "wiki:Steve (Minecraft)"),
    ("mc-enderman", "Enderman", "Minecraft", "r", "fandom:minecraft:Enderman"),
    # Anime
    ("an-tanjiro", "Tanjiro Kamado", "Anime", "c", "jikan:Tanjiro Kamado"),
    ("an-asuna", "Asuna", "Anime", "c", "jikan:Asuna Yuuki"),
    ("an-shinji", "Shinji Ikari", "Anime", "c", "jikan:Shinji Ikari"),
    ("an-naruto", "Naruto Uzumaki", "Anime", "r", "jikan:Naruto Uzumaki"),
    ("an-zoro", "Roronoa Zoro", "Anime", "r", "jikan:Roronoa Zoro"),
    ("an-nezuko", "Nezuko Kamado", "Anime", "r", "jikan:Nezuko Kamado"),
    ("an-kakashi", "Kakashi Hatake", "Anime", "r", "jikan:Kakashi Hatake"),
    ("an-vegeta", "Vegeta", "Anime", "r", "jikan:Vegeta"),
    ("an-killua", "Killua Zoldyck", "Anime", "r", "jikan:Killua Zoldyck"),
    ("an-anya", "Anya Forger", "Anime", "r", "jikan:Anya Forger"),
    ("an-power", "Power", "Anime", "r", "jikan:Power Chainsaw"),
    ("an-pochita", "Pochita", "Anime", "r", "jikan:Pochita"),
    ("an-megumin", "Megumin", "Anime", "r", "jikan:Megumin"),
    ("an-rem", "Rem", "Anime", "r", "jikan:Rem Re:Zero"),
    ("an-rei", "Rei Ayanami", "Anime", "r", "jikan:Rei Ayanami"),
    ("an-light", "Light Yagami", "Anime", "r", "jikan:Light Yagami"),
    ("an-goku", "Son Goku", "Anime", "e", "jikan:Son Goku"),
    ("an-luffy", "Monkey D. Luffy", "Anime", "e", "jikan:Monkey D. Luffy"),
    ("an-levi", "Levi Ackerman", "Anime", "e", "jikan:Levi Ackerman"),
    ("an-saitama", "Saitama", "Anime", "e", "jikan:Saitama"),
    ("an-makima", "Makima", "Anime", "e", "jikan:Makima"),
    ("an-frieren", "Frieren", "Anime", "e", "jikan:Frieren"),
    ("an-l", "L", "Anime", "e", "jikan:L Lawliet"),
    ("an-zerotwo", "Zero Two", "Anime", "e", "jikan:Zero Two"),
    ("an-edward", "Edward Elric", "Anime", "e", "jikan:Edward Elric"),
    ("an-spike", "Spike Spiegel", "Anime", "e", "jikan:Spike Spiegel"),
    ("an-gojo", "Satoru Gojo", "Anime", "l", "jikan:Satoru Gojo"),
)


def default_objects() -> list[dict[str, Any]]:
    return [
        {"id": f"obj-{oid}", "name": name, "set": set_name, "rarity": rarity_id, "src": src, "gacha": True, "url": None}
        for oid, name, set_name, rarity_id, src in _CATALOG
    ]


def object_label(item: dict[str, Any]) -> str:
    return f"{item['name']} · {item['set']}"


# ---------------------------------------------------------------------------
# Imágenes


def _get(url: str, timeout: float = 15.0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fuentes fijas
        return response.read()


def _json(url: str) -> Any:
    return json.loads(_get(url).decode("utf-8"))


_api_cache: dict[str, Any] = {}


def _cached(key: str, url: str) -> Any:
    if key not in _api_cache:
        _api_cache[key] = _json(url)
    return _api_cache[key]


def _same(a: str, b: str) -> bool:
    def norm(text: str) -> str:
        text = unicodedata.normalize("NFKD", text.lower())
        return re.sub(r"[^a-z0-9]", "", "".join(c for c in text if not unicodedata.combining(c)))
    return norm(a) == norm(b)


def resolve_url(src: str) -> str | None:
    """De la fuente de un objeto a la dirección de su imagen (o None)."""
    kind, _, rest = src.partition(":")
    if kind == "url":
        return rest
    if kind == "pokemon":
        return f"https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon/other/official-artwork/{int(rest)}.png"
    if kind == "valorant":
        data = _cached("val-agents", "https://valorant-api.com/v1/agents?isPlayableCharacter=true")["data"]
        agent = next((a for a in data if _same(a["displayName"], rest)), None)
        return agent and (agent.get("displayIcon") or agent.get("fullPortrait"))
    if kind == "valorant-weapon":
        data = _cached("val-weapons", "https://valorant-api.com/v1/weapons")["data"]
        weapon = next((w for w in data if _same(w["displayName"], rest)), None)
        return weapon and weapon.get("displayIcon")
    if kind == "lol":
        version = _cached("lol-versions", "https://ddragon.leagueoflegends.com/api/versions.json")[0]
        return f"https://ddragon.leagueoflegends.com/cdn/{version}/img/champion/{rest}.png"
    if kind == "jikan":
        query = urllib.parse.urlencode({"q": rest, "limit": 1, "order_by": "favorites", "sort": "desc"})
        time.sleep(0.5)  # Jikan permite unas 3 peticiones por segundo
        data = _json(f"https://api.jikan.moe/v4/characters?{query}")["data"]
        return data[0]["images"]["jpg"]["image_url"] if data else None
    if kind == "fandom":
        wiki, _, title = rest.partition(":")
        query = urllib.parse.urlencode({
            "action": "query", "prop": "pageimages", "titles": title, "pithumbsize": 400, "format": "json", "redirects": 1,
        })
        pages = _json(f"https://{wiki}.fandom.com/api.php?{query}").get("query", {}).get("pages", {})
        for page in pages.values():
            thumb = page.get("thumbnail", {}).get("source")
            if thumb:
                return thumb
        return None
    if kind == "wiki":
        title = urllib.parse.quote(rest.replace(" ", "_"), safe="")
        data = _json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{title}")
        return (data.get("thumbnail") or data.get("originalimage") or {}).get("source")
    return None


def normalize_image(data: bytes, size: int = IMAGE_SIZE) -> bytes:
    """Cuadrada, con fondo transparente y la figura centrada sin deformar."""
    from PIL import Image

    image = Image.open(io.BytesIO(data))
    image = image.convert("RGBA")
    bbox = image.getchannel("A").getbbox()
    if bbox:
        image = image.crop(bbox)
    image.thumbnail((size, size), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(image, ((size - image.width) // 2, (size - image.height) // 2), image)
    buffer = io.BytesIO()
    out.save(buffer, format="PNG")
    return buffer.getvalue()


def image_path(folder: Path, object_id: str) -> Path:
    return folder / f"{object_id}.png"


def fetch_image(item: dict[str, Any], folder: Path) -> str | None:
    """Baja la imagen de un objeto. Devuelve un error o None si ha ido bien."""
    try:
        url = item.get("url") or resolve_url(str(item.get("src", "")))
        if not url:
            return "no se encontró la imagen"
        png = normalize_image(_get(url))
    except Exception as error:  # red, JSON raro, imagen rota…
        return f"{type(error).__name__}: {error}"[:120]
    folder.mkdir(parents=True, exist_ok=True)
    tmp = image_path(folder, item["id"]).with_suffix(".tmp")
    tmp.write_bytes(png)
    tmp.replace(image_path(folder, item["id"]))
    return None


def sync_images(objects: list[dict[str, Any]], folder: Path, *, force: bool = False) -> dict[str, str]:
    """Baja las imágenes que falten (o todas con `force`). Devuelve {id: error} de las que fallan."""
    failed: dict[str, str] = {}
    for item in objects:
        if not force and image_path(folder, item["id"]).exists():
            continue
        error = fetch_image(item, folder)
        if error:
            failed[item["id"]] = error
    if failed:
        log.warning("Gachapon: %s imágenes de objetos no se pudieron bajar: %s", len(failed), ", ".join(sorted(failed))[:500])
    return failed


# ---------------------------------------------------------------------------
# Etiquetas generadas con gente y canales del servidor

USER_TAGS = (
    ("Aniquila-{u}s", "r"), ("Fan nº1 de {u}", "c"), ("Archienemigo de {u}", "r"), ("Sombra de {u}", "c"),
    ("Discípulo de {u}", "c"), ("{u} lover", "c"), ("Guardaespaldas de {u}", "r"), ("Clon barato de {u}", "c"),
    ("Exterminador de {u}s", "e"), ("El otro {u}", "r"), ("Hater de {u}", "c"), ("Cazador de {u}s", "r"),
    ("Sucesor de {u}", "e"), ("Doble de {u}", "c"), ("Maestro de {u}", "e"), ("Pesadilla de {u}", "e"),
    ("Mánager de {u}", "r"), ("Carry de {u}", "r"), ("{u} de Hacendado", "c"), ("{u} versión pro", "e"),
)
CHANNEL_TAGS = (
    ("El rey {de} {c}", "e"), ("Okupa {de} {c}", "c"), ("Leyenda {de} {c}", "e"), ("Fantasma {de} {c}", "c"),
    ("Alcalde {de} {c}", "r"), ("Señor {de} {c}", "r"), ("Vigilante {de} {c}", "r"), ("Spammer {de} {c}", "c"),
    ("El último {de} {c}", "r"), ("Patrimonio {de} {c}", "e"), ("Mueble {de} {c}", "c"), ("Becario {de} {c}", "c"),
)
TAG_MAX = 30


def _clean_channel(name: str) -> str | None:
    """«🎬・cartelera» → «cartelera»; «off-topic» → «off topic»."""
    name = "".join(c for c in name if c.isalnum() or c in " -_")
    name = re.sub(r"[-_]+", " ", name).strip().lower()
    return name if 2 <= len(name) <= 16 else None


def _clean_user(name: str) -> str | None:
    """El nombre entero (sin emojis ni símbolos raros), no solo la primera palabra."""
    name = "".join(c for c in name if c.isalnum() or c in " ._-")
    name = " ".join(name.split())
    return name if 2 <= len(name) <= 20 else None


def _article(word: str) -> str:
    """«de la cartelera», «del general», «de los memes»: el artículo a ojo por la terminación."""
    last = word.split()[-1]
    if last.endswith("as"):
        return "de las"
    if last.endswith("os") or last.endswith("es"):
        return "de los"
    if last.endswith("a") or last.endswith("ión") or last.endswith("dad"):
        return "de la"
    return "del"


def generate_tag(rng: Any, users: list[str], channels: list[str]) -> tuple[str, str] | None:
    """(texto, rareza) de una etiqueta nueva, o None si no hay nombres que usar."""
    clean_users = [u for u in (_clean_user(n) for n in users) if u]
    clean_channels = [c for c in (_clean_channel(n) for n in channels) if c]
    options: list[tuple[str, str, str, str]] = []
    if clean_users:
        options += [("u", t, r, rng.choice(clean_users)) for t, r in USER_TAGS]
    if clean_channels:
        options += [("c", t, r, rng.choice(clean_channels)) for t, r in CHANNEL_TAGS]
    rng.shuffle(options)
    for kind, template, rarity_id, name in options:
        if kind == "u":
            if "{u}s" in template and " " in name:
                continue  # «Cazador de Juan Pérezs» no: el plural solo con nombres de una palabra
            text = template.format(u=name)
        else:
            text = template.format(de=_article(name), c=name)
        if not template.startswith("{u}"):
            text = text[0].upper() + text[1:]
        if len(text) <= TAG_MAX:
            return text, rarity_id
    return None
