"""Imagen del perfil del gachapon, dibujada con Pillow.

Tres arquitecturas (Credencial, Vitrina y Carta) que se combinan con los cosméticos
equipados: color, fondo, marco del avatar, título y efecto. Se dibuja al doble de
tamaño y se reduce al final para que los bordes queden suaves.
"""

import io
import math
import random
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from noah_bot.modules import rich_text as rt
from noah_bot.modules.gachapon import hex_to_rgb
from noah_bot.modules.gachapon_art import _circle_avatar, _fit_image, _font, _glow, _mix, _starfield, _star_points

S = 2  # se dibuja a escala S y se reduce al final
RGB = tuple[int, int, int]
RAINBOW = ((255, 95, 109), (255, 195, 113), (107, 255, 149), (78, 161, 255), (176, 124, 255), (255, 107, 214))
WHITE = (255, 255, 255)
DARK = (14, 15, 19)
SIZES = {"arch-cred": (960, 440), "arch-vit": (960, 600), "arch-carta": (600, 840)}


@dataclass(frozen=True, slots=True)
class ProfileData:
    name: str
    avatar: bytes | None
    stats: tuple[tuple[str, str], ...]  # (etiqueta, valor), 4 como mucho
    showcase: tuple[tuple[str, str, str, bytes | None], ...]  # (nombre, rareza, color hex, imagen del objeto), 3 como mucho
    rank: int | None
    look: dict[str, str]  # ranura -> id del cosmético
    color: str  # hex o «rainbow»
    title: str


# ---------------------------------------------------------------------------
# Color del perfil (sólido o arcoíris)


def _accent_rgb(color: str) -> RGB:
    return (255, 107, 214) if color == "rainbow" else hex_to_rgb(color)


@lru_cache(maxsize=16)
def _rainbow(size: tuple[int, int]) -> Image.Image:
    strip = Image.new("RGB", (len(RAINBOW), 1))
    strip.putdata(list(RAINBOW))
    strip = strip.resize((size[0], 1), Image.Resampling.BILINEAR)
    return strip.resize(size, Image.Resampling.NEAREST)


def _paint(image: Image.Image, mask: Image.Image, color: str | RGB, alpha: float = 1.0) -> None:
    """Pinta `mask` con el color del perfil (o un RGB fijo)."""
    if alpha < 1:
        mask = mask.point(lambda v: int(v * alpha))
    if color == "rainbow":
        fill = _rainbow(image.size)
    else:
        fill = Image.new("RGB", image.size, color if isinstance(color, tuple) else hex_to_rgb(color))
    image.paste(fill, (0, 0), mask)


def _mask(size: tuple[int, int]) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    mask = Image.new("L", size, 0)
    return mask, ImageDraw.Draw(mask)


def _overlay(image: Image.Image, box: tuple[float, float, float, float], radius: float, rgba: tuple[int, int, int, int]) -> None:
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius, fill=rgba)
    image.alpha_composite(layer)


def _gradient(size: tuple[int, int], c0: RGB, c1: RGB, direction: str = "v") -> Image.Image:
    base = Image.linear_gradient("L")
    if direction == "h":
        mask = base.rotate(90).transpose(Image.Transpose.FLIP_LEFT_RIGHT).resize(size)
    elif direction == "d":
        v = base.resize(size)
        h = base.rotate(90).transpose(Image.Transpose.FLIP_LEFT_RIGHT).resize(size)
        mask = Image.blend(v, h, 0.5)
    else:
        mask = base.resize(size)
    return Image.composite(Image.new("RGB", size, c1), Image.new("RGB", size, c0), mask)


def _add(image: Image.Image, light: Image.Image) -> Image.Image:
    rgb = ImageChops.add(image.convert("RGB"), light)
    return rgb.convert("RGBA") if image.mode == "RGBA" else rgb


# ---------------------------------------------------------------------------
# Fondos


