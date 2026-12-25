"""Animaciones del gachapon con el estilo del banner: noche casi negra con niebla que se
mueve, luz de luna fría, la cinta azul como único acento, cristales iridiscentes que
flotan y bandas negras de cine.

- `render_roulette`: la cinta. Cada casilla que pasa suelta una chispa en el marcador; al
  frenar, el halo se carga, los lados se apagan y la cámara se acerca.
- `render_star`: el gacha. Un hilo de luz enciende un orbe; cada subida de rareza suma
  cristales que orbitan (la racha se ve sin texto) y antes de estallar se cierran las bandas.
- `render_casino`: la ruleta, vista desde arriba. La bola es una luz con estela; cada
  casilla que pisa se enciende un instante y la cámara se acerca hasta que para.
- `render_coin`: la moneda del doble o nada. Sale de la repisa, se queda casi quieta en lo
  alto y cae de golpe.
- `render_*_still`: la imagen de reposo de cada juego.

Todo se compone en float (numpy): fondo + capa de luz con resplandor («bloom»), y al final
se pasa a GIF. Los GIF no tienen bucle: Discord los reproduce una vez y se quedan en el
último fotograma; después el bot los cambia por el PNG final para que no se repitan al
recargar el canal. Es CPU: se llama con `asyncio.to_thread`.
"""

from __future__ import annotations

import io
import math
import random
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

from noah_bot.modules import gachapon_art as art
from noah_bot.modules.gachapon import (
    CASINO_WHEEL,
    DEST_ID,
    casino_color,
    hex_to_rgb,
    is_rare,
    levels,
    rarity,
    rarity_level,
    roulette_label,
    roulette_name,
    roulette_value,
)

W, H = art.W, art.H
FRAME_MS = 70  # ~14 fps; los GIF solo admiten múltiplos de 10 ms
HOLD_MS = 2200  # el último fotograma se queda quieto
MIST_STEP_MS = FRAME_MS * 3  # la niebla avanza cada 3 fotogramas: apenas se nota y el GIF pesa menos
GIF_COLORS = 254  # el 255 es el transparente («igual que antes»); con menos, los halos se ven a anillos
GIF_TRANSPARENT = 255
GIF_SCALE = 0.8  # el GIF se manda más pequeño que el dibujo (384×240): pesa menos y llega antes a Discord
GIF_FUZZ = 8  # cambios de color menores que esto no se vuelven a mandar (niebla, halos): mucho menos peso
INK = np.array([8, 9, 13], dtype=np.float32)
INK2 = np.array([20, 21, 29], dtype=np.float32)
MIST = np.array([70, 73, 88], dtype=np.float32)
MOON = (236, 240, 250)
RIBBON = (58, 92, 245)
SHARD_COLORS = ((120, 232, 255), (156, 124, 255), (92, 140, 255), (236, 242, 255), (255, 156, 222))
BAR = 22  # bandas de cine


@dataclass(frozen=True, slots=True)
class Animation:
    gif: bytes
    still: bytes  # PNG del último fotograma
    duration_ms: int  # lo que tarda la animación (sin contar el final quieto)


# ---------------------------------------------------------------------------
# Fondo: degradado, estrellas, niebla y halo de luna


def _value_noise(rng: np.random.Generator, w: int, h: int, cells_x: int, cells_y: int) -> np.ndarray:
    grid = rng.random((cells_y + 1, cells_x + 1)).astype(np.float32)
    img = Image.fromarray((grid * 255).astype(np.uint8), "L").resize((w, h), Image.Resampling.BICUBIC)
    return np.asarray(img, dtype=np.float32) / 255


@lru_cache(maxsize=4)
def _mist_texture(seed: int) -> np.ndarray:
    """Niebla en jirones, tres veces más ancha que la pantalla para poder desplazarla."""
    w, h = W * 3, H
    rng = np.random.default_rng(seed)
    n = _value_noise(rng, w, h, 9, 3) * 0.5 + _value_noise(rng, w, h, 22, 7) * 0.3 + _value_noise(rng, w, h, 50, 16) * 0.2
    n = np.clip((n - 0.42) / 0.4, 0, 1) ** 1.8
    ramp = np.linspace(0.35, 1.0, h, dtype=np.float32)[:, None]  # más niebla abajo, como en el banner
    return (n * ramp).astype(np.float32)


@lru_cache(maxsize=4)
def _sky(seed: int) -> np.ndarray:
    """Degradado azulado con estrellas (lo que no se mueve)."""
    y = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
    x = np.linspace(0, 1, W, dtype=np.float32)[None, :, None]
    img = INK + (INK2 - INK) * np.clip(0.55 * y + 0.25 * x, 0, 1)
    rng = random.Random(seed)
    stars = Image.new("L", (W, H), 0)
    draw = ImageDraw.Draw(stars)
    for _ in range(220):
        sx, sy = rng.random() * W, rng.random() * H
        size = 0.5 + rng.random() * 1.1
        draw.ellipse((sx, sy, sx + size, sy + size), fill=int(50 + rng.random() ** 2 * 205))
    img = img + (np.asarray(stars, dtype=np.float32) / 255)[:, :, None] * np.array([190, 196, 214], dtype=np.float32)
    return img.astype(np.float32)


@lru_cache(maxsize=64)
def _radial(radius: int) -> np.ndarray:
    """Disco de luz suave (1 en el centro, 0 en el borde) de diámetro 2·radius."""
    d = radius * 2
    yy, xx = np.mgrid[0:d, 0:d].astype(np.float32)
    r = np.sqrt((xx - radius + 0.5) ** 2 + (yy - radius + 0.5) ** 2) / radius
    return np.clip(1 - r, 0, 1) ** 2.2


def add_glow(canvas: np.ndarray, cx: float, cy: float, radius: float, rgb, k: float) -> None:
    if k <= 0.01 or radius < 2:
        return
    radius = int(radius)
    disc = _radial(radius)
    x0, y0 = int(cx) - radius, int(cy) - radius
    xa, ya = max(0, x0), max(0, y0)
    xb, yb = min(W, x0 + 2 * radius), min(H, y0 + 2 * radius)
    if xa >= xb or ya >= yb:
        return
    canvas[ya:yb, xa:xb] += disc[ya - y0 : yb - y0, xa - x0 : xb - x0, None] * (np.array(rgb, dtype=np.float32) * k)


@lru_cache(maxsize=48)
def _sky_with_mist(seed: int, off: int, mist_k: float) -> np.ndarray:
    """Cielo + niebla en una posición: la niebla solo avanza cada 3 fotogramas, así que se repite."""
    tex = _mist_texture(seed)
    img = _sky(seed) + tex[:, off : off + W, None] * (MIST * mist_k)
    img.setflags(write=False)
    return img


