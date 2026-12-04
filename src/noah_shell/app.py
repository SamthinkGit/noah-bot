"""Noah Shell: un Discord minimalista de solo lectura en la terminal.

    uv run noah-shell https://xxxx.trycloudflare.com --token XXXXX

El acceso (URL y token) llega por DM al hacer `.noah shell init` en Discord.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import re
import sys
import time
import webbrowser
from collections import defaultdict
from typing import Any

from rich.console import Group
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widget import Widget
from textual.widgets import ContentSwitcher, Input, OptionList, Static
from textual.widgets.option_list import Option

from noah_shell import render as R
from noah_shell import search as S
from noah_shell.rpc import AuthError, Disconnected, RpcError, ShellClient
from noah_shell.state import LocalState
from noah_shell.widgets import MessageList, Spinner, voice_detail, voice_list_entry, voice_status

URL_IN_TEXT = re.compile(r"https?://[^\s<>()]+[^\s<>().,;:!?'\"]")

CSS = """
Screen { background: #0d1016; color: #c9d1d9; }
.pane { border: round #2b3240; border-title-color: #39c5bb; border-title-style: bold; padding: 0 1; background: #0d1016; }
.pane:focus, .pane:focus-within { border: round #39c5bb; }
OptionList { background: #0d1016; border: none; padding: 0; scrollbar-size-vertical: 1; scrollbar-color: #39c5bb; scrollbar-background: #161b24; }
OptionList:focus { border: none; }
OptionList > .option-list--option-highlighted { background: #1d2633; color: #ffffff; text-style: none; }
OptionList:focus > .option-list--option-highlighted { background: #1d2a3a; }
OptionList > .option-list--option-disabled { color: #8b949e; }
OptionList > .option-list--option-hover { background: #161d28; }
#status { dock: bottom; height: 1; background: #161a22; color: #8b949e; padding: 0 1; }

/* conexión */
#connect { padding: 1 3; height: 1fr; }
#cmdline { color: #8b949e; height: 1; }
#welcome { border: round #39c5bb; width: 64; height: auto; padding: 0 2; margin: 1 0; }
#steps { height: auto; }
#cards-title { margin-top: 1; height: 1; }
#cards { grid-size: 3; grid-gutter: 1 2; height: auto; margin-top: 1; }
.card { border: round #2b3240; padding: 0 1; height: auto; }
.card:focus { border: round #39c5bb; background: #121822; }

/* principal */
#body { height: 1fr; padding: 1 1 0 1; }
#left { width: 32; }
#servers { height: auto; max-height: 50%; }
#info { height: 1fr; margin-top: 1; }
#channels { width: 32; margin-left: 1; }
#right { width: 1fr; margin-left: 1; padding: 0 0 0 1; }
#loading { height: auto; }
#switcher { height: 1fr; }
#voicepane { height: 1fr; scrollbar-size-vertical: 1; }
#typing { height: 1; color: #8b949e; }
#hints { height: 2; border-top: solid #2b3240; color: #8b949e; }
#newbelow { dock: bottom; height: 1; width: auto; background: #39c5bb; color: #000000; display: none; offset: 1 0; }

/* búsqueda */
#q { border: round #39c5bb; background: #0d1016; margin: 1 2 0 2; height: 3; }
#q:focus { border: round #39c5bb; }
#searchbody { height: 1fr; padding: 1 2 0 2; }
#sleft { width: 40; }
#filters { height: auto; }
#suggest { height: 1fr; margin-top: 1; }
#sright { width: 1fr; margin-left: 2; }
#summary { height: 1; }
#results { height: 1fr; }
#shints { height: 2; border-top: solid #2b3240; color: #8b949e; }

/* voz */
#voicebody { height: 1fr; padding: 1 2 0 2; }
#vlist { width: 48; }
#vdetail { width: 1fr; margin-left: 2; }

/* diálogos */
ModalScreen { align: center middle; background: rgba(0,0,0,0.55); }
.dialog { width: 90; max-width: 95%; height: auto; max-height: 90%; border: round #39c5bb; background: #0d1016; padding: 1 2; }
.dialog OptionList { height: auto; max-height: 12; margin-top: 1; }
"""


def _owner_text(guild: dict[str, Any]) -> Text:
    return Text(guild.get("owner") or "?", style=R.TEXT)


def guild_prompt(guild: dict[str, Any]) -> Text:
    text = Text(guild.get("name") or "?", style=Style(bold=True, color=R.BRIGHT))
    members = R.number(guild.get("member_count"))
    online = guild.get("online")
    text.append(f"\n  {members} miembros", style=R.DIM)
    if online is not None:
        text.append(f" · {online} ", style=R.DIM)
        text.append("●", style=R.GREEN)
    return text


def guild_info(guild: dict[str, Any], width: int = 26) -> Text:
    rows = [
        ("dueño", guild.get("owner") or "?"),
        ("creado", R.date_label(R.parse_time(guild.get("created_at")))),
        ("miembros", f"{R.number(guild.get('member_count'))} ({guild.get('bots', 0)} bots)"),
        ("canales", f"{guild.get('text_channels', 0)} texto · {guild.get('voice_channels', 0)} voz"),
        ("roles", str(guild.get("roles", 0))),
        ("boosts", f"nivel {guild.get('boost_level', 0)} · {guild.get('boosts') or 0}"),
        ("en voz", str(guild.get("in_voice", 0))),
    ]
    text = Text()
    for label, value in rows:
        text.append(f"{label:<9}", style=R.DIM)
        text.append(f"{value}\n", style=R.TEXT)
    members, online = guild.get("member_count") or 0, guild.get("online")
    if online is not None and members:
        text.append("\nen línea\n", style=R.DIM)
        text.append_text(R.bar(online / members, width - 6))
        text.append(f" {online * 100 // members}%\n", style=R.TEXT)
    hourly = guild.get("messages_24h") or []
    if hourly:
        text.append(f"\nmensajes 24h · {sum(hourly)}\n", style=R.DIM)
        text.append(R.sparkline(hourly, 0), style=R.ACCENT)
        text.append("\n")
    daily = guild.get("messages_7d") or []
    if daily and any(daily):
        text.append(f"\nmensajes 7 d · {sum(daily)}\n", style=R.DIM)
        text.append(R.sparkline(daily, 0), style=R.ACCENT)
    return text


# -- barra de estado ----------------------------------------------------------------------


class StatusBar(Static):
    def __init__(self, hints: str = "", **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self.hints = hints

    def on_mount(self) -> None:
        self.refresh_status()
        self.set_interval(1.0, self.refresh_status)

    def refresh_status(self) -> None:
        app: NoahShell = self.app  # type: ignore[assignment]
        left = Text()
        if app.connection == "conectado":
            left.append("● ", style=R.GREEN)
            left.append("conectado", style=R.DIM)
            if app.ping_ms is not None:
                left.append(f" · ping {app.ping_ms} ms", style=R.DIM)
        elif app.connection == "reconectando":
            frame = R.SPINNER[int(time.monotonic() * 10) % len(R.SPINNER)]
            left.append(f"{frame} reconectando…", style=R.YELLOW)
        else:
            left.append("○ " + app.connection, style=R.RED)
        left.append(" · solo lectura", style=R.DIM)
        if app.expires_at:
            left.append(f" · caduca en {R.duration(app.expires_at - time.time())}", style=R.FAINT)
        right = Text(f"{self.hints}  {time.strftime('%H:%M')}", style=R.DIM)
        table = Table.grid(expand=True)
        table.add_column()
        table.add_column(justify="right")
        table.add_row(left, right)
        self.update(table)


# -- conexión y servidores --------------------------------------------------------------------


class GuildCard(Static, can_focus=True):
    def __init__(self, guild: dict[str, Any]) -> None:
        super().__init__(classes="card")
        self.guild = guild

    def on_mount(self) -> None:
        self.update(self._content())

    def _content(self) -> Text:
        guild = self.guild
        text = Text()
        text.append(f" {R.initial(guild['name'])}{R.initial(guild['name'].split(' ')[-1]) if ' ' in guild['name'] else ''} ", style=Style(color="#000000", bgcolor=R.ACCENT, bold=True))
        text.append(f" {guild['name']}\n", style=Style(bold=True, color=R.BRIGHT))
        text.append(f"id {guild['id']}\n\n", style=R.FAINT)
        members, online = guild.get("member_count") or 0, guild.get("online")
        text.append("miembros ", style=R.DIM)
        text.append(f"{R.number(members)} ", style=R.TEXT)
        text.append(f"({guild.get('bots', 0)} bots)\n", style=R.FAINT)
        if online is not None and members:
            text.append_text(R.bar(online / members, 22))
            text.append(f"\n● {online} en línea\n", style=R.GREEN)
        text.append(f"\ncanales  ", style=R.DIM)
        text.append(f"{guild.get('text_channels', 0)} texto · {guild.get('voice_channels', 0)} voz\n", style=R.TEXT)
        text.append("roles    ", style=R.DIM)
        text.append(f"{guild.get('roles', 0)} · boost {guild.get('boost_level', 0)}\n", style=R.TEXT)
        text.append("dueño    ", style=R.DIM)
        text.append(f"{guild.get('owner') or '?'}\n", style=R.TEXT)
        text.append("creado   ", style=R.DIM)
        text.append(f"{R.date_label(R.parse_time(guild.get('created_at')))}\n", style=R.TEXT)
        text.append("en voz   ", style=R.DIM)
        in_voice = guild.get("in_voice") or 0
        text.append(f"{in_voice} ahora\n" if in_voice else "nadie\n", style=R.GREEN if in_voice else R.FAINT)
        daily = guild.get("messages_7d") or []
        text.append("\nactividad 7 d  ", style=R.DIM)
        text.append(R.sparkline(daily, 0) if any(daily) else "sin datos", style=R.ACCENT if any(daily) else R.FAINT)
        return text

    def on_click(self) -> None:
        self.screen.choose(self.guild)  # type: ignore[attr-defined]

    def key_enter(self) -> None:
        self.screen.choose(self.guild)  # type: ignore[attr-defined]


class ConnectScreen(Screen):
    BINDINGS = [
        Binding("right,down,l,j", "app.focus_next", "siguiente", show=False),
        Binding("left,up,h,k", "app.focus_previous", "anterior", show=False),
        Binding("r", "retry", "reintentar", show=False),
        Binding("q,ctrl+c", "app.quit", "salir", show=False),
    ]

    def __init__(self, select_only: bool = False) -> None:
        super().__init__()
        self.select_only = select_only
        self.failed = False

    def compose(self) -> ComposeResult:
        app: NoahShell = self.app  # type: ignore[assignment]
        with Vertical(id="connect"):
            yield Static(Text(f"$ noah-shell {app.client.url.removesuffix('/ws')} --token ••••••••", style=R.DIM), id="cmdline")
            welcome = Text()
            welcome.append("✻ ", style=R.ACCENT)
            welcome.append("Bienvenido a Noah Shell\n", style=Style(bold=True, color=R.BRIGHT))
            welcome.append("  ? atajos · / buscar mensajes · q salir\n", style=R.DIM)
            welcome.append("  Discord en tu terminal, en modo solo lectura", style=R.DIM)
            yield Static(welcome, id="welcome")
            yield Vertical(id="steps")
            yield Static("", id="cards-title")
            yield Grid(id="cards")
        yield StatusBar("←→ elegir · enter entrar · q salir", id="status")

    def on_mount(self) -> None:
        self.boot()

    async def _step(self, label: str, coro: Any, done: Any) -> Any:
        steps = self.query_one("#steps")
        spinner = Spinner(label)
        await steps.mount(spinner)
        started = time.monotonic()
        try:
            result = await coro
        except Exception as error:
            await spinner.remove()
            line = Text("✗ ", style=R.RED)
            line.append(label, style=R.TEXT)
            line.append(f"  {error}", style=R.RED)
            await steps.mount(Static(line))
            raise
        await spinner.remove()
        elapsed = int((time.monotonic() - started) * 1000)
        line = Text("⏺ ", style=R.GREEN)
        line.append(label + " ", style=R.TEXT)
        line.append("·" * max(2, 34 - len(label)), style=R.LINE)
        line.append(f" {done(result) if callable(done) else done}", style=R.GREEN)
        line.append(f"  {elapsed} ms", style=R.FAINT)
        await steps.mount(Static(line))
        return result

    @work(exclusive=True, group="boot")
    async def boot(self) -> None:
        app: NoahShell = self.app  # type: ignore[assignment]
        self.failed = False
        await self.query_one("#steps").remove_children()
        try:
            if not self.select_only:
                auth = await self._step("Conectando con Noah", app.client.connect(), "listo")
                app.on_connected(auth)
                bot = (auth.get("bot") or {}).get("name") or "Noah"
                await self._step("Verificando token", asyncio.sleep(0.15), f"{bot} · solo lectura")
            guilds = await self._step(
                "Sincronizando servidores", app.client.request("guilds"), lambda g: f"{len(g)} servidores"
            )
        except AuthError as error:
            self.failed = True
            hint = Text(f"\n  {error} Pide un acceso nuevo con .noah shell init · q para salir", style=R.DIM)
            await self.query_one("#steps").mount(Static(hint))
            return
        except (Disconnected, RpcError, OSError) as error:
            self.failed = True
            _ = error
            hint = Text("\n  ¿Está abierta la shell (.noah shell init)? r reintentar · q salir", style=R.DIM)
            await self.query_one("#steps").mount(Static(hint))
            return
        app.guilds = guilds
        title = Text("─ servidores ", style=R.DIM)
        title.append("─" * 60, style=R.LINE)
        title.append(" ←→ elegir · enter entrar ─", style=R.DIM)
        self.query_one("#cards-title", Static).update(title)
        grid = self.query_one("#cards", Grid)
        await grid.remove_children()
        cards = [GuildCard(g) for g in guilds]
        await grid.mount_all(cards)
        for index, card in enumerate(cards):
            card.styles.opacity = 0.0
            card.styles.animate("opacity", 1.0, duration=0.25, delay=0.06 * index)
        if cards:
            last = app.state.data.get("last_guild")
            target = next((c for c in cards if c.guild["id"] == last), cards[0])
            target.focus()

    def action_retry(self) -> None:
        if self.failed:
            self.boot()

    def choose(self, guild: dict[str, Any]) -> None:
        app: NoahShell = self.app  # type: ignore[assignment]
        app.open_main(guild["id"])


# -- pantalla principal ------------------------------------------------------------------------


HINTS = {
    "servers": "↑↓ servidor · enter abrir · → canales",
    "channels": "↑↓ canal · enter entrar · → mensajes · ← servidores · v voz",
    "messages": "↑↓ mensaje · PgUp/PgDn · g/G inicio/fin · ← canales · enter detalles · r respuesta · s spoiler",
    "voicepane": "↑↓ desplazar · ← canales · v todos los canales de voz",
}


class MainScreen(Screen):
    BINDINGS = [
        Binding("1", "pane('servers')", "servidores", show=False),
        Binding("2", "pane('channels')", "canales", show=False),
        Binding("3", "pane('messages')", "mensajes", show=False),
        Binding("tab", "cycle(1)", "panel", show=False, priority=True),
        Binding("shift+tab", "cycle(-1)", "panel", show=False, priority=True),
        Binding("right,l", "move_pane(1)", "derecha", show=False),
        Binding("left,h,escape", "move_pane(-1)", "izquierda", show=False),
        Binding("/,ctrl+f", "search", "buscar", show=False),
        Binding("v", "voice", "voz", show=False),
        Binding("question_mark", "help", "ayuda", show=False),
        Binding("ctrl+r", "reload", "recargar", show=False),
        Binding("q", "app.quit", "salir", show=False),
    ]
    PANES = ["servers", "channels", "messages"]

    def __init__(self, guild_id: str) -> None:
        super().__init__()
        self.guild_id = guild_id
        self.guild: dict[str, Any] = {}
        self.categories: list[dict[str, Any]] = []
        self.channels: dict[str, dict[str, Any]] = {}
        self.channel_id: str | None = None
        self.voice_cache: dict[str, dict[str, Any]] = {}
        self.voice_loaded = 0.0
        self._highlight_timer: Any = None
        self._guild_timer: Any = None
        self._booting = True

    def compose(self) -> ComposeResult:
        with Horizontal(id="body"):
            with Vertical(id="left"):
                yield OptionList(id="servers", classes="pane")
                yield Static(id="info", classes="pane")
            yield OptionList(id="channels", classes="pane")
            with Vertical(id="right", classes="pane"):
                yield Vertical(id="loading")
                with ContentSwitcher(initial="messages", id="switcher"):
                    yield MessageList(id="messages")
                    with VerticalScroll(id="voicepane", can_focus=True):
                        yield Static(id="voicebody")
                yield Static("", id="newbelow")
                yield Static("", id="typing")
                yield Static("", id="hints")
        yield StatusBar("tab panel · / buscar · v voz · ? ayuda · q salir", id="status")

    def on_mount(self) -> None:
        self.query_one("#servers").border_title = "¹ servidores"
        self.query_one("#info").border_title = "info"
        self.query_one("#channels").border_title = "² canales"
        self.query_one("#right").border_title = "³ mensajes"
        self.fill_servers()
        self.set_interval(0.25, self.update_typing)
        self.load_guild(self.guild_id, restore=True)
        self.on_resize()

    def on_resize(self, event: Any = None) -> None:
        _ = event
        width = self.size.width
        self.query_one("#left").display = width >= 118
        self.query_one("#channels").display = width >= 70

    @property
    def nahapp(self) -> "NoahShell":
        return self.app  # type: ignore[return-value]

    # -- servidores ---------------------------------------------------------------

    def fill_servers(self) -> None:
        servers = self.query_one("#servers", OptionList)
        highlighted = self.guild_id
        servers.clear_options()
        servers.add_options([Option(guild_prompt(g), id=g["id"]) for g in self.nahapp.guilds])
        with_index = servers.get_option_index(highlighted) if highlighted else 0
        servers.highlighted = with_index

    @on(OptionList.OptionHighlighted, "#servers")
    def _server_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self._guild_timer is not None:
            self._guild_timer.stop()
            self._guild_timer = None
        if self._booting or event.option_id == self.guild_id:
            return
        guild_id = event.option_id
        self._guild_timer = self.set_timer(0.35, lambda: self.load_guild(guild_id or self.guild_id))

    @on(OptionList.OptionSelected, "#servers")
    def _server_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_id and event.option_id != self.guild_id:
            self.load_guild(event.option_id)
        self.action_pane("channels")

    @work(exclusive=True, group="guild")
    async def load_guild(self, guild_id: str, restore: bool = False) -> None:
        app = self.nahapp
        self.guild_id = guild_id
        try:
            guild, categories = await asyncio.gather(
                app.client.request("guild", guild_id=guild_id),
                app.client.request("channels", guild_id=guild_id),
            )
        except (RpcError, Disconnected) as error:
            self.notify(f"No se pudo abrir el servidor: {error}", severity="error")
            return
        self.guild = guild
        self.categories = categories
        self.voice_cache = {}
        info = self.query_one("#info", Static)
        info.border_title = guild.get("name") or "info"
        info.update(guild_info(guild, max(20, info.size.width - 2)))
        self.fill_channels()
        app.state.remember(guild_id)
        app.state.save()
        last = app.state.last_channel(guild_id)
        first_text = next((c["id"] for c in self.channels.values() if c["kind"] in ("text", "news")), None)
        target = last if last in self.channels else first_text
        self._booting = False
        if target:
            channels = self.query_one("#channels", OptionList)
            with_index = channels.get_option_index(target)
            channels.highlighted = with_index
            await self._open(target, focus=False)
        if restore:
            self.action_pane("channels")

    # -- canales ------------------------------------------------------------------

    def channel_prompt(self, channel: dict[str, Any], indent: str = "") -> Text:
        app = self.nahapp
        kind = channel["kind"]
        icon = {"text": "#", "news": "»", "voice": "∿", "stage": "◎", "forum": "▤", "thread": "└"}.get(kind, "·")
        unread = app.unread.get(channel["id"], 0)
        last_read = app.state.last_read(channel["id"])
        has_new = bool(
            channel.get("last_message_id") and last_read and int(channel["last_message_id"]) > last_read
        )
        name_style = Style(color=R.BRIGHT if (unread or has_new) else R.TEXT)
        if kind in ("voice", "stage") and not channel.get("members"):
            name_style = Style(color=R.DIM)
        text = Text(f"{indent}{icon} ", style=R.FAINT if kind != "thread" else R.LINE)
        text.append(channel["name"], style=name_style)
        if kind in ("voice", "stage"):
            text.append("  ")
            text.append_text(voice_status(channel))
        elif unread:
            text.append("  ")
            text.append(f" {unread if unread < 100 else '99+'} ", style=Style(color="#ffffff", bgcolor="#da3633", bold=True))
        elif has_new:
            text.append("  •", style=R.DIM)
        return text

    def fill_channels(self) -> None:
        options: list[Option] = []
        self.channels = {}
        for category in self.categories:
            if category.get("name"):
                options.append(Option(Text(f"▾ {category['name'].upper()}", style=Style(color=R.DIM, bold=True)), id=f"cat:{category['id']}", disabled=True))
            for channel in category.get("channels", []):
                self.channels[channel["id"]] = channel
                options.append(Option(self.channel_prompt(channel, "  "), id=channel["id"]))
                for thread in channel.get("threads") or []:
                    self.channels[thread["id"]] = thread
                    options.append(Option(self.channel_prompt(thread, "    "), id=thread["id"]))
        channels = self.query_one("#channels", OptionList)
        channels.clear_options()
        channels.add_options(options)

    def refresh_channel(self, channel_id: str) -> None:
        channel = self.channels.get(channel_id)
        if channel is None:
            return
        indent = "    " if channel["kind"] == "thread" else "  "
        try:
            self.query_one("#channels", OptionList).replace_option_prompt(channel_id, self.channel_prompt(channel, indent))
        except Exception:  # noqa: BLE001
            pass

    @on(OptionList.OptionHighlighted, "#channels")
    def _channel_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self._highlight_timer is not None:
            self._highlight_timer.stop()
            self._highlight_timer = None
        if self._booting or not event.option_id or event.option_id == self.channel_id:
            return
        channel_id = event.option_id
        self._highlight_timer = self.set_timer(0.3, lambda: self.open_channel(channel_id, focus=False))

    @on(OptionList.OptionSelected, "#channels")
    def _channel_selected(self, event: OptionList.OptionSelected) -> None:
        if not event.option_id:
            return
        if self._highlight_timer is not None:
            self._highlight_timer.stop()
        channel = self.channels.get(event.option_id) or {}
        if event.option_id == self.channel_id:
            self.action_pane("messages")
            return
        self.open_channel(event.option_id, focus=channel.get("kind") not in ("forum",))

    @work(exclusive=True, group="channel")
    async def open_channel(self, channel_id: str, focus: bool = True, around: str | None = None) -> None:
        await self._open(channel_id, focus=focus, around=around)

    async def _open(self, channel_id: str, focus: bool = True, around: str | None = None) -> None:
        app = self.nahapp
        channel = self.channels.get(channel_id)
        if channel is None:
            return
        self.channel_id = channel_id
        right = self.query_one("#right")
        switcher = self.query_one("#switcher", ContentSwitcher)
        kind = channel["kind"]
        if kind in ("voice", "stage"):
            right.border_title = f"³ ∿ {channel['name']}"
            switcher.current = "voicepane"
            await self.show_voice(channel_id)
            if focus:
                self.query_one("#voicepane").focus()
            return
        if kind == "forum":
            right.border_title = f"³ ▤ {channel['name']}"
            switcher.current = "voicepane"
            threads = channel.get("threads") or []
            body = Text("Los foros se leen por publicaciones: elige una en la lista de canales.\n\n", style=R.DIM)
            for thread in threads:
                body.append(f"  └ {thread['name']}\n", style=R.TEXT)
            if not threads:
                body.append("  (no hay publicaciones activas)", style=R.FAINT)
            self.query_one("#voicebody", Static).update(body)
            return

        title = Text(f"³ {'#' if kind != 'thread' else '└'} {channel['name']}", style=Style(bold=True, color=R.ACCENT))
        if channel.get("topic"):
            topic = channel["topic"].replace("\n", " ")
            title.append(f" — {topic[:80]}{'…' if len(topic) > 80 else ''}", style=Style(color=R.DIM, bold=False))
        right.border_title = title
        switcher.current = "messages"
        loading = self.query_one("#loading")
        await loading.remove_children()
        await loading.mount(Spinner(f"Leyendo #{channel['name']}", "esc para cancelar"))
        messages_view = self.query_one("#messages", MessageList)
        messages_view.me_id = None
        try:
            params: dict[str, Any] = {"channel_id": channel_id, "limit": 50}
            if around:
                params["around"] = around
            data = await app.client.request("history", **params)
        except (RpcError, Disconnected) as error:
            await loading.remove_children()
            self.notify(f"No se pudo leer #{channel['name']}: {error}", severity="error")
            return
        await loading.remove_children()
        if self.channel_id != channel_id:
            return
        last_read = app.state.last_read(channel_id)
        await messages_view.set_messages(
            channel_id,
            data["messages"],
            has_more=data["has_more"] if not around else True,
            last_read=last_read,
            select_id=int(around) if around else None,
        )
        app.unread.pop(channel_id, None)
        if data["messages"] and not around:
            app.state.mark_read(channel_id, data["messages"][-1]["id"])
            channel["last_message_id"] = data["messages"][-1]["id"]
        app.state.remember(self.guild_id, channel_id)
        app.state.save()
        self.refresh_channel(channel_id)
        self._update_newbelow()
        if focus:
            messages_view.focus()

    @on(MessageList.NeedOlder)
    async def _need_older(self, event: MessageList.NeedOlder) -> None:
        messages_view = self.query_one("#messages", MessageList)
        channel_id = messages_view.channel_id
        if channel_id is None:
            return
        loading = self.query_one("#loading")
        await loading.mount(Spinner("Cargando mensajes anteriores"))
        try:
            data = await self.nahapp.client.request("history", channel_id=channel_id, before=str(event.before_id), limit=50)
        except (RpcError, Disconnected) as error:
            messages_view.loading_older = False
            await loading.remove_children()
            self.notify(str(error), severity="error")
            return
        await loading.remove_children()
        if messages_view.channel_id == channel_id:
            await messages_view.prepend(data["messages"], data["has_more"])

    @on(MessageList.ReachedBottom)
    def _reached_bottom(self, event: MessageList.ReachedBottom) -> None:
        if self.channel_id:
            self.nahapp.state.mark_read(self.channel_id, event.message_id)
        self._update_newbelow()

    @on(MessageList.OpenDetails)
    def _details(self, event: MessageList.OpenDetails) -> None:
        self.app.push_screen(DetailScreen(event.message, self.guild_id))

    @on(MessageList.JumpTo)
    def _jump(self, event: MessageList.JumpTo) -> None:
        self.jump(event.channel_id, event.message_id)

    def jump(self, channel_id: str, message_id: str) -> None:
        if channel_id not in self.channels:
            self.notify("Ese canal no está en este servidor.", severity="warning")
            return
        channels = self.query_one("#channels", OptionList)
        with_index = channels.get_option_index(channel_id)
        self._booting = True
        channels.highlighted = with_index
        self._booting = False
        self.channel_id = None
        self.open_channel(channel_id, focus=True, around=message_id)

    def _update_newbelow(self) -> None:
        count = self.query_one("#messages", MessageList).unread_below
        badge = self.query_one("#newbelow", Static)
        badge.display = count > 0
        if count:
            badge.update(f" ↓ {count} nuevo{'s' if count != 1 else ''} · End para bajar ")

    # -- voz ----------------------------------------------------------------------

    async def fetch_voice(self, force: bool = False) -> dict[str, dict[str, Any]]:
        if force or not self.voice_cache or time.time() - self.voice_loaded > 20:
            data = await self.nahapp.client.request("voice", guild_id=self.guild_id)
            self.voice_cache = {c["id"]: c for c in data}
            self.voice_loaded = time.time()
        return self.voice_cache

    async def show_voice(self, channel_id: str, force: bool = False) -> None:
        body = self.query_one("#voicebody", Static)
        try:
            cache = await self.fetch_voice(force)
        except (RpcError, Disconnected) as error:
            body.update(Text(f"No se pudo leer la voz: {error}", style=R.RED))
            return
        channel = cache.get(channel_id)
        if channel is not None:
            body.update(voice_detail(channel))

    # -- en directo ---------------------------------------------------------------

    async def live_message(self, message: dict[str, Any]) -> None:
        channel_id = message["channel_id"]
        channel = self.channels.get(channel_id)
        if channel is not None:
            channel["last_message_id"] = message["id"]
        app = self.nahapp
        typing = app.typing.get(channel_id)
        if typing:
            typing.pop((message.get("author") or {}).get("name"), None)
        if channel_id == self.channel_id:
            seen = await self.query_one("#messages", MessageList).append(message)
            if seen:
                app.state.mark_read(channel_id, message["id"])
            self._update_newbelow()
        elif channel is not None:
            app.unread[channel_id] = app.unread.get(channel_id, 0) + 1
        self.refresh_channel(channel_id)

    def live_update(self, message: dict[str, Any]) -> None:
        if message["channel_id"] == self.channel_id:
            self.query_one("#messages", MessageList).update_message(message)

    async def live_delete(self, data: dict[str, Any]) -> None:
        if data.get("channel_id") == self.channel_id:
            await self.query_one("#messages", MessageList).delete_message(data["message_id"])

    def live_reaction(self, data: dict[str, Any]) -> None:
        if data.get("channel_id") == self.channel_id:
            self.query_one("#messages", MessageList).react(data["message_id"], data["emoji"], int(data["delta"]))

    async def live_voice(self, data: dict[str, Any]) -> None:
        if data.get("guild_id") != self.guild_id:
            return
        try:
            cache = await self.fetch_voice(force=True)
        except (RpcError, Disconnected):
            return
        for channel_id, info in cache.items():
            channel = self.channels.get(channel_id)
            if channel is not None:
                channel["members"] = info.get("members") or []
                channel["voice"] = {"last": info.get("last"), "live_since": info.get("live_since")}
                self.refresh_channel(channel_id)
        current = self.channels.get(self.channel_id or "")
        if current and current["kind"] in ("voice", "stage"):
            await self.show_voice(current["id"])

    def update_typing(self) -> None:
        line = self.query_one("#typing", Static)
        names = [
            name
            for name, at in (self.nahapp.typing.get(self.channel_id or "", {}) or {}).items()
            if time.time() - at < 9
        ]
        if not names:
            line.update("")
            return
        frame = R.SPINNER[int(time.monotonic() * 10) % len(R.SPINNER)]
        who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" y {names[-1]}"
        verb = "está" if len(names) == 1 else "están"
        text = Text(f"{frame} ", style=Style(color=R.ACCENT, bold=True))
        text.append(f"{who} {verb} escribiendo…", style=R.DIM)
        line.update(text)

    async def resync(self) -> None:
        """Tras reconectar: canales al día y mensajes que llegaron mientras tanto."""
        try:
            self.categories = await self.nahapp.client.request("channels", guild_id=self.guild_id)
        except (RpcError, Disconnected):
            return
        self.fill_channels()
        messages_view = self.query_one("#messages", MessageList)
        if self.channel_id and messages_view.items and messages_view.channel_id == self.channel_id:
            after = messages_view.items[-1].message["id"]
            try:
                data = await self.nahapp.client.request("history", channel_id=self.channel_id, after=after, limit=100)
            except (RpcError, Disconnected):
                return
            for message in data["messages"]:
                await messages_view.append(message)

    # -- foco y acciones ------------------------------------------------------------

    def on_descendant_focus(self, event: Any) -> None:
        widget = event.widget
        key = widget.id or ""
        hints = HINTS.get(key, HINTS["messages"])
        self.query_one("#hints", Static).update(Text(hints, style=R.DIM))

    def _pane_widget(self, name: str) -> Widget:
        if name == "messages":
            switcher = self.query_one("#switcher", ContentSwitcher)
            return self.query_one("#voicepane") if switcher.current == "voicepane" else self.query_one("#messages")
        return self.query_one(f"#{name}")

    def _current_pane(self) -> str:
        focused = self.focused
        if focused is None:
            return "channels"
        if focused.id in ("messages", "voicepane"):
            return "messages"
        return focused.id or "channels"

    def action_pane(self, name: str) -> None:
        widget = self._pane_widget(name)
        if widget.display and widget.parent and widget.parent.display:
            widget.focus()
        elif name == "servers":
            self.query_one("#channels").focus()

    def action_cycle(self, step: int) -> None:
        visible = [p for p in self.PANES if self._pane_widget(p).display and (p != "servers" or self.query_one("#left").display)]
        current = self._current_pane()
        index = visible.index(current) if current in visible else 0
        self.action_pane(visible[(index + step) % len(visible)])

    def action_move_pane(self, step: int) -> None:
        current = self._current_pane()
        if step < 0 and current == "messages":
            self.action_pane("channels")
        elif step < 0 and current == "channels" and self.query_one("#left").display:
            self.action_pane("servers")
        elif step > 0 and current == "servers":
            self.action_pane("channels")
        elif step > 0 and current == "channels":
            channels = self.query_one("#channels", OptionList)
            option = channels.highlighted_option
            if option is not None and option.id != self.channel_id:
                self.open_channel(option.id or "", focus=True)
            else:
                self.action_pane("messages")

    def action_search(self) -> None:
        def done(result: tuple[str, str] | None) -> None:
            if result:
                self.jump(*result)

        self.app.push_screen(SearchScreen(self.guild, list(self.channels.values())), done)

    def action_voice(self) -> None:
        def done(result: str | None) -> None:
            if result and result in self.channels:
                channels = self.query_one("#channels", OptionList)
                channels.highlighted = channels.get_option_index(result)
                self.channel_id = None
                self.open_channel(result, focus=True)

        self.app.push_screen(VoiceScreen(self.guild), done)

    def action_help(self) -> None:
        self.app.push_screen(HelpScreen())

    def action_reload(self) -> None:
        if self.channel_id:
            channel_id, self.channel_id = self.channel_id, None
            self.open_channel(channel_id, focus=True)


# -- búsqueda --------------------------------------------------------------------------------


class SearchScreen(Screen):
    BINDINGS = [
        Binding("escape", "close", "cerrar", show=False),
        Binding("n", "more", "más", show=False),
        Binding("question_mark", "app.push_screen('help')", "ayuda", show=False),
    ]

    def __init__(self, guild: dict[str, Any], channels: list[dict[str, Any]]) -> None:
        super().__init__()
        self.guild = guild
        self.channels = [c for c in channels if c["kind"] in ("text", "news", "thread", "voice", "stage")]
        self.known_users: dict[str, str] = {}
        self.search_query: S.Query | None = None
        self.page_offset = 0
        self.total = 0
        self._suggest_timer: Any = None
        self._suggest_token = 0

    def compose(self) -> ComposeResult:
        yield Input(
            placeholder="texto  de:usuario  en:#canal  tiene:imagen  menciona:  antes:  después:  durante:  fijado:",
            id="q",
            select_on_focus=False,
        )
        with Horizontal(id="searchbody"):
            with Vertical(id="sleft"):
                yield Static(id="filters", classes="pane")
                yield OptionList(id="suggest", classes="pane")
            with Vertical(id="sright", classes="pane"):
                yield Static("", id="summary")
                yield MessageList(id="results")
                yield Static(Text("↑↓ resultado · enter ir al mensaje · n más · esc volver a escribir", style=R.DIM), id="shints")
        yield StatusBar("tab sugerencias · enter buscar · esc cerrar", id="status")

    def on_mount(self) -> None:
        self.query_one("#q", Input).border_title = f"/ buscar en {self.guild.get('name', '')}"
        self.query_one("#filters").border_title = "filtros"
        self.query_one("#suggest").border_title = "sugerencias"
        self.query_one("#sright").border_title = "resultados"
        results = self.query_one("#results", MessageList)
        results.always_header = True
        self.show_filters()
        self.update_suggestions()
        self.query_one("#q", Input).focus()

    def show_filters(self) -> None:
        text = Text()
        query = S.parse(self.query_one("#q", Input).value)
        rows = [
            ("de", ", ".join(query.users)),
            ("en", ", ".join("#" + c for c in query.channels)),
            ("menciona", ", ".join(query.mentions)),
            ("tiene", ", ".join(query.has)),
            ("antes de", R.date_label(query.before) if query.before else ""),
            ("después de", R.date_label(query.after) if query.after else ""),
            ("fijado", {True: "sí", False: "no"}.get(query.pinned, "")),
            ("texto", query.content),
        ]
        for label, value in rows:
            text.append(f"{label:<11}", style=R.DIM)
            text.append(f"{value or '—'}\n", style=Style(color=R.ACCENT) if value else R.LINE)
        for error in query.errors:
            text.append(f"\n{error}", style=R.RED)
        self.query_one("#filters", Static).update(text)

    @on(Input.Changed, "#q")
    def _changed(self, event: Input.Changed) -> None:
        _ = event
        self.show_filters()
        if self._suggest_timer is not None:
            self._suggest_timer.stop()
        self._suggest_timer = self.set_timer(0.18, self.update_suggestions)

    @work(exclusive=True, group="suggest")
    async def update_suggestions(self) -> None:
        value = self.query_one("#q", Input).value
        key, partial = S.current_token(value)
        suggest = self.query_one("#suggest", OptionList)
        options: list[Option] = []
        if key in ("de", "menciona"):
            suggest.border_title = "usuarios"
            try:
                data = await self.app.client.request("members", guild_id=self.guild["id"], query=partial, limit=15)  # type: ignore[attr-defined]
            except (RpcError, Disconnected):
                data = {"members": [], "total": 0}
            suggest.border_title = f"usuarios · {len(data['members'])} de {data['total']}"
            for member in data["members"]:
                self.known_users[member["username"].casefold()] = member["id"]
                self.known_users[member["name"].casefold()] = member["id"]
                prompt = Text()
                prompt.append(f" {R.initial(member['name'])} ", style=Style(color="#ffffff", bgcolor=R.avatar_color(member["id"]), bold=True))
                prompt.append(f" {member['name']}", style=Style(color=member.get("color") or R.TEXT))
                prompt.append(f"  @{member['username']}", style=R.FAINT)
                if member.get("bot"):
                    prompt.append("  bot", style=R.FAINT)
                options.append(Option(prompt, id=f"{key}:@{member['username']}"))
        elif key == "en":
            suggest.border_title = "canales"
            folded = partial.lstrip("#").casefold()
            for channel in self.channels:
                if folded in channel["name"].casefold():
                    icon = "∿" if channel["kind"] in ("voice", "stage") else "#"
                    options.append(Option(Text(f"{icon} {channel['name']}", style=R.TEXT), id=f"en:#{channel['name']}"))
                if len(options) >= 30:
                    break
        elif key == "tiene":
            suggest.border_title = "tiene"
            for label in S.HAS_LABELS:
                if label.startswith(partial.lower()):
                    options.append(Option(Text(label, style=R.TEXT), id=f"tiene:{label}"))
        elif key in ("antes", "después", "durante"):
            suggest.border_title = "fecha"
            today = R.now()
            for label, value_ in (("hoy", "hoy"), ("ayer", "ayer"), (f"{today:%Y-%m-%d}", f"{today:%Y-%m-%d}")):
                options.append(Option(Text(label, style=R.TEXT), id=f"{key}:{value_}"))
        elif key == "fijado":
            suggest.border_title = "fijado"
            options = [Option(Text("sí", style=R.TEXT), id="fijado:sí"), Option(Text("no", style=R.TEXT), id="fijado:no")]
        else:
            suggest.border_title = "filtros disponibles"
            matching = [k for k, _ in S.KEY_HELP if partial and k.startswith(partial.lower())]
            for name, help_text in S.KEY_HELP:
                if not matching or name in matching:
                    prompt = Text(f"{name:<10}", style=Style(color=R.ACCENT))
                    prompt.append(help_text, style=R.DIM)
                    options.append(Option(prompt, id=f"key:{name}"))
        suggest.clear_options()
        suggest.add_options(options)
        if options:
            suggest.highlighted = 0

    @on(OptionList.OptionSelected, "#suggest")
    def _apply(self, event: OptionList.OptionSelected) -> None:
        option_id = event.option_id or ""
        field = self.query_one("#q", Input)
        if option_id.startswith("key:"):
            new_value = S.replace_token(field.value, option_id[4:]).rstrip(" ")
        else:
            new_value = S.replace_token(field.value, option_id)
        field.value = new_value
        field.cursor_position = len(new_value)
        field.focus()

    def on_key(self, event: Any) -> None:
        focused = self.focused
        if event.key == "tab" and focused is not None and focused.id == "q":
            event.prevent_default()
            event.stop()
            self.query_one("#suggest").focus()
        elif event.key == "tab" and focused is not None and focused.id == "suggest":
            event.prevent_default()
            event.stop()
            self.query_one("#q").focus()
        elif event.key == "down" and focused is not None and focused.id == "q":
            event.stop()
            results = self.query_one("#results", MessageList)
            if results.items:
                results.focus()

    @on(Input.Submitted, "#q")
    def _submit(self, event: Input.Submitted) -> None:
        _ = event
        self.run_search(reset=True)

    async def _resolve_users(self, names: list[str]) -> list[str]:
        ids = []
        for name in names:
            key = name.casefold()
            if key.isdigit():
                ids.append(key)
                continue
            if key not in self.known_users:
                try:
                    data = await self.app.client.request("members", guild_id=self.guild["id"], query=name, limit=1)  # type: ignore[attr-defined]
                except (RpcError, Disconnected):
                    data = {"members": []}
                if data["members"]:
                    self.known_users[key] = data["members"][0]["id"]
            if key in self.known_users:
                ids.append(self.known_users[key])
            else:
                self.notify(f"No encuentro a «{name}».", severity="warning")
        return ids

    @work(exclusive=True, group="search")
    async def run_search(self, reset: bool) -> None:
        app: NoahShell = self.app  # type: ignore[assignment]
        field = self.query_one("#q", Input)
        if reset:
            self.search_query = S.parse(field.value)
            self.page_offset = 0
        query = self.search_query
        if query is None or query.empty:
            self.notify("Escribe algo o añade un filtro.", severity="warning")
            return
        summary = self.query_one("#summary", Static)
        results = self.query_one("#results", MessageList)
        loading = Spinner("Buscando")
        await self.query_one("#sright").mount(loading, before=0)
        try:
            channel_ids = []
            for name in query.channels:
                match = next((c for c in self.channels if c["name"].casefold() == name.casefold()), None)
                if match is None:
                    match = next((c for c in self.channels if name.casefold() in c["name"].casefold()), None)
                if match:
                    channel_ids.append(match["id"])
            params: dict[str, Any] = {
                "guild_id": self.guild["id"],
                "content": query.content,
                "author_ids": await self._resolve_users(query.users),
                "mentions": await self._resolve_users(query.mentions),
                "channel_ids": channel_ids,
                "has": query.has,
                "offset": self.page_offset,
            }
            if query.before:
                params["before_ts"] = query.before.timestamp()
            if query.after:
                params["after_ts"] = query.after.timestamp()
            if query.pinned is not None:
                params["pinned"] = query.pinned
            started = time.monotonic()
            data = await app.client.request("search", timeout=90, **params)
        except (RpcError, Disconnected) as error:
            await loading.remove()
            self.notify(f"La búsqueda falló: {error}", severity="error")
            return
        await loading.remove()
        names = {c["id"]: c["name"] for c in self.channels}
        messages = []
        for message in data["messages"]:
            message = dict(message)
            message["_channel"] = names.get(message["channel_id"], "?")
            messages.append(message)
        results.highlight = [w for w in query.content.split() if len(w) > 1]
        self.total = int(data.get("total") or 0)
        if reset:
            await results.set_messages("search", messages, has_more=False, last_read=None, edge_hint=False)
            if results.items:
                results._select(0, animate=False)
                results.call_after_refresh(results.scroll_home, animate=False)
        else:
            for message in messages:
                await results.append(message)
        self.page_offset += len(data["messages"])
        elapsed = f"{time.monotonic() - started:.1f} s".replace(".", ",")
        text = Text(f"{R.number(self.total)} resultados", style=Style(bold=True, color=R.BRIGHT))
        text.append(f" · más recientes primero · {elapsed}", style=R.DIM)
        if not data.get("indexed"):
            text.append(" · sin índice: historial reciente", style=R.YELLOW)
        if self.page_offset < self.total:
            text.append(f" · n para {min(25, self.total - self.page_offset)} más", style=R.FAINT)
        summary.update(text)
        if results.items:
            results.focus()

    @on(MessageList.OpenDetails, "#results")
    def _open_result(self, event: MessageList.OpenDetails) -> None:
        event.stop()
        self.dismiss((event.message["channel_id"], event.message["id"]))

    @on(MessageList.NeedOlder, "#results")
    def _ignore_older(self, event: MessageList.NeedOlder) -> None:
        event.stop()

    def action_more(self) -> None:
        if self.focused is not None and self.focused.id == "q":
            return
        if self.search_query is not None and self.page_offset < self.total:
            self.run_search(reset=False)

    def action_close(self) -> None:
        focused = self.focused
        if focused is not None and focused.id in ("results", "suggest"):
            self.query_one("#q").focus()
            return
        self.dismiss(None)


# -- voz -----------------------------------------------------------------------------------


class VoiceScreen(Screen):
    BINDINGS = [
        Binding("escape,q", "close", "volver", show=False),
        Binding("right,l", "focus_detail", "detalle", show=False),
        Binding("left,h", "focus_list", "lista", show=False),
        Binding("ctrl+r", "reload", "recargar", show=False),
    ]

    def __init__(self, guild: dict[str, Any]) -> None:
        super().__init__()
        self.guild = guild
        self.channels: list[dict[str, Any]] = []

    def compose(self) -> ComposeResult:
        with Horizontal(id="voicebody"):
            yield OptionList(id="vlist", classes="pane")
            with VerticalScroll(id="vdetail", classes="pane", can_focus=True):
                yield Static(id="vdetailbody")
        yield StatusBar("↑↓ canal · enter abrir en la lista · esc volver", id="status")

    def on_mount(self) -> None:
        self.query_one("#vlist").border_title = "canales de voz"
        self.reload()
        self.set_interval(30, self.reload)
        self.query_one("#vlist").focus()

    @work(exclusive=True, group="voice")
    async def reload(self) -> None:
        app: NoahShell = self.app  # type: ignore[assignment]
        try:
            self.channels = await app.client.request("voice", guild_id=self.guild["id"])
        except (RpcError, Disconnected) as error:
            self.notify(f"No se pudo leer la voz: {error}", severity="error")
            return
        vlist = self.query_one("#vlist", OptionList)
        current = vlist.highlighted_option.id if vlist.highlighted_option else None
        vlist.border_title = f"canales de voz · {len(self.channels)} · {self.guild.get('name', '')}"
        vlist.clear_options()
        options = []
        def order(channel: dict[str, Any]) -> tuple[int, float]:
            if channel.get("members"):
                return (0, -len(channel["members"]))
            end = R.parse_time((channel.get("last") or {}).get("end"))
            return (1, -end.timestamp()) if end else (2, 0.0)

        for channel in sorted(self.channels, key=order):
            options.append(Option(voice_list_entry(channel), id=channel["id"]))
            options.append(None)
        vlist.add_options(options)
        if options:
            index = vlist.get_option_index(current) if current and any(c["id"] == current for c in self.channels) else 0
            vlist.highlighted = index
            self.show(vlist.highlighted_option.id if vlist.highlighted_option else None)

    def show(self, channel_id: str | None) -> None:
        channel = next((c for c in self.channels if c["id"] == channel_id), None)
        detail = self.query_one("#vdetail")
        if channel is None:
            return
        detail.border_title = f"∿ {channel['name']}"
        self.query_one("#vdetailbody", Static).update(voice_detail(channel))

    @on(OptionList.OptionHighlighted, "#vlist")
    def _highlight(self, event: OptionList.OptionHighlighted) -> None:
        self.show(event.option_id)

    @on(OptionList.OptionSelected, "#vlist")
    def _select(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_id)

    def action_focus_detail(self) -> None:
        self.query_one("#vdetail").focus()

    def action_focus_list(self) -> None:
        self.query_one("#vlist").focus()

    def action_close(self) -> None:
        self.dismiss(None)


# -- diálogos --------------------------------------------------------------------------------


class HelpScreen(ModalScreen):
    BINDINGS = [Binding("escape,q,question_mark", "dismiss", "cerrar", show=False)]

    def compose(self) -> ComposeResult:
        table = Table.grid(padding=(0, 3))
        table.add_column(style=Style(color=R.ACCENT, bold=True), no_wrap=True)
        table.add_column(style=R.TEXT)
        rows = [
            ("general", ""),
            ("tab / shift+tab", "cambiar de panel (también 1 2 3)"),
            ("← →", "panel anterior / siguiente"),
            ("/  ctrl+f", "buscar mensajes en el servidor"),
            ("v", "canales de voz: quién está, última conexión, sesiones"),
            ("ctrl+r", "recargar el canal"),
            ("q", "salir"),
            ("", ""),
            ("servidores y canales", ""),
            ("↑ ↓", "moverse (se previsualiza solo)"),
            ("enter", "entrar"),
            ("", ""),
            ("mensajes", ""),
            ("↑ ↓  j k", "mensaje anterior / siguiente (arriba carga más)"),
            ("PgUp PgDn", "saltar varios"),
            ("g / G", "primero / último"),
            ("enter", "detalles, enlaces y adjuntos del mensaje"),
            ("r", "ir al mensaje al que responde"),
            ("s", "mostrar u ocultar spoilers"),
            ("", ""),
            ("búsqueda", ""),
            ("de: en: tiene:", "filtros como en Discord; tab abre las sugerencias"),
            ("antes: después: durante:", "hoy, ayer o 2026-12-01"),
            ("enter", "buscar / ir al resultado · n más resultados"),
        ]
        for key, text in rows:
            if key and not text:
                table.add_row(Text(key.upper(), style=Style(color=R.DIM, bold=True)), "")
            else:
                table.add_row(key, text)
        with Vertical(classes="dialog"):
            title = Text("✻ ", style=R.ACCENT)
            title.append("Atajos de Noah Shell\n", style=Style(bold=True, color=R.BRIGHT))
            yield Static(Group(title, table, Text("\nesc para cerrar", style=R.FAINT)))


class DetailScreen(ModalScreen):
    BINDINGS = [
        Binding("escape,q", "dismiss", "cerrar", show=False),
        Binding("c", "copy", "copiar enlace", show=False),
        Binding("i", "copy_id", "copiar id", show=False),
    ]

    def __init__(self, message: dict[str, Any], guild_id: str) -> None:
        super().__init__()
        self.message = message
        self.guild_id = guild_id
        self.jump = f"https://discord.com/channels/{guild_id}/{message['channel_id']}/{message['id']}"

    def links(self) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = [("abrir en Discord", self.jump)]
        for attachment in self.message.get("attachments") or []:
            found.append((f"adjunto · {attachment.get('filename')}", attachment.get("url")))
        for embed in self.message.get("embeds") or []:
            for key in ("url", "image", "thumbnail", "video"):
                if embed.get(key):
                    found.append((f"embed · {key}", embed[key]))
        for url in URL_IN_TEXT.findall(self.message.get("content") or ""):
            found.append(("enlace", url))
        seen, unique = set(), []
        for label, url in found:
            if url and url not in seen:
                seen.add(url)
                unique.append((label, url))
        return unique

    def compose(self) -> ComposeResult:
        message = self.message
        author = message.get("author") or {}
        info = Text()
        info.append(author.get("name") or "?", style=Style(bold=True, color=R.user_color(author)))
        info.append(f"  @{author.get('username')}  id {author.get('id')}\n", style=R.FAINT)
        created = R.parse_time(message.get("created_at"))
        info.append(f"{R.day_label(created)} · {created:%H:%M:%S}\n" if created else "", style=R.DIM)
        if message.get("edited_at"):
            edited = R.parse_time(message["edited_at"])
            info.append(f"editado {R.short_time(edited)}\n", style=R.DIM)
        info.append(f"mensaje {message['id']} · canal {message['channel_id']}\n", style=R.FAINT)
        if message.get("reactions"):
            info.append("\n")
            info.append_text(R.reactions_line(message["reactions"]))
            info.append("\n")
        content = message.get("content") or ""
        with Vertical(classes="dialog"):
            yield Static(info)
            if content:
                yield Static(Group(*R.markdown(content, R.RenderContext(mentions=message.get("mentions") or {}, reveal=True))))
            options = []
            for label, url in self.links():
                prompt = Text(f"{label}\n", style=R.TEXT)
                prompt.append(f"  {url}", style=Style(color=R.LINK, link=url))
                options.append(Option(prompt, id=url))
            yield OptionList(*options, id="links")
            yield Static(Text("enter abrir en el navegador · c copiar enlace al mensaje · i copiar id · esc cerrar", style=R.FAINT))

    def on_mount(self) -> None:
        self.query_one("#links").focus()

    @on(OptionList.OptionSelected, "#links")
    def _open(self, event: OptionList.OptionSelected) -> None:
        if event.option_id:
            webbrowser.open(event.option_id)
            self.notify("Abierto en el navegador.")

    def action_copy(self) -> None:
        self.app.copy_to_clipboard(self.jump)
        self.notify("Enlace copiado.")

    def action_copy_id(self) -> None:
        self.app.copy_to_clipboard(str(self.message["id"]))
        self.notify("ID copiado.")


class NoticeScreen(ModalScreen):
    BINDINGS = [Binding("escape,enter,q", "close", "cerrar", show=False)]

    def __init__(self, title: str, body: str, exit_after: bool) -> None:
        super().__init__()
        self.title_text = title
        self.body = body
        self.exit_after = exit_after

    def compose(self) -> ComposeResult:
        text = Text("✻ ", style=R.ACCENT)
        text.append(self.title_text + "\n\n", style=Style(bold=True, color=R.BRIGHT))
        text.append(self.body + "\n\n", style=R.TEXT)
        text.append("enter para " + ("salir" if self.exit_after else "seguir"), style=R.FAINT)
        with Vertical(classes="dialog"):
            yield Static(text)

    def action_close(self) -> None:
        if self.exit_after:
            self.app.exit()
        else:
            self.dismiss()


# -- app ---------------------------------------------------------------------------------------


class NoahShell(App):
    CSS = CSS
    TITLE = "Noah Shell"
    ENABLE_COMMAND_PALETTE = False
    SCREENS = {"help": HelpScreen}

    def __init__(self, url: str, token: str) -> None:
        super().__init__()
        self.client = ShellClient(url, token)
        self.client.on_event = self.dispatch_event
        self.client.on_disconnect = self.connection_lost
        self.state = LocalState()
        self.guilds: list[dict[str, Any]] = []
        self.unread: dict[str, int] = {}
        self.typing: dict[str, dict[str, float]] = defaultdict(dict)
        self.connection = "conectando"
        self.ping_ms: int | None = None
        self.expires_at: float | None = None
        self.main: MainScreen | None = None
        self.closing = False

    def on_mount(self) -> None:
        self.push_screen(ConnectScreen())
        self.set_interval(15, self.measure_ping)

    def on_connected(self, auth: dict[str, Any]) -> None:
        self.connection = "conectado"
        self.expires_at = auth.get("expires_at")

    def open_main(self, guild_id: str) -> None:
        self.main = MainScreen(guild_id)
        self.switch_screen(self.main)

    async def measure_ping(self) -> None:
        if not self.client.connected:
            return
        started = time.monotonic()
        try:
            await self.client.request("ping", timeout=10)
        except (RpcError, Disconnected):
            return
        self.ping_ms = int((time.monotonic() - started) * 1000)

    def dispatch_event(self, event: str, data: dict[str, Any]) -> Any:
        # Lo que cambia el estado de la conexión va síncrono: el cierre llega justo antes de que se corte.
        if event == "closing":
            self.closing = True
            self.connection = "cerrada"
            self.push_screen(NoticeScreen("Noah Shell se ha cerrado", data.get("reason") or "", exit_after=True))
            return None
        if event == "typing":
            self.typing[data["channel_id"]][data["user"]] = time.time()
            return None
        return self.handle_event(event, data)

    async def handle_event(self, event: str, data: dict[str, Any]) -> None:
        main = self.main
        if main is None or not main.is_attached:
            if event == "message_create":
                self.unread[data["channel_id"]] = self.unread.get(data["channel_id"], 0) + 1
            return
        if event == "message_create":
            await main.live_message(data)
        elif event == "message_update":
            main.live_update(data)
        elif event == "message_delete":
            await main.live_delete(data)
        elif event == "reaction":
            main.live_reaction(data)
        elif event == "voice_update":
            await main.live_voice(data)

    def connection_lost(self) -> None:
        if self.closing:
            return
        self.connection = "reconectando"
        self.reconnect()

    @work(exclusive=True, group="reconnect")
    async def reconnect(self) -> None:
        delay = 1.0
        while not self.closing:
            await asyncio.sleep(delay)
            try:
                auth = await self.client.connect()
            except AuthError as error:
                self.connection = "desconectado"
                self.push_screen(
                    NoticeScreen("Sin acceso", f"{error} Abre otra con .noah shell init en Discord.", exit_after=True)
                )
                return
            except Disconnected:
                delay = min(delay * 2, 15.0)
                continue
            self.on_connected(auth)
            self.notify("Conexión recuperada.")
            if self.main is not None and self.main.is_attached:
                await self.main.resync()
            return

    async def on_unmount(self) -> None:
        self.state.save()
        await self.client.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="noah-shell",
        description="Noah Shell: Discord de solo lectura en la terminal. El acceso llega por DM con .noah shell init.",
    )
    parser.add_argument("url", nargs="?", help="URL que da Noah (https://xxxx.trycloudflare.com)")
    parser.add_argument("--token", "-t", help="token de acceso (o NOAH_SHELL_TOKEN)")
    args = parser.parse_args()

    url = args.url or os.getenv("NOAH_SHELL_URL")
    token = args.token or os.getenv("NOAH_SHELL_TOKEN")
    if url and "#" in url and not token:
        url, _, token = url.partition("#")
    if not url:
        parser.error("falta la URL. Usa: noah-shell <url> --token <token>")
    if not token:
        try:
            token = getpass.getpass("Token de Noah Shell: ").strip()
        except (EOFError, KeyboardInterrupt):
            sys.exit(1)
    NoahShell(url, token).run()


if __name__ == "__main__":
    main()
