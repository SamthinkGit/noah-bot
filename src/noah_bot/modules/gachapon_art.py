"""Imágenes fijas del gachapon, dibujadas con Pillow.

- `render_banner`: PNG del banner con el premio destacado y los últimos ganadores.
- Piezas que usan las animaciones (`gachapon_anim`): tarjeta del gacha, casillas de
  la cinta y la pastilla con el resultado.
"""
import io
import math
import random
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from noah_bot.modules import rich_text as rt

from noah_bot.modules.gachapon import (
    hex_to_rgb,
    is_rare,
    rarity,
    roulette_caption,
    roulette_label,
    roulette_value,
)

FONTS_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
BOLD_FONT = FONTS_DIR / "Inter-SemiBold.otf"
REGULAR_FONT = FONTS_DIR / "Inter-Regular.otf"

W, H = 480, 300  # tamaño de las animaciones
BANNER_W, BANNER_H = 960, 600
BG = (5, 6, 10)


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


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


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


def _fit_image(data: bytes | None, box: int) -> Image.Image | None:
    """Imagen de un objeto (PNG con transparencia) metida en un cuadrado de `box` px."""
    if not data:
        return None
    try:
        image = Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception:
        return None
    image.thumbnail((box, box), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    out.paste(image, ((box - image.width) // 2, (box - image.height) // 2), image)
    return out


@lru_cache(maxsize=64)
def _card(rgb: tuple[int, int, int], name: str, rarity_name: str, stars: int, top: bool, image: bytes | None = None) -> Image.Image:
    """Tarjeta RGBA con gema (o la imagen del objeto), nombre, rareza y estrellas. Sin
    emojis: Pillow no los pinta."""
    cw, ch, pad = 196, 214, 28
    picture = _fit_image(image, 92)  # antes de reutilizar el nombre para el lienzo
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
    if picture is not None:
        shadow = Image.new("RGBA", image.size, (0, 0, 0, 0))
        shadow.paste(Image.new("RGBA", picture.size, rgb + (255,)), (int(cx - 46), gy - 50), picture)
        image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(9)))
        image.alpha_composite(picture, (int(cx - 46), gy - 50))
    elif top:
        gdraw.polygon(_star_points(cx, gy, 34, 9, 4), fill=rgb + (255,))
        gdraw.polygon(_star_points(cx, gy, 16, 5, 4), fill=(255, 255, 255, 230))
    else:
        gdraw.polygon([(cx, gy - 30), (cx + 26, gy), (cx, gy + 30), (cx - 26, gy)], fill=rgb + (255,))
        gdraw.polygon([(cx, gy - 30), (cx + 26, gy), (cx, gy - 4), (cx - 26, gy)], fill=_mix(rgb, (255, 255, 255), 0.45) + (255,))
    if picture is None:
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


# ---------------------------------------------------------------------------
# Cartas de la tirada ×5


@lru_cache(maxsize=128)
def mini_card(rgb: tuple[int, int, int], big: str, name: str, sub: str, stars: int, top: bool, image: bytes | None = None,
              back: bool = False) -> Image.Image:
    """Carta pequeña (84×116 + halo) para enseñar varias tiradas a la vez. `back`: el reverso."""
    w, h, pad, k = 84, 116, 14, 3
    big_img = Image.new("RGBA", ((w + pad * 2) * k, (h + pad * 2) * k), (0, 0, 0, 0))
    x0, y0, x1, y1 = pad * k, pad * k, (pad + w) * k - 1, (pad + h) * k - 1
    if not back:
        halo = Image.new("L", big_img.size, 0)
        ImageDraw.Draw(halo).rounded_rectangle((x0, y0, x1, y1), 10 * k, fill=220 if top else 120)
        big_img.paste(Image.new("RGBA", big_img.size, rgb + (255,)), (0, 0), halo.filter(ImageFilter.GaussianBlur(9 * k)))
    body = Image.new("RGB", (x1 - x0 + 1, y1 - y0 + 1), (14, 15, 19))
    bd = ImageDraw.Draw(body)
    top_rgb = (24, 26, 40) if back else _mix((14, 15, 19), rgb, 0.32)
    for yy in range(body.height):
        bd.line((0, yy, body.width, yy), fill=_mix(top_rgb, (12, 13, 16), min(1.0, yy / (body.height * 0.75))))
    mask = Image.new("L", body.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, body.width - 1, body.height - 1), 9 * k, fill=255)
    big_img.paste(body, (x0, y0), mask)
    draw = ImageDraw.Draw(big_img)
    cx = (x0 + x1) / 2
    if back:
        draw.rounded_rectangle((x0, y0, x1, y1), 9 * k, outline=(58, 92, 245, 255), width=k)
        draw.rounded_rectangle((x0 + 7 * k, y0 + 7 * k, x1 - 7 * k, y1 - 7 * k), 6 * k, outline=(58, 92, 245, 140), width=k)
        cy = (y0 + y1) / 2
        draw.polygon(_star_points(cx, cy, 18 * k, 5 * k, 4), fill=(140, 165, 255, 255))
        draw.polygon(_star_points(cx, cy, 7 * k, 2.5 * k, 4), fill=(255, 255, 255, 235))
    else:
        draw.rounded_rectangle((x0, y0, x1, y1), 9 * k, outline=_mix(rgb, (0, 0, 0), 0.2) + (255,), width=2 * k)
        picture = _fit_image(image, 58 * k)
        if picture is not None:
            big_img.alpha_composite(picture, (int(cx - 29 * k), y0 + 8 * k))
        elif big:
            layer = Image.new("RGBA", big_img.size, (0, 0, 0, 0))
            font = _font((26 if len(big) <= 3 else 19 if len(big) <= 5 else 14) * k)
            _text_center(ImageDraw.Draw(layer), cx, y0 + 20 * k, big, font, rgb + (255,))
            big_img.alpha_composite(layer.filter(ImageFilter.GaussianBlur(4 * k)))
            big_img.alpha_composite(layer)
        else:
            gy = y0 + 36 * k
            draw.polygon([(cx, gy - 22 * k), (cx + 18 * k, gy), (cx, gy + 22 * k), (cx - 18 * k, gy)], fill=rgb + (255,))
            draw.polygon([(cx, gy - 22 * k), (cx + 18 * k, gy), (cx, gy - 3 * k), (cx - 18 * k, gy)], fill=_mix(rgb, (255, 255, 255), 0.45) + (255,))
        name_font = _font(10 * k)
        lines = _wrap(draw, name, name_font, (w - 10) * k, 2)
        y = y0 + 70 * k
        for line in lines:
            _text_center(draw, cx, y, line, name_font, (255, 255, 255, 255))
            y += 13 * k
        _text_center(draw, cx, y1 - 18 * k, sub.upper(), _font(7 * k), rgb + (255,))
        total = stars * 9 - 2
        for i in range(min(stars, 6)):
            sx = cx - total * k / 2 + i * 9 * k + 3.5 * k
            draw.polygon(_star_points(sx, y1 - 26 * k, 3.6 * k, 1.5 * k), fill=rgb + (255,))
    return big_img.resize((w + pad * 2, h + pad * 2), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# Naipes del blackjack (los palos se dibujan: Inter no tiene ♠♦♣)

CARD_RED = (255, 86, 104)
CARD_WHITE = (236, 240, 250)


def _suit(draw: ImageDraw.ImageDraw, suit: str, cx: float, cy: float, s: float, fill) -> None:
    if suit == "d":
        draw.polygon([(cx, cy - s), (cx + s * 0.72, cy), (cx, cy + s), (cx - s * 0.72, cy)], fill=fill)
        return
    if suit == "h":
        r = s * 0.52
        draw.ellipse((cx - s + 0.02 * s, cy - s * 0.75, cx - s + 2 * r, cy - s * 0.75 + 2 * r), fill=fill)
        draw.ellipse((cx + s - 2 * r, cy - s * 0.75, cx + s - 0.02 * s, cy - s * 0.75 + 2 * r), fill=fill)
        draw.polygon([(cx - s * 0.97, cy - s * 0.1), (cx + s * 0.97, cy - s * 0.1), (cx, cy + s)], fill=fill)
        return
    if suit == "s":
        r = s * 0.5
        draw.polygon([(cx, cy - s), (cx + s * 0.95, cy + s * 0.15), (cx - s * 0.95, cy + s * 0.15)], fill=fill)
        draw.ellipse((cx - s * 0.98, cy - s * 0.2, cx - s * 0.98 + 2 * r, cy - s * 0.2 + 2 * r), fill=fill)
        draw.ellipse((cx + s * 0.98 - 2 * r, cy - s * 0.2, cx + s * 0.98, cy - s * 0.2 + 2 * r), fill=fill)
        draw.polygon([(cx, cy + s * 0.2), (cx + s * 0.35, cy + s), (cx - s * 0.35, cy + s)], fill=fill)
        return
    r = s * 0.42
    for dx, dy in ((0, -0.5), (-0.5, 0.15), (0.5, 0.15)):
        x, y = cx + dx * s, cy + dy * s
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)
    draw.polygon([(cx, cy), (cx + s * 0.35, cy + s), (cx - s * 0.35, cy + s)], fill=fill)


