"""Texto en imágenes con fuentes de respaldo.

Los nombres de Discord traen de todo: 【✦ Samthink ✦】﮲ᴼʷⁿᵉʳ, emojis, letras de otros
alfabetos… Inter (la fuente del bot) no tiene esos caracteres y Pillow pinta un
cuadrado vacío. Aquí cada carácter se dibuja con la primera fuente que lo tenga:

1. la fuente pedida (Inter),
2. fuentes del sistema con muchos símbolos, emojis (en color) y alfabetos de Asia,
3. si ninguna lo tiene, su forma básica Unicode (ᴼʷⁿᵉʳ → Owner),
4. y si tampoco, se quita en lugar de pintar un cuadrado.

Uso: `draw_text(draw, (x, y), texto, font, fill)`, `text_width(texto, font)` y
`fit_text(texto, font, ancho)`, que funcionan como `draw.text`/`textlength`.
"""

import unicodedata
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

_WIN = Path("C:/Windows/Fonts")
# (ruta, índice dentro del .ttc, es emoji en color)
_REGULAR = (
    (_WIN / "segoeui.ttf", 0, False),
    (_WIN / "seguisym.ttf", 0, False),
    (_WIN / "seguiemj.ttf", 0, True),
    (_WIN / "YuGothM.ttc", 0, False),
    (_WIN / "msgothic.ttc", 0, False),
    (_WIN / "malgun.ttf", 0, False),
    (_WIN / "msyh.ttc", 0, False),
    (_WIN / "Nirmala.ttc", 0, False),
    (_WIN / "LeelawUI.ttf", 0, False),
    (_WIN / "javatext.ttf", 0, False),
    (_WIN / "ebrima.ttf", 0, False),
    (_WIN / "gadugi.ttf", 0, False),
    (_WIN / "mmrtext.ttf", 0, False),
    (_WIN / "seguihis.ttf", 0, False),
    (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), 0, False),
    (Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"), 0, False),
    (Path("/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf"), 0, False),
    (Path("/usr/share/fonts/truetype/noto/NotoSansSymbols-Regular.ttf"), 0, False),
    (Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"), 0, False),
    (Path("/System/Library/Fonts/Apple Symbols.ttf"), 0, False),
)
_BOLD = ((_WIN / "segoeuib.ttf", 0, False), (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"), 0, False))
# Selectores de variante y uniones de emoji: no se dibujan solos.
_INVISIBLE = {"\u200d", "\ufe0e", "\ufe0f", "\u200b", "\u200c", "\u2060"}
Font = ImageFont.FreeTypeFont | ImageFont.ImageFont


def _available(bold: bool) -> tuple[tuple[str, int, bool], ...]:
    chain = (_BOLD + _REGULAR) if bold else _REGULAR
    return tuple((str(path), index, emoji) for path, index, emoji in chain if path.exists())


@lru_cache(maxsize=64)
def _probe(path: str, index: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, 32, index=index)


def _render(font: ImageFont.FreeTypeFont, ch: str) -> bytes:
    image = Image.new("L", (64, 64), 0)
    ImageDraw.Draw(image).text((8, 8), ch, font=font, fill=255)
    return image.tobytes()


@lru_cache(maxsize=64)
def _missing_glyph(path: str, index: int) -> bytes:
    # Un carácter privado que ninguna fuente tiene: así se ve su «cuadrado» de no encontrado.
    return _render(_probe(path, index), "\U0010fffd")


@lru_cache(maxsize=50000)
def _has_glyph(path: str, index: int, ch: str) -> bool:
    if ch.isspace():
        return True
    try:
        font = _probe(path, index)
        drawn = _render(font, ch)
    except Exception:
        return False
    if drawn == _missing_glyph(path, index):
        return False
    return any(drawn) or font.getlength(ch) > 0


def _font_at(path: str, index: int, size: int) -> ImageFont.FreeTypeFont:
    return _sized(path, index, size)


@lru_cache(maxsize=256)
def _sized(path: str, index: int, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size, index=index)


def _is_bold(font: Font) -> bool:
    path = getattr(font, "path", "") or ""
    name = Path(str(path)).name.lower()
    return "bold" in name or "semibold" in name or name.endswith("b.ttf")


def _chain(font: Font) -> list[tuple[str, int, bool]]:
    path = getattr(font, "path", None)
    if not path:
        return []
    primary = (str(path), int(getattr(font, "index", 0) or 0), False)
    return [primary, *[f for f in _available(_is_bold(font)) if f[0] != primary[0]]]


def _is_emoji(ch: str) -> bool:
    """Emojis de verdad (🎮🔥…). Los símbolos como ✦ o ★ se quedan como texto."""
    return 0x1F000 <= ord(ch) <= 0x1FAFF


def _pick(chain: list[tuple[str, int, bool]], ch: str) -> tuple[str, int, bool] | None:
    if _is_emoji(ch):
        # Los emojis, en color: primero la fuente de emojis aunque otra tenga el símbolo.
        chain = sorted(chain, key=lambda entry: not entry[2])
    for entry in chain:
        if _has_glyph(entry[0], entry[1], ch):
            return entry
    return None


@lru_cache(maxsize=2048)
def _runs_cached(text: str, chain: tuple[tuple[str, int, bool], ...]) -> tuple[tuple[str, tuple[str, int, bool]], ...]:
    runs: list[list] = []
    for raw in text:
        if raw in _INVISIBLE:
            continue
        pieces = [raw]
        entry = _pick(list(chain), raw)
        if entry is None:
            # Forma básica: ᴼ → O, ｆｕｌｌ → full, ① → 1…
            simple = unicodedata.normalize("NFKC", raw)
            if simple == raw:
                continue
            pieces = [c for c in simple if c not in _INVISIBLE]
        for ch in pieces:
            entry = entry if pieces == [raw] else _pick(list(chain), ch)
            if entry is None:
                continue
            if runs and runs[-1][1] == entry:
                runs[-1][0] += ch
            else:
                runs.append([ch, entry])
    return tuple((segment, entry) for segment, entry in runs)


def _runs(text: str, font: Font) -> list[tuple[str, Font, bool]]:
    chain = _chain(font)
    if not chain:
        return [(text, font, False)]
    size = int(getattr(font, "size", 16))
    out: list[tuple[str, Font, bool]] = []
    for segment, (path, index, emoji) in _runs_cached(text, tuple(chain)):
        run_font = font if path == chain[0][0] else _font_at(path, index, size)
        out.append((segment, run_font, emoji))
    return out


def clean(text: str, font: Font) -> str:
    """El texto tal y como se va a dibujar (sin lo que ninguna fuente tiene)."""
    return "".join(segment for segment, _f, _e in _runs(text, font))


def text_width(text: str, font: Font) -> float:
    return sum(run_font.getlength(segment) for segment, run_font, _e in _runs(text, font))


def draw_text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, font: Font, fill) -> float:
    """Como `draw.text` con la esquina arriba a la izquierda. Todas las fuentes
    comparten la línea base de la principal. Devuelve el ancho dibujado."""
    x, y = xy
    try:
        baseline = y + font.getmetrics()[0]  # type: ignore[union-attr]
    except AttributeError:
        draw.text((x, y), text, font=font, fill=fill)
        return draw.textlength(text, font=font)
    start = x
    for segment, run_font, emoji in _runs(text, font):
        if emoji:
            draw.text((x, baseline), segment, font=run_font, fill=fill, anchor="ls", embedded_color=True)
        else:
            draw.text((x, baseline), segment, font=run_font, fill=fill, anchor="ls")
        x += run_font.getlength(segment)
    return x - start


def fit_text(text: str, font: Font, max_width: float) -> str:
    """Recorta con «…» para que quepa en `max_width`."""
    text = clean(text, font)
    if text_width(text, font) <= max_width:
        return text
    while text and text_width(text + "…", font) > max_width:
        text = text[:-1]
    return text.rstrip() + "…"
