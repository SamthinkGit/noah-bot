"""Pinta mensajes de Discord en la terminal con Rich: markdown, embeds, adjuntos..."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.measure import Measurement
from rich.segment import Segment
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

# -- paleta (variante A) -------------------------------------------------------------

ACCENT = "#39c5bb"
BG = "#0d1016"
PANEL = "#131823"
LINE = "#2b3240"
TEXT = "#c9d1d9"
BRIGHT = "#f0f6fc"
DIM = "#8b949e"
FAINT = "#6e7681"
LINK = "#58a6ff"
GREEN = "#3fb950"
YELLOW = "#d29922"
RED = "#f85149"
MENTION_BG = "#2d3157"
MENTION_FG = "#a5b4ff"
AVATAR_COLORS = ["#8957e5", "#d29922", "#238636", "#1f6feb", "#bf4b8a", "#db6d28", "#2f81a5", "#9e6a03"]

SPINNER = ["·", "✢", "✳", "✶", "✻", "✽", "✻", "✶", "✳", "✢"]
SPARK = "▁▂▃▄▅▆▇█"

MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
MONTHS_LONG = [
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]
WEEKDAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
LEXERS = {
    "py": "python", "js": "javascript", "ts": "typescript", "sh": "bash", "shell": "bash",
    "yml": "yaml", "md": "markdown", "rs": "rust", "cs": "csharp", "c++": "cpp", "kt": "kotlin",
    "ansi": "text", "diff": "diff", "json": "json", "html": "html", "css": "css", "sql": "sql",
}


# -- utilidades ----------------------------------------------------------------------


def parse_time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), timezone.utc).astimezone()
    try:
        return datetime.fromisoformat(str(value)).astimezone()
    except ValueError:
        return None


def now() -> datetime:
    return datetime.now().astimezone()


def short_time(moment: datetime | None) -> str:
    if moment is None:
        return "?"
    today = now().date()
    if moment.date() == today:
        return f"hoy {moment:%H:%M}"
    if moment.date() == today - timedelta(days=1):
        return f"ayer {moment:%H:%M}"
    if moment.year == today.year:
        return f"{moment.day} {MONTHS[moment.month - 1]} {moment:%H:%M}"
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year} {moment:%H:%M}"


def day_label(moment: datetime) -> str:
    return f"{WEEKDAYS[moment.weekday()]}, {moment.day} de {MONTHS_LONG[moment.month - 1]} de {moment.year}"


def date_label(moment: datetime | None) -> str:
    if moment is None:
        return "?"
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year}"


def duration(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min"
    return f"{seconds} s"


def ago(moment: datetime | None) -> str:
    if moment is None:
        return "nunca"
    delta = (now() - moment).total_seconds()
    if delta < 60:
        return "ahora"
    if delta < 3600:
        return f"hace {int(delta // 60)} min"
    if delta < 86400:
        return f"hace {int(delta // 3600)} h"
    if delta < 86400 * 60:
        return f"hace {int(delta // 86400)} d"
    return f"hace {int(delta // (86400 * 30))} meses"


def size_label(size: int | None) -> str:
    if not size:
        return "?"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            text = f"{value:.0f}" if unit == "B" else f"{value:.1f}".replace(".", ",")
            return f"{text} {unit}"
        value /= 1024
    return f"{size} B"


def number(value: int | None) -> str:
    if value is None:
        return "?"
    return f"{value:,}".replace(",", ".")


def sparkline(values: Iterable[float], lo: float | None = None, hi: float | None = None) -> str:
    values = list(values)
    if not values:
        return ""
    lo = min(values) if lo is None else lo
    hi = max(values) if hi is None else hi
    span = hi - lo
    if span <= 0:
        return SPARK[0] * len(values)
    return "".join(SPARK[max(0, min(7, int((v - lo) / span * 7.999)))] for v in values)


def bar(ratio: float, width: int, color: str = GREEN) -> Text:
    ratio = max(0.0, min(1.0, ratio))
    filled = round(ratio * width)
    if ratio > 0 and filled == 0:
        filled = 1
    out = Text("█" * filled, style=color)
    out.append("░" * (width - filled), style=LINE)
    return out


def user_color(user: dict[str, Any] | None) -> str:
    if not user:
        return DIM
    if user.get("color"):
        return user["color"]
    return "#dbe3ea"


def avatar_color(user_id: str | int) -> str:
    return AVATAR_COLORS[int(user_id or 0) % len(AVATAR_COLORS)]


def initial(name: str) -> str:
    for char in name or "?":
        if char.isalnum():
            return char.upper()
    return "?"


# -- barra lateral (embeds, citas) --------------------------------------------------------


class Bar:
    """Pinta `inner` con una barra de color a la izquierda, como los embeds de Discord."""

    def __init__(self, inner: RenderableType, color: str, char: str = "▌", background: str | None = None) -> None:
        self.inner = inner
        self.color = color
        self.char = char
        self.background = background

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        width = max(4, options.max_width - 2)
        style = Style(bgcolor=self.background) if self.background else None
        lines = console.render_lines(self.inner, options.update(width=width, height=None), style=style, pad=bool(style))
        bar = Segment(self.char + " ", Style(color=self.color, bgcolor=self.background))
        for line in lines:
            yield bar
            yield from line
            yield Segment.line()

    def __rich_measure__(self, console: Console, options: ConsoleOptions) -> Measurement:
        inner = Measurement.get(console, options, self.inner)
        return Measurement(inner.minimum + 2, inner.maximum + 2)


# -- markdown de Discord -------------------------------------------------------------------


@dataclass
class RenderContext:
    mentions: dict[str, Any] = field(default_factory=dict)
    reveal: bool = False
    highlight: list[str] = field(default_factory=list)
    me_id: str | None = None


INLINE = [
    ("escape", re.compile(r"\\([\\*_~`|>#\-\[\]()<:@])")),
    ("code2", re.compile(r"``(.+?)``", re.S)),
    ("code", re.compile(r"`([^`\n]+)`")),
    ("spoiler", re.compile(r"\|\|(.+?)\|\|", re.S)),
    ("mlink", re.compile(r"\[([^\]\n]+)\]\(<?(https?://[^)\s>]+)>?\)")),
    ("url", re.compile(r"<?(https?://[^\s<>]+[^\s<>.,;:!?)\]'\"])>?")),
    ("user", re.compile(r"<@!?(\d+)>")),
    ("role", re.compile(r"<@&(\d+)>")),
    ("channel", re.compile(r"<#(\d+)>")),
    ("emoji", re.compile(r"<a?:(\w+):\d+>")),
    ("time", re.compile(r"<t:(-?\d+)(?::([tTdDfFR]))?>")),
    ("everyone", re.compile(r"@(everyone|here)\b")),
    ("bi", re.compile(r"\*\*\*(.+?)\*\*\*", re.S)),
    ("bold", re.compile(r"\*\*(.+?)\*\*", re.S)),
    ("under", re.compile(r"__(.+?)__", re.S)),
    ("strike", re.compile(r"~~(.+?)~~", re.S)),
    ("ital", re.compile(r"\*(?![\s*])(.+?)(?<![\s*])\*", re.S)),
    ("ital_", re.compile(r"(?<![\w])_(?!\s)(.+?)(?<!\s)_(?![\w])", re.S)),
]


def _timestamp(value: str, kind: str | None) -> str:
    try:
        moment = datetime.fromtimestamp(int(value), timezone.utc).astimezone()
    except (OverflowError, OSError, ValueError):
        return value
    kind = kind or "f"
    if kind == "R":
        delta = (moment - now()).total_seconds()
        return ago(moment) if delta <= 0 else f"dentro de {duration(delta)}"
    if kind == "t":
        return f"{moment:%H:%M}"
    if kind == "T":
        return f"{moment:%H:%M:%S}"
    if kind == "d":
        return f"{moment:%d/%m/%Y}"
    if kind == "D":
        return f"{moment.day} de {MONTHS_LONG[moment.month - 1]} de {moment.year}"
    if kind == "F":
        return f"{day_label(moment)} {moment:%H:%M}"
    return f"{moment.day} de {MONTHS_LONG[moment.month - 1]} de {moment.year} {moment:%H:%M}"


def inline(text: str, ctx: RenderContext, style: Style | None = None) -> Text:
    style = style or Style()
    out = Text()
    pos = 0
    length = len(text)
    while pos < length:
        best: tuple[str, re.Match[str]] | None = None
        for name, pattern in INLINE:
            match = pattern.search(text, pos)
            if match and (best is None or match.start() < best[1].start()):
                best = (name, match)
                if match.start() == pos:
                    break
        if best is None:
            out.append(text[pos:], style)
            break
        name, match = best
        if match.start() > pos:
            out.append(text[pos : match.start()], style)
        _token(out, name, match, ctx, style)
        pos = max(match.end(), pos + 1)
    return out


def _token(out: Text, name: str, match: re.Match[str], ctx: RenderContext, style: Style) -> None:
    users = ctx.mentions.get("users", {}) if ctx.mentions else {}
    if name == "escape":
        out.append(match.group(1), style)
    elif name in ("code", "code2"):
        out.append(f" {match.group(1).strip()} ", style + Style(color="#e6edf3", bgcolor="#1d2330"))
    elif name == "spoiler":
        inner = inline(match.group(1), ctx, style)
        if ctx.reveal:
            inner.stylize(Style(bgcolor="#1d2633"))
            out.append_text(inner)
        else:
            out.append("█" * max(3, min(cell_len(inner.plain), 60)), Style(color="#3a4252"))
    elif name == "mlink":
        out.append(match.group(1), style + Style(color=LINK, underline=True, link=match.group(2)))
    elif name == "url":
        url = match.group(1)
        out.append(url, style + Style(color=LINK, underline=True, link=url))
    elif name == "user":
        uid = match.group(1)
        info = users.get(uid) or {}
        mention_style = Style(color=MENTION_FG, bgcolor=MENTION_BG)
        if ctx.me_id and uid == ctx.me_id:
            mention_style = Style(color="#ffd57a", bgcolor="#4d3a12", bold=True)
        out.append(f"@{info.get('name') or 'usuario'}", style + mention_style)
    elif name == "role":
        info = (ctx.mentions or {}).get("roles", {}).get(match.group(1)) or {}
        color = info.get("color") or MENTION_FG
        out.append(f"@{info.get('name') or 'rol'}", style + Style(color=color, bgcolor="#1f2430"))
    elif name == "channel":
        channel = (ctx.mentions or {}).get("channels", {}).get(match.group(1))
        out.append(f"#{channel or 'canal'}", style + Style(color=MENTION_FG, bgcolor=MENTION_BG))
    elif name == "emoji":
        out.append(f":{match.group(1)}:", style + Style(color="#e3b341"))
    elif name == "time":
        out.append(_timestamp(match.group(1), match.group(2)), style + Style(bgcolor="#1d2330"))
    elif name == "everyone":
        out.append(match.group(0), style + Style(color="#ffd57a", bgcolor="#4d3a12"))
    elif name == "bi":
        out.append_text(inline(match.group(1), ctx, style + Style(bold=True, italic=True, color=BRIGHT)))
    elif name == "bold":
        out.append_text(inline(match.group(1), ctx, style + Style(bold=True, color=BRIGHT)))
    elif name == "under":
        out.append_text(inline(match.group(1), ctx, style + Style(underline=True)))
    elif name == "strike":
        out.append_text(inline(match.group(1), ctx, style + Style(strike=True, color=DIM)))
    elif name in ("ital", "ital_"):
        out.append_text(inline(match.group(1), ctx, style + Style(italic=True)))


def _highlight(text: Text, words: list[str]) -> Text:
    if words:
        text.highlight_words(words, Style(color="#ffd57a", bgcolor="#4d3a12"), case_sensitive=False)
    return text


FENCE = re.compile(r"```(?:([\w+#.-]+)\n)?(.*?)```", re.S)
LIST_ITEM = re.compile(r"^(\s*)([-*]|\d+\.)\s+(.*)$")


def markdown(content: str, ctx: RenderContext, style: Style | None = None) -> list[RenderableType]:
    """Bloques de Rich para un texto con el markdown de Discord."""
    blocks: list[RenderableType] = []
    pos = 0
    for match in FENCE.finditer(content):
        if match.start() > pos:
            blocks.extend(_lines(content[pos : match.start()], ctx, style))
        code = match.group(2).strip("\n")
        lang = (match.group(1) or "").lower()
        if not match.group(1) and "\n" not in match.group(2):
            code = match.group(2).strip()
        lexer = LEXERS.get(lang, lang or "text")
        try:
            syntax = Syntax(code, lexer, theme="github-dark", background_color="#0a0c10", word_wrap=True, padding=(0, 1))
        except Exception:  # noqa: BLE001 - lexer desconocido
            syntax = Syntax(code, "text", theme="github-dark", background_color="#0a0c10", word_wrap=True, padding=(0, 1))
        blocks.append(Bar(syntax, LINE, "│"))
        pos = match.end()
    if pos < len(content):
        blocks.extend(_lines(content[pos:], ctx, style))
    return blocks


def _lines(chunk: str, ctx: RenderContext, style: Style | None) -> list[RenderableType]:
    chunk = chunk.strip("\n")
    if not chunk.strip():
        return []
    blocks: list[RenderableType] = []
    paragraph = Text()
    quote: list[str] = []
    in_long_quote = False

    def flush_quote() -> None:
        if quote:
            inner = Group(*_lines("\n".join(quote), ctx, style))
            blocks.append(Bar(inner, "#4b5563", "▎"))
            quote.clear()

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph.plain:
            paragraph.rstrip()
            blocks.append(_highlight(paragraph, ctx.highlight))
        paragraph = Text()

    for line in chunk.split("\n"):
        if in_long_quote:
            quote.append(line)
            continue
        if line.startswith(">>> "):
            flush_paragraph()
            in_long_quote = True
            quote.append(line[4:])
            continue
        if line.startswith("> ") or line == ">":
            flush_paragraph()
            quote.append(line[2:])
            continue
        flush_quote()
        heading = re.match(r"^(#{1,3}) (.+)$", line)
        sub = re.match(r"^-# (.+)$", line)
        item = LIST_ITEM.match(line)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            heading_style = Style(bold=True, color=BRIGHT, underline=level == 1)
            blocks.append(_highlight(inline(heading.group(2), ctx, heading_style), ctx.highlight))
        elif sub:
            flush_paragraph()
            blocks.append(_highlight(inline(sub.group(1), ctx, Style(color=FAINT)), ctx.highlight))
        elif item:
            flush_paragraph()
            indent = "  " * (len(item.group(1)) // 2)
            marker = "•" if item.group(2) in ("-", "*") else item.group(2)
            line_text = Text(f"{indent}{marker} ", style=DIM)
            line_text.append_text(inline(item.group(3), ctx, style))
            blocks.append(_highlight(line_text, ctx.highlight))
        else:
            if paragraph.plain:
                paragraph.append("\n")
            paragraph.append_text(inline(line, ctx, style))
    flush_paragraph()
    flush_quote()
    return blocks


# -- mensajes ----------------------------------------------------------------------------


def _link(label: str, url: str | None, style: str = LINK) -> Text:
    return Text(label, style=Style(color=style, underline=True, link=url) if url else Style(color=style))


def embed_block(embed: dict[str, Any], ctx: RenderContext) -> RenderableType:
    parts: list[RenderableType] = []
    if embed.get("provider"):
        parts.append(Text(embed["provider"], style=FAINT))
    if embed.get("author"):
        parts.append(Text(embed["author"], style=Style(bold=True, color=TEXT)))
    if embed.get("title"):
        title_style = Style(bold=True, color=LINK if embed.get("url") else BRIGHT, link=embed.get("url"))
        parts.append(inline(embed["title"], ctx, title_style))
    if embed.get("description"):
        parts.extend(markdown(embed["description"], ctx))
    fields = embed.get("fields") or []
    if fields:
        grid = Table.grid(padding=(0, 3))
        row: list[RenderableType] = []
        rows: list[list[RenderableType]] = []
        for item in fields:
            cell = Group(Text(item.get("name") or "", style=Style(bold=True, color=DIM)), *markdown(item.get("value") or "", ctx))
            if item.get("inline") and len(row) < 3:
                row.append(cell)
            else:
                if row:
                    rows.append(row)
                row = [cell]
                if not item.get("inline"):
                    rows.append(row)
                    row = []
        if row:
            rows.append(row)
        columns = max(len(r) for r in rows)
        for _ in range(columns):
            grid.add_column()
        for r in rows:
            grid.add_row(*(r + [""] * (columns - len(r))))
        parts.append(grid)
    for key, label in (("image", "imagen"), ("thumbnail", "miniatura"), ("video", "vídeo")):
        url = embed.get(key)
        if url and not (key == "thumbnail" and embed.get("image")):
            line = Text("▣ ", style=DIM)
            line.append_text(_link(f"{label} · {_short_url(url)}", url))
            parts.append(line)
    if embed.get("footer") or embed.get("timestamp"):
        footer = Text(embed.get("footer") or "", style=FAINT)
        moment = parse_time(embed.get("timestamp"))
        if moment:
            footer.append((" · " if footer.plain else "") + short_time(moment), style=FAINT)
        parts.append(footer)
    if not parts:
        parts.append(_link(_short_url(embed.get("url") or "") or "embed", embed.get("url")))
    return Bar(Group(*parts), embed.get("color") or "#4b5563", "▌", background=PANEL)


def _short_url(url: str, limit: int = 70) -> str:
    url = re.sub(r"^https?://", "", url or "")
    url = re.sub(r"\?.*$", "", url)
    return url if len(url) <= limit else url[: limit - 1] + "…"


def attachment_line(attachment: dict[str, Any], ctx: RenderContext) -> Text:
    kind = (attachment.get("content_type") or "").split("/")[0]
    icon = {"image": "▣", "video": "▶", "audio": "♪"}.get(kind, "▤")
    line = Text(f"{icon} ", style=DIM)
    name = attachment.get("filename") or "adjunto"
    if attachment.get("spoiler") and not ctx.reveal:
        line.append("SPOILER ", style=Style(color=RED, bold=True))
    line.append_text(_link(name, attachment.get("url")))
    meta = [size_label(attachment.get("size"))]
    if attachment.get("width") and attachment.get("height"):
        meta.append(f"{attachment['width']}×{attachment['height']}")
    line.append("  " + " · ".join(meta), style=FAINT)
    url = attachment.get("url") or ""
    if url:
        line.append("\n  ")
        line.append(_short_url(url, 200), style=Style(color=FAINT, link=url))
    return line


def reactions_line(reactions: list[dict[str, Any]]) -> Text:
    line = Text()
    for index, reaction in enumerate(reactions):
        if index:
            line.append(" ")
        emoji = reaction.get("emoji") or "?"
        style = Style(color="#e3b341") if emoji.startswith(":") else Style()
        line.append(" ", Style(bgcolor="#1d2330"))
        line.append(emoji, style + Style(bgcolor="#1d2330"))
        line.append(f" {reaction.get('count', 0)} ", Style(color=TEXT, bgcolor="#1d2330"))
    return line


def header_line(message: dict[str, Any]) -> Text:
    author = message.get("author") or {}
    line = Text()
    if message.get("_channel"):
        line.append(f"# {message['_channel']}  ", style=DIM)
    line.append(author.get("name") or "?", Style(color=user_color(author), bold=True))
    if author.get("bot") or message.get("webhook"):
        line.append(" ")
        line.append(" BOT " if author.get("bot") else " APP ", Style(color="#ffffff", bgcolor="#5865f2", bold=True))
    if author.get("owner"):
        line.append(" ♛", style=YELLOW)
    line.append(f"  {short_time(parse_time(message.get('created_at')))}", style=FAINT)
    if message.get("pinned"):
        line.append("  fijado", style=YELLOW)
    return line


def reply_line(reference: dict[str, Any], ctx: RenderContext) -> Text:
    line = Text("╭─ ", style=FAINT)
    author = reference.get("author")
    if author:
        line.append(f"@{author.get('name')} ", style=Style(color=user_color(author)))
    snippet = inline(reference.get("content") or "", RenderContext(mentions=ctx.mentions, reveal=ctx.reveal), Style(color=DIM))
    snippet.truncate(110, overflow="ellipsis")
    line.append_text(snippet)
    return line


def message_body(message: dict[str, Any], ctx: RenderContext, *, header: bool) -> list[RenderableType]:
    parts: list[RenderableType] = []
    if message.get("reference"):
        parts.append(reply_line(message["reference"], ctx))
    if header:
        parts.append(header_line(message))
    if message.get("system"):
        parts.append(Text(f"→ {message['system']}", style=Style(color=DIM, italic=True)))
    else:
        content = message.get("content") or ""
        if content:
            blocks = markdown(content, ctx)
            if message.get("edited_at") and blocks and isinstance(blocks[-1], Text):
                blocks[-1].append(" (editado)", style=FAINT)
            elif message.get("edited_at"):
                blocks.append(Text("(editado)", style=FAINT))
            parts.extend(blocks)
    forwarded = message.get("forwarded")
    if forwarded:
        inner: list[RenderableType] = [Text("↪ reenviado", style=Style(color=DIM, italic=True))]
        inner.extend(markdown(forwarded.get("content") or "", ctx))
        inner.extend(Text(f"▤ {name}", style=DIM) for name in forwarded.get("attachments") or [])
        inner.extend(embed_block(e, ctx) for e in forwarded.get("embeds") or [])
        parts.append(Bar(Group(*inner), "#4b5563", "▎"))
    for embed in message.get("embeds") or []:
        parts.append(embed_block(embed, ctx))
    for attachment in message.get("attachments") or []:
        parts.append(attachment_line(attachment, ctx))
    for sticker in message.get("stickers") or []:
        parts.append(Text(f"◆ sticker · {sticker}", style=DIM))
    poll = message.get("poll")
    if poll:
        lines: list[RenderableType] = [Text(poll.get("question") or "encuesta", style=Style(bold=True, color=BRIGHT))]
        total = sum(a.get("votes") or 0 for a in poll.get("answers") or []) or 1
        for answer in poll.get("answers") or []:
            votes = answer.get("votes") or 0
            row = Text("  ")
            row.append_text(bar(votes / total, 14, ACCENT))
            row.append(f" {votes:>3}  {answer.get('text')}", style=TEXT)
            lines.append(row)
        lines.append(Text("encuesta cerrada" if poll.get("closed") else "encuesta abierta", style=FAINT))
        parts.append(Bar(Group(*lines), ACCENT, "▌", background=PANEL))
    thread = message.get("thread")
    if thread:
        count = thread.get("count")
        label = f"↳ hilo · {thread.get('name')}" + (f" · {count} mensajes" if count is not None else "")
        parts.append(Text(label, style=Style(color=ACCENT)))
    if message.get("reactions"):
        parts.append(reactions_line(message["reactions"]))
    if not parts:
        parts.append(Text("(mensaje vacío)", style=FAINT))
    return parts


def message_renderable(
    message: dict[str, Any], ctx: RenderContext, *, header: bool, selected: bool
) -> RenderableType:
    author = message.get("author") or {}
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(width=5, no_wrap=True)
    grid.add_column(ratio=1)
    if header:
        left = Text()
        if message.get("reference"):
            left.append("\n")
        left.append(" ")
        left.append(f" {initial(author.get('name') or '?')} ", Style(color="#ffffff", bgcolor=avatar_color(author.get("id") or 0), bold=True))
    elif selected:
        moment = parse_time(message.get("created_at"))
        left = Text(f"{moment:%H:%M}" if moment else "", style=FAINT)
    else:
        left = Text("")
    grid.add_row(left, Group(*message_body(message, ctx, header=header)))
    return grid
