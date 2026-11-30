"""Imágenes del gachapon, dibujadas con Pillow.

- `render_banner`: PNG del banner con el premio destacado y los últimos ganadores.
- `render_roulette`: GIF de la cinta que frena hasta el premio, y PNG del final.
- `render_star`: GIF de la estrella que sube de color por rarezas, y PNG del final.
- `render_coin`: GIF de la moneda del doble o nada.

Los GIF no tienen bucle: Discord los reproduce una vez y se quedan en el último
fotograma. Después el bot cambia el GIF por el PNG final para que no se repita al
recargar el canal. Todo esto es CPU: se llama con `asyncio.to_thread`.
"""

import io
import math
import random
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from noah_bot.modules import rich_text as rt

from noah_bot.modules.gachapon import (
    DEST_ID,
    hex_to_rgb,
    is_rare,
    levels,
    rarity,
    rarity_level,
    roulette_caption,
    roulette_label,
    roulette_name,
    roulette_value,
)

FONTS_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
BOLD_FONT = FONTS_DIR / "Inter-SemiBold.otf"
REGULAR_FONT = FONTS_DIR / "Inter-Regular.otf"

W, H = 480, 300  # animaciones
BANNER_W, BANNER_H = 960, 600
BG = (5, 6, 10)
FRAME_MS = 70  # ~14 fps; los GIF solo admiten múltiplos de 10 ms
HOLD_MS = 2200  # el último fotograma se queda quieto


@dataclass(frozen=True, slots=True)
class Animation:
    gif: bytes
    still: bytes  # PNG del último fotograma
    duration_ms: int  # lo que tarda en llegar al resultado


# ---------------------------------------------------------------------------
# Utilidades


@lru_cache(maxsize=64)
def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = BOLD_FONT if bold else REGULAR_FONT
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        for fallback in ("arialbd.ttf" if bold else "arial.ttf", "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(fallback, size)
            except OSError:
                continue
        return ImageFont.load_default()


def _scale(rgb: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    k = max(0.0, min(1.0, k))
    return (int(rgb[0] * k), int(rgb[1] * k), int(rgb[2] * k))


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))  # type: ignore[return-value]


@lru_cache(maxsize=1)
def _falloff() -> Image.Image:
    """Degradado radial: blanco en el centro y negro del todo en el borde del círculo.

    `Image.radial_gradient` no llega a 0 en los lados del cuadro y deja un borde
    cuadrado al sumar luces, así que se dibuja con círculos concéntricos."""
    size = 256
    image = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(image)
    half = size / 2
    for r in range(int(half), 0, -1):
        value = int(255 * (1 - r / half) ** 2.2)
        draw.ellipse((half - r, half - r, half + r, half + r), fill=value)
    return image.filter(ImageFilter.GaussianBlur(1.5))


