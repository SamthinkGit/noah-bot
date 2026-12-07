"""Caché en disco de las animaciones del gachapon.

Generar un GIF cuesta unos segundos de CPU, y ese era casi todo el retraso al tirar. Como los
resultados posibles son pocos (cada premio de la cinta, cada premio del gacha, los 37
números de la ruleta, cara o cruz), cada uno se genera una vez y se guarda:

    gachapon_media/anim/<servidor>/<firma>/<clave>-<variante>.gif / .png / .json

La «firma» resume lo que cambia el dibujo (rarezas, premios, color del banner…): si
el admin toca algo, la firma cambia, se usan animaciones nuevas y las viejas se borran.
Al arrancar y tras cada cambio se preparan en segundo plano (`prewarm`). Si se pide
una que aún no está, se genera en el momento como antes.
"""

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import os
import random
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from noah_bot.modules import gachapon as gp
from noah_bot.modules import gachapon_anim as anim
from noah_bot.modules import gachapon_objects as gobj

log = logging.getLogger(__name__)
ART_VERSION = "7"  # súbelo si cambia el dibujo, para no reutilizar GIF viejos
SHARED = "comun"  # la ruleta de casino no depende del servidor
REEL_VARIANTS = 3
STAR_VARIANTS = 1
Render = Callable[[int], anim.Animation]


# Los GIF se dibujan en varios hilos a la vez: Pillow y numpy sueltan el GIL en lo pesado
# (desenfoques, redimensionar, cuantizar), así que varias tiradas avanzan en paralelo.
# Hilos y no procesos: los procesos nuevos vuelven a cargar el programa al arrancar y,
# según cómo se lance el bot, pueden romper el arranque o comerse la RAM.
RENDER_WORKERS = max(2, min(4, os.cpu_count() or 2))
_pool = ThreadPoolExecutor(RENDER_WORKERS, thread_name_prefix="gachapon-anim")


async def run_render(render: Callable[..., anim.Animation], *args: Any) -> anim.Animation:
    return await asyncio.get_running_loop().run_in_executor(_pool, functools.partial(render, *args))


def shutdown_render_pool() -> None:
    """Descarta lo pendiente al apagar el bot (los hilos mueren con el proceso)."""
    _pool.shutdown(wait=False, cancel_futures=True)