@lru_cache(maxsize=256)
def playing_card(card: str, w: int, h: int, accent: tuple[int, int, int] | None = None, glow: bool = False) -> Image.Image:
    """Naipe RGBA con 14 px de margen para el halo. `card` es «10h», «As»… o «?» (reverso)."""
    k, pad = 3, 14
    big = Image.new("RGBA", ((w + pad * 2) * k, (h + pad * 2) * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    x0, y0, x1, y1 = pad * k, pad * k, (pad + w) * k - 1, (pad + h) * k - 1
    hidden = card == "?"
    rank, suit = ("", "") if hidden else (card[:-1], card[-1])
    color = CARD_RED if suit in ("h", "d") else CARD_WHITE
    edge = accent or (_mix((40, 42, 52), (58, 92, 245), 0.5) if hidden else _mix((40, 42, 52), color, 0.25))
    if glow:
        halo = Image.new("L", big.size, 0)
        ImageDraw.Draw(halo).rounded_rectangle((x0, y0, x1, y1), 9 * k, fill=200)
        big.paste(Image.new("RGBA", big.size, edge + (255,)), (0, 0), halo.filter(ImageFilter.GaussianBlur(8 * k)))
    body = Image.new("RGB", (x1 - x0 + 1, y1 - y0 + 1), (16, 17, 21))
    bd = ImageDraw.Draw(body)
    for yy in range(body.height):
        t = yy / body.height
        bd.line((0, yy, body.width, yy), fill=_mix(_mix((26, 27, 33), (14, 15, 19), t), edge, max(0.0, (t - 0.55) / 0.45) * 0.22))
    mask = Image.new("L", body.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, body.width - 1, body.height - 1), 8 * k, fill=255)
    big.paste(body, (x0, y0), mask)
    d.rounded_rectangle((x0, y0, x1, y1), 8 * k, outline=edge + (255,), width=2 * k if accent else k)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if hidden:
        d.rounded_rectangle((x0 + 6 * k, y0 + 6 * k, x1 - 6 * k, y1 - 6 * k), 5 * k, outline=(58, 92, 245, 200), width=k)
        d.polygon(_star_points(cx, cy, w * 0.26 * k, w * 0.07 * k, 4), fill=(120, 150, 255, 255))
        d.polygon(_star_points(cx, cy, w * 0.1 * k, w * 0.035 * k, 4), fill=(255, 255, 255, 230))
        for i in range(10):
            rx = x0 + (8 + (i * 37) % max(1, w - 16)) * k
            ry = y0 + (10 + (i * 53) % max(1, h - 20)) * k
            d.ellipse((rx, ry, rx + 1.6 * k, ry + 1.6 * k), fill=(200, 210, 255, 160))
    else:
        scale_k = w / 58
        f = _font(int((18 if len(rank) < 2 else 15) * scale_k * k))
        d.text((x0 + 7 * scale_k * k, y0 + 5 * scale_k * k), rank, font=f, fill=color + (255,))
        _suit(d, suit, x0 + 13 * scale_k * k, y0 + 34 * scale_k * k, 5 * scale_k * k, color + (255,))
        layer = Image.new("RGBA", big.size, (0, 0, 0, 0))
        _suit(ImageDraw.Draw(layer), suit, cx + 6 * scale_k * k, cy + 8 * scale_k * k, 15 * scale_k * k, color + (255,))
        big.alpha_composite(layer.filter(ImageFilter.GaussianBlur(6 * k)))
        big.alpha_composite(layer)
    return big.resize((w + pad * 2, h + pad * 2), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# Piezas de las animaciones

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
        size = 21 if len(label) > 3 else 27
        font = _font(size)
        while size > 12 and ImageDraw.Draw(image).textlength(label, font=font) > TW - 12:  # «BOOSTED» cabe entero
            size -= 1
            font = _font(size)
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


def _pill(frame: Image.Image, rgb: tuple[int, int, int], big: str, small: str, k: float) -> None:
    if k <= 0:
        return
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    # Textos largos (el total de una tirada ×5) se encogen hasta caber.
    size = 22
    big_font, small_font = _font(size), _font(12, bold=False)
    while size > 11 and draw.textlength(big, font=big_font) > W - 56:
        size -= 1
        big_font = _font(size)
    width = max(draw.textlength(big, font=big_font), draw.textlength(small, font=small_font) if small else 0) + 40
    x0, y1 = W / 2 - width / 2, H - 16
    y0 = y1 - (58 if small else 40)
    draw.rounded_rectangle((x0, y0, x0 + width, y1), 12, fill=(12, 13, 16, 235), outline=_mix(rgb, (0, 0, 0), 0.35) + (255,), width=1)
    if small:
        _text_center(draw, W / 2, y0 + 6 + (22 - size) / 2, big, big_font, rgb + (255,))
        _text_center(draw, W / 2, y0 + 36, small, small_font, (235, 236, 240, 200))
    else:
        _text_center(draw, W / 2, y0 + 7 + (22 - size) / 2, big, big_font, rgb + (255,))
    if k < 1:
        layer.putalpha(layer.getchannel("A").point(lambda v: int(v * k)))
    frame.paste(layer, (0, 0), layer)


def _visual_pick(cfg: dict[str, Any], rng: random.Random) -> dict[str, Any]:
    """Casillas de relleno: como la ruleta real pero con más premios raros a la vista."""
    rewards = cfg["roulette"]
    total = sum(max(0.0, float(r["weight"])) for r in rewards) or 1
    weights = [max(float(r["weight"]), total * 0.05) for r in rewards]
    return rng.choices(rewards, weights=weights)[0]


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