@lru_cache(maxsize=512)
def _sprite(diameter: int, rgb: tuple[int, int, int]) -> Image.Image:
    diameter = max(2, diameter)
    mask = _falloff().resize((diameter, diameter), Image.Resampling.BILINEAR)
    return Image.merge("RGB", [mask.point(lambda v, c=c: v * c // 255) for c in rgb])


def _add(frame: Image.Image, sprite: Image.Image, cx: float, cy: float) -> None:
    """Suma luz (modo aditivo) centrada en (cx, cy)."""
    w, h = sprite.size
    x0, y0 = int(cx - w / 2), int(cy - h / 2)
    box = (max(0, x0), max(0, y0), min(frame.width, x0 + w), min(frame.height, y0 + h))
    if box[0] >= box[2] or box[1] >= box[3]:
        return
    region = frame.crop(box)
    part = sprite.crop((box[0] - x0, box[1] - y0, box[2] - x0, box[3] - y0))
    frame.paste(ImageChops.add(region, part), box)


def _glow(frame: Image.Image, cx: float, cy: float, radius: float, rgb: tuple[int, int, int], k: float = 1.0) -> None:
    if k <= 0.02 or radius < 1:
        return
    step = 4 if radius < 60 else 12
    diameter = max(4, int(round(radius * 2 / step)) * step)
    _add(frame, _sprite(diameter, _scale(rgb, k)), cx, cy)


GIF_DITHER = Image.Dither.FLOYDSTEINBERG  # sin tramado, los brillos se ven a escalones


def _shared_palette(frames: list[Image.Image]) -> Image.Image:
    """Una sola paleta para todo el GIF, sacada de fotogramas repartidos por la animación.

    Con una paleta por fotograma, el GIF solo guarda la zona que cambia y se ve el
    recuadro donde termina. `quantize` con octree ignora el tramado, así que la paleta
    se saca aparte y luego cada fotograma se mapea sobre ella con tramado.
    """
    picks = frames[:: max(1, len(frames) // 16)][:16] + [frames[-1]]
    tile_w, tile_h = W // 2, H // 2
    cols = 4
    rows = math.ceil(len(picks) / cols)
    mosaic = Image.new("RGB", (tile_w * cols, tile_h * rows), BG)
    for index, frame in enumerate(picks):
        mosaic.paste(frame.resize((tile_w, tile_h), Image.Resampling.BILINEAR), ((index % cols) * tile_w, (index // cols) * tile_h))
    return mosaic.quantize(colors=255, method=Image.Quantize.FASTOCTREE)


def _gif(frames: list[Image.Image], durations: list[int], dither: bool = True) -> bytes:
    """Sin tramado el GIF pesa de 2 a 4 veces menos (y sube antes a Discord), pero los
    brillos se ven a escalones: solo se usa donde hay degradados que lo necesitan."""
    palette = _shared_palette(frames)
    paletted = [f.quantize(palette=palette, dither=GIF_DITHER if dither else Image.Dither.NONE) for f in frames]
    buffer = io.BytesIO()
    # Sin `loop`: el GIF se reproduce una vez y se queda en el último fotograma.
    paletted[0].save(buffer, format="GIF", save_all=True, append_images=paletted[1:], duration=durations, disposal=1)
    return buffer.getvalue()


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _push(frames: list[Image.Image], durations: list[int], frame: Image.Image, ms: int = FRAME_MS) -> None:
    """Añade un fotograma; si es igual al anterior, alarga el anterior."""
    if frames and ImageChops.difference(frames[-1], frame).getbbox() is None:
        durations[-1] += ms
        return
    frames.append(frame)
    durations.append(ms)


def _star_points(cx: float, cy: float, outer: float, inner: float, points: int = 5, rot: float = -math.pi / 2) -> list[tuple[float, float]]:
    out = []
    for i in range(points * 2):
        r = outer if i % 2 == 0 else inner
        a = rot + i * math.pi / points
        out.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    return out


def _starfield(seed: int, w: int, h: int, count: int) -> Image.Image:
    rng = random.Random(seed)
    image = Image.new("RGB", (w, h), BG)
    draw = ImageDraw.Draw(image)
    for _ in range(count):
        x, y = rng.random() * w, rng.random() * h
        level = int(40 + rng.random() * 170)
        size = rng.random() * 1.4 + 0.4
        draw.ellipse((x, y, x + size, y + size), fill=(level, level, level))
    return image


def _text_center(draw: ImageDraw.ImageDraw, cx: float, y: float, text: str, font, fill) -> None:
    # Con fuentes de respaldo: los nombres de premios y personas traen símbolos y emojis.
    rt.draw_text(draw, (cx - rt.text_width(text, font) / 2, y), text, font, fill)


def _spaced(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font, spacing: float, fill) -> float:
    for char in text:
        draw.text((x, y), char, font=font, fill=fill)
        x += draw.textlength(char, font=font) + spacing
    return x


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: float, max_lines: int = 2) -> list[str]:
    _ = draw
    words, lines, line = rt.clean(text, font).split(), [], ""
    for word in words:
        probe = f"{line} {word}".strip()
        if rt.text_width(probe, font) <= width or not line:
            line = probe
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    lines = [rt.fit_text(item, font, width) for item in lines]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        while rt.text_width(lines[-1] + "…", font) > width and len(lines[-1]) > 1:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    return lines


# ---------------------------------------------------------------------------
# Tarjeta de resultado (gacha)


def _card(rgb: tuple[int, int, int], name: str, rarity_name: str, stars: int, top: bool) -> Image.Image:
    """Tarjeta RGBA con gema, nombre, rareza y estrellas. Sin emojis: Pillow no los pinta."""
    cw, ch, pad = 196, 214, 28
    image = Image.new("RGBA", (cw + pad * 2, ch + pad * 2), (0, 0, 0, 0))
    halo = Image.new("L", image.size, 0)
    ImageDraw.Draw(halo).rounded_rectangle((pad, pad, pad + cw, pad + ch), 14, fill=200 if top else 130)
    halo = halo.filter(ImageFilter.GaussianBlur(14))
    image.paste(Image.new("RGBA", image.size, rgb + (255,)), (0, 0), halo)

    body = Image.new("RGB", (cw, ch), (12, 13, 16))
    top_color = _mix((12, 13, 16), rgb, 0.3)
    draw = ImageDraw.Draw(body)
    for y in range(ch):
        draw.line((0, y, cw, y), fill=_mix(top_color, (12, 13, 16), min(1.0, y / (ch * 0.72))))
    mask = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, cw - 1, ch - 1), 14, fill=255)
    image.paste(body, (pad, pad), mask)

    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((pad, pad, pad + cw - 1, pad + ch - 1), 14, outline=_mix(rgb, (0, 0, 0), 0.25), width=2)
    cx = pad + cw / 2
    # Gema: destello de 4 puntas para el destacado, rombo para el resto.
    gem = Image.new("RGBA", image.size, (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(gem)
    gy = pad + 58
    if top:
        gdraw.polygon(_star_points(cx, gy, 34, 9, 4), fill=rgb + (255,))
        gdraw.polygon(_star_points(cx, gy, 16, 5, 4), fill=(255, 255, 255, 230))
    else:
        gdraw.polygon([(cx, gy - 30), (cx + 26, gy), (cx, gy + 30), (cx - 26, gy)], fill=rgb + (255,))
        gdraw.polygon([(cx, gy - 30), (cx + 26, gy), (cx, gy - 4), (cx - 26, gy)], fill=_mix(rgb, (255, 255, 255), 0.45) + (255,))
    glow = gem.filter(ImageFilter.GaussianBlur(10))
    image.alpha_composite(glow)
    image.alpha_composite(gem)

    name_font = _font(16)
    lines = _wrap(draw, name, name_font, cw - 24)
    y = pad + 106
    for line in lines:
        _text_center(draw, cx, y, line, name_font, (255, 255, 255))
        y += 21
    label_font = _font(11)
    label = rarity_name.upper()
    width = sum(draw.textlength(c, font=label_font) + 2 for c in label) - 2
    _spaced(draw, cx - width / 2, pad + 158, label, label_font, 2, rgb)
    total = stars * 18 - 4
    for i in range(stars):
        sx = cx - total / 2 + i * 18 + 7
        draw.polygon(_star_points(sx, pad + 190, 7.5, 3.2), fill=rgb)
    return image


def _place_card(frame: Image.Image, card: Image.Image, scale: float, alpha: float) -> None:
    if scale <= 0.05 or alpha <= 0.02:
        return
    w, h = card.size
    size = (max(1, int(w * scale)), max(1, int(h * scale)))
    piece = card.resize(size, Image.Resampling.BILINEAR) if scale != 1 else card
    if alpha < 1:
        piece = piece.copy()
        piece.putalpha(piece.getchannel("A").point(lambda v: int(v * alpha)))
    frame.paste(piece, (int(W / 2 - size[0] / 2), int(H / 2 - size[1] / 2)), piece)


def _back_ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 + 2.70158 * (t - 1) ** 3 + 1.70158 * (t - 1) ** 2


# ---------------------------------------------------------------------------
# Estrella (gacha)


def render_star(cfg: dict[str, Any], result: dict[str, Any], seed: int | None = None) -> Animation:
    rng = random.Random(seed)
    levels_ = levels(cfg)
    colors = [hex_to_rgb(level["color"]) for level in levels_]
    target = rarity_level(cfg, result["rarity"])
    top = result["rarity"] == DEST_ID
    rar = rarity(cfg, result["rarity"])
    cx, cy = W / 2, H / 2

    t_comet, t_arrive = 1000, 2100
    t = t_arrive + 400
    ups: list[tuple[int, int, int]] = []  # (inicio, momento de subir, nivel)
    for level in range(1, target + 1):
        hold = 1250 if level == target else 640
        ups.append((t, t + hold, level))
        t += hold + 280
    fizz: tuple[int, int] | None = None
    if not top and rng.random() < 0.55:
        fizz = (t, t + 1000)
        t += 1250
    t_burst = t + 200
    t_reveal = t_burst + 360
    t_end = t_burst + (1500 if top else 1000)

    card = _card(colors[target], result["name"], rar["name"], int(rar["stars"]), top)
    sky = _starfield(rng.randrange(10**6), W, H, 140)
    frames: list[Image.Image] = []
    durations: list[int] = []
    particles: list[list[float]] = []  # x, y, vx, vy, vida, caída, r, g, b
    inflow: list[list[float]] = []  # ángulo, radio, velocidad
    rings: list[tuple[int, tuple[int, int, int], float]] = []
    tail: list[tuple[float, float]] = []
    level = 0
    flash = 0.0
    flash_rgb = (255, 255, 255)
    dim = 1.0
    done_ups: set[int] = set()
    fizzed = burst = arrived = False

    def burst_particles(n: int, rgb: tuple[int, int, int], speed: float) -> None:
        for _ in range(n):
            a = rng.random() * math.tau
            v = speed * (0.25 + rng.random() * 0.75)
            particles.append([cx, cy, math.cos(a) * v, math.sin(a) * v, 1.0, 0.5 + rng.random() * 0.9, *rgb])

    now = 0
    while now <= t_end:
        dt = FRAME_MS / 1000
        for _start, at, lvl in ups:
            if lvl not in done_ups and now >= at:
                done_ups.add(lvl)
                level = lvl
                flash, flash_rgb = 0.9, colors[lvl]
                rings.append((now, colors[lvl], 3))
                burst_particles(30 + lvl * 10, colors[lvl], 280)
        if fizz and not fizzed and now >= fizz[1]:
            fizzed, dim = True, 0.7
            burst_particles(12, (130, 134, 142), 80)
        if not burst and now >= t_burst:
            burst = True
            flash, flash_rgb = 1.0, colors[target]
            rings.append((now, colors[target], 7))
            rings.append((now + 140, (255, 255, 255), 2))
            burst_particles(170 if top else 90, colors[target], 560 if top else 340)
            if top:
                burst_particles(60, (255, 255, 255), 440)

        holding = any(start <= now < at for start, at, _ in ups) or (fizz is not None and fizz[0] <= now < fizz[1])
        shake = 0.0
        for start, at, lvl in ups:
            if start <= now < at:
                p = (now - start) / (at - start)
                shake = max(shake, p * p * (6 if lvl == target else 3.5))
        if fizz and fizz[0] <= now < fizz[1]:
            p = (now - fizz[0]) / (fizz[1] - fizz[0])
            shake = max(shake, p * p * 4.5)
        if burst and now < t_burst + 320:
            shake = max(shake, (1 - (now - t_burst) / 320) * (11 if top else 5))
        color = colors[level]

        frame = sky.copy()
        if now > t_arrive:
            _glow(frame, cx, cy, W * 0.62, color, 0.24 * dim)
        # Lo que brilla (estelas, partículas, anillos) va en una capa aparte que se suma
        # a la imagen, para que no se vea oscuro encima de la luz.
        light = Image.new("RGB", (W, H), (0, 0, 0))
        draw = ImageDraw.Draw(light)

        # Luz que entra hacia el centro mientras carga o tiembla.
        if (now < t_arrive or holding) and not burst:
            for _ in range(3 if holding else 2):
                inflow.append([rng.random() * math.tau, 170 + rng.random() * 130, 40 + rng.random() * 60])
        for item in inflow[:]:
            item[2] += 620 * dt
            item[1] -= item[2] * dt
            if item[1] < 16:
                inflow.remove(item)
                continue
            a, r = item[0], item[1]
            length = min(42, item[2] * 0.07)
            k = min(0.75, (300 - r) / 260)
            draw.line(
                (cx + math.cos(a) * r, cy + math.sin(a) * r, cx + math.cos(a) * (r + length), cy + math.sin(a) * (r + length)),
                fill=_scale(color if now > t_arrive else (255, 255, 255), k),
                width=1,
            )

        # Cometa que cae hasta el centro.
        if t_comet <= now < t_arrive + 120:
            u = min(1.0, (now - t_comet) / (t_arrive - t_comet))
            e = 4 * u**3 if u < 0.5 else 1 - (-2 * u + 2) ** 3 / 2
            p0, p1 = (W + 40, -40), (W * 0.92, H * 0.78)
            x = (1 - e) ** 2 * p0[0] + 2 * (1 - e) * e * p1[0] + e * e * cx
            y = (1 - e) ** 2 * p0[1] + 2 * (1 - e) * e * p1[1] + e * e * cy
            tail.append((x, y))
            del tail[:-14]
            for i in range(1, len(tail)):
                q = i / len(tail)
                draw.line((*tail[i - 1], *tail[i]), fill=_scale((255, 255, 255), q * 0.9), width=max(1, int(q * 7)))
            _glow(frame, x, y, 26, (255, 255, 255), 1.0)
            if u >= 1 and not arrived:
                arrived = True
                flash, flash_rgb = 0.5, (255, 255, 255)
                rings.append((now, (255, 255, 255), 2))

        # Orbe del centro.
        if now >= t_arrive and (not burst or now < t_burst + 400):
            radius = 6 + 16 * _back_ease((now - t_arrive) / 380) + math.sin(now / 130) * 1.5 + shake * 0.4
            alpha = 1.0
            if burst:
                k = (now - t_burst) / 400
                radius *= 1 + k * 3
                alpha = max(0.0, 1 - k)
            ox = cx + (rng.random() - 0.5) * shake
            oy = cy + (rng.random() - 0.5) * shake
            _glow(frame, ox, oy, radius * 4.6, color, 0.95 * dim * alpha)
            _glow(frame, ox, oy, radius * 1.6, color, 0.7 * dim * alpha)
            core = radius * 0.45
            ImageDraw.Draw(frame).ellipse((ox - core, oy - core, ox + core, oy + core), fill=_scale((255, 255, 255), 0.95 * dim * alpha))
            if holding:
                for _ in range(4):
                    a = rng.random() * math.tau
                    length = radius * (1.3 + rng.random() * 2)
                    points = [(ox + math.cos(a) * radius * 0.6, oy + math.sin(a) * radius * 0.6)]
                    for j in range(1, 4):
                        rr = radius * 0.6 + (length - radius * 0.6) * j / 3
                        aa = a + (rng.random() - 0.5) * 0.5
                        points.append((ox + math.cos(aa) * rr, oy + math.sin(aa) * rr))
                    draw.line(points, fill=_scale(color, 0.7), width=1)

        # Rayos que giran en las rarezas altas.
        big = target >= max(2, len(levels_) - 2)
        if level >= 2 or (burst and big):
            k = max(0.0, 1 - (now - t_burst) / (t_end - t_burst)) if burst else 0.6
            strength = 0.075 * k * (1.7 if top or (level == target and big) else 1)
            if strength > 0.01:
                rays = Image.new("RGB", (W, H), (0, 0, 0))
                rdraw = ImageDraw.Draw(rays)
                base = now / 2400
                ray_rgb = _scale(color, strength * 2.2)
                for j in range(12):
                    a = base + j * math.tau / 12
                    tip = (cx + math.cos(a) * W, cy + math.sin(a) * W)
                    side = (math.cos(a + math.pi / 2) * 24, math.sin(a + math.pi / 2) * 24)
                    rdraw.polygon([(cx, cy), (tip[0] + side[0], tip[1] + side[1]), (tip[0] - side[0], tip[1] - side[1])], fill=ray_rgb)
                frame = ImageChops.add(frame, rays)

        for start, rgb, width in rings[:]:
            if now < start:
                continue
            radius = (now - start) * 0.42
            a = 1 - radius / 320
            if a <= 0:
                rings.remove((start, rgb, width))
                continue
            draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=_scale(rgb, a), width=max(1, int(width * a)))

        for p in particles[:]:
            k = 0.18**dt
            p[2] *= k
            p[3] *= k
            p[0] += p[2] * dt
            p[1] += p[3] * dt
            p[4] -= p[5] * dt
            if p[4] <= 0:
                particles.remove(p)
                continue
            size = 1.2 + p[4] * 1.4
            draw.ellipse((p[0] - size, p[1] - size, p[0] + size, p[1] + size), fill=_scale((int(p[6]), int(p[7]), int(p[8])), p[4]))

        frame = ImageChops.add(frame, light)
        if flash > 0.02:
            frame = ImageChops.add(frame, Image.new("RGB", (W, H), _scale(flash_rgb, flash * 0.55)))
        flash = max(0.0, flash - dt * 2.6)

        if now >= t_reveal:
            k = min(1.0, (now - t_reveal) / 800)
            frame = Image.blend(frame, Image.new("RGB", (W, H), BG), 0.5 * k)
            appear = (now - t_reveal) / 520
            _place_card(frame, card, 0.6 + 0.4 * _back_ease(appear), min(1.0, appear * 2.2))

        if shake > 0.5:
            frame = ImageChops.offset(frame, int((rng.random() - 0.5) * shake), int((rng.random() - 0.5) * shake))
        _push(frames, durations, frame)
        now += FRAME_MS

    durations[-1] += HOLD_MS
    return Animation(_gif(frames, durations), _png(frames[-1]), t_end)


def render_star_still(cfg: dict[str, Any]) -> bytes:
    frame = _starfield(11, W, H, 140)
    rgb = hex_to_rgb(cfg["banner_color"])
    _glow(frame, W / 2, H / 2, 110, rgb, 0.55)
    draw = ImageDraw.Draw(frame)
    draw.polygon(_star_points(W / 2, H / 2, 30, 8, 4), fill=(255, 255, 255))
    _text_center(draw, W / 2, H - 46, "Pulsa Tirar", _font(15), (200, 204, 214))
    return _png(frame)


# ---------------------------------------------------------------------------
# Cinta (ruleta)

TW, TH, STEP = 86, 104, 92


@lru_cache(maxsize=256)
def _tile(label: str, caption: str, rgb: tuple[int, int, int], hot: bool, star: bool, alpha: float = 1.0, lit: bool = False) -> Image.Image:
    pad = 16
    image = Image.new("RGBA", (TW + pad * 2, TH + pad * 2), (0, 0, 0, 0))
    if lit:
        halo = Image.new("L", image.size, 0)
        ImageDraw.Draw(halo).rounded_rectangle((pad, pad, pad + TW, pad + TH), 9, fill=230)
        image.paste(Image.new("RGBA", image.size, rgb + (255,)), (0, 0), halo.filter(ImageFilter.GaussianBlur(9)))
    body = Image.new("RGB", (TW, TH), (16, 17, 21))
    draw = ImageDraw.Draw(body)
    top = _mix((23, 24, 29), rgb, 0.22) if hot else (23, 24, 29)
    for y in range(TH):
        t = y / TH
        base = _mix(top, (15, 16, 20), t)
        glow = max(0.0, (t - 0.4) / 0.6) * 0.32
        draw.line((0, y, TW, y), fill=_mix(base, rgb, glow))
    draw.rectangle((0, TH - 3, TW, TH), fill=rgb)
    mask = Image.new("L", (TW, TH), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, TW - 1, TH - 1), 8, fill=255)
    image.paste(body, (pad, pad), mask)
    draw = ImageDraw.Draw(image)
    if lit:
        draw.rounded_rectangle((pad, pad, pad + TW - 1, pad + TH - 1), 8, outline=rgb, width=2)
    cx = pad + TW / 2
    if star:
        draw.polygon(_star_points(cx, pad + 38, 15, 6.5), fill=rgb)
        if label:
            _text_center(draw, cx, pad + 56, label, _font(15), rgb)
    else:
        font = _font(21 if len(label) > 3 else 27)
        text = Image.new("RGBA", image.size, (0, 0, 0, 0))
        _text_center(ImageDraw.Draw(text), cx, pad + 26, label, font, rgb + (255,))
        if hot:
            image.alpha_composite(text.filter(ImageFilter.GaussianBlur(5)))
        image.alpha_composite(text)
    _text_center(draw, cx, pad + 72, caption, _font(11, bold=False), (255, 255, 255, 135))
    if alpha < 1:
        image.putalpha(image.getchannel("A").point(lambda v: int(v * alpha)))
    return image


def _tile_for(cfg: dict[str, Any], reward: dict[str, Any], alpha: float = 1.0, lit: bool = False) -> Image.Image:
    rgb = hex_to_rgb(rarity(cfg, reward["rarity"])["color"])
    star = reward["kind"] in ("gacha", "item")
    label = f"+{reward['n']}" if reward["kind"] == "gacha" else ("" if reward["kind"] == "item" else roulette_label(cfg, reward))
    caption = roulette_caption(reward, roulette_value(cfg, reward) if reward["kind"] == "coins" else None)
    return _tile(label, caption, rgb, is_rare(cfg, reward["rarity"]), star, round(alpha, 1), lit)


@lru_cache(maxsize=1)
def _reel_overlay() -> Image.Image:
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    fade = int(W * 0.22)
    for x in range(fade):
        a = int(255 * (1 - x / fade) ** 1.4)
        ImageDraw.Draw(overlay).line((x, 0, x, H), fill=BG + (a,))
        ImageDraw.Draw(overlay).line((W - 1 - x, 0, W - 1 - x, H), fill=BG + (a,))
    marker = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mdraw = ImageDraw.Draw(marker)
    top, bottom, mx = H / 2 - TH / 2 - 16, H / 2 + TH / 2 + 16, W / 2
    mdraw.rectangle((mx - 1, top, mx + 1, bottom), fill=(255, 255, 255, 255))
    mdraw.polygon([(mx - 7, top - 2), (mx + 7, top - 2), (mx, top + 8)], fill=(255, 255, 255, 255))
    mdraw.polygon([(mx - 7, bottom + 2), (mx + 7, bottom + 2), (mx, bottom - 8)], fill=(255, 255, 255, 255))
    overlay.alpha_composite(marker.filter(ImageFilter.GaussianBlur(4)))
    overlay.alpha_composite(marker)
    return overlay


@lru_cache(maxsize=1)
def _reel_background() -> Image.Image:
    frame = Image.new("RGB", (W, H), BG)
    _glow(frame, W / 2, H / 2, W * 0.6, (255, 255, 255), 0.05)
    return frame


def _reel_frame(cfg: dict[str, Any], keys: list[dict[str, Any]], x: float, speed: float = 0.0, win: int | None = None,
                near: int | None = None, win_scale: float = 1.0, tint: tuple[int, int, int] | None = None, marker: bool = True) -> Image.Image:
    frame = _reel_background().copy()
    if tint:
        _glow(frame, W / 2, H / 2, W * 0.6, tint, 0.22)
    blur = max(0.0, min(1.0, (speed - 700) / 2200))
    y0 = H / 2 - TH / 2 - 16
    first = max(0, int(x // STEP) - 1)
    last = min(len(keys) - 1, first + W // STEP + 3)
    win_tile = None
    for i in range(first, last + 1):
        tx = i * STEP - x - 16
        if win is not None:
            if i == win:
                win_tile = (i, tx)
                continue
            alpha = 0.6 if i == near else 0.2
        else:
            alpha = 1 - blur * 0.35
        if blur > 0.05:
            for offset, k in ((speed * 0.012, 0.22), (speed * 0.006, 0.32)):
                ghost = _tile_for(cfg, keys[i], k * blur)
                frame.paste(ghost, (int(tx + offset), int(y0)), ghost)
        tile = _tile_for(cfg, keys[i], alpha)
        frame.paste(tile, (int(tx), int(y0)), tile)
    if win_tile is not None:
        i, tx = win_tile
        tile = _tile_for(cfg, keys[i], 1.0, lit=True)
        if win_scale != 1:
            size = (int(tile.width * win_scale), int(tile.height * win_scale))
            tile = tile.resize(size, Image.Resampling.BILINEAR)
        cx = tx + 16 + TW / 2
        frame.paste(tile, (int(cx - tile.width / 2), int(H / 2 - tile.height / 2)), tile)
    overlay = _reel_overlay()
    if marker:
        frame.paste(overlay, (0, 0), overlay)
    else:
        fades = overlay.copy()
        ImageDraw.Draw(fades).rectangle((W / 2 - 12, 0, W / 2 + 12, H), fill=(0, 0, 0, 0))
        frame.paste(fades, (0, 0), fades)
    return frame


def _pill(frame: Image.Image, rgb: tuple[int, int, int], big: str, small: str, k: float) -> None:
    if k <= 0:
        return
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    big_font, small_font = _font(22), _font(12, bold=False)
    width = max(draw.textlength(big, font=big_font), draw.textlength(small, font=small_font)) + 40
    x0, y1 = W / 2 - width / 2, H - 16
    y0 = y1 - 58
    draw.rounded_rectangle((x0, y0, x0 + width, y1), 12, fill=(12, 13, 16, 235), outline=_mix(rgb, (0, 0, 0), 0.35) + (255,), width=1)
    _text_center(draw, W / 2, y0 + 6, big, big_font, rgb + (255,))
    _text_center(draw, W / 2, y0 + 36, small, small_font, (235, 236, 240, 200))
    if k < 1:
        layer.putalpha(layer.getchannel("A").point(lambda v: int(v * k)))
    frame.paste(layer, (0, 0), layer)


def _visual_pick(cfg: dict[str, Any], rng: random.Random) -> dict[str, Any]:
    """Casillas de relleno: como la ruleta real pero con más premios raros a la vista."""
    rewards = cfg["roulette"]
    total = sum(max(0.0, float(r["weight"])) for r in rewards) or 1
    weights = [max(float(r["weight"]), total * 0.05) for r in rewards]
    return rng.choices(rewards, weights=weights)[0]


def render_roulette(cfg: dict[str, Any], reward: dict[str, Any], seed: int | None = None) -> Animation:
    rng = random.Random(seed)
    count, target = 56, 46
    keys = [_visual_pick(cfg, rng) for _ in range(count)]
    keys[target] = reward
    others = [r for r in cfg["roulette"] if r["id"] != reward["id"]]
    rare = sorted(others, key=lambda r: (-rarity_level(cfg, r["rarity"]), float(r["weight"])))[:2]
    side = 0
    if rare and not is_rare(cfg, reward["rarity"]) and rng.random() < 0.72:
        side = rng.choice((-1, 1))
        keys[target + side] = rng.choice(rare)
    if rare and rng.random() < 0.6:
        keys[target - 3 - rng.randrange(3)] = rare[0]

    jitter = side * (TW / 2 - 3 - rng.random() * 5) if side else (rng.random() - 0.5) * (TW - 26)
    final_x = target * STEP + TW / 2 + jitter - W / 2
    spin_ms = 6800
    frames: list[Image.Image] = []
    durations: list[int] = []
    now = 0
    while now <= spin_ms:
        u = now / spin_ms
        x = final_x * (1 - (1 - u) ** 4)
        speed = final_x * 4 * (1 - u) ** 3 / spin_ms * 1000
        _push(frames, durations, _reel_frame(cfg, keys, x, speed))
        now += FRAME_MS

    rgb = hex_to_rgb(rarity(cfg, reward["rarity"])["color"])
    big = f"+{roulette_label(cfg, reward)}" if reward["kind"] == "coins" else roulette_label(cfg, reward)
    if reward["kind"] == "item":
        big = str(reward.get("name", "Premio"))[:28]
    small = f"{roulette_name(cfg, reward)} · {rarity(cfg, reward['rarity'])['name']}"
    if reward["kind"] == "item":
        small = rarity(cfg, reward["rarity"])["name"]
    for step in range(1, 13):
        t = step * FRAME_MS
        frame = _reel_frame(cfg, keys, final_x, win=target, near=target + side if side else None,
                            win_scale=1 + 0.1 * _back_ease(t / 420), tint=rgb, marker=t < 250)
        _pill(frame, rgb, big, small, max(0.0, (t - 300) / 360))
        _push(frames, durations, frame)
    durations[-1] += HOLD_MS
    return Animation(_gif(frames, durations, dither=False), _png(frames[-1]), spin_ms + 12 * FRAME_MS)


def render_roulette_still(cfg: dict[str, Any]) -> bytes:
    rewards = sorted(cfg["roulette"], key=lambda r: rarity_level(cfg, r["rarity"]))
    keys = [rewards[(i * 3 + 1) % len(rewards)] for i in range(9)]
    return _png(_reel_frame(cfg, keys, 4 * STEP + TW / 2 - W / 2))


# ---------------------------------------------------------------------------
# Ruleta de casino

CASINO_ORDER = (0, 32, 15, 19, 4, 21, 2, 25, 17, 34, 6, 27, 13, 36, 11, 30, 8, 23, 10, 5, 24, 16, 33, 1, 20, 14, 31, 9, 22, 18, 29, 7, 28, 12, 35, 3, 26)
CASINO_REDS = frozenset({1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36})
POCKET_RGB = {"red": (200, 36, 46), "black": (22, 24, 30), "green": (22, 150, 74)}
POCKET_TEXT = {"red": (239, 68, 68), "black": (226, 228, 234), "green": (34, 197, 94)}
WHEEL_R = 128  # radio del borde de madera
POCKET_OUT, POCKET_IN = 112, 84  # anillo de casillas
TRACK_R, REST_R = 119, 97  # donde corre la bola y donde se queda


def _pocket_color(number: int) -> str:
    return "green" if number == 0 else "red" if number in CASINO_REDS else "black"


def _pocket_angle(index: int) -> float:
    """Ángulo (grados, sentido horario, 0 = derecha) del centro de una casilla con la rueda quieta."""
    return -90 + index * 360 / len(CASINO_ORDER)


@lru_cache(maxsize=1)
def _casino_wheel() -> Image.Image:
    """La rueda entera (sin bola), dibujada al doble y reducida. Se gira en cada fotograma."""
    k = 2
    size = (WHEEL_R * 2 + 8) * k
    c = size / 2
    wheel = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(wheel)
    # Borde de madera con brillo.
    draw.ellipse((c - WHEEL_R * k, c - WHEEL_R * k, c + WHEEL_R * k, c + WHEEL_R * k), fill=(74, 44, 24))
    draw.ellipse((c - (WHEEL_R - 4) * k, c - (WHEEL_R - 4) * k, c + (WHEEL_R - 4) * k, c + (WHEEL_R - 4) * k), fill=(43, 26, 15))
    draw.ellipse((c - (POCKET_OUT + 3) * k, c - (POCKET_OUT + 3) * k, c + (POCKET_OUT + 3) * k, c + (POCKET_OUT + 3) * k), fill=(201, 162, 39))
    step = 360 / len(CASINO_ORDER)
    for index, number in enumerate(CASINO_ORDER):
        a = _pocket_angle(index)
        draw.pieslice((c - POCKET_OUT * k, c - POCKET_OUT * k, c + POCKET_OUT * k, c + POCKET_OUT * k), a - step / 2, a + step / 2, fill=POCKET_RGB[_pocket_color(number)])
    # Separadores dorados entre casillas.
    for index in range(len(CASINO_ORDER)):
        a = math.radians(_pocket_angle(index) - step / 2)
        draw.line((c + math.cos(a) * POCKET_IN * k, c + math.sin(a) * POCKET_IN * k, c + math.cos(a) * POCKET_OUT * k, c + math.sin(a) * POCKET_OUT * k), fill=(201, 162, 39), width=k)
    # Números girados hacia fuera.
    font = _font(11 * k)
    for index, number in enumerate(CASINO_ORDER):
        a = _pocket_angle(index)
        label = Image.new("RGBA", (28 * k, 16 * k), (0, 0, 0, 0))
        ImageDraw.Draw(label).text((14 * k, 8 * k), str(number), font=font, fill=(255, 255, 255), anchor="mm")
        label = label.rotate(-(a + 90), resample=Image.Resampling.BICUBIC, expand=True)
        r = (POCKET_OUT - 9) * k
        x, y = c + math.cos(math.radians(a)) * r, c + math.sin(math.radians(a)) * r
        wheel.alpha_composite(label, (int(x - label.width / 2), int(y - label.height / 2)))
    # Cono central de madera con aspas doradas.
    draw = ImageDraw.Draw(wheel)
    draw.ellipse((c - POCKET_IN * k, c - POCKET_IN * k, c + POCKET_IN * k, c + POCKET_IN * k), fill=(201, 162, 39))
    draw.ellipse((c - (POCKET_IN - 3) * k, c - (POCKET_IN - 3) * k, c + (POCKET_IN - 3) * k, c + (POCKET_IN - 3) * k), fill=(92, 56, 30))
    draw.ellipse((c - 58 * k, c - 58 * k, c + 58 * k, c + 58 * k), fill=(62, 37, 20))
    for spoke in range(4):
        a = math.radians(spoke * 90 + 45)
        draw.line((c, c, c + math.cos(a) * 52 * k, c + math.sin(a) * 52 * k), fill=(214, 178, 74), width=5 * k)
    draw.ellipse((c - 14 * k, c - 14 * k, c + 14 * k, c + 14 * k), fill=(230, 196, 92))
    draw.ellipse((c - 6 * k, c - 6 * k, c + 6 * k, c + 6 * k), fill=(255, 236, 170))
    return wheel.resize((size // k, size // k), Image.Resampling.LANCZOS)


@lru_cache(maxsize=1)
def _casino_table() -> Image.Image:
    table = _gradient_radial((W, H), (16, 72, 44), (5, 22, 13))
    shadow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(shadow).ellipse((W / 2 - WHEEL_R - 6, H / 2 - WHEEL_R + 4, W / 2 + WHEEL_R + 6, H / 2 + WHEEL_R + 14), fill=170)
    table.paste((0, 0, 0), (0, 0, W, H), shadow.filter(ImageFilter.GaussianBlur(10)))
    return table


def _gradient_radial(size: tuple[int, int], inner: tuple[int, int, int], outer: tuple[int, int, int]) -> Image.Image:
    mask = _falloff().resize(size, Image.Resampling.BILINEAR)
    return Image.composite(Image.new("RGB", size, inner), Image.new("RGB", size, outer), mask)


def _ball(frame: Image.Image, x: float, y: float, alpha: float = 1.0) -> None:
    draw = ImageDraw.Draw(frame)
    shade = int(255 * alpha)
    draw.ellipse((x - 5.5, y - 4.5, x + 5.5, y + 6.5), fill=_scale((0, 0, 0), 1 - 0.6 * alpha))
    draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill=(shade, shade, int(shade * 0.97)))
    draw.ellipse((x - 2.6, y - 3.4, x + 0.6, y - 0.2), fill=(255, 255, 255))


def _casino_frame(wheel_deg: float, ball_deg: float | None, ball_r: float, trail: list[tuple[float, float]] | None = None,
                  win_index: int | None = None, glow: float = 0.0) -> Image.Image:
    frame = _casino_table().copy()
    wheel = _casino_wheel().rotate(-wheel_deg, resample=Image.Resampling.BICUBIC)
    cx, cy = W / 2, H / 2
    frame.paste(wheel, (int(cx - wheel.width / 2), int(cy - wheel.height / 2)), wheel)
    if win_index is not None and glow > 0:
        step = 360 / len(CASINO_ORDER)
        a = _pocket_angle(win_index) + wheel_deg
        number = CASINO_ORDER[win_index]
        mask = Image.new("L", (W, H), 0)
        md = ImageDraw.Draw(mask)
        md.pieslice((cx - POCKET_OUT, cy - POCKET_OUT, cx + POCKET_OUT, cy + POCKET_OUT), a - step / 2, a + step / 2, fill=255)
        md.ellipse((cx - POCKET_IN, cy - POCKET_IN, cx + POCKET_IN, cy + POCKET_IN), fill=0)
        light = Image.new("RGB", (W, H), (0, 0, 0))
        light.paste(_scale(POCKET_TEXT[_pocket_color(number)], min(1.0, glow * 1.4)), (0, 0, W, H), mask.filter(ImageFilter.GaussianBlur(5)))
        frame = ImageChops.add(frame, light)
        outline = Image.new("L", (W, H), 0)
        od = ImageDraw.Draw(outline)
        od.arc((cx - POCKET_OUT - 2, cy - POCKET_OUT - 2, cx + POCKET_OUT + 2, cy + POCKET_OUT + 2), a - step / 2, a + step / 2, fill=255, width=5)
        frame.paste((255, 236, 170), (0, 0, W, H), outline.point(lambda v: int(v * glow)))
    if ball_deg is not None:
        for i, (tx, ty) in enumerate(trail or []):
            _ball(frame, tx, ty, 0.25 + 0.2 * i)
        rad = math.radians(ball_deg)
        _ball(frame, cx + math.cos(rad) * ball_r, cy + math.sin(rad) * ball_r)
    return frame


def render_casino(number: int, seed: int | None = None) -> Animation:
    """La rueda gira a un lado y la bola al otro; la bola cae, rebota entre casillas
    vecinas y se queda en `number`, que se ilumina."""
    rng = random.Random(seed)
    index = CASINO_ORDER.index(number)
    step = 360 / len(CASINO_ORDER)
    spin_ms = 7000
    start = rng.random() * 360
    wheel_turns = 1.1 + rng.random() * 0.3
    ball_turns = 6 + rng.random() * 1.5
    settle = 0.86  # a partir de aquí la bola va pegada a su casilla
    frames: list[Image.Image] = []
    durations: list[int] = []
    trail: list[tuple[float, float]] = []
    now = 0
    while now <= spin_ms:
        u = now / spin_ms
        wheel_deg = start - wheel_turns * 360 * (1 - (1 - u) ** 2)
        k = min(1.0, u / settle)
        rel = ball_turns * 360 * (1 - k) ** 2.6
        # Caída al anillo de casillas con rebotes y saltos a las casillas de al lado.
        drop = max(0.0, min(1.0, (u - 0.6) / 0.28))
        radius = TRACK_R + (REST_R - TRACK_R) * (drop * drop * (3 - 2 * drop))
        if 0 < drop < 1:
            radius += 7 * abs(math.sin(drop * math.pi * 3.5)) * (1 - drop)
            rel += step * 1.6 * math.sin(drop * math.pi * 4.5) * (1 - drop) ** 1.4
        ball_deg = _pocket_angle(index) + wheel_deg + rel
        rad = math.radians(ball_deg)
        position = (W / 2 + math.cos(rad) * radius, H / 2 + math.sin(rad) * radius)
        speed = ball_turns * 360 * 2.6 * (1 - k) ** 1.6 / spin_ms * FRAME_MS
        visible_trail = trail[-2:] if speed > 6 else []
        _push(frames, durations, _casino_frame(wheel_deg, ball_deg, radius, visible_trail))
        trail.append(position)
        now += FRAME_MS
    final_wheel = start - wheel_turns * 360
    final_ball = _pocket_angle(index) + final_wheel
    color = _pocket_color(number)
    label = {"red": "Rojo", "black": "Negro", "green": "Verde"}[color]
    for frame_no in range(1, 12):
        t = frame_no * FRAME_MS
        frame = _casino_frame(final_wheel, final_ball, REST_R, win_index=index, glow=min(1.0, t / 300) * (0.75 + 0.25 * math.sin(t / 90)))
        _pill(frame, POCKET_TEXT[color], str(number), label, max(0.0, (t - 200) / 300))
        _push(frames, durations, frame)
    durations[-1] += HOLD_MS
    return Animation(_gif(frames, durations, dither=False), _png(frames[-1]), spin_ms + 11 * FRAME_MS)


def render_casino_still() -> bytes:
    frame = _casino_frame(0, -90 + 12, TRACK_R)
    draw = ImageDraw.Draw(frame)
    _text_center(draw, W / 2, H - 30, "Elige cuánto y a qué color", _font(13, bold=False), (190, 210, 196))
    return _png(frame)


# ---------------------------------------------------------------------------
# Moneda (doble o nada)


@lru_cache(maxsize=16)
def _coin_face(text: str, gold: bool) -> Image.Image:
    size = 120
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    if gold:
        outer, inner, light, ink = (201, 143, 34), (245, 196, 81), (255, 238, 176), (58, 42, 5)
    else:
        outer, inner, light, ink = (74, 77, 85), (52, 54, 61), (120, 124, 134), (220, 222, 228)
    draw.ellipse((0, 0, size - 1, size - 1), fill=outer)
    draw.ellipse((6, 6, size - 7, size - 7), fill=inner)
    shine = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(shine).ellipse((22, 16, 62, 50), fill=light + (110,))
    image.alpha_composite(shine.filter(ImageFilter.GaussianBlur(8)))
    font = _font(32 if len(text) <= 3 else 24)
    _text_center(draw, size / 2, size / 2 - 22, text, font, ink)
    return image


def render_coin(won: bool, low_label: str, seed: int | None = None) -> Animation:
    rng = random.Random(seed)
    front, back = _coin_face("×2", True), _coin_face(low_label, False)
    total = 10 * 180 + (0 if won else 180)  # medias vueltas en grados
    spin_ms = 4000
    bg = _starfield(rng.randrange(10**6), W, H, 60)
    _glow(bg, W / 2, H / 2 + 10, 190, (40, 44, 60), 0.8)
    frames: list[Image.Image] = []
    durations: list[int] = []
    now = 0
    while now <= spin_ms + 480:
        u = min(1.0, now / spin_ms)
        rot = math.radians(total * (1 - (1 - u) ** 3))
        land = max(0.0, min(1.0, (u - 0.8) / 0.2))
        lift = (-46 - 6 * math.sin(now / 180)) * (1 - land * land)
        frame = bg.copy()
        draw = ImageDraw.Draw(frame)
        shadow_w = 90 * (1 + lift / 150)
        sy = H / 2 + 74
        draw.ellipse((W / 2 - shadow_w / 2, sy - 6, W / 2 + shadow_w / 2, sy + 6), fill=(2, 2, 4))
        squash = abs(math.cos(rot))
        face = front if math.cos(rot) >= 0 else back
        height = max(2, int(face.height * squash))
        piece = face.resize((face.width, height), Image.Resampling.BILINEAR)
        cy = H / 2 + lift
        frame.paste(piece, (int(W / 2 - piece.width / 2), int(cy - height / 2)), piece)
        if u >= 1 and won:
            _glow(frame, W / 2, cy, 120, (245, 196, 81), min(1.0, (now - spin_ms) / 300) * 0.5)
            frame.paste(front, (int(W / 2 - front.width / 2), int(cy - front.height / 2)), front)
        _push(frames, durations, frame)
        now += FRAME_MS
    durations[-1] += HOLD_MS
    return Animation(_gif(frames, durations, dither=False), _png(frames[-1]), spin_ms + 480)


# ---------------------------------------------------------------------------
# Banner


def _circle_avatar(data: bytes | None, size: int, initial: str, rgb: tuple[int, int, int]) -> Image.Image:
    avatar: Image.Image | None = None
    if data:
        try:
            avatar = Image.open(io.BytesIO(data)).convert("RGB").resize((size, size), Image.Resampling.LANCZOS)
        except Exception:
            avatar = None
    if avatar is None:
        avatar = Image.new("RGB", (size, size), rgb)
        draw = ImageDraw.Draw(avatar)
        letter = next((c for c in initial if c.isalnum()), "?").upper()
        _text_center(draw, size / 2, size / 2 - 14, letter, _font(22), (255, 255, 255))
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(avatar, (0, 0), mask.resize((size, size), Image.Resampling.LANCZOS))
    return out


AVATAR_COLORS = ((230, 126, 34), (155, 89, 182), (26, 188, 156), (231, 76, 60), (52, 152, 219), (22, 160, 133))


def render_banner(cfg: dict[str, Any], winners: list[tuple[str, bytes | None]], image: bytes | None = None) -> bytes:
    """PNG 960×600: imagen del admin (o fondo propio), premio destacado y ganadores."""
    rgb = hex_to_rgb(cfg["banner_color"])
    canvas: Image.Image | None = None
    if image is not None and cfg.get("image_mode", "fondo") == "fondo":
        try:
            canvas = ImageOps.fit(Image.open(io.BytesIO(image)).convert("RGB"), (BANNER_W, BANNER_H), Image.Resampling.LANCZOS)
            canvas = Image.blend(canvas, Image.new("RGB", canvas.size, BG), 0.25)
        except Exception:
            canvas = None
    if canvas is None:
        canvas = _starfield(7, BANNER_W, BANNER_H, 260)
        _glow(canvas, BANNER_W * 0.74, BANNER_H * 0.4, 340, rgb, 0.6)
        _glow(canvas, BANNER_W * 0.1, BANNER_H * 1.1, 420, rgb, 0.28)
        sparkle = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(sparkle).polygon(_star_points(BANNER_W * 0.74, BANNER_H * 0.42, 120, 30, 4), fill=(255, 255, 255, 255))
        glow = Image.new("RGBA", canvas.size, rgb + (0,))
        glow.putalpha(sparkle.getchannel("A").filter(ImageFilter.GaussianBlur(34)))
        canvas = canvas.convert("RGBA")
        canvas.alpha_composite(glow)
        canvas.alpha_composite(sparkle)
        canvas = canvas.convert("RGB")

    shade = Image.new("L", canvas.size, 0)
    sdraw = ImageDraw.Draw(shade)
    for x in range(int(BANNER_W * 0.78)):
        sdraw.line((x, 0, x, BANNER_H), fill=int(220 * (1 - x / (BANNER_W * 0.78))))
    bottom = Image.new("L", canvas.size, 0)
    bdraw = ImageDraw.Draw(bottom)
    for y in range(int(BANNER_H * 0.5), BANNER_H):
        bdraw.line((0, y, BANNER_W, y), fill=int(240 * (y - BANNER_H * 0.5) / (BANNER_H * 0.5)))
    dark = Image.new("RGB", canvas.size, BG)
    canvas.paste(dark, (0, 0), ImageChops.lighter(shade, bottom))

    draw = ImageDraw.Draw(canvas)
    _spaced(draw, 56, 58, "GACHAPON · BANNER SEMANAL", _font(17), 2.2, rgb)
    name = cfg["banner_name"]
    size = 80
    while rt.text_width(name, _font(size)) > BANNER_W * 0.66 and size > 34:
        size -= 2
    rt.draw_text(draw, (52, 86), rt.fit_text(name, _font(size), BANNER_W * 0.7), _font(size), (255, 255, 255))
    # Descripción que escribe el admin (hasta 4 líneas, sin pisar la estrella). Vacía: nada.
    desc = str(cfg.get("banner_desc") or "").strip()
    if desc:
        desc_font = _font(22, bold=False)
        for index, line in enumerate(_wrap(draw, desc, desc_font, BANNER_W * 0.54, 4)):
            rt.draw_text(draw, (56, 106 + size + 20 + index * 30), line, desc_font, (200, 202, 210))

    _spaced(draw, 56, BANNER_H - 146, "GANADORES DEL BANNER", _font(15), 2, (150, 152, 160))
    if not winners:
        draw.text((56, BANNER_H - 100), "Aún sin ganadores", font=_font(22, bold=False), fill=(220, 222, 228))
    x = 56
    for index, (winner_name, avatar) in enumerate(winners[:5]):
        cy = BANNER_H - 84
        if index == 0:
            draw.ellipse((x - 4, cy - 28, x + 52, cy + 28), outline=rgb, width=3)
        face = _circle_avatar(avatar, 48, winner_name, AVATAR_COLORS[sum(map(ord, winner_name)) % len(AVATAR_COLORS)])
        canvas.paste(face, (x, int(cy - 24)), face)
        label = rt.fit_text(winner_name, _font(21), 190)
        width = rt.draw_text(draw, (x + 60, cy - 14), label, _font(21), (255, 255, 255) if index == 0 else (205, 207, 214))
        x += 60 + int(width) + 30
        if x > BANNER_W - 160:
            break
    tag = ".nachapon"
    draw.text((BANNER_W - 40 - draw.textlength(tag, font=_font(16, bold=False)), BANNER_H - 52), tag, font=_font(16, bold=False), fill=(120, 122, 130))
    return _png(canvas)


def normalize_upload(data: bytes) -> bytes:
    """Imagen subida por el admin: se recorta a 960×600 y se guarda como PNG."""
    image = Image.open(io.BytesIO(data))
    image = ImageOps.exif_transpose(image).convert("RGB")
    return _png(ImageOps.fit(image, (BANNER_W, BANNER_H), Image.Resampling.LANCZOS))