def _background(bg: str, size: tuple[int, int], acc: RGB) -> Image.Image:
    w, h = size
    if bg == "bg-degradado":
        return _gradient(size, _mix((11, 12, 16), acc, 0.45), (11, 12, 16), "d")
    if bg == "bg-estrellas":
        image = _starfield(9, w, h, w * h // (1800 * S * S))
        _glow(image, w * 0.78, h * 0.2, w * 0.5, acc, 0.45)
        return image
    if bg == "bg-reticula":
        image = Image.new("RGB", size, (8, 6, 15))
        horizon = h * 0.5
        _glow(image, w / 2, horizon, w * 0.45, acc, 0.45)
        lines = Image.new("RGB", size, (0, 0, 0))
        draw = ImageDraw.Draw(lines)
        line_rgb = tuple(int(c * 0.6) for c in acc)
        for i in range(-14, 15):
            draw.line((w / 2 + i * 14 * S, horizon, w / 2 + i * w * 0.16, h), fill=line_rgb, width=S)
        for k in range(1, 14):
            y = horizon + (k / 13) ** 2.1 * (h - horizon)
            draw.line((0, y, w, y), fill=tuple(int(c * (0.3 + k / 20)) for c in acc), width=S)
        image = ImageChops.add(image, lines)
        sky = _gradient((w, int(horizon)), (8, 6, 15), _mix((8, 6, 15), acc, 0.25))
        image.paste(sky, (0, 0))
        return image
    if bg == "bg-aurora":
        image = _gradient(size, (5, 7, 22), (26, 16, 51))
        image = ImageChops.lighter(image, _starfield(3, w, h, w * h // (2500 * S * S)).point(lambda v: int(v * 0.8)))
        waves = Image.new("RGB", size, (0, 0, 0))
        draw = ImageDraw.Draw(waves)
        for rgb, phase, base in ((acc, 0.0, 0.28), ((42, 255, 198), 1.4, 0.4), ((255, 95, 210), 2.6, 0.18)):
            for band in range(0, 22, 2):
                points = [
                    (x, h * base + math.sin(x / (w / 6) + phase) * h * 0.1 + math.sin(x / (w / 17) + phase * 2) * h * 0.03 + band * h * 0.006)
                    for x in range(0, w + 10, 10)
                ]
                draw.line(points, fill=tuple(int(c * 0.16) for c in rgb), width=max(2, int(h * 0.02)))
        return ImageChops.add(image, waves.filter(ImageFilter.GaussianBlur(4 * S)))
    if bg == "bg-nebulosa":
        image = Image.new("RGB", size, (5, 4, 10))
        _glow(image, w * 0.25, h * 0.3, w * 0.45, (255, 79, 216), 0.45)
        _glow(image, w * 0.7, h * 0.6, w * 0.5, (91, 108, 255), 0.5)
        _glow(image, w * 0.55, h * 0.15, w * 0.3, acc, 0.45)
        _glow(image, w * 0.9, h * 0.9, w * 0.3, (42, 255, 198), 0.25)
        return ImageChops.lighter(image, _starfield(21, w, h, w * h // (1500 * S * S)))
    return Image.new("RGB", size, _mix((16, 17, 22), acc, 0.06))


# ---------------------------------------------------------------------------
# Marcos del avatar


def _ring(draw: ImageDraw.ImageDraw, cx: float, cy: float, radius: float, width: float) -> None:
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=255, width=max(1, int(width)))


def _frame(image: Image.Image, frame: str, cx: float, cy: float, r: float, color: str) -> Image.Image:
    acc = _accent_rgb(color)
    if frame == "fr-doble":
        mask, draw = _mask(image.size)
        _ring(draw, cx, cy, r * 1.04, r * 0.05)
        _ring(draw, cx, cy, r * 1.15, r * 0.022)
        _paint(image, mask, color)
    elif frame == "fr-orbita":
        mask, draw = _mask(image.size)
        _ring(draw, cx, cy, r * 1.03, r * 0.035)
        outer = r * 1.17
        for k in range(36):
            a0 = k * 10
            draw.arc((cx - outer, cy - outer, cx + outer, cy + outer), a0, a0 + 5.5, fill=255, width=max(1, int(r * 0.025)))
        _paint(image, mask, color)
        light = Image.new("RGB", image.size, (0, 0, 0))
        for angle, size in ((-0.6, 0.07), (2.3, 0.05)):
            x, y = cx + math.cos(angle) * outer, cy + math.sin(angle) * outer
            _glow(light, x, y, r * 0.22, acc, 0.8)
            ImageDraw.Draw(light).ellipse((x - r * size, y - r * size, x + r * size, y + r * size), fill=WHITE)
        image = _add(image, light)
    elif frame == "fr-laurel":
        draw = ImageDraw.Draw(image)
        _ring(ImageDraw.Draw(m := Image.new("L", image.size, 0)), cx, cy, r * 1.03, r * 0.04)
        _paint(image, m, (231, 195, 90))
        for side in (-1, 1):
            for k in range(9):
                a = math.pi / 2 + side * (0.35 + k * 0.27)
                x, y = cx + math.cos(a) * r * 1.16, cy + math.sin(a) * r * 1.16
                rot = a + side * 0.9
                pts = []
                for t in range(16):
                    u = t / 16 * math.tau
                    ex, ey = math.cos(u) * r * 0.13, math.sin(u) * r * 0.055
                    pts.append((x + ex * math.cos(rot) - ey * math.sin(rot), y + ex * math.sin(rot) + ey * math.cos(rot)))
                draw.polygon(pts, fill=(217, 178, 74) if k % 2 else (243, 215, 122))
    elif frame == "fr-llamas":
        light = Image.new("RGB", image.size, (0, 0, 0))
        draw = ImageDraw.Draw(light)
        for k in range(26):
            a = k / 26 * math.tau
            length = r * (0.18 + ((k * 7) % 5) * 0.05)
            width = r * 0.13
            perp = (math.cos(a + math.pi / 2), math.sin(a + math.pi / 2))
            base = (cx + math.cos(a) * r, cy + math.sin(a) * r)
            tip = (cx + math.cos(a) * (r + length), cy + math.sin(a) * (r + length) - length * 0.35)
            for scale, rgb in ((1.0, (255, 77, 46)), (0.55, (255, 180, 60))):
                draw.polygon(
                    [(base[0] + perp[0] * width * scale, base[1] + perp[1] * width * scale),
                     (base[0] + (tip[0] - base[0]) * scale, base[1] + (tip[1] - base[1]) * scale),
                     (base[0] - perp[0] * width * scale, base[1] - perp[1] * width * scale)],
                    fill=rgb,
                )
        image = _add(image, ImageChops.add(light.filter(ImageFilter.GaussianBlur(r * 0.05)), light.point(lambda v: int(v * 0.6))))
        mask, draw = _mask(image.size)
        _ring(draw, cx, cy, r * 1.03, r * 0.05)
        _paint(image, mask, (255, 138, 61))
    elif frame == "fr-corona":
        light = Image.new("RGB", image.size, (0, 0, 0))
        _glow(light, cx, cy - r * 1.1, r * 0.7, (245, 196, 81), 0.45)
        image = _add(image, light)
        mask, draw = _mask(image.size)
        _ring(draw, cx, cy, r * 1.05, r * 0.07)
        _paint(image, mask, (245, 196, 81))
        draw = ImageDraw.Draw(image)
        cw, by, peak = r * 1.0, cy - r * 0.98, r * 0.45
        points = [(-0.5, 0), (-0.38, -1), (-0.2, -0.45), (0, -1.15), (0.2, -0.45), (0.38, -1), (0.5, 0)]
        draw.polygon([(cx + fx * cw, by + fy * peak) for fx, fy in points], fill=(245, 196, 81))
        for fx, fy in ((-0.38, -1), (0, -1.15), (0.38, -1)):
            gx, gy, gr = cx + fx * cw, by + fy * peak, r * 0.06
            draw.ellipse((gx - gr, gy - gr, gx + gr, gy + gr), fill=acc)
    else:  # fr-aro
        mask, draw = _mask(image.size)
        _ring(draw, cx, cy, r * 1.04, r * 0.06)
        _paint(image, mask, color)
    return image


def _fallback_face(name: str, size: int) -> Image.Image:
    """Sin foto: círculo con degradado y la inicial grande."""
    face = _gradient((size, size), (59, 165, 93), (29, 111, 134), "d").convert("RGBA")
    draw = ImageDraw.Draw(face)
    initial = next((c for c in name if c.isalnum()), "?").upper()
    font = _font(int(size * 0.5))
    box = draw.textbbox((0, 0), initial, font=font)
    draw.text(((size - (box[2] - box[0])) / 2 - box[0], (size - (box[3] - box[1])) / 2 - box[1]), initial, font=font, fill=WHITE)
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    face.putalpha(mask.resize((size, size), Image.Resampling.LANCZOS))
    return face


def _avatar(image: Image.Image, data: ProfileData, cx: float, cy: float, r: float) -> Image.Image:
    size = int(r * 2)
    face = _circle_avatar(data.avatar, size, data.name, (59, 165, 93)) if data.avatar else _fallback_face(data.name, size)
    image.paste(face, (int(cx - r), int(cy - r)), face)
    return _frame(image, data.look.get("frame", "fr-aro"), cx, cy, r, data.color)


# ---------------------------------------------------------------------------
# Efectos


def _effect(image: Image.Image, fx: str, acc: RGB) -> Image.Image:
    w, h = image.size
    if fx in ("fx-brillo", "fx-holo"):
        band = _gradient((w, h), (0, 0, 0), (0, 0, 0))
        mask = Image.new("L", (w, h), 0)
        draw = ImageDraw.Draw(mask)
        for offset, strength, width in ((0.0, 34, 0.09), (0.1, 26, 0.05)):
            x0 = w * (0.3 + offset)
            draw.polygon([(x0, 0), (x0 + w * width, 0), (x0 + w * width - h * 0.6, h), (x0 - h * 0.6, h)], fill=strength)
        mask = mask.filter(ImageFilter.GaussianBlur(w * 0.02))
        band.paste(WHITE, (0, 0, w, h), mask)
        image = _add(image, band)
    if fx == "fx-holo":
        # Se gira un arcoíris más grande y se recorta el centro: así no quedan esquinas negras.
        big = _rainbow((w * 2, h * 2)).rotate(-25, resample=Image.Resampling.BILINEAR)
        rainbow = big.crop((w // 2, h // 2, w // 2 + w, h // 2 + h))
        rgb = image.convert("RGB")
        mixed = Image.blend(rgb, ImageChops.overlay(rgb, rainbow), 0.35)
        image = mixed.convert("RGBA") if image.mode == "RGBA" else mixed
    if fx == "fx-chispas":
        rng = random.Random(5)
        light = Image.new("RGB", (w, h), (0, 0, 0))
        draw = ImageDraw.Draw(light)
        for i in range(34):
            x, y, s = rng.random() * w, rng.random() * h, (2 + rng.random() * 6) * S
            _glow(light, x, y, s * 3, acc, 0.4)
            draw.polygon(_star_points(x, y, s, s * 0.28, 4), fill=acc if i % 3 == 0 else WHITE)
        image = _add(image, light)
    return image


# ---------------------------------------------------------------------------
# Texto


def _fit(draw: ImageDraw.ImageDraw, text: str, size: int, max_width: float) -> Any:
    """Fuente más grande (hasta `size`) con la que el nombre cabe. Mide con las fuentes
    de respaldo, porque los nombres traen símbolos y emojis."""
    _ = draw
    while size > 14:
        font = _font(size * S)
        if rt.text_width(text, font) <= max_width:
            return font
        size -= 2
    return _font(14 * S)


def _name(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, font: Any, max_width: float, fill: RGB = WHITE) -> float:
    """Dibuja un nombre (con símbolos, emojis…) recortado a `max_width`."""
    return rt.draw_text(draw, xy, rt.fit_text(text, font, max_width), font, fill)


def _spaced_mask(size: tuple[int, int], x: float, y: float, text: str, font: Any, spacing: float) -> tuple[Image.Image, float]:
    mask, draw = _mask(size)
    for char in text:
        draw.text((x, y), char, font=font, fill=255)
        x += draw.textlength(char, font=font) + spacing
    return mask, x


def _spaced_width(draw: ImageDraw.ImageDraw, text: str, font: Any, spacing: float) -> float:
    return sum(draw.textlength(c, font=font) + spacing for c in text) - spacing


def _gem(image: Image.Image, x: float, y: float, s: float, rgb: RGB) -> Image.Image:
    light = Image.new("RGB", image.size, (0, 0, 0))
    _glow(light, x, y, s * 2.2, rgb, 0.5)
    image = _add(image, light)
    draw = ImageDraw.Draw(image)
    draw.polygon([(x, y - s), (x + s * 0.8, y), (x, y + s), (x - s * 0.8, y)], fill=rgb)
    draw.polygon([(x, y - s), (x + s * 0.8, y), (x, y - s * 0.15), (x - s * 0.8, y)], fill=_mix(rgb, WHITE, 0.45))
    return image


def _thing(image: Image.Image, x: float, y: float, s: float, rgb: RGB, picture: bytes | None) -> Image.Image:
    """La imagen del objeto (con un halo de su rareza) centrada en (x, y), de `s` de radio.
    Sin imagen, una gema del color de la rareza."""
    fitted = _fit_image(picture, int(s * 2))
    if fitted is None:
        return _gem(image, x, y, s * 0.55, rgb)
    light = Image.new("RGB", image.size, (0, 0, 0))
    _glow(light, x, y, s * 1.5, rgb, 0.55)
    image = _add(image, light)
    image.alpha_composite(fitted, (int(x - fitted.width / 2), int(y - fitted.height / 2)))
    return image


def _border(image: Image.Image, color: str, alpha: float) -> None:
    w, h = image.size
    mask, draw = _mask(image.size)
    draw.rounded_rectangle((S, S, w - S - 1, h - S - 1), 14 * S, outline=255, width=3 * S)
    _paint(image, mask, color, alpha)


# ---------------------------------------------------------------------------
# Arquitecturas


def _credencial(data: ProfileData) -> Image.Image:
    W, H = 960 * S, 440 * S
    acc = _accent_rgb(data.color)
    image = _background(data.look.get("bg", "bg-liso"), (W, H), acc).convert("RGBA")
    shade = Image.new("L", (W, H), 0)
    sd = ImageDraw.Draw(shade)
    for x in range(W):
        t = x / W
        sd.line((x, 0, x, H), fill=int(255 * (0.15 + min(1, t / 0.36) * 0.4 + max(0, t - 0.36) / 0.64 * 0.23)))
    image.paste((5, 6, 10, 255), (0, 0, W, H), shade)
    image = _avatar(image, data, 190 * S, 205 * S, 108 * S)
    draw = ImageDraw.Draw(image)
    _name(draw, (360 * S, 70 * S), data.name, _fit(draw, data.name, 58, 540 * S), 540 * S)
    mask, _ = _spaced_mask(image.size, 362 * S, 146 * S, data.title.upper(), _font(17 * S), 2.4 * S)
    _paint(image, mask, data.color)
    line, ld = _mask(image.size)
    ld.rectangle((360 * S, 186 * S, 900 * S, 187.5 * S), fill=255)
    _paint(image, line, data.color, 0.35)
    draw = ImageDraw.Draw(image)
    for i, (label, value) in enumerate(data.stats[:4]):
        x = (360 + i * 138) * S
        draw.text((x, 208 * S), label, font=_font(14 * S, bold=False), fill=(170, 172, 180))
        # Cifras largas («125.400 ec») encogen para no pisar la columna de al lado.
        draw.text((x, 256 * S), value, font=_fit(draw, value, 28, 128 * S), fill=WHITE, anchor="ls")
    if data.showcase:
        mask, _ = _spaced_mask(image.size, 362 * S, 300 * S, "VITRINA", _font(12 * S), 2 * S)
        _paint(image, mask, (140, 142, 150))
        x = 362 * S
        for name, _rarity, color, picture in data.showcase[:3]:
            if picture:
                image = _thing(image, x + 22 * S, 350 * S, 22 * S, hex_to_rgb(color), picture)
                gap = 52 * S
            else:
                image = _gem(image, x + 9 * S, 342 * S, 9 * S, hex_to_rgb(color))
                gap = 26 * S
            draw = ImageDraw.Draw(image)
            width = _name(draw, (x + gap, 331 * S if not picture else 339 * S), name, _font(16 * S), 150 * S)
            x += gap + width + 26 * S
            if x > 880 * S:
                break
    if data.rank:
        tag = f"#{data.rank} en ecos · .nachapon"
        font = _font(14 * S, bold=False)
        draw.text((W - 30 * S - draw.textlength(tag, font=font), H - 44 * S), tag, font=font, fill=(130, 132, 140))
    _border(image, data.color, 0.55)
    return image


def _vitrina(data: ProfileData) -> Image.Image:
    W, H, top = 960 * S, 600 * S, 240 * S
    acc = _accent_rgb(data.color)
    image = Image.new("RGBA", (W, H), DARK + (255,))
    head = _background(data.look.get("bg", "bg-liso"), (W, top), acc).convert("RGBA")
    fade = Image.new("L", (W, top), 0)
    fd = ImageDraw.Draw(fade)
    for y in range(top // 2, top):
        fd.line((0, y, W, y), fill=int(217 * (y - top / 2) / (top / 2)))
    head.paste(DARK + (255,), (0, 0, W, top), fade)
    image.paste(head, (0, 0))
    image.paste(_gradient((W, H - top), _mix(DARK, acc, 0.08), (11, 12, 16)), (0, top))
    draw = ImageDraw.Draw(image)
    draw.ellipse((150 * S - 100 * S, top - 100 * S, 150 * S + 100 * S, top + 100 * S), fill=DARK)
    image = _avatar(image, data, 150 * S, top, 88 * S)
    draw = ImageDraw.Draw(image)
    _name(draw, (272 * S, top + 8 * S), data.name, _fit(draw, data.name, 48, 420 * S), 420 * S)
    font = _font(15 * S)
    chip_w = draw.textlength(data.title, font=font) + 28 * S
    _overlay(image, (272 * S, top + 66 * S, 272 * S + chip_w, top + 94 * S), 14 * S, acc + (46,))
    mask, md = _mask(image.size)
    md.text((286 * S, top + 70 * S), data.title, font=font, fill=255)
    _paint(image, mask, data.color)
    draw = ImageDraw.Draw(image)
    if data.rank:
        tag = f"#{data.rank} en ecos"
        mono = _font(14 * S)
        draw.text((W - 34 * S - draw.textlength(tag, font=mono), top + 26 * S), tag, font=mono, fill=(140, 142, 150))
    for i, (label, value) in enumerate(data.stats[:4]):
        x, y = (34 + i * 228) * S, top + 118 * S
        _overlay(image, (x, y, x + 212 * S, y + 72 * S), 12 * S, (255, 255, 255, 13))
        draw = ImageDraw.Draw(image)
        draw.text((x + 16 * S, y + 10 * S), value, font=_font(26 * S), fill=WHITE)
        draw.text((x + 16 * S, y + 44 * S), label, font=_font(13 * S, bold=False), fill=(150, 152, 160))
    for i, (name, rarity_name, color, picture) in enumerate(data.showcase[:3]):
        rgb = hex_to_rgb(color)
        x, y, w, h = (34 + i * 302) * S, top + 212 * S, 286 * S, 96 * S
        card = _gradient((w, h), _mix(DARK, rgb, 0.22), (14, 15, 19))
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), 12 * S, fill=255)
        image.paste(card, (x, y), mask)
        ImageDraw.Draw(image).rounded_rectangle((x, y, x + w - 1, y + h - 1), 12 * S, outline=_mix(DARK, rgb, 0.6), width=S + 1)
        left = 74 * S
        if picture:
            image = _thing(image, x + 46 * S, y + h / 2, 36 * S, rgb, picture)
            left = 92 * S
        else:
            image = _gem(image, x + 40 * S, y + h / 2, 18 * S, rgb)
        draw = ImageDraw.Draw(image)
        _name(draw, (x + left, y + 24 * S), name, _font(18 * S), w - left - 12 * S)
        mask, _ = _spaced_mask(image.size, x + left + S, y + 54 * S, rarity_name.upper(), _font(12 * S), 1.6 * S)
        _paint(image, mask, rgb)
    _border(image, data.color, 0.5)
    return image


def _carta(data: ProfileData) -> Image.Image:
    W, H, b = 600 * S, 840 * S, 16 * S
    acc = _accent_rgb(data.color)
    image = Image.new("RGBA", (W, H), (10, 10, 12, 255))
    outer, od = _mask((W, H))
    od.rounded_rectangle((0, 0, W - 1, H - 1), 30 * S, fill=255)
    _paint(image, outer, data.color)
    inner = _background(data.look.get("bg", "bg-liso"), (W, H), acc).convert("RGBA")
    shade = Image.new("L", (W, H), 0)
    sd = ImageDraw.Draw(shade)
    for y in range(int(H * 0.45), H):
        sd.line((0, y, W, y), fill=int(217 * (y - H * 0.45) / (H * 0.55)))
    inner.paste((5, 6, 10, 255), (0, 0, W, H), shade)
    _overlay(inner, (b + 18 * S, b + 18 * S, W - b - 18 * S, b + 110 * S), 14 * S, (5, 6, 10, 140))
    draw = ImageDraw.Draw(inner)
    font = _fit(draw, data.name, 44, W - 120 * S)
    shown = rt.fit_text(data.name, font, W - 120 * S)
    rt.draw_text(draw, (W / 2 - rt.text_width(shown, font) / 2, b + 26 * S), shown, font, WHITE)
    title_font = _font(14 * S)
    tw = _spaced_width(draw, data.title.upper(), title_font, 2.2 * S)
    mask, _ = _spaced_mask(inner.size, W / 2 - tw / 2, b + 80 * S, data.title.upper(), title_font, 2.2 * S)
    _paint(inner, mask, data.color)
    inner = _avatar(inner, data, W / 2, 300 * S, 130 * S)
    for i, (label, value) in enumerate(data.stats[:4]):
        x, y = b + (26 + (i % 2) * 272) * S, (490 + (i // 2) * 92) * S
        _overlay(inner, (x, y, x + 256 * S, y + 78 * S), 12 * S, (5, 6, 10, 153))
        draw = ImageDraw.Draw(inner)
        draw.text((x + 18 * S, y + 12 * S), value, font=_font(28 * S), fill=WHITE)
        draw.text((x + 18 * S, y + 48 * S), label, font=_font(14 * S, bold=False), fill=(160, 162, 170))
    for i, (name, _rarity, color, picture) in enumerate(data.showcase[:3]):
        x = b + (26 + i * 182) * S
        _overlay(inner, (x, 690 * S, x + 166 * S, 782 * S), 12 * S, (5, 6, 10, 153))
        if picture:
            inner = _thing(inner, x + 83 * S, 716 * S, 27 * S, hex_to_rgb(color), picture)
        else:
            inner = _gem(inner, x + 83 * S, 722 * S, 15 * S, hex_to_rgb(color))
        draw = ImageDraw.Draw(inner)
        lf = _font(14 * S)
        label = rt.fit_text(name, lf, 150 * S)
        rt.draw_text(draw, (x + 83 * S - rt.text_width(label, lf) / 2, 750 * S), label, lf, WHITE)
    inner = _effect(inner, data.look.get("fx", "fx-none"), acc)
    clip = Image.new("L", (W, H), 0)
    ImageDraw.Draw(clip).rounded_rectangle((b, b, W - b - 1, H - b - 1), 20 * S, fill=255)
    image.paste(inner, (0, 0), clip)
    if data.rank:
        draw = ImageDraw.Draw(image)
        tag = f"#{data.rank} · NACHAPON"
        font = _font(12 * S)
        draw.text((W / 2 - draw.textlength(tag, font=font) / 2, H - b + 1 * S), tag, font=font, fill=(10, 10, 12))
    return image


def render_profile(data: ProfileData) -> bytes:
    arch = data.look.get("arch", "arch-cred")
    if arch == "arch-vit":
        image = _vitrina(data)
    elif arch == "arch-carta":
        image = _carta(data)
    else:
        arch = "arch-cred"
        image = _credencial(data)
    if arch != "arch-carta":
        image = _effect(image, data.look.get("fx", "fx-none"), _accent_rgb(data.color))
    image = image.convert("RGB").resize(SIZES[arch], Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