def _short(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


class AnimationCache:
    def __init__(self, root: str | Path = "gachapon_media/anim") -> None:
        self.root = Path(root)
        self._locks: dict[str, asyncio.Lock] = {}
        self._warming: dict[str, asyncio.Task] = {}
        # Tiradas que se están dibujando ahora mismo para alguien: mientras haya alguna, lo de
        # segundo plano se espera (si no, le quita la CPU a quien está jugando).
        self._foreground = 0
        self._prewarm_lock = asyncio.Lock()  # un servidor detrás de otro, no todos a la vez

    @contextlib.asynccontextmanager
    async def foreground(self) -> AsyncIterator[None]:
        self._foreground += 1
        try:
            yield
        finally:
            self._foreground -= 1

    async def render_now(self, render: Callable[..., anim.Animation], *args: Any) -> anim.Animation:
        """Dibuja algo que no va a la caché (blackjack, tiradas ×5) con prioridad."""
        async with self.foreground():
            return await run_render(render, *args)

    async def _yield_to_players(self) -> None:
        while self._foreground:
            await asyncio.sleep(0.25)

    # -- firmas y rutas ------------------------------------------------------

    @staticmethod
    def signature(cfg: dict[str, Any]) -> str:
        # Sin «gacha» ni «cosmetics»: las etiquetas que se generan solas los cambian a menudo
        # y no deben tirar toda la caché (cada premio del gacha ya va en su propia clave).
        relevant = {key: cfg.get(key) for key in ("rarities", "banner_color", "banner_name", "roulette", "spin_price")}
        return _short(ART_VERSION + json.dumps(relevant, sort_keys=True, ensure_ascii=False))

    def _dir(self, scope: str, signature: str) -> Path:
        return self.root / scope / signature

    def _variants(self, folder: Path, key: str) -> list[Path]:
        return sorted(folder.glob(f"{key}-*.json")) if folder.exists() else []

    def _load(self, meta: Path) -> anim.Animation | None:
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            return anim.Animation(meta.with_suffix(".gif").read_bytes(), meta.with_suffix(".png").read_bytes(), int(info["duration_ms"]))
        except (OSError, ValueError, KeyError):
            return None

    def _save(self, folder: Path, key: str, variant: int, animation: anim.Animation) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        base = folder / f"{key}-{variant}"
        base.with_suffix(".gif").write_bytes(animation.gif)
        base.with_suffix(".png").write_bytes(animation.still)
        base.with_suffix(".json").write_text(json.dumps({"duration_ms": animation.duration_ms}), encoding="utf-8")

    async def _get(self, scope: str, signature: str, key: str, render: Render, variants: int) -> anim.Animation:
        folder = self._dir(scope, signature)
        stored = self._variants(folder, key)
        if stored:
            animation = await asyncio.to_thread(self._load, random.choice(stored))
            if animation is not None:
                return animation
        # No está: se genera ahora. Con candado, para no generar dos veces la misma.
        lock = self._locks.setdefault(f"{scope}/{signature}/{key}", asyncio.Lock())
        async with lock:
            stored = self._variants(folder, key)
            if stored:
                animation = await asyncio.to_thread(self._load, stored[0])
                if animation is not None:
                    return animation
            variant = random.randrange(variants)
            async with self.foreground():
                animation = await run_render(render, variant)
            await asyncio.to_thread(self._save, folder, key, variant, animation)
            return animation

    # -- animaciones concretas -----------------------------------------------

    def _reel_job(self, cfg: dict[str, Any], reward: dict[str, Any], boost: dict[str, Any] | None = None,
                  shift: int = 0, mult: int = 1, reveal: dict[str, Any] | None = None) -> tuple[str, Render, int]:
        key = f"cinta{reward['id']}"
        if boost is not None:
            key = f"cinta-boost{shift}-{reward['id']}"
        if mult > 1:
            key = f"{key}-x{mult}"
        variants = REEL_VARIANTS
        if reveal is not None:
            # Objeto: la carta se da la vuelta y enseña cuál es. Una animación por objeto
            # (la primera vez se dibuja en el momento; luego sale de la caché).
            image = reveal.get("image")
            key += "-obj" + _short(f"{reveal['id']}|{reveal['name']}|{reveal.get('set', '')}" + (hashlib.sha1(image).hexdigest() if image else ""))
            variants = 1
        render = functools.partial(anim.render_roulette, cfg, reward, boost=boost, shift=shift, mult=mult, reveal=reveal)
        return key, render, variants

    def _star_job(self, cfg: dict[str, Any], rarity_id: str, name: str, image: bytes | None = None) -> tuple[str, Render, int]:
        key = f"estrella-{rarity_id}-{_short(name + (hashlib.sha1(image).hexdigest() if image else ''))}"
        result = {"rarity": rarity_id, "name": name, "image": image}
        return key, functools.partial(anim.render_star, cfg, result), STAR_VARIANTS

    def _coin_job(self, cfg: dict[str, Any], won: bool) -> tuple[str, Render, int]:
        # 10 o nada: si sale cara te llevas el Boosted Ticket (×10); si no, nada.
        return f"moneda10-{int(won)}", functools.partial(anim.render_coin, won, "0", high_label="×10"), 1

    async def reel(self, guild_id: int, cfg: dict[str, Any], reward: dict[str, Any], *,
                   boost: dict[str, Any] | None = None, shift: int = 0, mult: int = 1,
                   reveal: dict[str, Any] | None = None) -> anim.Animation:
        key, render, variants = self._reel_job(cfg, reward, boost, shift, mult, reveal)
        return await self._get(str(guild_id), self.signature(cfg), key, render, variants)

    async def star(self, guild_id: int, cfg: dict[str, Any], rarity_id: str, name: str, image: bytes | None = None) -> anim.Animation:
        key, render, variants = self._star_job(cfg, rarity_id, name, image)
        return await self._get(str(guild_id), self.signature(cfg), key, render, variants)

    async def coin(self, guild_id: int, cfg: dict[str, Any], won: bool) -> anim.Animation:
        key, render, variants = self._coin_job(cfg, won)
        return await self._get(str(guild_id), self.signature(cfg), key, render, variants)

    async def casino(self, number: int) -> anim.Animation:
        return await self._get(SHARED, ART_VERSION, f"ruleta{number}", functools.partial(anim.render_casino, number), 1)

    # -- preparar en segundo plano --------------------------------------------

    def _jobs(self, cfg: dict[str, Any], image_for: Callable[[str], bytes | None] | None = None) -> list[tuple[str, Render, int]]:
        jobs = [self._reel_job(cfg, reward) for reward in cfg["roulette"]]
        jobs.append(self._star_job(cfg, gp.DEST_ID, cfg["banner_name"]))
        for rarity in cfg["rarities"]:
            for item in gp.gacha_pool(cfg, rarity["id"]):
                if item["type"] == "cosmetic":
                    jobs.append(self._star_job(cfg, rarity["id"], gp.cosmetic_title(item)))
                elif item["type"] == "object":
                    image = image_for(item["id"]) if image_for else None
                    jobs.append(self._star_job(cfg, rarity["id"], gobj.object_label(item), image))
                else:
                    jobs.append(self._star_job(cfg, rarity["id"], item["name"]))
        jobs += [self._coin_job(cfg, True), self._coin_job(cfg, False)]
        return jobs

    def prewarm(self, guild_id: int, cfg: dict[str, Any], *, include_casino: bool = False,
                image_for: Callable[[str], bytes | None] | None = None) -> None:
        """Prepara en segundo plano lo que falte. Si ya había una preparación en marcha
        para este servidor, la cancela (la config ha vuelto a cambiar)."""
        scope = str(guild_id)
        running = self._warming.get(scope)
        if running is not None and not running.done():
            running.cancel()
        self._warming[scope] = asyncio.create_task(self._prewarm(scope, cfg, include_casino, image_for))

    async def _prewarm(self, scope: str, cfg: dict[str, Any], include_casino: bool,
                       image_for: Callable[[str], bytes | None] | None = None) -> None:
        signature = self.signature(cfg)
        await asyncio.to_thread(self._clean, scope, signature)
        if include_casino:  # las ruletas de una versión anterior del dibujo
            await asyncio.to_thread(self._clean, SHARED, ART_VERSION)
        made = 0
        try:
            # Primero lo que más se juega y antes se nota: la ruleta (37 números), la moneda y la
            # cinta. Las estrellas del gacha (cientos, una por premio) van al final.
            work: list[tuple[str, str, str, Render, int]] = []
            if include_casino:
                for number in gp.CASINO_WHEEL:
                    work.append((SHARED, ART_VERSION, f"ruleta{number}", functools.partial(anim.render_casino, number), 1))
            jobs = await asyncio.to_thread(self._jobs, cfg, image_for)
            jobs.sort(key=lambda job: 0 if job[0].startswith("moneda") else 1 if job[0].startswith("cinta") else 2)
            work += [(scope, signature, *job) for job in jobs]
            async with self._prewarm_lock:
                for job_scope, job_sig, key, render, variants in work:
                    folder = self._dir(job_scope, job_sig)
                    for variant in range(variants):
                        if (folder / f"{key}-{variant}.json").exists():
                            continue
                        await self._yield_to_players()
                        animation = await run_render(render, variant)
                        await asyncio.to_thread(self._save, folder, key, variant, animation)
                        made += 1
                        await asyncio.sleep(0.05)  # deja respirar al bot entre animación y animación
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("No se pudieron preparar las animaciones del gachapon (%s)", scope)
        if made:
            log.info("Gachapon: %s animaciones preparadas para %s", made, scope)

    def _clean(self, scope: str, keep: str) -> None:
        folder = self.root / scope
        if not folder.exists():
            return
        for child in folder.iterdir():
            if child.is_dir() and child.name != keep:
                shutil.rmtree(child, ignore_errors=True)
