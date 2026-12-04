"""Widgets de Noah Shell: spinner, lista de mensajes y paneles de voz."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from rich.console import Group, RenderableType
from rich.rule import Rule
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.message import Message
from textual.reactive import reactive
from textual.widget import Widget
from textual.widgets import Static

from noah_shell import render as R

GROUP_GAP = timedelta(minutes=7)


class Spinner(Static):
    """`✻ Cargando… (0,4 s · esc para cancelar)` con el asterisco girando, como Claude Code."""

    DEFAULT_CSS = "Spinner { height: auto; color: #39c5bb; }"

    def __init__(self, label: str, hint: str | None = None, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self.label = label
        self.hint = hint
        self._frame = 0
        self._start = time.monotonic()

    def on_mount(self) -> None:
        self._tick()
        self.set_interval(0.1, self._tick)

    def set_label(self, label: str) -> None:
        self.label = label
        self._tick()

    def _tick(self) -> None:
        self._frame = (self._frame + 1) % len(R.SPINNER)
        elapsed = f"{time.monotonic() - self._start:.1f} s".replace(".", ",")
        text = Text()
        text.append(R.SPINNER[self._frame] + " ", style=Style(color=R.ACCENT, bold=True))
        text.append(self.label + "…", style=Style(color=R.ACCENT))
        extra = elapsed + (f" · {self.hint}" if self.hint else "")
        text.append(f"  ({extra})", style=R.FAINT)
        self.update(text)


class Separator(Widget):
    DEFAULT_CSS = "Separator { height: 1; margin: 1 0 0 0; }"

    def __init__(self, label: str, color: str = R.FAINT, align: str = "center") -> None:
        super().__init__()
        self.label = label
        self.color = color
        self.align = align

    def render(self) -> RenderableType:
        return Rule(Text(f" {self.label} ", style=self.color), style=self.color, characters="─", align=self.align)  # type: ignore[arg-type]


class MessageItem(Widget):
    DEFAULT_CSS = """
    MessageItem { height: auto; padding: 0 1 0 0; border-left: outer #0d1016; }
    MessageItem.-header { margin-top: 1; }
    MessageItem.-selected { background: #141c28; border-left: outer #39c5bb; }
    MessageItem.-flash { background: #2a2410; }
    """

    selected: reactive[bool] = reactive(False)

    def __init__(self, message: dict[str, Any], header: bool, owner: "MessageList") -> None:
        super().__init__()
        self.message = message
        self.header = header
        self.owner = owner
        self.reveal = False
        self.set_class(header, "-header")

    @property
    def message_id(self) -> int:
        return int(self.message["id"])

    def watch_selected(self, value: bool) -> None:
        self.set_class(value, "-selected")
        self.refresh(layout=True)

    def render(self) -> RenderableType:
        ctx = R.RenderContext(
            mentions=self.message.get("mentions") or {},
            reveal=self.reveal,
            highlight=self.owner.highlight,
            me_id=self.owner.me_id,
        )
        return R.message_renderable(self.message, ctx, header=self.header, selected=self.selected)

    def replace(self, message: dict[str, Any]) -> None:
        self.message = message
        self.refresh(layout=True)

    def on_click(self) -> None:
        self.owner.select_item(self)


def _needs_header(previous: dict[str, Any] | None, message: dict[str, Any]) -> bool:
    if previous is None or message.get("reference") or message.get("system") or previous.get("system"):
        return True
    if (previous.get("author") or {}).get("id") != (message.get("author") or {}).get("id"):
        return True
    before, after = R.parse_time(previous.get("created_at")), R.parse_time(message.get("created_at"))
    if before is None or after is None:
        return True
    return after - before > GROUP_GAP or before.date() != after.date()


class MessageList(VerticalScroll, can_focus=True):
    """Mensajes de un canal. ↑↓ recorre mensajes; al llegar arriba carga los anteriores."""

    DEFAULT_CSS = """
    MessageList { height: 1fr; scrollbar-size-vertical: 1; scrollbar-color: #39c5bb; scrollbar-background: #161b24; }
    """

    BINDINGS = [
        Binding("up,k", "move(-1)", "subir", show=False),
        Binding("down,j", "move(1)", "bajar", show=False),
        Binding("pageup", "page(-1)", "página arriba", show=False),
        Binding("pagedown", "page(1)", "página abajo", show=False),
        Binding("home,g", "edge(-1)", "primero", show=False),
        Binding("end,G", "edge(1)", "último", show=False),
        Binding("s", "spoilers", "spoilers", show=False),
        Binding("enter", "details", "detalles", show=False),
        Binding("r", "jump_reply", "ir a respuesta", show=False),
    ]

    class _ListMessage(Message):
        def __init__(self, source: "MessageList") -> None:
            super().__init__()
            self.source = source

        @property
        def control(self) -> "MessageList":
            return self.source

    class NeedOlder(_ListMessage):
        def __init__(self, source: "MessageList", before_id: int) -> None:
            super().__init__(source)
            self.before_id = before_id

    class OpenDetails(_ListMessage):
        def __init__(self, source: "MessageList", message: dict[str, Any]) -> None:
            super().__init__(source)
            self.message = message

    class JumpTo(_ListMessage):
        def __init__(self, source: "MessageList", channel_id: str, message_id: str) -> None:
            super().__init__(source)
            self.channel_id = channel_id
            self.message_id = message_id

    class ReachedBottom(_ListMessage):
        def __init__(self, source: "MessageList", message_id: int) -> None:
            super().__init__(source)
            self.message_id = message_id

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.items: list[MessageItem] = []
        self.index = -1
        self.has_more = False
        self.loading_older = False
        self.channel_id: str | None = None
        self.highlight: list[str] = []
        self.me_id: str | None = None
        self.unread_below = 0
        self.always_header = False

    # -- contenido ------------------------------------------------------------------

    def _build(
        self, messages: list[dict[str, Any]], previous: dict[str, Any] | None, last_read: int | None
    ) -> list[Widget]:
        widgets: list[Widget] = []
        new_marked = False
        for message in messages:
            moment = R.parse_time(message.get("created_at"))
            before = R.parse_time(previous.get("created_at")) if previous else None
            if moment and (before is None or before.date() != moment.date()):
                widgets.append(Separator(R.day_label(moment)))
            fresh = False
            if last_read and not new_marked and int(message["id"]) > last_read:
                widgets.append(Separator("nuevos", R.RED, "right"))
                new_marked = True
                fresh = True
            header = self.always_header or fresh or _needs_header(previous, message)
            item = MessageItem(message, header, self)
            widgets.append(item)
            previous = message
        return widgets

    async def set_messages(
        self,
        channel_id: str,
        messages: list[dict[str, Any]],
        *,
        has_more: bool,
        last_read: int | None,
        select_id: int | None = None,
        edge_hint: bool = True,
    ) -> None:
        self.channel_id = channel_id
        self.has_more = has_more
        self.unread_below = 0
        await self.remove_children()
        if has_more and edge_hint:
            await self.mount(Static(Text("  ↑ sube para cargar mensajes anteriores", style=R.FAINT), id="older-hint"))
        elif messages and edge_hint:
            await self.mount(Static(Text("  Este es el principio del canal.", style=R.FAINT), id="older-hint"))
        widgets = self._build(messages, None, last_read if select_id is None else None)
        if widgets:
            await self.mount_all(widgets)
        self.items = [w for w in widgets if isinstance(w, MessageItem)]
        self.index = -1
        if not self.items:
            await self.mount(Static(Text("\n  Aquí no hay mensajes todavía.", style=R.FAINT)))
            return
        target = len(self.items) - 1
        if select_id is not None:
            target = next((i for i, item in enumerate(self.items) if item.message_id == select_id), target)
        self._select(target, animate=False)
        if select_id is not None:
            self.flash(self.items[target])
        else:
            self.call_after_refresh(self.scroll_end, animate=False)

    async def prepend(self, messages: list[dict[str, Any]], has_more: bool) -> None:
        self.has_more = has_more
        self.loading_older = False
        hint = self.query("#older-hint")
        if hint:
            await hint.remove()
        if not messages:
            await self.mount(Static(Text("  Este es el principio del canal.", style=R.FAINT), id="older-hint"), before=0)
            return
        anchor = self.items[0] if self.items else None
        widgets = self._build(messages, None, None)
        if anchor is not None and not _needs_header(messages[-1], anchor.message):
            anchor.header = False
            anchor.set_class(False, "-header")
        # El separador de día del primer mensaje antiguo ya estaba si coincide la fecha.
        first_children = list(self.children)
        if first_children and isinstance(first_children[0], Separator) and anchor is not None:
            last_old = R.parse_time(messages[-1].get("created_at"))
            first_new = R.parse_time(anchor.message.get("created_at"))
            if last_old and first_new and last_old.date() == first_new.date():
                await first_children[0].remove()
        await self.mount_all(widgets, before=0)
        if has_more:
            await self.mount(Static(Text("  ↑ sube para cargar mensajes anteriores", style=R.FAINT), id="older-hint"), before=0)
        else:
            await self.mount(Static(Text("  Este es el principio del canal.", style=R.FAINT), id="older-hint"), before=0)
        new_items = [w for w in widgets if isinstance(w, MessageItem)]
        self.items = new_items + self.items
        self.index += len(new_items)
        if anchor is not None:
            self.call_after_refresh(self.scroll_to_widget, anchor, animate=False, top=True)

    async def append(self, message: dict[str, Any]) -> bool:
        """Añade un mensaje en directo. Devuelve True si se ve (estabas abajo del todo)."""
        if any(item.message["id"] == message["id"] for item in self.items[-20:]):
            return True
        at_bottom = self.is_vertical_scroll_end or self.max_scroll_y - self.scroll_y < 3
        previous = self.items[-1].message if self.items else None
        widgets = self._build([message], previous, None)
        await self.mount_all(widgets)
        item = widgets[-1]
        assert isinstance(item, MessageItem)
        self.items.append(item)
        if at_bottom:
            if self.index == len(self.items) - 2:
                self._select(len(self.items) - 1, animate=True)
            self.call_after_refresh(self.scroll_end, animate=True, duration=0.2)
            return True
        self.unread_below += 1
        return False

    def update_message(self, message: dict[str, Any]) -> None:
        for item in self.items:
            if item.message["id"] == message["id"]:
                item.replace(message)

    async def delete_message(self, message_id: str) -> None:
        for position, item in enumerate(self.items):
            if item.message["id"] == message_id:
                deleted = dict(item.message)
                deleted["content"] = "~~mensaje borrado~~"
                deleted["embeds"], deleted["attachments"], deleted["reactions"] = [], [], []
                item.replace(deleted)
                item.styles.opacity = 0.55
                return

    def react(self, message_id: str, emoji: str, delta: int) -> None:
        for item in self.items:
            if item.message["id"] != message_id:
                continue
            reactions = [dict(r) for r in item.message.get("reactions") or []]
            for reaction in reactions:
                if reaction.get("emoji") == emoji:
                    reaction["count"] = max(0, int(reaction.get("count", 0)) + delta)
                    break
            else:
                if delta > 0:
                    reactions.append({"emoji": emoji, "count": delta})
            item.replace({**item.message, "reactions": [r for r in reactions if r.get("count")]})

    # -- selección ------------------------------------------------------------------

    @property
    def current(self) -> MessageItem | None:
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    def _select(self, index: int, animate: bool = True) -> None:
        if not self.items:
            return
        index = max(0, min(index, len(self.items) - 1))
        if self.current is not None:
            self.current.selected = False
        self.index = index
        item = self.items[index]
        item.selected = True
        if index == 0 and not self.has_more:
            self.call_after_refresh(self.scroll_home, animate=animate, duration=0.15)
        else:
            self.call_after_refresh(self.scroll_to_widget, item, animate=animate, duration=0.15)
        if index == len(self.items) - 1:
            self.unread_below = 0
            self.post_message(self.ReachedBottom(self, item.message_id))
        if index == 0 and self.has_more and not self.loading_older:
            self.loading_older = True
            self.post_message(self.NeedOlder(self, item.message_id))

    def select_item(self, item: MessageItem) -> None:
        if item in self.items:
            self.focus()
            self._select(self.items.index(item))

    def flash(self, item: MessageItem) -> None:
        item.add_class("-flash")
        self.set_timer(1.6, lambda: item.remove_class("-flash"))
        self.call_after_refresh(self.scroll_to_center, item, animate=False)

    def action_move(self, delta: int) -> None:
        if self.index == 0 and delta < 0 and self.has_more and not self.loading_older:
            self.loading_older = True
            self.post_message(self.NeedOlder(self, self.items[0].message_id))
            return
        self._select(self.index + delta)

    def action_page(self, direction: int) -> None:
        step = max(1, self.size.height // 4)
        self._select(self.index + direction * step)

    def action_edge(self, direction: int) -> None:
        self._select(0 if direction < 0 else len(self.items) - 1)

    def action_spoilers(self) -> None:
        if self.current is not None:
            self.current.reveal = not self.current.reveal
            self.current.refresh(layout=True)

    def action_details(self) -> None:
        if self.current is not None:
            self.post_message(self.OpenDetails(self, self.current.message))

    def action_jump_reply(self) -> None:
        if self.current is None:
            return
        reference = self.current.message.get("reference")
        if not reference or not reference.get("message_id"):
            self.app.bell()
            return
        target = int(reference["message_id"])
        for index, item in enumerate(self.items):
            if item.message_id == target:
                self._select(index)
                self.flash(item)
                return
        self.post_message(self.JumpTo(self, reference.get("channel_id") or self.channel_id or "", reference["message_id"]))

    def on_mouse_scroll_down(self) -> None:
        if self.is_vertical_scroll_end:
            self.unread_below = 0

    def on_mouse_scroll_up(self) -> None:
        if self.scroll_y <= 1 and self.has_more and not self.loading_older and self.items:
            self.loading_older = True
            self.post_message(self.NeedOlder(self, self.items[0].message_id))


# -- voz ------------------------------------------------------------------------------------


def voice_status(channel: dict[str, Any]) -> Text:
    """Estado corto para la lista de canales: `● 4` o `hace 2 h`."""
    members = channel.get("members") or []
    if members:
        return Text(f"● {len(members)}", style=R.GREEN)
    voice = channel.get("voice") or {}
    last = voice.get("last") or channel.get("last")
    if last and last.get("end"):
        return Text(R.ago(R.parse_time(last["end"])), style=R.FAINT)
    return Text("sin datos", style=R.FAINT)


def _user(name: str, color: str | None) -> Text:
    return Text(name or "?", style=Style(color=color or "#dbe3ea"))


def voice_list_entry(channel: dict[str, Any]) -> Text:
    members = channel.get("members") or []
    text = Text()
    if members:
        text.append("● ", style=R.GREEN)
        text.append(channel["name"], style=Style(bold=True, color=R.BRIGHT))
        since = R.parse_time(channel.get("live_since"))
        text.append(f"\n  {len(members)} dentro" + (f" · desde hace {R.duration((R.now() - since).total_seconds())}" if since else ""), style=R.DIM)
        names = Text("\n  ")
        for index, member in enumerate(members[:6]):
            if index:
                names.append(", ", style=R.FAINT)
            names.append_text(_user(member.get("name"), member.get("color")))
        if len(members) > 6:
            names.append(f" +{len(members) - 6}", style=R.FAINT)
        text.append_text(names)
        return text
    last = channel.get("last")
    text.append("○ ", style=R.FAINT)
    text.append(channel["name"], style=Style(bold=True, color=R.TEXT))
    if last and last.get("end"):
        start, end = R.parse_time(last.get("start")), R.parse_time(last.get("end"))
        text.append(f"  {R.ago(end)}", style=R.DIM)
        span = f"{R.short_time(start)} → {end:%H:%M}" if start and end else R.short_time(end)
        lasted = f" · {R.duration((end - start).total_seconds())}" if start and end else ""
        text.append(f"\n  última: {span}{lasted}", style=R.DIM)
        if last.get("last_out"):
            text.append("\n  último en salir: ", style=R.FAINT)
            text.append(last["last_out"], style=R.TEXT)
    else:
        text.append("\n  sin conexiones registradas", style=R.FAINT)
    return text


def _card(label: str, value: str) -> Table:
    table = Table.grid()
    table.add_column()
    table.add_row(Text(label, style=R.DIM))
    table.add_row(Text(value, style=Style(color=R.BRIGHT, bold=True)))
    return table


def voice_detail(channel: dict[str, Any]) -> RenderableType:
    members = channel.get("members") or []
    last = channel.get("last") or {}
    parts: list[RenderableType] = []

    title = Text("∿ ", style=R.ACCENT)
    title.append(channel.get("name") or "?", style=Style(bold=True, color=R.BRIGHT))
    meta = []
    if channel.get("user_limit"):
        meta.append(f"límite {channel['user_limit']}")
    if channel.get("bitrate"):
        meta.append(f"{int(channel['bitrate']) // 1000} kbps")
    if channel.get("category"):
        meta.append(f"categoría {channel['category']}")
    if meta:
        title.append("  " + " · ".join(meta), style=R.DIM)
    parts.append(title)
    parts.append(Text(""))

    cards = Table.grid(padding=(0, 4))
    for _ in range(4):
        cards.add_column()
    if members:
        since = R.parse_time(channel.get("live_since"))
        first = _card("en directo", f"{len(members)} dentro")
        second = _card("desde", R.short_time(since) if since else "?")
        third = _card("lleva", R.duration((R.now() - since).total_seconds()) if since else "?")
    else:
        start, end = R.parse_time(last.get("start")), R.parse_time(last.get("end"))
        first = _card("última conexión", R.short_time(start or end) if (start or end) else "nunca")
        second = _card("duró", R.duration((end - start).total_seconds()) if start and end else "?")
        third = _card("pico", f"{last['peak']} personas" if last.get("peak") else "?")
    fourth = _card("7 días", R.duration(channel.get("seconds_7d")) if channel.get("tracked") else "sin datos")
    cards.add_row(first, second, third, fourth)
    parts.append(cards)
    parts.append(Text(""))

    if members:
        parts.append(Text("dentro ahora", style=R.DIM))
        for member in members:
            row = Text("  ")
            row.append_text(_user(member.get("name"), member.get("color")))
            flags = []
            if member.get("streaming"):
                flags.append("en directo")
            if member.get("video"):
                flags.append("cámara")
            if member.get("deafened"):
                flags.append("ensordecido")
            elif member.get("muted"):
                flags.append("muteado")
            since = R.parse_time(member.get("since"))
            if since:
                flags.append(R.duration((R.now() - since).total_seconds()))
            if flags:
                row.append("  " + " · ".join(flags), style=R.FAINT)
            parts.append(row)
        parts.append(Text(""))

    occupancy = channel.get("occupancy_24h") or []
    if occupancy:
        parts.append(Text("ocupación · últimas 24 h", style=R.DIM))
        line = Text()
        for value in occupancy:
            line.append(R.SPARK[min(7, int(value * 7.999))] * 2, style=R.ACCENT if value > 0 else R.LINE)
        parts.append(line)
        start = R.now() - timedelta(hours=23)
        axis = "".join(f"{(start + timedelta(hours=h)):%H}h".ljust(12) for h in range(0, 24, 6))
        parts.append(Text(axis.rstrip() + "   ahora", style=R.FAINT))
        parts.append(Text(""))

    sessions = channel.get("sessions") or []
    if sessions:
        parts.append(Text("sesiones recientes", style=R.DIM))
        table = Table(box=None, padding=(0, 3, 0, 0), show_edge=False, header_style=Style(color=R.FAINT))
        for name in ("usuario", "entró", "salió", "duración"):
            table.add_column(name)
        for session in sessions[:15]:
            joined, left = R.parse_time(session.get("joined")), R.parse_time(session.get("left"))
            lasted = R.duration((left - joined).total_seconds()) if joined and left else "?"
            table.add_row(
                Text(session.get("name") or "?", style=Style(color=R.avatar_color(session.get("user_id") or 0))),
                ("≈ " if session.get("approx") else "") + R.short_time(joined),
                R.short_time(left),
                lasted,
            )
        parts.append(table)
        parts.append(Text(""))

    periods = channel.get("periods") or []
    if periods:
        parts.append(Text("conexiones anteriores", style=R.DIM))
        for period in periods[:8]:
            start, end = R.parse_time(period.get("start")), R.parse_time(period.get("end"))
            row = Text(f"  {R.short_time(start)} → {R.short_time(end)}", style=R.TEXT)
            if start and end:
                row.append(f"  {R.duration((end - start).total_seconds())}", style=R.DIM)
            if period.get("peak"):
                row.append(f" · pico {period['peak']}", style=R.FAINT)
            users = period.get("users") or []
            if users:
                row.append(" · " + ", ".join(users[:5]) + (" …" if len(users) > 5 else ""), style=R.FAINT)
            parts.append(row)
    if not channel.get("tracked") and not members:
        parts.append(
            Text(
                "Noah apunta las sesiones de cada canal desde que se instaló la shell; "
                "lo de antes sale de la última salida registrada por persona.",
                style=R.FAINT,
            )
        )
    parts.append(Text("\nno puedes unirte a voz desde la shell", style=R.FAINT))
    return Group(*parts)