def background(t_ms: float, *, seed: int = 3, mist_speed: float = 0.012, mist_k: float = 1.0,
               halo: tuple[float, float, float, float] | None = None) -> np.ndarray:
    tex = _mist_texture(seed)
    off = int((t_ms // MIST_STEP_MS) * MIST_STEP_MS * mist_speed) % (tex.shape[1] - W)
    img = _sky_with_mist(seed, off, round(mist_k, 2)).copy()
    if halo:
        hx, hy, hr, hk = halo
        add_glow(img, hx, hy, hr, MOON, hk)
    return img


def under(bg: np.ndarray, layer: Image.Image) -> np.ndarray:
    """Pega una capa RGBA (casillas, rueda, repisa…) sobre el fondo, debajo de la luz."""
    img = Image.fromarray(np.clip(bg, 0, 255).astype(np.uint8), "RGB")
    img.paste(layer, (0, 0), layer)
    return np.asarray(img, dtype=np.float32)


# ---------------------------------------------------------------------------
# Capa de luz: se dibuja con PIL y se suma con resplandor


class Light:
    def __init__(self) -> None:
        self.img = Image.new("RGB", (W, H), (0, 0, 0))
        self.draw = ImageDraw.Draw(self.img)

    def array(self, bloom: float = 1.0) -> np.ndarray:
        base = np.asarray(self.img, dtype=np.float32)
        if bloom <= 0:
            return base
        # Los dos desenfoques, a media y a un cuarto de resolución: casi igual y mucho más rápido.
        # Se suman a media resolución y se amplían de una vez (al ser borroso, no se nota).
        half = self.img.resize((W // 2, H // 2), Image.Resampling.BILINEAR)
        small = np.asarray(half.filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float32)
        wide = half.resize((W // 4, H // 4), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(4))
        big = np.asarray(wide.resize((W // 2, H // 2), Image.Resampling.BILINEAR), dtype=np.float32)
        glow = (small * (0.9 * bloom) + big * (1.6 * bloom)).repeat(2, axis=0).repeat(2, axis=1)
        return base + glow


def scale(rgb, k: float) -> tuple[int, int, int]:
    k = max(0.0, k)
    return (min(255, int(rgb[0] * k)), min(255, int(rgb[1] * k)), min(255, int(rgb[2] * k)))


def mix(a, b, t: float) -> tuple[int, int, int]:
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))


def wisp(light: Light, points: list[tuple[float, float]], rgb=MOON, k: float = 1.0, width: float = 2.0) -> None:
    """Hilo de luz que se afina hacia la cola (el primer punto es la cola)."""
    n = len(points)
    for i in range(1, n):
        q = i / (n - 1)
        light.draw.line((*points[i - 1], *points[i]), fill=scale(rgb, k * q), width=max(1, int(round(width * (0.3 + 0.7 * q)))))


@dataclass(slots=True)
class Shard:
    """Cristal iridiscente: un paralelogramo fino que brilla y se apaga al girar."""

    x: float
    y: float
    vx: float
    vy: float
    size: float
    rot: float
    spin: float
    rgb: tuple[int, int, int]
    life: float = 1.0
    decay: float = 0.5
    drag: float = 0.35
    gravity: float = 0.0

    def step(self, dt: float) -> bool:
        k = self.drag**dt
        self.vx *= k
        self.vy = self.vy * k + self.gravity * dt
        self.x += self.vx * dt
        self.y += self.vy * dt
        self.rot += self.spin * dt
        self.life -= self.decay * dt
        return self.life > 0

    def draw(self, light: Light, k: float = 1.0) -> None:
        shine = 0.35 + 0.65 * abs(math.cos(self.rot * 1.7))
        a, s = self.rot, self.size
        dx, dy = math.cos(a) * s, math.sin(a) * s
        px, py = -math.sin(a) * s * 0.28, math.cos(a) * s * 0.28
        points = [(self.x - dx - px, self.y - dy - py), (self.x + dx * 0.6 - px, self.y + dy * 0.6 - py),
                  (self.x + dx + px, self.y + dy + py), (self.x - dx * 0.6 + px, self.y - dy * 0.6 + py)]
        light.draw.polygon(points, fill=scale(self.rgb, min(1.0, self.life * 1.4) * shine * k))


def burst(rng: random.Random, x: float, y: float, n: int, speed: float, colors=SHARD_COLORS, size=(2.0, 5.0),
          decay=(0.45, 0.9), gravity: float = 18.0) -> list[Shard]:
    out = []
    for _ in range(n):
        a = rng.random() * math.tau
        v = speed * (0.25 + rng.random() * 0.75)
        out.append(Shard(x, y, math.cos(a) * v, math.sin(a) * v, rng.uniform(*size), rng.random() * math.tau,
                         rng.uniform(-6, 6), rng.choice(colors), 1.0, rng.uniform(*decay), 0.3, gravity))
    return out


def drifting(rng: random.Random, n: int) -> list[Shard]:
    """Cristales sueltos que flotan por la escena (ambiente)."""
    return [Shard(rng.random() * W, rng.random() * H, rng.uniform(-8, 8), rng.uniform(-14, -3), rng.uniform(1.5, 3.4),
                  rng.random() * math.tau, rng.uniform(-2, 2), rng.choice(SHARD_COLORS), 1.0, 0.0, 1.0, 0.0) for _ in range(n)]


def drift(shards: list[Shard], light: Light, dt: float, k: float, bottom: float = H) -> None:
    for shard in shards:
        shard.step(dt)
        shard.x %= W
        shard.y %= bottom
        shard.draw(light, k)


def fly(shards: list[Shard], light: Light, dt: float) -> None:
    """Mueve y dibuja los cristales de una explosión; quita los que se apagan."""
    for shard in shards[:]:
        if not shard.step(dt):
            shards.remove(shard)
            continue
        shard.draw(light)


# ---------------------------------------------------------------------------
# Composición y GIF


@lru_cache(maxsize=32)
def _vignette(k: float) -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    r = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2) / math.sqrt(2)
    return np.clip(1 - k * r**1.6 * 1.4, 0, 1)


def compose(bg: np.ndarray, light: Light | None = None, *, bloom: float = 1.0, flash: float = 0.0, flash_rgb=MOON,
            bars: float = 1.0, vignette: float = 0.0, layers: list[tuple[Image.Image, tuple[int, int]]] | None = None,
            zoom: float = 1.0, focus: tuple[float, float] | None = None) -> Image.Image:
    img = bg
    if light is not None:
        img = img + light.array(bloom)
    if flash > 0.01:
        img = img + np.array(flash_rgb, dtype=np.float32) * flash
    if vignette > 0.01:
        img = img * _vignette(round(vignette, 2))[:, :, None]
    out = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), "RGB")
    for layer, pos in layers or []:
        out.paste(layer, pos, layer)
    if zoom > 1.001:
        zx, zy = focus or (W / 2, H / 2)
        cw, ch = W / zoom, H / zoom
        x0 = min(max(0.0, zx - cw / 2), W - cw)
        y0 = min(max(0.0, zy - ch / 2), H - ch)
        out = out.resize((W, H), Image.Resampling.BILINEAR, box=(x0, y0, x0 + cw, y0 + ch))
    if bars > 0:
        h = int(BAR * bars)
        draw = ImageDraw.Draw(out)
        draw.rectangle((0, 0, W, h), fill=(0, 0, 0))
        draw.rectangle((0, H - h, W, H), fill=(0, 0, 0))
    return out


def ease_out(u: float, p: float = 3) -> float:
    u = max(0.0, min(1.0, u))
    return 1 - (1 - u) ** p


def back(u: float) -> float:
    """Llega un poco más allá y vuelve (para las cosas que aparecen)."""
    u = max(0.0, min(1.0, u))
    return 1 + 2.70158 * (u - 1) ** 3 + 1.70158 * (u - 1) ** 2


def _gif(frames: list[Image.Image], durations: list[int], accents=()) -> bytes:
    """Una paleta para todo el GIF, sacada de fotogramas repartidos y de una franja con los
    colores de acento (cristales, cinta, rareza) para que no se pierdan. Sin tramado: pesa
    la mitad y con tanta niebla no se notan los escalones.

    Para que pese poco (y Discord lo enseñe a tiempo): se reduce a GIF_SCALE, y cada fotograma
    solo manda los píxeles que cambian de verdad; el resto va transparente y se ve el anterior."""
    if GIF_SCALE != 1.0:
        size = (round(W * GIF_SCALE), round(H * GIF_SCALE))
        frames = [frame.resize(size, Image.Resampling.BILINEAR, reducing_gap=None) for frame in frames]
    fw, fh = frames[0].size
    # Además de fotogramas repartidos, los más brillantes (destellos, estallidos): si no,
    # se quedan sin tonos y se ven a escalones.
    brightness = [sum(ImageStat.Stat(frame.resize((48, 30))).mean) for frame in frames]
    brightest = sorted(range(len(frames)), key=brightness.__getitem__)[-5:]
    picks = frames[:: max(1, len(frames) // 20)] + [frames[i] for i in brightest] + frames[-6:]
    cols = 5
    rows = math.ceil(len(picks) / cols)
    tw, th = fw // 2, fh // 2
    colors = [*SHARD_COLORS, RIBBON, MOON, *accents]
    mosaic = Image.new("RGB", (tw * cols, th * rows + th * 2))
    for i, frame in enumerate(picks):
        mosaic.paste(frame.resize((tw, th), Image.Resampling.BILINEAR), ((i % cols) * tw, (i // cols) * th))
    draw = ImageDraw.Draw(mosaic)
    cell = (tw * cols) / (len(colors) * 6)
    for ci, rgb in enumerate(colors):
        for li, k in enumerate((0.25, 0.4, 0.55, 0.7, 0.85, 1.0)):
            x0 = (ci * 6 + li) * cell
            draw.rectangle((x0, th * rows, x0 + cell, th * rows + th * 2), fill=scale(rgb, k))
    palette = mosaic.quantize(colors=GIF_COLORS, method=Image.Quantize.MEDIANCUT)
    rgb = palette.getpalette()[: GIF_COLORS * 3]
    rgb += [0, 0, 0] * (256 - len(rgb) // 3)
    lut = np.array(rgb, dtype=np.int16).reshape(256, 3)
    paletted: list[Image.Image] = []
    shown: np.ndarray | None = None  # lo que se ve ahora mismo en pantalla (índices de la paleta)
    for frame in frames:
        index = np.asarray(frame.quantize(palette=palette, dither=Image.Dither.NONE))
        if shown is None:
            shown, out = index.copy(), index
        else:
            # Se compara con lo que se ve (no con el fotograma anterior): los cambios pequeños
            # no se van acumulando hasta verse.
            same = np.abs(lut[index] - lut[shown]).max(axis=2) <= GIF_FUZZ
            out = np.where(same, GIF_TRANSPARENT, index)
            shown = np.where(same, shown, index)
        image = Image.fromarray(out.astype(np.uint8), "P")
        image.putpalette(rgb)
        paletted.append(image)
    buffer = io.BytesIO()
    # Sin `loop`: el GIF se reproduce una vez y se queda en el último fotograma.
    paletted[0].save(buffer, format="GIF", save_all=True, append_images=paletted[1:], duration=durations,
                     disposal=1, transparency=GIF_TRANSPARENT, optimize=False)
    return buffer.getvalue()


@dataclass
class _Film:
    frames: list[Image.Image] = field(default_factory=list)

    def add(self, frame: Image.Image) -> None:
        self.frames.append(frame)

    def finish(self, accents=()) -> Animation:
        durations = [FRAME_MS] * len(self.frames)
        played = sum(durations)
        durations[-1] += HOLD_MS
        return Animation(_gif(self.frames, durations, accents), art._png(self.frames[-1]), played)


def _shake(frame: Image.Image, rng: random.Random, amount: float) -> Image.Image:
    if amount <= 0.5:
        return frame
    return ImageChops.offset(frame, int((rng.random() - 0.5) * amount), int((rng.random() - 0.5) * amount))


# ---------------------------------------------------------------------------
# Cinta


TW, TH, STEP = art.TW, art.TH, art.STEP
REEL_CY = H / 2 - 4
REEL_SPIN_MS = 6800
REEL_RESULT_MS = 1750


def _reel_keys(cfg: dict[str, Any], reward: dict[str, Any], rng: random.Random,
               boost: dict[str, Any] | None = None, shift: int = 0):
    """Casillas de la cinta y dónde para. Para en cualquier punto de la casilla (no
    siempre en el borde) y solo a veces deja un premio raro al lado. Con boost, para en
    la casilla del Boost y el premio está `shift` casillas más allá."""
    count = 52 + rng.randrange(10)
    target = count - 10 + rng.randrange(3)
    keys = [art._visual_pick(cfg, rng) for _ in range(count)]
    # El boost solo se ve cuando toca de verdad (si no, parece que hay boosts por todas partes).
    for i, key in enumerate(keys):
        while key["kind"] == "boost" and any(r["kind"] != "boost" for r in cfg["roulette"]):
            key = keys[i] = art._visual_pick(cfg, rng)
    land = target + shift if boost else target
    if boost:
        keys[target] = boost
        # Entre el boost y el premio, casillas normales (sin otro boost).
        for i in range(target + 1, land):
            while keys[i]["kind"] == "boost":
                keys[i] = art._visual_pick(cfg, rng)
    keys[land] = reward
    others = [r for r in cfg["roulette"] if r["id"] != reward["id"] and r["kind"] != "boost"]
    rare = sorted(others, key=lambda r: (-rarity_level(cfg, r["rarity"]), float(r["weight"])))[:2]
    side = 0
    if not boost and rare and not is_rare(cfg, reward["rarity"]) and rng.random() < 0.18:
        side = rng.choice((-1, 1))
        keys[target + side] = rng.choice(rare)
    if rare and rng.random() < 0.5:
        keys[target - 3 - rng.randrange(4)] = rare[0]
    # Dónde para dentro de la casilla: en cualquier sitio, un poco hacia el lado del casi.
    if side:
        jitter = side * rng.uniform(TW * 0.12, TW / 2 - 5)
    else:
        jitter = rng.uniform(-(TW / 2 - 6), TW / 2 - 6)
    final_x = target * STEP + TW / 2 + jitter - W / 2
    return keys, target, side, final_x


def _reel_tiles(cfg: dict[str, Any], keys: list[dict[str, Any]], x: float, *, speed: float = 0.0, win: int | None = None,
                near: int | None = None, win_scale: float = 1.0, spot: float = 0.0, near_k: float = 0.0,
                win_face: Image.Image | None = None) -> Image.Image:
    """Capa RGBA con las casillas. Las de los lados se apagan; `spot` las apaga más (foco).
    `win_face`: lo que se dibuja en la casilla ganadora en vez de la casilla (la carta girando)."""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    blur = max(0.0, min(1.0, (speed - 700) / 2200))
    y0 = REEL_CY - TH / 2 - 16
    first = max(0, int(x // STEP) - 1)
    last = min(len(keys) - 1, first + W // STEP + 3)
    win_tile = None
    for i in range(first, last + 1):
        tx = i * STEP - x - 16
        d = abs(tx + 16 + TW / 2 - W / 2) / (W / 2)
        alpha = max(0.12, 1 - d * (0.55 + spot * 0.4) - blur * 0.25)
        if win is not None:
            if i == win:
                win_tile = tx
                continue
            alpha = 0.18 + (near_k * 0.5 if i == near else 0)
        if blur > 0.05:
            for offset, k in ((speed * 0.012, 0.22), (speed * 0.006, 0.32)):
                layer.alpha_composite(art._tile_for(cfg, keys[i], k * blur * alpha), (int(tx + offset), int(y0)))
        layer.alpha_composite(art._tile_for(cfg, keys[i], alpha), (int(tx), int(y0)))
    if win_tile is not None:
        tile = win_face if win_face is not None else art._tile_for(cfg, keys[win], 1.0, lit=True)
        if win_scale != 1:
            tile = tile.resize((int(tile.width * win_scale), int(tile.height * win_scale)), Image.Resampling.BILINEAR)
        cx = win_tile + 16 + TW / 2
        layer.alpha_composite(tile, (int(cx - tile.width / 2), int(REEL_CY - tile.height / 2)))
    return layer


def _reel_marker(light: Light, k: float) -> None:
    """Marcador de luz con dos puntas azules; `k` lo hace brillar al pasar cada casilla."""
    top, bottom = REEL_CY - TH / 2 - 18, REEL_CY + TH / 2 + 18
    light.draw.line((W / 2, top, W / 2, bottom), fill=scale(MOON, 0.55 + 0.45 * k), width=2)
    for y, d in ((top, 1), (bottom, -1)):
        light.draw.polygon([(W / 2 - 6, y - 3 * d), (W / 2 + 6, y - 3 * d), (W / 2, y + 6 * d)], fill=scale(RIBBON, 1.2))


def _flip(front: Image.Image, back_face: Image.Image, u: float) -> Image.Image:
    """Media vuelta de carta (u de 0 a 1): `front` se estrecha hasta el canto y se abre `back_face`."""
    u = max(0.0, min(1.0, u))
    side = front if u < 0.5 else back_face
    width = max(2, int(side.width * abs(math.cos(math.pi * u))))
    return side.resize((width, side.height), Image.Resampling.BILINEAR)


def _object_face(cfg: dict[str, Any], reveal: dict[str, Any]) -> Image.Image:
    """Cara de la carta con el objeto que ha tocado (imagen, nombre y saga)."""
    rar = rarity(cfg, reveal["rarity"])
    return art.mini_card(hex_to_rgb(rar["color"]), "", str(reveal["name"]), str(reveal.get("set") or rar["name"]),
                         0, False, reveal.get("image"))  # sin estrellas: pisan los nombres de dos líneas


REVEAL_AT_MS = 520  # tras parar la cinta, cuándo empieza a girar la carta del objeto
REVEAL_FLIP_MS = 460
REVEAL_HOLD_MS = 1500  # lo que se queda a la vista el objeto antes de acabar


def _reel_result(cfg: dict[str, Any], reward: dict[str, Any], mult: int = 1) -> tuple[str, str]:
    rar_name = rarity(cfg, reward["rarity"])["name"]
    tail = f" · ×{mult}" if mult > 1 else ""
    if reward["kind"] == "item":
        return str(reward.get("name", "Premio"))[:28], rar_name
    if reward["kind"] == "ticket":
        return "Boosted Ticket", f"{rar_name}{tail}"
    if reward["kind"] == "coins":
        big = f"+{roulette_value(cfg, reward) * mult}"
    elif reward["kind"] in ("spins", "gacha", "pity", "recharge") and mult > 1:
        big = f"+{int(reward.get('n', 1)) * mult}"
    else:
        big = roulette_label(cfg, reward)
    return big, f"{roulette_name(cfg, reward)} · {rar_name}{tail}"


BOOST_RGB = (92, 200, 255)


def render_roulette(cfg: dict[str, Any], reward: dict[str, Any], seed: int | None = None, *,
                    boost: dict[str, Any] | None = None, shift: int = 0, mult: int = 1,
                    reveal: dict[str, Any] | None = None) -> Animation:
    """`reveal`: si toca un objeto ({"name", "set", "rarity", "image"}), la casilla ganadora
    se da la vuelta como una carta y enseña cuál es."""
    rng = random.Random(seed)
    keys, target, side, final_x = _reel_keys(cfg, reward, rng, boost, shift)
    land = target + shift if boost else target
    spin_ms = REEL_SPIN_MS + rng.randrange(-900, 700, FRAME_MS)
    rgb = hex_to_rgb(rarity(cfg, reward["rarity"])["color"])
    film = _Film()
    ambient = drifting(rng, 10)
    sparks: list[Shard] = []  # chispas del marcador al pasar cada casilla
    gather: list[Shard] = []  # al final, cristales que se acercan al marcador
    last_cell = None
    tick = 0.0
    dt = FRAME_MS / 1000
    power = rng.uniform(3.4, 4.6)  # unas cintas frenan antes y otras apuran más
    for now in range(0, spin_ms + 1, FRAME_MS):
        u = now / spin_ms
        x = final_x * (1 - (1 - u) ** power)
        speed = final_x * power * (1 - u) ** (power - 1) / spin_ms * 1000
        slow = max(0.0, min(1.0, (u - 0.55) / 0.45))  # 0 rápido → 1 parado
        cell = int((x + W / 2) // STEP)
        if last_cell is not None and cell != last_cell:
            tick = 1.0
            for _ in range(1 if speed > 1500 else 3):
                y = REEL_CY + rng.choice((-1, 1)) * (TH / 2 + 18)
                sparks.append(Shard(W / 2, y, rng.uniform(-70, 70), rng.uniform(-60, 60), rng.uniform(1.6, 3), rng.random() * 6,
                                    rng.uniform(-8, 8), rng.choice(SHARD_COLORS), 1.0, 2.2, 0.2))
        last_cell = cell
        if u > 0.78 and rng.random() < 0.8 and not boost:
            a = rng.random() * math.tau
            r = rng.uniform(140, 220)
            sx, sy = W / 2 + math.cos(a) * r, REEL_CY + math.sin(a) * r * 0.6
            gather.append(Shard(sx, sy, (W / 2 - sx) * 1.1, (REEL_CY - sy) * 1.1, rng.uniform(1.6, 3.2), rng.random() * 6,
                                rng.uniform(-6, 6), rng.choice(SHARD_COLORS), 1.0, 0.9, 1.0))
        # El halo y la cámara cambian despacio: van a la mitad de fotogramas (el GIF pesa menos).
        hu = (now - now % (2 * FRAME_MS)) / spin_ms
        held_slow = max(0.0, min(1.0, (hu - 0.55) / 0.45))
        bg = background(now, halo=(W / 2, REEL_CY - 30, 150 + 40 * held_slow, 0.14 + 0.38 * held_slow * held_slow))
        bg = under(bg, _reel_tiles(cfg, keys, x, speed=speed, spot=slow))
        light = Light()
        _reel_marker(light, tick)
        drift(ambient, light, dt, 0.55)
        fly(sparks, light, dt)
        fly(gather, light, dt)
        tick = max(0.0, tick - dt * 5)
        zoom = 1 + 0.07 * ease_out(max(0.0, (hu - 0.7) / 0.3), 2)
        film.add(compose(bg, light, zoom=zoom, focus=(W / 2, REEL_CY)))

    end_x = final_x
    elapsed = spin_ms
    if boost:
        # Para en el Boost: destello azul, «BOOST» y la cinta pega un empujón.
        b_rgb = BOOST_RGB
        pop = burst(rng, W / 2, REEL_CY, 46, 300, colors=(b_rgb, b_rgb, *SHARD_COLORS), gravity=40)
        flash = 0.45
        for t in range(FRAME_MS, 700 + 1, FRAME_MS):
            bg = background(elapsed + t, halo=(W / 2, REEL_CY - 30, 190, 0.5))
            bg = under(bg, _reel_tiles(cfg, keys, final_x, win=target, win_scale=1 + 0.12 * back(t / 300)))
            light = Light()
            drift(ambient, light, dt, 0.55)
            fly(pop, light, dt)
            frame = compose(bg, light, flash=flash, flash_rgb=b_rgb, zoom=1.07, focus=(W / 2, REEL_CY))
            art._pill(frame, b_rgb, "BOOST", f"+{shift} {'casilla' if shift == 1 else 'casillas'}", min(1.0, t / 200))
            flash *= 0.6
            film.add(_shake(frame, rng, 5 * max(0.0, 1 - t / 400)))
        elapsed += 700
        end_x = final_x + shift * STEP + rng.uniform(-(TW / 2 - 8), TW / 2 - 8) - (final_x - (target * STEP + TW / 2 - W / 2))
        push_ms = 650 + shift * 250
        trail: list[Shard] = []
        for t in range(FRAME_MS, push_ms + 1, FRAME_MS):
            q = t / push_ms
            x = final_x + (end_x - final_x) * back(q) if q < 1 else end_x
            speed = (end_x - final_x) / push_ms * 1000 * 2 * (1 - q)
            if rng.random() < 0.9:
                trail.append(Shard(W / 2 + rng.uniform(-40, 40), REEL_CY + rng.uniform(-50, 50), -260, 0, rng.uniform(1.5, 3), 0, 0,
                                   b_rgb, 1.0, 2.5, 0.5))
            bg = background(elapsed + t, halo=(W / 2, REEL_CY - 30, 190, 0.4))
            bg = under(bg, _reel_tiles(cfg, keys, x, speed=abs(speed), spot=1.0))
            light = Light()
            _reel_marker(light, 1.0 - q)
            drift(ambient, light, dt, 0.55)
            fly(trail, light, dt)
            film.add(compose(bg, light, zoom=1.07, focus=(W / 2, REEL_CY)))
        elapsed += push_ms

    big, small = _reel_result(cfg, reward, mult)
    if boost:
        small = f"{small} · boost +{shift}"
    result_ms, pill_at = REEL_RESULT_MS, 300
    front = face = None
    if reveal is not None:
        front, face = art._tile_for(cfg, reward, 1.0, lit=True), _object_face(cfg, reveal)
        result_ms = REVEAL_AT_MS + REVEAL_FLIP_MS + REVEAL_HOLD_MS
        pill_at = REVEAL_AT_MS + REVEAL_FLIP_MS // 2
        big = str(reveal["name"])[:28]
        small = f"{reveal.get('set') or 'Objeto'} · {rarity(cfg, reward['rarity'])['name']}"
    pop = burst(rng, W / 2, REEL_CY, 70 if is_rare(cfg, reward["rarity"]) or mult > 1 else 40, 320, colors=(rgb, rgb, *SHARD_COLORS), gravity=60)
    flash = 0.55
    flipped = False
    for t in range(FRAME_MS, result_ms + 1, FRAME_MS):
        held_t = t - t % (2 * FRAME_MS)
        win_face = None
        if face is not None and t >= REVEAL_AT_MS:
            u = (t - REVEAL_AT_MS) / REVEAL_FLIP_MS
            win_face = _flip(front, face, u)
            if u >= 0.5 and not flipped:  # al asomar el objeto: destello y cristales
                flipped = True
                pop += burst(rng, W / 2, REEL_CY, 46, 300, colors=(rgb, rgb, *SHARD_COLORS), gravity=60)
                flash = 0.4
        bg = background(elapsed + t, halo=(W / 2, REEL_CY - 30, 190, 0.52 - 0.2 * min(1.0, held_t / 900)))
        bg = under(bg, _reel_tiles(cfg, keys, end_x, win=land, near=target + side if side else None,
                                   win_scale=1 + 0.1 * back(t / 420), near_k=max(0.0, 1 - t / 500), win_face=win_face))
        light = Light()
        drift(ambient, light, dt, 0.55)
        fly(pop, light, dt)
        frame = compose(bg, light, flash=flash, flash_rgb=mix(rgb, MOON, 0.5), zoom=1.07 - 0.07 * ease_out(held_t / 700), focus=(W / 2, REEL_CY))
        art._pill(frame, rgb, big, small, max(0.0, (t - pill_at) / 360))
        flash *= 0.55
        film.add(frame)
    return film.finish([hex_to_rgb(level["color"]) for level in levels(cfg)] + [BOOST_RGB])


def render_roulette_still(cfg: dict[str, Any]) -> bytes:
    rewards = sorted(cfg["roulette"], key=lambda r: rarity_level(cfg, r["rarity"]))
    keys = [rewards[(i * 3 + 1) % len(rewards)] for i in range(9)]
    bg = background(0, halo=(W / 2, REEL_CY - 30, 150, 0.14))
    bg = under(bg, _reel_tiles(cfg, keys, 4 * STEP + TW / 2 - W / 2))
    light = Light()
    _reel_marker(light, 0.0)
    drift(drifting(random.Random(1), 10), light, 0.0, 0.55)
    return art._png(compose(bg, light))


# ---------------------------------------------------------------------------
# Gacha


CX, CY = W / 2, H / 2


def _star_timeline(cfg: dict[str, Any], result: dict[str, Any], rng: random.Random):
    """Entrada, una espera por cada subida de rareza (la última más larga), a veces una
    falsa alarma que se apaga, el estallido y la tarjeta."""
    target = rarity_level(cfg, result["rarity"])
    top = result["rarity"] == DEST_ID
    t_comet, t_arrive = 420, 1500
    t = t_arrive + 400
    ups: list[tuple[int, int, int]] = []  # (empieza a cargar, sube, nivel)
    for level in range(1, target + 1):
        hold = 1250 if level == target else 640
        ups.append((t, t + hold, level))
        t += hold + 280
    fizz: tuple[int, int] | None = None
    if not top and rng.random() < 0.55:
        fizz = (t, t + 1000)
        t += 1250
    t_burst = t + 200
    return target, top, t_comet, t_arrive, ups, fizz, t_burst, t_burst + 360, t_burst + (1500 if top else 1000)


def _place(card: Image.Image, scale_k: float, alpha: float) -> tuple[Image.Image, tuple[int, int]] | None:
    if scale_k <= 0.05 or alpha <= 0.02:
        return None
    piece = card.resize((max(1, int(card.width * scale_k)), max(1, int(card.height * scale_k))), Image.Resampling.BILINEAR)
    if alpha < 1:
        piece.putalpha(piece.getchannel("A").point(lambda v: int(v * alpha)))
    return piece, (int(CX - piece.width / 2), int(CY - piece.height / 2))


def render_star(cfg: dict[str, Any], result: dict[str, Any], seed: int | None = None) -> Animation:
    rng = random.Random(seed)
    colors = [hex_to_rgb(level["color"]) for level in levels(cfg)]
    target, top, t_comet, t_arrive, ups, fizz, t_burst, t_reveal, t_end = _star_timeline(cfg, result, rng)
    rar = rarity(cfg, result["rarity"])
    card = art._card(colors[target], result["name"], rar["name"], int(rar["stars"]), top, result.get("image"))
    film = _Film()
    ambient = drifting(rng, 12)
    orbit: list[list[float]] = []  # ángulo, radio, velocidad, nivel
    spirals: list[list[float]] = []  # ángulo, radio, fuerza
    rings: list[tuple[int, tuple[int, int, int]]] = []
    particles: list[Shard] = []
    streaks: list[tuple[float, float]] = []  # ángulo, largo
    trail: list[tuple[float, float]] = []
    level, flash, flash_rgb, dim, mist_pulse = 0, 0.0, MOON, 1.0, 0.0
    done: set[int] = set()
    fizzed = burst_done = False
    dt = FRAME_MS / 1000
    for now in range(0, t_end + 1, FRAME_MS):
        for _start, at, lvl in ups:
            if lvl not in done and now >= at:
                done.add(lvl)
                level = lvl
                flash, flash_rgb = 0.35, colors[lvl]
                rings.append((now, colors[lvl]))
                mist_pulse = 1.0
                for _ in range(6):  # la racha: seis cristales más girando por cada subida
                    orbit.append([rng.random() * math.tau, 34 + lvl * 7 + rng.uniform(-4, 4), rng.uniform(1.6, 2.6), lvl])
                particles += burst(rng, CX, CY, 18 + lvl * 6, 220, colors=(colors[lvl], colors[lvl], *SHARD_COLORS[:2]))
        if fizz and not fizzed and now >= fizz[1]:
            fizzed, dim = True, 0.6
            for o in orbit:  # falsa alarma: la mitad de los cristales caen apagados
                particles.append(Shard(CX + math.cos(o[0]) * o[1], CY + math.sin(o[0]) * o[1], math.cos(o[0]) * 20, 10, 2.4, o[0], 2,
                                       (120, 124, 136), 1.0, 0.7, 0.5, 120))
            orbit = orbit[: len(orbit) // 2]
        if not burst_done and now >= t_burst:
            burst_done = True
            flash, flash_rgb = 0.75, colors[target]
            rings.append((now, colors[target]))
            rings.append((now + 120, MOON))
            particles += burst(rng, CX, CY, 150 if top else 90, 520 if top else 360, colors=(colors[target], colors[target], *SHARD_COLORS), gravity=50)
            streaks = [(rng.random() * math.tau, rng.uniform(140, 320)) for _ in range(16 if top else 10)]
            orbit = []
        holding = any(s <= now < at for s, at, _ in ups) or (fizz is not None and fizz[0] <= now < fizz[1])
        shake = 0.0
        for s, at, lvl in ups:
            if s <= now < at:
                p = (now - s) / (at - s)
                shake = max(shake, p * p * (5 if lvl == target else 3))
        if fizz and fizz[0] <= now < fizz[1]:
            p = (now - fizz[0]) / (fizz[1] - fizz[0])
            shake = max(shake, p * p * 4)
        color = colors[level]
        tension = 0.0  # desde la última subida hasta el estallido: las bandas se cierran
        if ups and ups[-1][0] <= now < t_burst:
            tension = min(1.0, (now - ups[-1][0]) / max(1, t_burst - ups[-1][0]))

        bg = background(now, mist_k=1.0 + 0.6 * mist_pulse, halo=(CX, CY, 170, (0.12 if now < t_arrive else 0.3) * dim))
        mist_pulse = max(0.0, mist_pulse - dt * 1.6)
        light = Light()
        drift(ambient, light, dt, 0.5)

        # Hilo de luz que entra, como la magia de la mano, y enciende el orbe.
        if t_comet <= now < t_arrive + 140:
            u = min(1.0, (now - t_comet) / (t_arrive - t_comet))
            e = ease_out(u, 2.4)
            p0, p1 = (-30, H * 0.25), (W * 0.3, H * 0.9)
            x = (1 - e) ** 2 * p0[0] + 2 * (1 - e) * e * p1[0] + e * e * CX
            y = (1 - e) ** 2 * p0[1] + 2 * (1 - e) * e * p1[1] + e * e * CY
            trail.append((x + math.sin(now / 90) * 3, y))
            del trail[:-22]
            if len(trail) > 2:
                wisp(light, trail, MOON, 1.0, 3)
            add_glow(bg, x, y, 30, MOON, 0.9)
            if u >= 1 and not rings:
                rings.append((now, MOON))
                flash, flash_rgb = 0.25, MOON

        # Humo que entra en espiral al orbe mientras carga.
        if (holding or (t_arrive <= now < t_burst and rng.random() < 0.3)) and not burst_done:
            for _ in range(2 if holding else 1):
                spirals.append([rng.random() * math.tau, rng.uniform(120, 170), 1.0])
        for sp in spirals[:]:
            sp[1] -= (90 + (1 - sp[1] / 170) * 220) * dt
            sp[0] += 2.6 * dt
            sp[2] = min(1.0, sp[1] / 60)
            if sp[1] < 18 or burst_done:
                spirals.remove(sp)
                continue
            points = [(CX + math.cos(sp[0] - j * 0.09) * (sp[1] + j * 6), CY + math.sin(sp[0] - j * 0.09) * (sp[1] + j * 6) * 0.8) for j in range(10)]
            wisp(light, points[::-1], mix(MOON, color, 0.5) if level else MOON, 0.6 * sp[2], 1.4)

        # Orbe con sus cristales en órbita.
        if now >= t_arrive and (not burst_done or now < t_burst + 380):
            radius = 6 + 13 * back((now - t_arrive) / 380) + math.sin(now / 120) * 1.4 + shake * 0.5
            alpha = 1.0
            if burst_done:
                k = (now - t_burst) / 380
                radius *= 1 + k * 3
                alpha = max(0.0, 1 - k)
            ox = CX + (rng.random() - 0.5) * shake
            oy = CY + (rng.random() - 0.5) * shake
            add_glow(bg, ox, oy, radius * 5, color if level else MOON, 0.8 * dim * alpha)
            add_glow(bg, ox, oy, radius * 1.8, MOON, 0.9 * dim * alpha)
            core = radius * 0.42
            light.draw.ellipse((ox - core, oy - core, ox + core, oy + core), fill=scale(MOON, dim * alpha))
            spin = 1.0 + (2.4 if holding else 0) + tension * 3
            for o in orbit:
                o[0] += o[2] * spin * dt
                Shard(ox + math.cos(o[0]) * o[1], oy + math.sin(o[0]) * o[1] * 0.55, 0, 0, 3.0, o[0] * 2, 0, colors[int(o[3])]).draw(light, dim)

        for start, rgb in rings[:]:
            if now < start:
                continue
            r = (now - start) * 0.4
            a = 1 - r / 300
            if a <= 0:
                rings.remove((start, rgb))
                continue
            light.draw.ellipse((CX - r, CY - r * 0.75, CX + r, CY + r * 0.75), outline=scale(rgb, a * 0.9), width=max(1, int(3 * a)))

        if burst_done:
            k = max(0.0, 1 - (now - t_burst) / 700)
            for a, length in streaks:
                reach = length * (1.2 - k)
                light.draw.line((CX + math.cos(a) * 20, CY + math.sin(a) * 20, CX + math.cos(a) * reach, CY + math.sin(a) * reach),
                                fill=scale(mix(colors[target], MOON, 0.4), k), width=1)
        fly(particles, light, dt)

        layers = []
        if now >= t_reveal:
            appear = (now - t_reveal) / 520
            placed = _place(card, 0.6 + 0.4 * back(appear), min(1.0, appear * 2.2))
            if placed:
                layers.append(placed)
            bg = bg * (1 - 0.45 * min(1.0, (now - t_reveal) / 700))
        bars = 1 + 0.7 * (tension if not burst_done else max(0.0, 1 - (now - t_burst) / 300))
        frame = compose(bg, light, flash=flash, flash_rgb=flash_rgb, bars=bars, layers=layers)
        flash = max(0.0, flash - dt * 2.2)
        film.add(_shake(frame, rng, shake))
    return film.finish(colors)


def render_star_still(cfg: dict[str, Any]) -> bytes:
    rgb = hex_to_rgb(cfg["banner_color"])
    bg = background(0, halo=(CX, CY, 170, 0.3))
    add_glow(bg, CX, CY, 100, rgb, 0.8)
    add_glow(bg, CX, CY, 34, MOON, 0.9)
    light = Light()
    light.draw.ellipse((CX - 8, CY - 8, CX + 8, CY + 8), fill=MOON)
    for j in range(6):
        a = j * math.tau / 6 + 0.3
        Shard(CX + math.cos(a) * 46, CY + math.sin(a) * 46 * 0.55, 0, 0, 3.0, a * 2, 0, rgb).draw(light)
    drift(drifting(random.Random(11), 12), light, 0.0, 0.5)
    frame = compose(bg, light)
    art._text_center(ImageDraw.Draw(frame), W / 2, H - 50, "Pulsa Tirar", art._font(15), (200, 204, 214))
    return art._png(frame)


# ---------------------------------------------------------------------------
# Ruleta de casino


CASINO_STEP = 360 / len(CASINO_WHEEL)
WHEEL_R = 128  # borde de la rueda
POCKET_OUT, POCKET_IN = 112, 84  # anillo de casillas
TRACK_R, REST_R = 119, 97  # donde corre la bola y donde se queda
CASINO_SPIN_MS = 7000
CASINO_RESULT_MS = 1600
POCKET_RGB = {"red": (150, 26, 40), "black": (14, 15, 20), "green": (14, 118, 82)}
POCKET_GLOW = {"red": (255, 70, 86), "black": (220, 226, 240), "green": (60, 230, 160)}
POCKET_NAME = {"red": "Rojo", "black": "Negro", "green": "Verde"}
SILVER = (178, 184, 200)


def _pocket_angle(index: int) -> float:
    """Ángulo (grados, sentido horario, 0 = derecha) del centro de una casilla con la rueda quieta."""
    return -90 + index * CASINO_STEP


@lru_cache(maxsize=1)
def _wheel() -> Image.Image:
    """La rueda en plata y noche, con la cinta azul alrededor del centro. Se dibuja al
    doble y se reduce; luego se gira en cada fotograma."""
    k = 2
    size = (WHEEL_R * 2 + 8) * k
    c = size / 2
    wheel = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(wheel)

    def ring(r: float, fill) -> None:
        draw.ellipse((c - r * k, c - r * k, c + r * k, c + r * k), fill=fill)

    ring(WHEEL_R, (54, 57, 70))
    ring(WHEEL_R - 3, (20, 21, 28))
    ring(POCKET_OUT + 3, SILVER)
    box = (c - POCKET_OUT * k, c - POCKET_OUT * k, c + POCKET_OUT * k, c + POCKET_OUT * k)
    for index, number in enumerate(CASINO_WHEEL):
        a = _pocket_angle(index)
        draw.pieslice(box, a - CASINO_STEP / 2, a + CASINO_STEP / 2, fill=POCKET_RGB[casino_color(number)])
    for index in range(len(CASINO_WHEEL)):
        a = math.radians(_pocket_angle(index) - CASINO_STEP / 2)
        draw.line((c + math.cos(a) * POCKET_IN * k, c + math.sin(a) * POCKET_IN * k, c + math.cos(a) * POCKET_OUT * k, c + math.sin(a) * POCKET_OUT * k),
                  fill=SILVER, width=k)
    font = art._font(11 * k)
    for index, number in enumerate(CASINO_WHEEL):
        a = _pocket_angle(index)
        label = Image.new("RGBA", (28 * k, 16 * k), (0, 0, 0, 0))
        ImageDraw.Draw(label).text((14 * k, 8 * k), str(number), font=font, fill=MOON, anchor="mm")
        label = label.rotate(-(a + 90), resample=Image.Resampling.BICUBIC, expand=True)
        r = (POCKET_OUT - 9) * k
        x, y = c + math.cos(math.radians(a)) * r, c + math.sin(math.radians(a)) * r
        wheel.alpha_composite(label, (int(x - label.width / 2), int(y - label.height / 2)))
    draw = ImageDraw.Draw(wheel)
    ring(POCKET_IN, SILVER)
    ring(POCKET_IN - 2, RIBBON)
    ring(POCKET_IN - 5, (24, 25, 33))
    ring(58, (16, 17, 23))
    for spoke in range(4):
        a = math.radians(spoke * 90 + 45)
        draw.line((c, c, c + math.cos(a) * 52 * k, c + math.sin(a) * 52 * k), fill=SILVER, width=4 * k)
    ring(13, (200, 206, 222))
    ring(6, (250, 252, 255))
    return wheel.resize((size // k, size // k), Image.Resampling.LANCZOS)


@lru_cache(maxsize=1)
def _ball() -> Image.Image:
    img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((2, 2, 13, 13), fill=(238, 242, 252, 255))
    draw.ellipse((4.5, 3.5, 8, 7), fill=(255, 255, 255, 255))
    return img


def _pocket_mask(angle: float, r_out: float, r_in: float) -> Image.Image:
    """Máscara de una casilla (en pantalla) con la rueda centrada."""
    mask = Image.new("L", (W, H), 0)
    draw = ImageDraw.Draw(mask)
    draw.pieslice((W / 2 - r_out, H / 2 - r_out, W / 2 + r_out, H / 2 + r_out), angle - CASINO_STEP / 2, angle + CASINO_STEP / 2, fill=255)
    draw.ellipse((W / 2 - r_in, H / 2 - r_in, W / 2 + r_in, H / 2 + r_in), fill=0)
    return mask


def _bounces(rng: random.Random) -> tuple[tuple[float, float, float], ...]:
    """Rebotes de la bola al caer: (salto en casillas, altura en px, duración relativa).
    Saltos grandes al principio que se van apagando, a un lado o a otro."""
    out = []
    amp = rng.uniform(2.6, 4.2)
    height = rng.uniform(13, 18)
    n = rng.randint(6, 9)
    for i in range(n):
        sign = 1 if i == 0 else rng.choice((-1, 1, 1))
        out.append((sign * amp * rng.uniform(0.6, 1.0), height * rng.uniform(0.75, 1.0), 1.0 - i * 0.07))
        amp *= rng.uniform(0.5, 0.72)
        height *= rng.uniform(0.55, 0.75)
    return tuple(out)


BOUNCE_START, BOUNCE_END = 0.5, 0.95


def _ball_at(u: float, index: int, start: float, wheel_turns: float, ball_turns: float,
             bounces: tuple[tuple[float, float, float], ...] = ()) -> tuple[float, float, float, float]:
    """Rueda y bola en el instante `u` (0→1): la rueda gira a un lado y la bola al otro;
    al final la bola cae al anillo, rebota varias veces entre casillas (saltos que se van
    apagando) y se queda en la suya."""
    wheel_deg = start - wheel_turns * 360 * (1 - (1 - u) ** 2)
    k = min(1.0, u / 0.62)
    rel = ball_turns * 360 * (1 - k) ** 2.6
    p = max(0.0, min(1.0, (u - BOUNCE_START) / (BOUNCE_END - BOUNCE_START)))
    drop = min(1.0, p / 0.12)
    radius = TRACK_R + (REST_R - TRACK_R) * (drop * drop * (3 - 2 * drop))
    if bounces and p > 0:
        total_jump = sum(j for j, _h, _d in bounces) * CASINO_STEP
        durations = [d for _j, _h, d in bounces]
        span = sum(durations)
        cum, t0 = 0.0, 0.0
        q = p * span
        for jump, hop, dur in bounces:
            if q <= t0 + dur:
                f = (q - t0) / dur
                cum += jump * CASINO_STEP * (f * f * (3 - 2 * f))
                radius += hop * math.sin(math.pi * f) * (1 - p * 0.3)
                break
            cum += jump * CASINO_STEP
            t0 += dur
        entry = min(1.0, p / 0.08)
        rel += (cum - total_jump) * entry
    return wheel_deg, _pocket_angle(index) + wheel_deg + rel, radius, drop


def _ball_trail(u: float, motion: tuple[Any, ...], max_deg: float = 70.0) -> list[tuple[float, float]]:
    """Estela que sigue la curva de la bola hacia atrás en el tiempo (como mucho `max_deg`)."""
    _, b0, _, _ = _ball_at(u, *motion)
    points = []
    for j in range(40):
        uu = max(0.0, u - j * 0.0016)
        _, deg, r, _ = _ball_at(uu, *motion)
        if abs(deg - b0) > max_deg:
            break
        points.append((W / 2 + math.cos(math.radians(deg)) * r, H / 2 + math.sin(math.radians(deg)) * r))
        if uu == 0:
            break
    return points[::-1]


def _wheel_layer(wheel_deg: float) -> Image.Image:
    wheel = _wheel().rotate(-wheel_deg, resample=Image.Resampling.BILINEAR)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    layer.alpha_composite(wheel, (int(W / 2 - wheel.width / 2), int(H / 2 - wheel.height / 2)))
    return layer


def render_casino(number: int, seed: int | None = None) -> Animation:
    rng = random.Random(seed)
    index = CASINO_WHEEL.index(number)
    motion = (index, rng.random() * 360, 1.1 + rng.random() * 0.3, 6 + rng.random() * 1.5, _bounces(rng))
    color = casino_color(number)
    glow = POCKET_GLOW[color]
    film = _Film()
    ambient = drifting(rng, 10)
    ticks: list[list[float]] = []  # casilla, intensidad
    last_pocket = None
    pop: list[Shard] = []
    final: tuple[float, float] | None = None
    dt = FRAME_MS / 1000
    for now in range(0, CASINO_SPIN_MS + CASINO_RESULT_MS + 1, FRAME_MS):
        u = min(1.0, now / CASINO_SPIN_MS)
        t = now - CASINO_SPIN_MS  # tiempo desde que para
        wheel_deg, ball_deg, radius, drop = _ball_at(u, *motion)
        rad = math.radians(ball_deg)
        bx, by = W / 2 + math.cos(rad) * radius, H / 2 + math.sin(rad) * radius
        # La rueda, el halo y la cámara se mueven despacio: van a la mitad de fotogramas y el
        # GIF pesa casi la mitad. La bola, su estela y las casillas que pisa van a todos.
        held = now - now % (2 * FRAME_MS)
        hu = min(1.0, held / CASINO_SPIN_MS)
        wheel_deg, held_ball, held_r, drop = _ball_at(hu, *motion)
        held_rad = math.radians(held_ball)
        camera = (W / 2 + math.cos(held_rad) * held_r, H / 2 + math.sin(held_rad) * held_r)
        if final is None and u >= 1:
            final = (bx, by)
            pop = burst(rng, bx, by, 60, 260, colors=(glow, glow, *SHARD_COLORS), gravity=40)
        if u > 0.6:  # la casilla que pisa la bola se enciende un instante
            pocket = round((ball_deg - _ball_at(u, *motion)[0] - _pocket_angle(0)) / CASINO_STEP) % len(CASINO_WHEEL)
            if pocket != last_pocket:
                ticks.append([pocket, 1.0])
                last_pocket = pocket
        bg = background(now, halo=(W / 2, H / 2, 175, 0.18 + 0.15 * drop))
        bg = under(bg, _wheel_layer(wheel_deg))
        light = Light()
        drift(ambient, light, dt, 0.45)
        for tick in ticks[:]:
            n = CASINO_WHEEL[int(tick[0])]
            light.img.paste(scale(POCKET_GLOW[casino_color(n)], 0.55 * tick[1]), (0, 0),
                            _pocket_mask(_pocket_angle(int(tick[0])) + wheel_deg, POCKET_OUT, POCKET_IN))
            tick[1] -= dt * 4
            if tick[1] <= 0:
                ticks.remove(tick)
        if u >= 1:
            light.img.paste(scale(glow, 0.7 * (0.8 + 0.2 * math.sin(t / 90))), (0, 0),
                            _pocket_mask(_pocket_angle(index) + wheel_deg, POCKET_OUT + 2, POCKET_IN))
        trail = _ball_trail(u, motion)
        if len(trail) > 2:
            wisp(light, trail, MOON, 0.9, 3)
        add_glow(bg, bx, by, 16, MOON, 0.6)
        fly(pop, light, dt)
        held_t = held - CASINO_SPIN_MS
        zoom = 1 + 0.32 * ease_out(max(0.0, (hu - 0.72) / 0.28), 2) if hu < 1 else 1.32 - 0.18 * ease_out(held_t / 900)
        frame = compose(bg, light, layers=[(_ball(), (int(bx - 8), int(by - 8)))], zoom=zoom, focus=final or camera,
                        flash=0.07 if 0 <= t < FRAME_MS else 0.0, flash_rgb=glow)
        if u >= 1:
            art._pill(frame, glow if color != "black" else (226, 228, 234), str(number), POCKET_NAME[color], max(0.0, (t - 250) / 300))
        film.add(frame)
    return film.finish(tuple(POCKET_GLOW.values()))


def render_casino_still() -> bytes:
    bg = background(0, halo=(W / 2, H / 2, 175, 0.18))
    bg = under(bg, _wheel_layer(0))
    rad = math.radians(-90 + 12)
    bx, by = W / 2 + math.cos(rad) * TRACK_R, H / 2 + math.sin(rad) * TRACK_R
    add_glow(bg, bx, by, 16, MOON, 0.6)
    light = Light()
    drift(drifting(random.Random(3), 10), light, 0.0, 0.45)
    frame = compose(bg, light, layers=[(_ball(), (int(bx - 8), int(by - 8)))])
    art._text_center(ImageDraw.Draw(frame), W / 2, H - BAR + 3, "Elige cuánto y a qué color", art._font(12, bold=False), (176, 182, 200))
    return art._png(frame)


# ---------------------------------------------------------------------------
# Moneda del doble o nada


LEDGE_Y = H * 0.74


@lru_cache(maxsize=8)
def _coin_face(text: str, win: bool, size: int = 110) -> Image.Image:
    """Cara de plata con el canto azul (la de ×2) o cara apagada (la de perder)."""
    k = 3
    s = size * k
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if win:
        rim, body, ink, shine = RIBBON, (214, 220, 234), (24, 28, 44), (255, 255, 255)
    else:
        rim, body, ink, shine = (70, 74, 90), (40, 42, 54), (200, 204, 216), (120, 126, 146)
    draw.ellipse((0, 0, s - 1, s - 1), fill=rim)
    draw.ellipse((5 * k, 5 * k, s - 5 * k, s - 5 * k), fill=mix(body, (0, 0, 0), 0.15))
    draw.ellipse((9 * k, 9 * k, s - 9 * k, s - 9 * k), fill=body)
    gloss = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(gloss).ellipse((s * 0.18, s * 0.12, s * 0.55, s * 0.42), fill=shine + (90,))
    img.alpha_composite(gloss.filter(ImageFilter.GaussianBlur(8 * k)))
    draw.text((s / 2, s / 2), text, font=art._font((34 if len(text) <= 3 else 25) * k), fill=ink, anchor="mm")
    return img.resize((size, size), Image.Resampling.LANCZOS)


def _coin_sprite(front: Image.Image, back_face: Image.Image, phi: float) -> Image.Image:
    """Moneda girando sobre su eje vertical, con el canto azul cuando se ve de lado."""
    c = math.cos(phi)
    src = front if c >= 0 else back_face
    w = max(3, int(src.width * abs(c)))
    piece = src.resize((w, src.height), Image.Resampling.BILINEAR)
    thick = max(2, int(7 * (1 - abs(c))))
    out = Image.new("RGBA", (max(w, 4) + thick, src.height), (0, 0, 0, 0))
    edge = Image.new("RGBA", (w, src.height), (0, 0, 0, 0))
    ImageDraw.Draw(edge).ellipse((0, 0, w - 1, src.height - 1), fill=mix(RIBBON, (10, 12, 30), 0.35) + (255,))
    for i in range(thick, 0, -1):
        out.alpha_composite(edge, (i if c < 0 else thick - i, 0))
    out.alpha_composite(piece, (0 if c < 0 else thick, 0))
    return out


@lru_cache(maxsize=1)
def _ledge() -> Image.Image:
    """La repisa de piedra del banner: una losa oscura con el borde de arriba iluminado."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    top = int(LEDGE_Y)
    draw.polygon([(W * 0.14, top), (W * 0.86, top), (W * 0.95, top + 26), (W * 0.05, top + 26)], fill=(52, 54, 64, 255))
    draw.rectangle((W * 0.05, top + 26, W * 0.95, H), fill=(24, 25, 31, 255))
    draw.line((W * 0.14, top, W * 0.86, top), fill=(150, 156, 172, 255), width=1)
    rng = random.Random(4)
    for _ in range(14):  # grietas de la piedra
        x = rng.uniform(W * 0.1, W * 0.9)
        y = rng.uniform(top + 4, top + 22)
        draw.line((x, y, x + rng.uniform(-14, 14), y + rng.uniform(2, 8)), fill=(34, 35, 43, 255), width=1)
    return img


def _coin_shadow(bg: np.ndarray, width: float, k: float) -> np.ndarray:
    shadow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(shadow).ellipse((W / 2 - width / 2, LEDGE_Y + 2, W / 2 + width / 2, LEDGE_Y + 12), fill=int(200 * k))
    shadow = shadow.filter(ImageFilter.GaussianBlur(4))
    return bg * (1 - np.asarray(shadow, dtype=np.float32)[:, :, None] / 255 * 0.8)


def render_coin(won: bool, low_label: str, seed: int | None = None, high_label: str = "×10") -> Animation:
    """Sale de la repisa girando, se queda casi quieta en lo alto (cámara lenta, el halo se
    carga y los cristales giran alrededor) y cae de golpe. Si gana, estalla en cristales;
    si pierde, sale una bocanada de niebla y la luz se apaga."""
    rng = random.Random(seed)
    front, back_face = _coin_face(high_label, True), _coin_face(low_label, False)
    film = _Film()
    ambient = drifting(rng, 10)
    orbit = [[rng.random() * math.tau, rng.uniform(70, 95), rng.uniform(0.8, 1.6), rng.choice(SHARD_COLORS)] for _ in range(14)]
    t_up, t_hover, t_fall, t_land, t_end = 350, 1000, 2500, 3200, 4700
    half_turns = 12 + (0 if won else 1)  # termina enseñando su cara
    rest_y = LEDGE_Y - front.height / 2 + 2
    apex = H * 0.36
    ghosts: list[tuple[Image.Image, float]] = []
    pop: list[Shard] = []
    puff: list[list[float]] = []
    landed = False
    dt = FRAME_MS / 1000
    for now in range(0, t_end + 1, FRAME_MS):
        # Altura: sube rápido, flota y cae de golpe con un botecito.
        if now < t_up:
            y = rest_y
        elif now < t_hover:
            y = rest_y + (apex - rest_y) * ease_out((now - t_up) / (t_hover - t_up), 2.2)
        elif now < t_fall:
            y = apex - 8 * math.sin((now - t_hover) / (t_fall - t_hover) * math.pi)
        elif now < t_land:
            q = (now - t_fall) / (t_land - t_fall)
            y = apex + (rest_y - apex) * q * q
        else:
            q = (now - t_land) / 300
            y = rest_y - (10 * math.sin(q * math.pi) if q < 1 else 0)
        # Giro: rápido al subir, casi parado en lo alto y termina en su cara al caer.
        prog = 0.0
        if now >= t_up:
            if now < t_hover:
                prog = 0.55 * (now - t_up) / (t_hover - t_up)
            elif now < t_fall:
                prog = 0.55 + 0.2 * ease_out((now - t_hover) / (t_fall - t_hover), 1.5)
            else:
                prog = 0.75 + 0.25 * ease_out(min(1.0, (now - t_fall) / (t_land - t_fall)), 1.2)
        hovering = t_hover <= now < t_fall
        charge = ease_out((now - t_hover) / (t_fall - t_hover), 2) if hovering else (1.0 if now >= t_fall else 0.0)
        if now >= t_land and not landed:
            landed = True
            if won:
                pop = burst(rng, W / 2, rest_y, 80, 300, colors=(MOON, RIBBON, *SHARD_COLORS), gravity=70)
            else:
                puff = [[W / 2 + rng.uniform(-20, 20), rest_y + rng.uniform(-6, 6), rng.uniform(-40, 40), rng.uniform(-30, -6), 1.0] for _ in range(26)]
        lift = (rest_y - y) / (rest_y - apex)
        bg = background(now, halo=(W / 2, apex, 130 + 50 * charge, 0.12 + 0.35 * charge * (0.4 if landed and not won else 1)))
        bg = under(bg, _ledge())
        bg = _coin_shadow(bg, 80 * (1 - lift * 0.6), 1 - lift * 0.7)
        light = Light()
        drift(ambient, light, dt, 0.45, LEDGE_Y)
        if hovering or t_fall <= now < t_land:
            for o in orbit:
                o[0] += o[2] * (1.5 + 3 * charge) * dt
                Shard(W / 2 + math.cos(o[0]) * o[1], y + math.sin(o[0]) * o[1] * 0.45, 0, 0, 2.6, o[0] * 3, 0, o[3]).draw(light, 0.4 + 0.6 * charge)
        if landed:
            sprite = front if won else back_face
            if won:
                add_glow(bg, W / 2, y, 120, MOON, 0.45 * max(0.0, 1 - (now - t_land) / 1600) + 0.1)
        else:
            sprite = _coin_sprite(front, back_face, math.pi * half_turns * prog)
        layers = []
        if t_up <= now < t_hover or t_fall <= now < t_land:  # estela: los dos fotogramas anteriores, tenues
            for ghost, gy in ghosts[-2:]:
                faded = ghost.copy()
                faded.putalpha(faded.getchannel("A").point(lambda v: v // 4))
                layers.append((faded, (int(W / 2 - ghost.width / 2), int(gy - ghost.height / 2))))
        layers.append((sprite, (int(W / 2 - sprite.width / 2), int(y - sprite.height / 2))))
        ghosts.append((sprite, y))
        del ghosts[:-2]
        for p in puff[:]:
            p[0] += p[2] * dt
            p[1] += p[3] * dt
            p[4] -= dt * 0.7
            if p[4] <= 0:
                puff.remove(p)
                continue
            add_glow(bg, p[0], p[1], 26 + (1 - p[4]) * 30, (120, 124, 140), 0.25 * p[4])
        fly(pop, light, dt)
        after = 1.0 if now < t_land else max(0.0, 1 - (now - t_land) / 500)
        frame = compose(bg, light, layers=layers, flash=0.09 if won and 0 <= now - t_land < FRAME_MS else 0.0,
                        vignette=0.4 * charge * after, zoom=1 + 0.12 * charge * (1 if now < t_land else max(0.0, 1 - (now - t_land) / 600)),
                        focus=(W / 2, y))
        film.add(frame)
    return film.finish()


# ---------------------------------------------------------------------------
# Blackjack: «Foco» mientras juegas y «Duelo» cuando entra el crupier


BJ_GOLD = (245, 196, 81)
BJ_RED = (255, 86, 104)
BJ_BLUE = (78, 161, 255)
BJ_WHITE = (236, 240, 250)


def _bj_label(frame: Image.Image, x: float, y: float, text: str, size: int, rgb, alpha: int = 230, glow: bool = False) -> None:
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    art._text_center(ImageDraw.Draw(layer), x, y, text, art._font(size), tuple(rgb) + (alpha,))
    if glow:
        blurred = layer.filter(ImageFilter.GaussianBlur(7))
        frame.paste(blurred, (0, 0), blurred)
    frame.paste(layer, (0, 0), layer)


def _bj_chip(frame: Image.Image, x: float, y: float, text: str, rgb) -> None:
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    f = art._font(13)
    tw = d.textlength(text, font=f) + 18
    d.rounded_rectangle((x - tw / 2, y, x + tw / 2, y + 22), 11, fill=(12, 13, 16, 230), outline=mix(rgb, (0, 0, 0), 0.3) + (255,), width=1)
    art._text_center(d, x, y + 3, text, f, tuple(rgb) + (255,))
    frame.paste(layer, (0, 0), layer)


def _slide(card_img: Image.Image, x: float, y: float, q: float, angle: float = 0.0,
           source: tuple[float, float] = (W + 40, -60)) -> tuple[Image.Image, tuple[int, int]]:
    """Carta que llega desde `source` (el sabot, arriba a la derecha) hasta su sitio."""
    e = ease_out(min(1.0, max(0.0, q)), 3)
    sx, sy = source
    cx, cy = sx + (x - sx) * e, sy + (y - sy) * e
    img = card_img.rotate(angle + (1 - e) * 25, resample=Image.Resampling.BICUBIC, expand=True) if (angle or e < 1) else card_img
    return img, (int(cx - img.width / 2), int(cy - img.height / 2))


def _bj_total_text(cards: list[str]) -> str:
    from noah_bot.modules import gachapon_blackjack as bjl

    value, soft = bjl.total(cards)
    if bjl.is_natural(cards):
        return "BJ"
    return f"{value - 10}/{value}" if soft and value <= 21 and value != 21 else str(value)


def _focus_layers(player: list[str], dealer: list[str], hidden: bool, arrive: dict[int, float], dealer_arrive: dict[int, float],
                  rgb) -> list[tuple[Image.Image, tuple[int, int]]]:
    layers = []
    n = len(player)
    big = n <= 4
    cw, ch = (70, 98) if big else (58, 82)
    spread = 46 if big else 36
    for i, card in enumerate(player):
        x = W / 2 - 70 + (i - (n - 1) / 2) * spread
        angle = (i - (n - 1) / 2) * -6
        img = art.playing_card(card, cw, ch, None, False)
        layers.append(_slide(img, x, H / 2 + 16, arrive.get(i, 1.0), angle))
    for i, card in enumerate(dealer[:2]):
        shown = "?" if hidden and i == 1 else card
        img = art.playing_card(shown, 34, 48, None, False)
        layers.append(_slide(img, W - 112 + i * 30 + 31, 34 + 38, dealer_arrive.get(i, 1.0)))
    return layers


def render_bj_focus(player: list[str], dealer: list[str], new_from: int, bet: int, seed: int | None = None) -> Animation:
    """Tu turno: tu mano en grande, el total brillando y el crupier en pequeño. Las cartas
    desde `new_from` entran deslizándose (0 al repartir: entran todas)."""
    rng = random.Random(seed)
    film = _Film()
    ambient = drifting(rng, 8)
    value_text = _bj_total_text(player)
    rgb = BJ_BLUE
    deal = new_from == 0
    order = [("p", 0), ("d", 0), ("p", 1), ("d", 1)] if deal else [("p", i) for i in range(new_from, len(player))]
    step = 240
    t_end = len(order) * step + 380
    dt = FRAME_MS / 1000
    up = dealer[0][:-1]
    dealer_text = f"CRUPIER {11 if up == 'A' else 10 if up in ('J', 'Q', 'K') else up}"
    for now in range(0, t_end + 1, FRAME_MS):
        arrive: dict[int, float] = {}
        dealer_arrive: dict[int, float] = {}
        for k, (who, i) in enumerate(order):
            q = (now - k * step) / 420
            (arrive if who == "p" else dealer_arrive)[i] = q
        bg = background(now + 400, seed=7)
        add_glow(bg, W / 2 - 40, H / 2 + 20, 150, rgb, 0.3)
        light = Light()
        drift(ambient, light, dt, 0.5)
        layers = [(img, pos) for img, pos in _focus_layers(player, dealer, True, arrive, dealer_arrive, rgb)
                  if True]
        # Las cartas que aún no han salido no se dibujan.
        visible = []
        index = 0
        for i in range(len(player)):
            if arrive.get(i, 1.0) > 0:
                visible.append(layers[index])
            index += 1
        for i in range(2):
            if dealer_arrive.get(i, 1.0) > 0:
                visible.append(layers[index])
            index += 1
        frame = compose(bg, light, layers=visible)
        shown = all(v >= 1 for v in arrive.values()) if arrive else True
        k = 1.0 if shown else 0.0
        if now >= t_end - 380:
            k = min(1.0, (now - (t_end - 380)) / 200)
        if k > 0 or not deal:
            _bj_label(frame, W - 88, 122, value_text, 54, rgb, int(255 * max(k, 0.0 if deal else 1.0)), glow=True)
            _bj_label(frame, W - 88, 186, "TU MANO", 10, rgb, 230)
        _bj_label(frame, W - 76, 102, dealer_text, 9, (180, 186, 200), 220)
        _bj_chip(frame, 66, 46, f"{bet} ec", BJ_GOLD)
        film.add(frame)
    return film.finish((BJ_BLUE, BJ_GOLD, BJ_RED, BJ_WHITE))


def _fan_pos(n: int, i: int, cx: float, cy: float, spread: float = 16) -> tuple[float, float, float]:
    angle = (i - (n - 1) / 2) * -9
    x = cx + (i - (n - 1) / 2) * spread * 2
    y = cy + abs(i - (n - 1) / 2) * 5
    return x, y, angle


def render_bj_duel(player: list[str], dealer: list[str], result: str, big: str, small: str, seed: int | None = None) -> Animation:
    """Entra el crupier: pantalla partida, su carta tapada se gira, pide las que le toquen
    una a una y sale el resultado. `result` es el de `gachapon_blackjack`."""
    from noah_bot.modules import gachapon_blackjack as bjl

    rng = random.Random(seed)
    film = _Film()
    ambient = drifting(rng, 8)
    win = result in ("win", "dealer_bust", "blackjack")
    lose = result in ("lose", "bust")
    rgb = BJ_GOLD if win else BJ_RED if lose else BJ_WHITE
    dealer_rgb = BJ_RED if result == "dealer_bust" else None
    mine_rgb = BJ_GOLD if win else (BJ_RED if result == "bust" else None)
    dt = FRAME_MS / 1000
    t_split = 380  # la cámara se abre a dos mitades
    t_flip = t_split + 300
    draws = len(dealer) - 2
    t_draws = t_flip + 520
    t_result = t_draws + draws * 560 + 260
    t_end = t_result + 1100
    pop: list[Shard] = []
    flash = 0.0
    burst_done = False
    for now in range(0, t_end + 1, FRAME_MS):
        split = ease_out(min(1.0, now / t_split), 2)
        bg = background(now + 900, seed=5, halo=(W / 2, H / 2 - 12, 120, 0.4 * split))
        light = Light()
        drift(ambient, light, dt, 0.45)
        wisp(light, [(W / 2, 40 + i * 1.6) for i in range(int(100 * split) + 1)], RIBBON, 0.35, 1)
        layers = []
        # Tu mano: de la izquierda-centro hacia la derecha.
        n = len(player)
        for i, card in enumerate(player):
            x, y, angle = _fan_pos(n, i, W * (0.5 + 0.25 * split), H / 2 - 12)
            done = now >= t_result
            img = art.playing_card(card, 56, 80, mine_rgb if done else None, done and win)
            img = img.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
            layers.append((img, (int(x - img.width / 2), int(y - img.height / 2))))
        # El crupier: aparece a la izquierda.
        visible = 2 + max(0, min(draws, int((now - t_draws) // 560) + 1)) if now >= t_draws else 2
        dn = visible
        for i in range(visible):
            card = dealer[i]
            if i == 1 and now < t_flip + 110:
                f = (now - t_flip) / 220
                shown = "?" if f < 0.5 else card
            else:
                shown = card
            done = now >= t_result
            img = art.playing_card(shown, 56, 80, dealer_rgb if done else None, False)
            x, y, angle = _fan_pos(dn, i, W * (0.5 - 0.25 * split), H / 2 - 12)
            if i == 1 and t_flip <= now < t_flip + 220:  # giro de la tapada
                f = (now - t_flip) / 220
                sx = max(0.06, abs(1 - f * 2))
                img = img.resize((max(2, int(img.width * sx)), img.height), Image.Resampling.BILINEAR)
            img = img.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
            if i >= 2:
                q = (now - (t_draws + (i - 2) * 560)) / 420
                img, pos = _slide(img, x, y, q, 0, (W * 0.1, -70))
                layers.append((img, pos))
            else:
                layers.append((img, (int(x - img.width / 2), int(y - img.height / 2))))
            if split < 0.05:
                layers.pop()
        if now >= t_result and not burst_done:
            burst_done = True
            if win:
                pop = burst(rng, W * 0.75, H / 2 - 12, 70, 300, colors=(BJ_GOLD, BJ_GOLD, *SHARD_COLORS), gravity=50)
                flash = 0.35
        fly(pop, light, dt)
        frame = compose(bg, light, layers=layers, flash=flash, flash_rgb=BJ_GOLD)
        flash = max(0.0, flash - dt * 2)
        if split > 0.5:
            alpha = int(230 * min(1.0, (split - 0.5) * 2))
            _bj_label(frame, W * 0.25, 36, "CRUPIER", 11, (180, 186, 200), alpha)
            _bj_label(frame, W * 0.75, 36, "TÚ", 11, BJ_GOLD, alpha)
            dealer_cards = dealer[:visible] if now >= t_flip + 110 else dealer[:1]
            d_val = bjl.total(dealer_cards)[0]
            d_text = f"{d_val} · se pasa" if d_val > 21 else (f"{d_val} + ?" if now < t_flip + 110 else str(d_val))
            _bj_chip(frame, W * 0.25, 196, d_text, BJ_RED if d_val > 21 else BJ_WHITE)
            m_val = bjl.total(player)[0]
            _bj_chip(frame, W * 0.75, 196, f"{m_val} · te pasas" if m_val > 21 else _bj_total_text(player), BJ_RED if m_val > 21 else BJ_GOLD)
        if now >= t_result:
            art._pill(frame, rgb, big, small, min(1.0, (now - t_result) / 300))
        star = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(star).polygon(art._star_points(W / 2, H / 2 - 12, 22 * split, 6 * split, 4), fill=(236, 240, 250, int(255 * split)))
        glow = star.filter(ImageFilter.GaussianBlur(8))
        frame.paste(glow, (0, 0), glow)
        frame.paste(star, (0, 0), star)
        film.add(frame)
    return film.finish((BJ_BLUE, BJ_GOLD, BJ_RED, BJ_WHITE))


def render_bj_still(bet: int) -> bytes:
    """Pantalla de espera del blackjack: dos cartas boca abajo y la apuesta."""
    bg = background(0, seed=7)
    add_glow(bg, W / 2, H / 2, 150, BJ_BLUE, 0.25)
    light = Light()
    drift(drifting(random.Random(2), 8), light, 0.0, 0.5)
    layers = []
    for i in range(2):
        img = art.playing_card("?", 70, 98).rotate((i - 0.5) * -8, resample=Image.Resampling.BICUBIC, expand=True)
        layers.append((img, (int(W / 2 + (i - 0.5) * 50 - img.width / 2), int(H / 2 - img.height / 2))))
    frame = compose(bg, light, layers=layers)
    _bj_chip(frame, 66, 46, f"{bet} ec", BJ_GOLD)
    art._text_center(ImageDraw.Draw(frame), W / 2, H - BAR + 3, "Elige la apuesta y pulsa Repartir", art._font(12, bold=False), (176, 182, 200))
    return art._png(frame)


# ---------------------------------------------------------------------------
# Súper tirada ×5 del gacha: cinco estrellas caen, suben de rareza a la vez, cada una
# explota en su carta y la mejor se guarda para el final.


SUPER_SLOT = 92


def _super_label(frame: Image.Image, text: str, rgb, k: float, y: float = 46, size: int = 30) -> None:
    """Rótulo grande que aparece con un golpe («¡ÉPICO!») y se desvanece."""
    if k <= 0:
        return
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    art._text_center(ImageDraw.Draw(layer), W / 2, y, text, art._font(size), tuple(rgb) + (int(255 * min(1.0, k)),))
    glow = layer.filter(ImageFilter.GaussianBlur(8))
    frame.paste(glow, (0, 0), glow)
    frame.paste(layer, (0, 0), layer)


def render_super_gacha(cfg: dict[str, Any], pulls: list[dict[str, Any]], seed: int | None = None) -> Animation:
    """`pulls`: [{"rarity", "name", "sub", "image", "big"}]. Una tirada de golpe que se
    siente como cinco: caen, cargan juntas, suben de rareza y revientan una a una."""
    rng = random.Random(seed)
    n = len(pulls)
    colors = [hex_to_rgb(level["color"]) for level in levels(cfg)]
    names = [level["name"] for level in levels(cfg)]
    targets = [rarity_level(cfg, p["rarity"]) for p in pulls]
    best = max(range(n), key=lambda i: (targets[i], i))
    top_level = max(targets)
    xs = [W / 2 + (i - (n - 1) / 2) * SUPER_SLOT for i in range(n)]
    cy = H / 2 - 10
    cards = [
        art.mini_card(colors[targets[i]], p.get("big", ""), p["name"], p.get("sub", ""), int(rarity(cfg, p["rarity"])["stars"]),
                      p["rarity"] == DEST_ID, p.get("image"))
        for i, p in enumerate(pulls)
    ]
    # Tiempos: caída, subidas de rareza (la última más larga), a veces una falsa alarma y las revelaciones.
    falls = [i * 130 + rng.randrange(0, 60, 10) for i in range(n)]
    fall_ms = 560
    t = max(falls) + fall_ms + 300
    ups: list[tuple[int, int, int]] = []
    for lvl in range(1, top_level + 1):
        hold = (1300 if lvl >= 3 else 1050) if lvl == top_level else 560
        ups.append((t, t + hold, lvl))
        t += hold + 240
    fizz = None
    if top_level < len(colors) - 1 and rng.random() < 0.45:
        fizz = (t, t + 900)  # la mejor intenta subir otra vez... y no
        t += 1100
    order = sorted(range(n), key=lambda i: (targets[i], i))
    order.remove(best)
    order.append(best)
    reveal: dict[int, int] = {}
    t += 150
    for k, i in enumerate(order):
        if k == n - 1 and n > 1:
            t += 700  # pausa: la mejor tiembla sola
        reveal[i] = t
        t += 340
    t_end = t + 1500

    film = _Film()
    ambient = drifting(rng, 12)
    trails: list[list[tuple[float, float]]] = [[] for _ in range(n)]
    shown_level = [0] * n
    orbit: list[list[list[float]]] = [[] for _ in range(n)]
    rings: list[tuple[int, float, float, tuple[int, int, int]]] = []
    particles: list[Shard] = []
    spirals: list[list[float]] = []
    fired: set[Any] = set()
    flash, flash_rgb = 0.0, MOON
    label: tuple[str, tuple[int, int, int], int] | None = None
    dt = FRAME_MS / 1000
    for now in range(0, t_end + 1, FRAME_MS):
        light = Light()
        drift(ambient, light, dt, 0.5)
        reached = max(shown_level)
        bg = background(now, halo=(W / 2, cy, 230, 0.12 + 0.3 * reached / max(1, len(colors) - 1)))
        shake = 0.0
        # Subidas de rareza.
        charging_level = None
        for s, at, lvl in ups:
            if s <= now < at:
                charging_level = (lvl, (now - s) / (at - s))
            if now >= at and ("up", lvl) not in fired:
                fired.add(("up", lvl))
                flash, flash_rgb = 0.3 + 0.08 * lvl, colors[lvl]
                label = (f"¡{names[lvl].upper()}!", colors[lvl], now)
                for i in range(n):
                    if targets[i] >= lvl:
                        shown_level[i] = lvl
                        rings.append((now, xs[i], cy, colors[lvl]))
                        particles += burst(rng, xs[i], cy, 14 + 4 * lvl, 200, colors=(colors[lvl], colors[lvl], *SHARD_COLORS[:2]))
                        for _ in range(3):
                            orbit[i].append([rng.random() * math.tau, 18 + lvl * 3 + rng.uniform(-2, 2), rng.uniform(2, 3.2), lvl])
        if fizz and fizz[1] <= now and "fizz" not in fired:
            fired.add("fizz")
            for o in orbit[best][len(orbit[best]) // 2:]:
                particles.append(Shard(xs[best] + math.cos(o[0]) * o[1], cy + math.sin(o[0]) * o[1], math.cos(o[0]) * 20, 10, 2.2, o[0], 2,
                                       (120, 124, 136), 1.0, 0.8, 0.5, 120))
            orbit[best] = orbit[best][: len(orbit[best]) // 2]
        if charging_level:
            lvl, p = charging_level
            shake = max(shake, p * p * (4 if lvl == top_level else 2.5))
            if rng.random() < 0.9:
                for i in range(n):
                    if targets[i] >= lvl and rng.random() < 0.5:
                        spirals.append([i, rng.random() * math.tau, rng.uniform(55, 80)])
        fizzing = fizz is not None and fizz[0] <= now < fizz[1]
        if fizzing:
            p = (now - fizz[0]) / (fizz[1] - fizz[0])
            shake = max(shake, p * p * 3)
            if rng.random() < 0.7:
                spirals.append([best, rng.random() * math.tau, rng.uniform(55, 80)])
        last_wait = n > 1 and reveal[best] - 700 <= now < reveal[best]
        if last_wait:
            p = (now - (reveal[best] - 700)) / 700
            shake = max(shake, p * p * 5)
            if rng.random() < 0.9:
                spirals.append([best, rng.random() * math.tau, rng.uniform(60, 90)])
        for sp in spirals[:]:
            sp[2] -= 160 * dt
            sp[1] += 3.2 * dt
            if sp[2] < 8 or now >= reveal[int(sp[0])]:
                spirals.remove(sp)
                continue
            i = int(sp[0])
            points = [(xs[i] + math.cos(sp[1] - j * 0.12) * (sp[2] + j * 3), cy + math.sin(sp[1] - j * 0.12) * (sp[2] + j * 3) * 0.85) for j in range(8)]
            wisp(light, points[::-1], mix(MOON, colors[shown_level[i]], 0.6), 0.7, 1.2)

        layers = []
        for i in range(n):
            start = falls[i]
            if now < start:
                continue
            color = colors[shown_level[i]]
            if now < start + fall_ms:  # cae como un cometa desde arriba a la derecha
                e = ease_out((now - start) / fall_ms, 2.2)
                p0, p1 = (xs[i] + 170, -40), (xs[i] + 120, cy - 40)
                x = (1 - e) ** 2 * p0[0] + 2 * (1 - e) * e * p1[0] + e * e * xs[i]
                y = (1 - e) ** 2 * p0[1] + 2 * (1 - e) * e * p1[1] + e * e * cy
                trails[i].append((x, y))
                del trails[i][:-14]
                if len(trails[i]) > 2:
                    wisp(light, trails[i], MOON, 1.0, 2.5)
                add_glow(bg, x, y, 22, MOON, 0.9)
                continue
            if ("land", i) not in fired:
                fired.add(("land", i))
                rings.append((now, xs[i], cy, MOON))
                particles += burst(rng, xs[i], cy, 10, 140)
            if now < reveal[i]:
                lvl_now = shown_level[i]
                able = charging_level is None or targets[i] >= charging_level[0]
                dim = 1.0 if able or charging_level is None else 0.45
                if last_wait:
                    dim = 1.0 if i == best else 0.4
                grow = 0.0
                if charging_level and targets[i] >= charging_level[0]:
                    grow = charging_level[1] * 5
                if (fizzing or last_wait) and i == best:
                    grow = 7 * ((now - (fizz[0] if fizzing else reveal[best] - 700)) / (900 if fizzing else 700))
                jitter = shake * (1.0 if dim > 0.5 else 0.2)
                ox = xs[i] + (rng.random() - 0.5) * jitter
                oy = cy + (rng.random() - 0.5) * jitter
                radius = 8 + lvl_now * 1.6 + grow + math.sin(now / 110 + i) * 1.2
                add_glow(bg, ox, oy, radius * 4.5, color if lvl_now else MOON, 0.75 * dim)
                add_glow(bg, ox, oy, radius * 1.7, MOON, 0.85 * dim)
                core = radius * 0.45
                light.draw.ellipse((ox - core, oy - core, ox + core, oy + core), fill=scale(MOON, dim))
                for o in orbit[i]:
                    o[0] += o[2] * (2.4 if grow else 1.0) * dt
                    Shard(ox + math.cos(o[0]) * o[1], oy + math.sin(o[0]) * o[1] * 0.6, 0, 0, 2.6, o[0] * 2, 0, colors[int(o[3])]).draw(light, dim)
                continue
            if ("reveal", i) not in fired:
                fired.add(("reveal", i))
                big = i == best
                rings.append((now, xs[i], cy, color))
                particles += burst(rng, xs[i], cy, 110 if big else 36, 420 if big else 230,
                                   colors=(color, color, *SHARD_COLORS), gravity=60)
                if big:
                    flash, flash_rgb = 0.4 + 0.05 * targets[i], color
                    rings.append((now + 110, xs[i], cy, MOON))
                    if targets[i] >= 2:
                        label = (f"¡{names[targets[i]].upper()}!", color, now)
                else:
                    flash, flash_rgb = max(flash, 0.12), color
            u = (now - reveal[i]) / 420
            final_scale = 1.12 if i == best and n > 1 and now > reveal[best] else 1.0
            k = (0.35 + 0.65 * back(u)) * final_scale
            card = cards[i]
            piece = card.resize((max(1, int(card.width * k)), max(1, int(card.height * k))), Image.Resampling.BILINEAR)
            if n > 1 and now >= reveal[best] and i != best:
                piece.putalpha(piece.getchannel("A").point(lambda v: int(v * 0.72)))
            layers.append((piece, (int(xs[i] - piece.width / 2), int(cy - piece.height / 2))))
            if i == best and now >= reveal[best]:
                add_glow(bg, xs[i], cy, 120, color, 0.35 + 0.1 * math.sin(now / 160))
        if now >= reveal[best]:
            shake = max(shake, 6 * max(0.0, 1 - (now - reveal[best]) / 350))

        for ring in rings[:]:
            start, rx, ry, rgb = ring
            if now < start:
                continue
            r = (now - start) * 0.22
            a = 1 - r / 110
            if a <= 0:
                rings.remove(ring)
                continue
            light.draw.ellipse((rx - r, ry - r * 0.8, rx + r, ry + r * 0.8), outline=scale(rgb, a), width=max(1, int(3 * a)))
        fly(particles, light, dt)
        tension = 0.0
        if charging_level and charging_level[0] == top_level:
            tension = charging_level[1]
        if last_wait:
            tension = (now - (reveal[best] - 700)) / 700
        frame = compose(bg, light, flash=flash, flash_rgb=flash_rgb, layers=layers, bars=1 + 0.6 * tension)
        flash = max(0.0, flash - dt * 2.2)
        _super_label(frame, f"SÚPER TIRADA ×{n}", (176, 182, 200), min(1.0, now / 400) * 0.8, y=BAR + 6, size=11)
        if label is not None:
            age = now - label[2]
            if age < 900:
                k = min(1.0, age / 120) * (1.0 if age < 600 else max(0.0, 1 - (age - 600) / 300))
                _super_label(frame, label[0], label[1], k, y=BAR + 24, size=int(26 + 6 * max(0.0, 1 - age / 160)))
        film.add(_shake(frame, rng, shake))
    return film.finish(colors)


# ---------------------------------------------------------------------------
# Tirada ×5 de la cinta: tragaperras de cinco rodillos que paran uno a uno, con el mejor
# al final, y el boost empujando su rodillo.


REEL5_PITCH = 92  # entre rodillos
REEL5_STEP = 112  # entre casillas de un rodillo
REEL5_SPEED = 15.0  # casillas por segundo a toda velocidad
REEL5_FULL_MS = 1800  # todos a toda velocidad antes de empezar a frenar
REEL5_DECEL_MS = 1900  # lo que tarda en frenar cada rodillo
REEL5_GAP_MS = 950  # entre que empieza a frenar un rodillo y el siguiente
REEL5_BEST_DECEL_MS = 3800  # el mejor, el último, frena muy poco a poco
REEL5_EASE = 3.0  # cuanto más alto, más rato se arrastra al final


def render_super_reel(cfg: dict[str, Any], rolls: list[dict[str, Any]], big: str, small: str, seed: int | None = None, *,
                      reveals: list[dict[str, Any] | None] | None = None) -> Animation:
    """`rolls`: [{"reward", "boost", "shift"}] (lo que devuelve `roll_roulette`). `reveals`: por
    rodillo, el objeto que ha tocado (o None); esa casilla se da la vuelta y lo enseña."""
    rng = random.Random(seed)
    n = len(rolls)
    reveals = list(reveals or []) + [None] * n
    xs = [W / 2 + (i - (n - 1) / 2) * REEL5_PITCH for i in range(n)]
    pay_y = H / 2 - 8
    targets = [rarity_level(cfg, r["reward"]["rarity"]) for r in rolls]
    best = max(range(n), key=lambda i: (targets[i], bool(rolls[i].get("boost")), i))
    order = sorted(range(n), key=lambda i: (targets[i], i))
    order.remove(best)
    order.append(best)
    # Todos giran a tope y van frenando uno detrás de otro (se solapan); el mejor, el último,
    # empieza a frenar poco después del penúltimo pero se arrastra mucho más.
    stop: dict[int, int] = {}
    decel: dict[int, int] = {}
    for k, i in enumerate(order):
        last = k == n - 1 and n > 1
        begin = REEL5_FULL_MS + k * REEL5_GAP_MS - (REEL5_GAP_MS - 600 if last else 0)
        decel[i] = REEL5_BEST_DECEL_MS if last else REEL5_DECEL_MS
        stop[i] = begin + decel[i]
    others_done = max((stop[i] for i in range(n) if i != best), default=0)
    columns = []
    for i, roll in enumerate(rolls):
        p_start = REEL5_SPEED * (stop[i] - decel[i]) / 1000
        land = int(round(p_start + REEL5_SPEED * decel[i] / 1000 / REEL5_EASE)) + 1
        keys = [art._visual_pick(cfg, rng) for _ in range(land + 6)]
        for j, key in enumerate(keys):
            while key["kind"] == "boost" and any(r["kind"] != "boost" for r in cfg["roulette"]):
                key = keys[j] = art._visual_pick(cfg, rng)
        shift = int(roll.get("shift") or 0) if roll.get("boost") else 0
        if shift:
            keys[land] = roll["boost"]
        keys[land + shift] = roll["reward"]
        columns.append({"keys": keys, "land": land, "shift": shift, "p_start": p_start})
    boost_ms, push_ms = 520, 480
    done_at = {i: stop[i] + (boost_ms + push_ms if columns[i]["shift"] else 0) for i in range(n)}
    t_all = max(done_at.values())
    faces = {i: (art._tile_for(cfg, rolls[i]["reward"], 1.0, lit=True), _object_face(cfg, reveals[i]))
             for i in range(n) if reveals[i] is not None}
    flip_at = {i: done_at[i] + 350 for i in faces}
    t_end = max([t_all + 1700] + [flip_at[i] + REVEAL_FLIP_MS + REVEAL_HOLD_MS for i in faces])

    def position(i: int, now: int) -> float:
        col = columns[i]
        start = stop[i] - decel[i]
        if now < start:
            return REEL5_SPEED * now / 1000
        if now < stop[i]:
            u = (now - start) / decel[i]
            return col["p_start"] + (col["land"] - col["p_start"]) * ease_out(u, REEL5_EASE)
        if col["shift"] and now >= stop[i] + boost_ms:
            u = (now - stop[i] - boost_ms) / push_ms
            return col["land"] + col["shift"] * back(u)
        settle = (now - stop[i]) / 160
        return col["land"] + (0.12 * math.sin(settle * math.pi) if settle < 1 else 0.0)

    film = _Film()
    ambient = drifting(rng, 10)
    particles: list[Shard] = []
    rings: list[tuple[int, float, float, tuple[int, int, int]]] = []
    fired: set[Any] = set()
    flash, flash_rgb = 0.0, MOON
    dt = FRAME_MS / 1000
    last_p = [0.0] * n
    ticks = [0] * n  # casilla que pasó por la línea en el fotograma anterior
    for now in range(0, t_end + 1, FRAME_MS):
        light = Light()
        drift(ambient, light, dt, 0.45)
        # Solo queda el mejor girando: lo demás se apaga y sube la tensión.
        waiting_best = n > 1 and others_done <= now < stop[best]
        tension = (now - others_done) / max(1, stop[best] - others_done) if waiting_best else 0.0
        bg = background(now, halo=(W / 2, pay_y, 220, 0.14 + 0.25 * tension))
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        shake = 0.0
        for i in range(n):
            col = columns[i]
            p = position(i, now)
            speed = abs(p - last_p[i]) / dt
            last_p[i] = p
            stopped = now >= stop[i]
            final = now >= done_at[i]
            # Al ir despacio, cada casilla que pasa por la línea da un «clac» de luz.
            passing = int(math.floor(p + 0.5))
            if passing != ticks[i] and not stopped and speed < 9:
                add_glow(bg, xs[i], pay_y, 46, MOON if i != best else RIBBON, 0.10 + (0.12 if i == best and waiting_best else 0.0))
                if i == best and waiting_best:
                    shake = max(shake, 1.5 + 2.5 * tension)
            ticks[i] = passing
            win = col["land"] + col["shift"]
            dim_col = 0.45 if waiting_best and i != best else 1.0
            base = int(math.floor(p))
            for j in range(base - 2, base + 3):
                if not 0 <= j < len(col["keys"]):
                    continue
                y = pay_y + (j - p) * REEL5_STEP
                dist = abs(y - pay_y) / REEL5_STEP
                if dist > 1.6:
                    continue
                alpha = max(0.0, 1 - dist * 0.62) * dim_col
                lit = final and j == win
                if lit:
                    alpha = 1.0
                elif final:
                    alpha *= 0.55
                tile = art._tile_for(cfg, col["keys"][j], max(0.1, alpha), lit)
                if lit and i in faces and now >= flip_at[i]:
                    u = (now - flip_at[i]) / REVEAL_FLIP_MS
                    tile = _flip(*faces[i], u)
                    if u >= 0.5 and ("obj", i) not in fired:
                        fired.add(("obj", i))
                        obj_rgb = hex_to_rgb(rarity(cfg, rolls[i]["reward"]["rarity"])["color"])
                        particles += burst(rng, xs[i], pay_y, 30, 240, colors=(obj_rgb, obj_rgb, *SHARD_COLORS), gravity=60)
                        flash, flash_rgb = max(flash, 0.3), obj_rgb
                if lit and i == best and n > 1:
                    pop = 1 + 0.12 * back((now - done_at[i]) / 380)
                    tile = tile.resize((int(tile.width * pop), int(tile.height * pop)), Image.Resampling.BILINEAR)
                if speed > 6 and not stopped:  # estela al girar rápido
                    ghost = art._tile_for(cfg, col["keys"][j], max(0.1, round(alpha * 0.35, 1)), False)
                    layer.alpha_composite(ghost, (int(xs[i] - ghost.width / 2), int(y + REEL5_STEP * 0.22 - ghost.height / 2)))
                layer.alpha_composite(tile, (int(xs[i] - tile.width / 2), int(y - tile.height / 2)))
            # Golpe al parar, boost y premio.
            reward_rgb = hex_to_rgb(rarity(cfg, rolls[i]["reward"]["rarity"])["color"])
            if stopped and ("stop", i) not in fired:
                fired.add(("stop", i))
                landed = col["keys"][col["land"]]
                rgb = BOOST_RGB if col["shift"] else hex_to_rgb(rarity(cfg, landed["rarity"])["color"])
                rings.append((now, xs[i], pay_y, rgb))
                particles += burst(rng, xs[i], pay_y, 16, 170, colors=(rgb, rgb, *SHARD_COLORS[:2]))
                shake = max(shake, 2.5)
                if col["shift"]:
                    flash, flash_rgb = 0.35, BOOST_RGB
            if final and ("win", i) not in fired:
                fired.add(("win", i))
                rare = is_rare(cfg, rolls[i]["reward"]["rarity"])
                big_one = i == best and n > 1
                particles += burst(rng, xs[i], pay_y, 80 if big_one else 34 if rare else 20, 380 if big_one else 240,
                                   colors=(reward_rgb, reward_rgb, *SHARD_COLORS), gravity=60)
                rings.append((now, xs[i], pay_y, reward_rgb))
                if big_one:
                    flash, flash_rgb = 0.5 + (0.2 if rare else 0), reward_rgb
                    shake = max(shake, 6)
                elif rare:
                    flash, flash_rgb = max(flash, 0.25), reward_rgb
            if final:
                add_glow(bg, xs[i], pay_y, 60 if i != best else 95, reward_rgb, 0.3 if i != best else 0.45)
            if col["shift"] and stop[i] <= now < stop[i] + boost_ms + push_ms:
                k = min(1.0, (now - stop[i]) / 150)
                _boost_tag = (xs[i], pay_y - REEL5_STEP / 2 - 6, k)
                tag = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                td = ImageDraw.Draw(tag)
                f = art._font(11)
                text = f"BOOST +{col['shift']}"
                tw = td.textlength(text, font=f) + 14
                td.rounded_rectangle((xs[i] - tw / 2, _boost_tag[1] - 10, xs[i] + tw / 2, _boost_tag[1] + 10), 9,
                                     fill=(12, 13, 16, int(230 * k)), outline=BOOST_RGB + (int(255 * k),))
                art._text_center(td, xs[i], _boost_tag[1] - 7, text, f, BOOST_RGB + (int(255 * k),))
                layer.alpha_composite(tag)
        if waiting_best:
            shake = max(shake, tension * tension * 3)
            if rng.random() < 0.8:
                a = rng.random() * math.tau
                r = rng.uniform(80, 130)
                sx, sy = xs[best] + math.cos(a) * r, pay_y + math.sin(a) * r * 0.7
                particles.append(Shard(sx, sy, (xs[best] - sx) * 1.4, (pay_y - sy) * 1.4, rng.uniform(1.6, 3), rng.random() * 6,
                                       rng.uniform(-6, 6), rng.choice(SHARD_COLORS), 1.0, 1.1, 1.0))
        bg = under(bg, layer)
        # Línea de premio: dos flechas a los lados y un marco tenue.
        k_line = 0.55 + 0.45 * (tension if waiting_best else 1.0 if now >= t_all else 0.0)
        for x_edge, d in ((10, 1), (W - 10, -1)):
            light.draw.polygon([(x_edge, pay_y - 9), (x_edge, pay_y + 9), (x_edge + 9 * d, pay_y)], fill=scale(RIBBON, 1.3 * k_line))
        light.draw.line((22, pay_y - REEL5_STEP / 2 + 4, W - 22, pay_y - REEL5_STEP / 2 + 4), fill=scale(RIBBON, 0.45 * k_line), width=1)
        light.draw.line((22, pay_y + REEL5_STEP / 2 - 4, W - 22, pay_y + REEL5_STEP / 2 - 4), fill=scale(RIBBON, 0.45 * k_line), width=1)
        for ring in rings[:]:
            start, rx, ry, rgb = ring
            r = (now - start) * 0.16
            a = 1 - r / 55
            if a <= 0:
                rings.remove(ring)
                continue
            light.draw.rounded_rectangle((rx - 44 - r, ry - 52 - r, rx + 44 + r, ry + 52 + r), 10, outline=scale(rgb, a), width=max(1, int(3 * a)))
        fly(particles, light, dt)
        frame = compose(bg, light, flash=flash, flash_rgb=flash_rgb, bars=1 + 0.6 * tension)
        flash = max(0.0, flash - dt * 2.2)
        if now >= t_all:
            best_rgb = hex_to_rgb(rarity(cfg, rolls[best]["reward"]["rarity"])["color"])
            art._pill(frame, best_rgb, big, small, max(0.0, (now - t_all - 300) / 350))
        film.add(_shake(frame, rng, shake))
    return film.finish([hex_to_rgb(level["color"]) for level in levels(cfg)] + [BOOST_RGB])
