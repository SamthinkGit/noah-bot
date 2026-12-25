"""`.noah gachapon` (alias `.nachapon`): casino con ecos que se ganan en VC.

El banner es una pantalla compartida: quien pulsa **Ruleta**, **Cinta** o **Gacha** toma el turno
y todo el canal ve en directo su tirada en ese mismo mensaje. Al salir (o tras un rato
sin jugar) vuelve el banner con los ganadores y las misiones del día.

- Ecos: estar en VC con al menos otra persona, sin ensordecer, da `coins_per_hour`.
- Ruleta: de casino, rojo o negro (×2) y verde (×36), solo ecos.
- Blackjack: contra el crupier; se ve en grande tu mano y, cuando juega él, las dos.
- Cinta: tiradas compradas (la primera del día gratis); ningún premio da 0. Boost, 10 o nada
  (Boosted Ticket ×10) y recargas de emergencia.
- Gacha: tiradas de 10 ec o la oferta de 12 por 100 ec, con pity, objetos coleccionables,
  etiquetas y un premio destacado que elige el admin. Cinta y gacha se pueden tirar ×5.
- Apuestas: archivadas por ahora (las abiertas se siguen pagando solas).

Toda compra pide confirmación. El admin lo configura todo con `.noah gachapon admin` y
cualquiera puede verlo con `.noah gachapon rules`.

Todos los comandos son subcomandos del grupo (`.noah gachapon roulette`, `reel`, `profile`,
`blackjack`, `give`, `top`…) y `.nachapon` es su atajo con los mismos subcomandos.
"""

import asyncio
import functools
import io
import logging
import math
import re
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import discord
from discord.ext import commands, tasks

from noah_bot.commands.vc_stats import _voice_rooms
from noah_bot.modules import gachapon as gp
from noah_bot.modules import gachapon_anim as anim
from noah_bot.modules import gachapon_art as art
from noah_bot.modules import gachapon_blackjack as bj
from noah_bot.modules import gachapon_objects as gobj
from noah_bot.modules.gachapon_cache import AnimationCache
from noah_bot.modules import gachapon_profile as gpro
from noah_bot.modules import gachapon_rewards as rw
from noah_bot.modules.bot_context import get_bot_context
from noah_bot.modules.help_ui import HelpEntry, HelpModule, HelpSection, register_help, send_help
from noah_bot.modules.staff import DENIED, can

log = logging.getLogger(__name__)
NO_MENTIONS = discord.AllowedMentions.none()
TURN_IDLE_SECONDS = 90  # sin pulsar nada en este rato, otra persona puede quedarse el banner (nada se cierra solo)
BANNER_FILE = "gachapon.png"
EXTRA_FILE = "gachapon_arte.png"
GREEN = discord.Color(0x3ECF8E)
CASINO_GREEN = discord.Color(0x1F8A4C)
GREY_BUTTON = discord.ButtonStyle.secondary
GREY = discord.Color(0x80848E)
RED = discord.Color(0xDA373C)
BLURPLE = discord.Color(0x5865F2)
AMBER = discord.Color(0xF0B232)
BJ_BLUE = discord.Color(0x2F6FD6)
MAX_UPLOAD = 8 * 1024 * 1024
BJ_DEFAULT_BET = 10
TOP_DEFAULT = 10
TOP_MAX = 50  # un mensaje admite 4000 caracteres: 50 filas caben con margen

HELP = register_help(
    HelpModule(
        key="gachapon",
        emoji="🎰",
        name="Gachapon",
        summary="Ecos por estar en VC: ruleta, blackjack, cinta y gacha con banner",
        description=(
            "Estar en VC con más gente da ecos (10 h = 100 ec). Se gastan en la ruleta, el blackjack, "
            "la cinta y el gacha. El banner es una pantalla compartida: todos ven en directo quién "
            "tira y qué le sale."
        ),
        sections=(
            HelpSection(
                "Jugar",
                (
                    HelpEntry(".noah gachapon", "Saca el banner en este canal."),
                    HelpEntry(".noah gachapon roulette", "Saca el banner y coge el turno de ruleta de casino."),
                    HelpEntry(".noah gachapon blackjack", "Saca el banner y coge el turno de blackjack."),
                    HelpEntry(".noah gachapon reel", "Saca el banner y coge el turno de cinta."),
                    HelpEntry(".noah gachapon gacha", "Saca el banner y coge el turno de gacha."),
                    HelpEntry(
                        ".noah gachapon profile [@usuario]",
                        "Tu perfil en imagen. Con Personalizar equipas cosméticos y con Recompensas canjeas tus misiones.",
                    ),
                    HelpEntry(".noah gachapon collection", "Todo lo que ha salido en el servidor, de lo más raro a lo más común."),
                    HelpEntry(".noah gachapon recarga", f"Usa una recarga de emergencia (+{gp.RECHARGE_AMOUNT} ec) si te quedan menos de {gp.RECHARGE_BELOW} ec."),
                    HelpEntry(".noah gachapon give @usuario <cantidad>", "Pasa ecos a otra persona (pide confirmación)."),
                    HelpEntry(
                        ".noah gachapon top [--pity|--tickets|--nacha] [-n <num>] [--interactive]",
                        f"Quién tiene más ecos, pity, Boosted Tickets o tiradas de gacha (top 10, hasta {TOP_MAX} con `-n`). "
                        "Con `--interactive`, un panel para cambiar de categoría.",
                    ),
                    HelpEntry(".noah gachapon bets", "Apuestas abiertas entre la gente del servidor (se crean con **Nueva apuesta** en el banner)."),
                    HelpEntry(".noah gachapon rules", "Rarezas, premios y probabilidades actuales."),
                ),
                text=(
                    "-# Atajo: `.nachapon` en lugar de `.noah gachapon`, p. ej. `.nachapon roulette`. "
                    "También valen `bj` (blackjack), `perfil` (profile) y `coleccion` (collection)."
                ),
            ),
            HelpSection(
                "Admin",
                (
                    HelpEntry(".noah gachapon admin", "Panel para editar banner, rarezas, premios y precios.", staff=True),
                    HelpEntry(
                        ".noah gachapon set @usuario [+50|-20|=300]",
                        "Ajusta a mano los ecos de alguien (sin cantidad, enseña su saldo).",
                        staff=True,
                    ),
                    HelpEntry(
                        ".noah gachapon season [dd/mm/aaaa|hoy|mañana|off]",
                        "Fija el día en que empieza la nueva temporada (sin fecha, enseña la actual).",
                        staff=True,
                    ),
                    HelpEntry(
                        ".noah gachapon cosmetic [búsqueda]",
                        "Menú con buscador y botón del destacado: dáselo o quítaselo (o un cosmético, etiqueta u objeto) a una persona, a varias o a todos.",
                        staff=True,
                    ),
                    HelpEntry(
                        ".noah gachapon cosmetic @usuario give|take <nombre>",
                        "Lo mismo a mano, p. ej. `give Marco Laurel` (sin acción, lista lo que tiene).",
                        staff=True,
                    ),
                    HelpEntry(
                        ".noah gachapon quitar <nombre> [@usuario|todos]",
                        "Quita un objeto, etiqueta o cosmético a una persona o a todo el mundo (pide confirmación).",
                        staff=True,
                    ),
                    HelpEntry(".noah gachapon winners", "Quién ha ganado el premio destacado y cuántas veces.", staff=True),
                ),
                staff=True,
            ),
        ),
    )
)


# ---------------------------------------------------------------------------
# Utilidades


def _store(bot: discord.Client) -> gp.GachaponStore:
    return get_bot_context(bot).gachapon  # type: ignore[attr-defined]


def _is_admin(user: discord.abc.User | None, key: str = "admin") -> bool:
    return isinstance(user, discord.Member) and can(user, f"gachapon.{key}")


def _color(hex_value: str) -> discord.Color:
    r, g, b = gp.hex_to_rgb(hex_value)
    return discord.Color.from_rgb(r, g, b)


def _pct(value: float) -> str:
    pct = value * 100
    text = f"{pct:.0f}" if pct >= 10 else f"{pct:.1f}" if pct >= 1 else f"{pct:.2f}"
    return text.replace(".", ",") + " %"


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _link_text(text: str) -> str:
    return text.replace("[", "(").replace("]", ")")


def _stars(count: int) -> str:
    return "★" * max(1, int(count))


def _rarity_tag(cfg: dict[str, Any], rarity_id: str) -> str:
    item = gp.rarity(cfg, rarity_id)
    return f"{_stars(item['stars'])} **{item['name']}**"


async def _ephemeral(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=NO_MENTIONS)
    else:
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=NO_MENTIONS)


def _member_name(guild: discord.Guild, user_id: int) -> str:
    member = guild.get_member(user_id)
    return member.display_name if member else f"usuario {str(user_id)[-4:]}"


# ---------------------------------------------------------------------------
# Banner: estado de cada pantalla (en memoria; tras reiniciar vuelven al banner)


@dataclass(slots=True)
class Session:
    guild_id: int
    channel_id: int
    mode: str = "idle"  # idle | casino | bj | reel | gacha
    player_id: int | None = None
    busy: bool = False
    double: int = 0  # «10 o nada» esperando decisión (tras un ×5 puede haber varios)
    bet: int = gp.CASINO_BETS[1]  # apuesta elegida en la ruleta de casino
    bj_bet: int = BJ_DEFAULT_BET  # apuesta elegida en el blackjack
    last: str | None = None
    screen: tuple[str, bytes] | None = None  # imagen que se ve ahora en la pantalla
    shown: dict[str, Any] | None = None  # saldo congelado mientras dura la animación (no destripa el premio)
    table: bool = False  # mesa propia (el banner estaba ocupado): se borra al salir
    touched: float = field(default_factory=time.monotonic)


SESSIONS: dict[int, Session] = {}
MODE_TITLES = {"casino": "Ruleta", "bj": "Blackjack", "reel": "Cinta", "gacha": "Gacha"}


def _to_idle(session: Session) -> None:
    session.mode, session.player_id, session.last, session.double, session.screen = "idle", None, None, 0, None
# Animaciones ya generadas, en disco: tirar no espera a que se dibuje el GIF.
anim_cache = AnimationCache("gachapon_media/anim")
_banner_cache: dict[int, tuple[Any, bytes]] = {}


def _session(message: discord.Message) -> Session:
    session = SESSIONS.get(message.id)
    if session is None:
        session = SESSIONS[message.id] = Session(message.guild.id if message.guild else 0, message.channel.id)
    return session


async def _banner_png(bot: discord.Client, guild: discord.Guild) -> bytes:
    store = _store(bot)
    cfg = store.config(guild.id)
    winners = store.winners(guild.id)[:5]
    image_file = store.image_path(guild.id)
    signature = (
        cfg["banner_name"], cfg["banner_color"], cfg.get("banner_desc", ""), cfg["image_mode"], cfg["has_image"], cfg["hours"],
        cfg["hard_pity"], cfg["coins_per_hour"], tuple(w["user_id"] for w in winners),
        image_file.stat().st_mtime if cfg["has_image"] and image_file.exists() else 0,
    )
    cached = _banner_cache.get(guild.id)
    if cached is not None and cached[0] == signature:
        return cached[1]
    people: list[tuple[str, bytes | None]] = []
    for winner in winners:
        member = guild.get_member(winner["user_id"])
        avatar = None
        if member is not None:
            with suppress(discord.HTTPException):
                avatar = await member.display_avatar.with_static_format("png").with_size(64).read()
        people.append((_member_name(guild, winner["user_id"]), avatar))
    image = store.image_bytes(guild.id)
    png = await asyncio.to_thread(art.render_banner, cfg, people, image)
    _banner_cache[guild.id] = (signature, png)
    return png


async def _idle_files(bot: discord.Client, guild: discord.Guild) -> list[discord.File]:
    store = _store(bot)
    cfg = store.config(guild.id)
    files = [discord.File(io.BytesIO(await _banner_png(bot, guild)), filename=BANNER_FILE)]
    if cfg["has_image"] and cfg["image_mode"] == "aparte":
        extra = store.image_bytes(guild.id)
        if extra:
            files.insert(0, discord.File(io.BytesIO(extra), filename=EXTRA_FILE))
    return files


def _button(action: str, label: str, style: discord.ButtonStyle, arg: str | None = None, disabled: bool = False) -> "BannerButton":
    return BannerButton(action, arg, label=label, style=style, disabled=disabled)


def _can_recharge(user: dict[str, Any]) -> bool:
    return int(user.get("recharges", 0)) > 0 and user["coins"] < gp.RECHARGE_BELOW


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def build_banner_view(guild: discord.Guild, store: gp.GachaponStore, session: Session) -> discord.ui.LayoutView:
    cfg = store.config(guild.id)
    view = discord.ui.LayoutView(timeout=None)
    if session.mode == "idle":
        box = discord.ui.Container(accent_color=_color(cfg["banner_color"]))
        items = []
        if cfg["has_image"] and cfg["image_mode"] == "aparte":
            items.append(discord.MediaGalleryItem(f"attachment://{EXTRA_FILE}", description="Arte del banner"))
        items.append(discord.MediaGalleryItem(f"attachment://{BANNER_FILE}", description=f"Banner: {cfg['banner_name']}"))
        box.add_item(discord.ui.MediaGallery(*items))
        # Arriba los juegos (todos grises menos Gacha, el protagonista); abajo lo de consultar.
        row = discord.ui.ActionRow()
        row.add_item(_button("casino", "Ruleta", GREY_BUTTON))
        row.add_item(_button("bj", "Blackjack", GREY_BUTTON))
        row.add_item(_button("reel", "Cinta", GREY_BUTTON))
        row.add_item(_button("gacha", "Gacha", discord.ButtonStyle.primary))
        box.add_item(row)
        row = discord.ui.ActionRow()
        row.add_item(_button("me", "Perfil", GREY_BUTTON))
        row.add_item(_button("results", "Resultados", GREY_BUTTON))
        row.add_item(_button("news", "Novedades", GREY_BUTTON))
        box.add_item(row)
        view.add_item(box)
        return view

    mode = session.mode
    user = session.shown if session.busy and session.shown else store.user(guild.id, session.player_id or 0)
    hand = store.bj_hand(guild.id, session.player_id) if mode == "bj" and session.player_id else None
    accent = CASINO_GREEN if mode == "casino" else BJ_BLUE if mode == "bj" else GREEN if mode == "reel" else _color(cfg["banner_color"])
    box = discord.ui.Container(accent_color=accent)
    where = "🎲 **Mesa de**" if session.table else "🔴 **En directo** · juega"
    box.add_item(discord.ui.TextDisplay(f"{where} <@{session.player_id}> · {MODE_TITLES.get(mode, 'Gacha')}"))
    if session.screen is not None:
        box.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{session.screen[0]}")))
    if session.last:
        box.add_item(discord.ui.TextDisplay(session.last))
    # Los ecos de quien juega, siempre a la vista.
    coins = f"🪙 Tienes **{user['coins']} ec**"
    if mode == "casino":
        info = f"{coins} · apuestas **{session.bet} ec**\n-# Rojo o negro paga ×2, verde ×{gp.CASINO_GREEN_MULT}. Cambia la apuesta con el primer botón."
    elif mode == "bj":
        if hand:
            info = f"{coins} · en juego **{hand['bet']} ec**\n-# Pide carta, plántate o dobla (solo con las dos primeras). El crupier se planta en 17."
        else:
            info = f"{coins} · apuestas **{session.bj_bet} ec**\n-# Ganar paga ×1,9 (también con blackjack de salida). El crupier se planta en 17. Sin dividir."
    elif mode == "reel":
        info = f"{coins} · 🎟️ **{_plural(user['r_tokens'], 'tirada', 'tiradas')}** de cinta"
        if user.get("x_tokens"):
            info += f" · 🚀 **{_plural(user['x_tokens'], 'Boosted Ticket', 'Boosted Tickets')}**"
        if user.get("recharges"):
            info += f" · 🔋 **{_plural(user['recharges'], 'recarga', 'recargas')}**"
        info += f"\n-# La primera del día es gratis. **Tirar ×{gp.MULTI_MAX}** gasta hasta {gp.MULTI_MAX} tiradas de golpe."
    else:
        info = f"{coins} · 🎟️ **{_plural(user['g_tokens'], 'tirada', 'tiradas')}** de gacha\n-# Pity {gp_fmt(user['pity'])}/{cfg['hard_pity']}"
        info += f" · Oferta: {gp.PACK_SIZE} tiradas por {gp.PACK_PRICE} ec (sueltas serían {gp.PACK_SIZE * gp.PULL_PRICE} ec)."
    # Con la jugada en marcha (bola girando, mano a medias) aún no se sabe si has perdido.
    if _can_recharge(user) and mode != "reel" and not session.busy and not hand:
        info += f"\n-# 🔋 Te quedan pocos ecos: tienes {_plural(user['recharges'], 'recarga', 'recargas')} de emergencia (+{gp.RECHARGE_AMOUNT} ec)."
    box.add_item(discord.ui.TextDisplay(info))
    if session.busy:
        row = discord.ui.ActionRow()
        label = {"gacha": "Abriendo…", "bj": "Repartiendo…"}.get(mode, "Girando…")
        row.add_item(_button("busy", label, GREY_BUTTON, disabled=True))
        box.add_item(row)
        view.add_item(box)
        return view
    rows: list[list[BannerButton]] = []
    tail = [_button("hist", "Historial", GREY_BUTTON), _button("exit", "Salir", GREY_BUTTON)]
    if _can_recharge(user):
        tail.insert(0, _button("sos", f"🔋 Recarga (+{gp.RECHARGE_AMOUNT} ec)", GREY_BUTTON))
    if mode == "casino":
        rows.append([
            _button("amount", f"Apuesta: {session.bet} ec", GREY_BUTTON),
            _button("play", "🔴 Rojo", GREY_BUTTON, arg="red"),
            _button("play", "⚫ Negro", GREY_BUTTON, arg="black"),
            _button("play", "🟢 Verde", GREY_BUTTON, arg="green"),
        ])
        rows.append(tail)
    elif mode == "bj":
        if hand:
            can_double = bj.can_double(hand) and user["coins"] >= hand["bet"]
            rows.append([
                _button("hit", "Pedir", discord.ButtonStyle.primary),
                _button("stand", "Plantarse", GREY_BUTTON),
                _button("double", f"Doblar (+{hand['bet']} ec)", GREY_BUTTON, disabled=not can_double),
            ])
            # Con la mano a medias no se sale: se acaba la mano (o se planta sola si otra persona coge el banner).
            rows.append([_button("hist", "Historial", GREY_BUTTON), _button("exit", "Salir", GREY_BUTTON, disabled=True)])
        else:
            rows.append([
                _button("amount", f"Apuesta: {session.bj_bet} ec", GREY_BUTTON),
                _button("deal", "Repartir", discord.ButtonStyle.primary, disabled=user["coins"] < session.bj_bet),
            ])
            rows.append(tail)
    elif session.double:
        rows.append([
            _button("cash", f"Cobrar {cfg['spin_price']} ec", GREY_BUTTON),
            _button("flip", f"Lanzar moneda (×{gp.TICKET_MULT} o nada)", discord.ButtonStyle.primary),
        ])
    elif mode == "reel":
        free = store.has_free_spin(guild.id, session.player_id or 0)
        tokens = user["r_tokens"] + int(free)  # la gratis de hoy va aparte de las compradas
        many = min(gp.MULTI_MAX, tokens) if tokens >= 2 else gp.MULTI_MAX
        rows.append([
            _button("spin", "Tirar gratis" if free else "Tirar", GREY_BUTTON, disabled=tokens <= 0),
            _button("spin", f"Tirar ×{many}", GREY_BUTTON, arg="x5", disabled=tokens < 2),
            _button("shop", "Comprar", GREY_BUTTON),
        ])
        boosted = int(user.get("x_tokens", 0))
        if boosted >= gp.MULTI_MAX:
            tail.insert(0, _button("ticket", f"Boosted Ticket ×{gp.MULTI_MAX}", GREY_BUTTON, arg="x5"))
        if boosted:
            tail.insert(0, _button("ticket", "Boosted Ticket", GREY_BUTTON))
        rows.append(tail)
    else:
        tokens = user["g_tokens"]
        many = min(gp.MULTI_MAX, tokens) if tokens >= 2 else gp.MULTI_MAX
        rows.append([
            _button("pull", "Tirar", discord.ButtonStyle.primary, disabled=tokens <= 0),
            _button("pull", f"Tirar ×{many}", discord.ButtonStyle.primary, arg="x5", disabled=tokens < 2),
            _button("shop", "Comprar", GREY_BUTTON),
            _button("offer", f"🔥 Oferta ×{gp.PACK_SIZE} · {gp.PACK_PRICE} ec", discord.ButtonStyle.success),
        ])
        rows.append(tail)
    for buttons in rows:
        row = discord.ui.ActionRow()
        for button in buttons:
            row.add_item(button)
        box.add_item(row)
    view.add_item(box)
    return view


def gp_fmt(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".").replace(".", ",")


async def _screen_files(session: Session) -> list[discord.File]:
    if session.screen is None:
        return []
    name, data = session.screen
    return [discord.File(io.BytesIO(data), filename=name)]


async def _show(bot: discord.Client, guild: discord.Guild, message: discord.Message | discord.PartialMessage, session: Session) -> None:
    """Edita el banner con su estado actual, incluidas las imágenes."""
    store = _store(bot)
    if session.mode == "profile":
        member = guild.get_member(session.player_id or 0)
        if member is not None:
            png = await render_profile_png(bot, guild, member)
            await message.edit(view=build_profile_view(guild, store, member, back=True),
                               attachments=[discord.File(io.BytesIO(png), filename=PROFILE_FILE)], allowed_mentions=NO_MENTIONS)
            return
        _to_idle(session)
    files = await _idle_files(bot, guild) if session.mode == "idle" else await _screen_files(session)
    await message.edit(view=build_banner_view(guild, store, session), attachments=files, allowed_mentions=NO_MENTIONS)


async def post_banner(bot: discord.Client, channel: discord.abc.Messageable, guild: discord.Guild, player: discord.abc.User | None = None,
                      mode: str = "idle", *, table: bool = False) -> discord.Message:
    """Saca un banner. Con `table`, una mesa propia para `player` (no es un banner fijo:
    se borra cuando deja de jugar)."""
    store = _store(bot)
    session = Session(guild.id, getattr(channel, "id", 0), table=table)
    if player is not None and mode != "idle":
        await _prepare_mode(bot, guild, session, player.id, mode)
        files = await _screen_files(session)
    else:
        files = await _idle_files(bot, guild)
    message = await channel.send(view=build_banner_view(guild, store, session), files=files, allowed_mentions=NO_MENTIONS)
    SESSIONS[message.id] = session
    if not table:
        store.add_banner(guild.id, message.channel.id, message.id)
    return message


def _active_panel(guild_id: int, user_id: int, exclude: int | None = None) -> tuple[int, Session] | None:
    """Dónde está jugando ya alguien (banner o mesa), si su turno sigue vivo."""
    for message_id, session in SESSIONS.items():
        if (message_id != exclude and session.guild_id == guild_id and session.player_id == user_id
                and session.mode != "idle" and (session.busy or _turn_left(session) > 0)):
            return message_id, session
    return None


async def _release_elsewhere(bot: discord.Client, guild: discord.Guild, user_id: int, exclude: int | None = None) -> str | None:
    """Abrir una partida nueva cierra la que tuviera abierta en otro sitio (una por persona):
    su mesa se borra o el banner queda libre. Un «10 o nada» pendiente se cobra solo.
    Devuelve un aviso si no se puede ahora (está en mitad de una tirada)."""
    found = _active_panel(guild.id, user_id, exclude=exclude)
    if found is None:
        return None
    message_id, old = found
    if old.busy:
        return "Espera a que termine tu tirada en la otra partida."
    store = _store(bot)
    while old.double:
        old.double -= 1
        _, amount = store.settle_double(guild.id, user_id, flip=False)
        store.add_history(guild.id, user_id, "reel", f"{gp.TICKET_MULT} o nada · cobra {amount} ec")
    if old.table:
        await _close_table(bot, guild, message_id, old)
        return None
    if old.mode == "bj" and old.player_id:
        _abandon_bj(store, guild.id, old.player_id)
    _to_idle(old)
    channel = guild.get_channel(old.channel_id)
    if channel is not None and hasattr(channel, "get_partial_message"):
        with suppress(discord.HTTPException):
            await _show(bot, guild, channel.get_partial_message(message_id), old)  # type: ignore[attr-defined]
    return None


async def _close_table(bot: discord.Client, guild: discord.Guild, message_id: int, session: Session,
                       message: discord.Message | discord.PartialMessage | None = None) -> None:
    """Cierra una mesa propia: se planta el blackjack a medias y se borra el mensaje."""
    if session.mode == "bj" and session.player_id:
        _abandon_bj(_store(bot), guild.id, session.player_id)
    SESSIONS.pop(message_id, None)
    if message is None:
        channel = guild.get_channel(session.channel_id)
        if channel is None or not hasattr(channel, "get_partial_message"):
            return
        message = channel.get_partial_message(message_id)  # type: ignore[attr-defined]
    with suppress(discord.HTTPException):
        await message.delete()


async def _open_table(interaction: discord.Interaction, mode: str) -> None:
    """El banner está ocupado: en vez de esperar, una mesa propia en el mismo canal."""
    guild = interaction.guild
    assert guild is not None
    await post_banner(interaction.client, interaction.channel, guild, interaction.user, mode, table=True)  # type: ignore[arg-type]


async def _prepare_mode(bot: discord.Client, guild: discord.Guild, session: Session, user_id: int, mode: str) -> None:
    store = _store(bot)
    cfg = store.config(guild.id)
    # Quien deja el blackjack con una mano a medias se planta solo.
    if session.mode == "bj" and session.player_id and (mode != "bj" or session.player_id != user_id):
        _abandon_bj(store, guild.id, session.player_id)
    if session.player_id != user_id:
        session.bet = gp.CASINO_BETS[1]  # cada persona empieza con la apuesta de siempre
        session.bj_bet = BJ_DEFAULT_BET
    session.mode, session.player_id = mode, user_id
    session.busy, session.double = False, 0
    session.last = None
    session.touched = time.monotonic()
    if mode == "reel":
        if store.has_free_spin(guild.id, user_id):
            session.last = "🎁 La primera tirada de cinta del día es gratis: pulsa **Tirar** y no gasta ninguna de las tuyas."
        still = await asyncio.to_thread(anim.render_roulette_still, cfg)
        session.screen = ("cinta.png", still)
    elif mode == "casino":
        still = await asyncio.to_thread(anim.render_casino_still)
        session.screen = ("ruleta.png", still)
    elif mode == "bj":
        hand = store.bj_hand(guild.id, user_id)
        if hand:  # una mano que se quedó a medias (p. ej. tras reiniciar el bot)
            animation = await anim_cache.render_now(anim.render_bj_focus, hand["player"], hand["dealer"], len(hand["player"]), hand["bet"])
            session.screen = ("blackjack.png", animation.still)
            session.last = "🃏 Tenías una mano a medias: sigue donde la dejaste."
        else:
            session.screen = ("blackjack.png", await asyncio.to_thread(anim.render_bj_still, session.bj_bet))
    else:
        still = await asyncio.to_thread(anim.render_star_still, cfg)
        session.screen = ("gacha.png", still)


# refresco de banners en reposo (apuestas, ganadores o config cambiados) -----------

_refresh_tasks: dict[int, asyncio.Task] = {}


def schedule_banner_refresh(bot: discord.Client, guild_id: int, delay: float = 3.0) -> None:
    """Agrupa cambios seguidos en una sola edición de los banners del servidor."""
    pending = _refresh_tasks.get(guild_id)
    if pending is not None and not pending.done():
        return

    async def _run() -> None:
        await asyncio.sleep(delay)
        guild = bot.get_guild(guild_id)
        if guild is not None:
            await refresh_banners(bot, guild)

    _refresh_tasks[guild_id] = asyncio.create_task(_run())


async def refresh_banners(bot: discord.Client, guild: discord.Guild) -> None:
    store = _store(bot)
    for banner in store.banners(guild.id):
        session = SESSIONS.get(banner["message_id"])
        if session is not None and session.mode != "idle":
            continue  # se pone al día al salir
        channel = guild.get_channel(banner["channel_id"])
        if not isinstance(channel, discord.abc.Messageable):
            store.remove_banner(guild.id, banner["message_id"])
            continue
        session = session or Session(guild.id, banner["channel_id"])
        try:
            await _show(bot, guild, channel.get_partial_message(banner["message_id"]), session)  # type: ignore[attr-defined]
        except discord.NotFound:
            store.remove_banner(guild.id, banner["message_id"])
        except discord.HTTPException:
            log.warning("No se pudo actualizar el banner %s", banner["message_id"], exc_info=True)


# ---------------------------------------------------------------------------
# Botones del banner


class BannerButton(discord.ui.DynamicItem[discord.ui.Button], template=r"noah:gp:(?P<action>[a-z]+)(?::(?P<arg>[a-z0-9]+))?"):
    def __init__(self, action: str, arg: str | None = None, *, label: str = "·", style: discord.ButtonStyle = discord.ButtonStyle.secondary, disabled: bool = False) -> None:
        custom_id = f"noah:gp:{action}" + (f":{arg}" if arg else "")
        super().__init__(discord.ui.Button(label=label, style=style, disabled=disabled, custom_id=custom_id))
        self.action = action
        self.arg = arg

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /) -> "BannerButton":
        _ = interaction
        return cls(match["action"], match["arg"], label=item.label or "·", style=item.style, disabled=item.disabled)

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await on_banner_button(interaction, self.action, self.arg)
        except Exception:
            log.exception("Error en el botón %s del gachapon", self.action)
            with suppress(discord.HTTPException):
                await _ephemeral(interaction, "❌ Algo ha fallado. Inténtalo de nuevo.")


def _turn_left(session: Session) -> int:
    return max(0, int(TURN_IDLE_SECONDS - (time.monotonic() - session.touched)))


async def on_banner_button(interaction: discord.Interaction, action: str, arg: str | None) -> None:
    guild, message, bot = interaction.guild, interaction.message, interaction.client
    if guild is None or message is None or not isinstance(interaction.user, discord.Member):
        return
    session = _session(message)
    user = interaction.user

    if action == "busy":
        await interaction.response.defer()
        return
    if action == "commands":  # botón de banners viejos
        await interaction.response.send_message(view=CommandsView(bot, guild, message, _is_admin(user)), ephemeral=True, allowed_mentions=NO_MENTIONS)
        return
    if action in ("results", "hist"):
        # «Resultados» es de todo el mundo; «Historial», de quien lo pulsa.
        who = None if action == "results" else user.id
        await interaction.response.send_message(view=build_history_view(guild, _store(bot), who), ephemeral=True, allowed_mentions=NO_MENTIONS)
        return
    if action == "bet":  # botón de banners viejos
        await _ephemeral(interaction, "Las apuestas están archivadas por ahora. Prueba el **Blackjack**.")
        return
    if action == "me":
        await interaction.response.defer()
        await _open_profile(bot, guild, message, session, user, interaction.channel)
        return
    if action == "back":
        if (session.mode == "profile" and session.player_id != user.id and _turn_left(session) > 0
                and not _is_admin(user)):
            await _ephemeral(interaction, "Es el perfil de otra persona. Si no lo usa en un rato, podrás volver tú.")
            return
        await interaction.response.defer()
        if session.mode == "profile":
            _to_idle(session)
        await _show(bot, guild, message, session)
        return
    if action == "news":
        await interaction.response.send_message(view=build_changelog_view(), ephemeral=True, allowed_mentions=NO_MENTIONS)
        return
    if action == "collection":  # botón de banners viejos (ahora con `.nachapon coleccion`)
        await interaction.response.send_message(view=CollectionView(bot, guild, user.id), ephemeral=True, allowed_mentions=NO_MENTIONS)
        return
    if action in ("casino", "bj", "reel", "gacha", "roulette"):
        # «roulette» es el botón de banners publicados antes de separar Ruleta y Cinta.
        await _enter(interaction, session, "reel" if action == "roulette" else action)
        return

    # A partir de aquí, solo quien tiene el turno.
    if session.mode == "idle":
        await _ephemeral(interaction, "Esta pantalla ya no está en partida. Pulsa **Ruleta**, **Cinta** o **Gacha**.")
        return
    if session.player_id != user.id and not (action == "exit" and _is_admin(user)):
        if action == "exit":
            await _ephemeral(interaction, "Solo puede salir quien está jugando.")
            return
        # Otra persona pulsa en una partida ajena: juega a la vez, en su propia mesa del mismo juego
        # (o se queda el banner si el turno ya estaba abandonado).
        await _enter(interaction, session, session.mode)
        return
    session.touched = time.monotonic()
    if action == "exit":
        if session.busy:
            await _ephemeral(interaction, "Espera a que termine la tirada.")
            return
        if session.double:
            await _ephemeral(interaction, "Primero decide el 10 o nada: cobrar o lanzar la moneda.")
            return
        await interaction.response.defer()
        if session.table:
            await _close_table(bot, guild, message.id, session, message)
            return
        if session.mode == "bj" and session.player_id:
            _abandon_bj(_store(bot), guild.id, session.player_id)
        _to_idle(session)
        await _show(bot, guild, message, session)
    elif action == "buy" and arg:
        await _confirm_buy(interaction, message, session, arg[0], int(arg[1:]))
    elif action == "offer":
        await _confirm_buy(interaction, message, session, "g", gp.PACK_SIZE)
    elif action == "spin":
        if arg == "x5":
            await _spin_multi(interaction, message, session)
        else:
            await _spin(interaction, message, session)
    elif action == "ticket":
        if arg == "x5":
            await _spin_multi(interaction, message, session, boosted=True)
        else:
            await _spin(interaction, message, session, boosted=True)
    elif action == "pull":
        await _pull(interaction, message, session, many=arg == "x5")
    elif action in ("cash", "flip"):
        await _double(interaction, message, session, flip=action == "flip")
    elif action == "sos":
        await _recharge(interaction, message, session)
    elif action in ("deal", "hit", "stand", "double"):
        await _blackjack(interaction, message, session, action)
    elif action == "amount":
        if session.busy:
            await interaction.response.defer()
            return
        coins = _store(bot).user(guild.id, user.id)["coins"]
        if session.mode == "bj":
            await interaction.response.send_modal(BlackjackBetModal(message, session, coins))
        else:
            await interaction.response.send_modal(CasinoBetModal(message, session, coins))
    elif action == "shop":
        if session.mode not in ("reel", "gacha") or session.busy:
            await interaction.response.defer()
            return
        kind = "r" if session.mode == "reel" else "g"
        await interaction.response.send_modal(BuyModal(message, session, kind, _store(bot).config(guild.id)))
    elif action == "play" and arg in ("red", "black", "green"):
        await _casino(interaction, message, session, arg)


async def _enter(interaction: discord.Interaction, session: Session, mode: str) -> None:
    guild, message, user = interaction.guild, interaction.message, interaction.user
    assert guild is not None and message is not None
    # Una partida por persona: la nueva cierra la que tuviera abierta en otro sitio.
    notice = await _release_elsewhere(interaction.client, guild, user.id, exclude=message.id)
    if notice:
        await _ephemeral(interaction, notice)
        return
    if session.mode != "idle" and session.player_id != user.id and (session.table or session.busy or _turn_left(session) > 0):
        # Ocupado por otra persona (o es la mesa de otro): se juega a la vez, cada uno en su mesa.
        await interaction.response.defer()
        await _open_table(interaction, mode)
        return
    if session.busy:
        await _ephemeral(interaction, "Espera a que termine la tirada.")
        return
    await interaction.response.defer()
    await _prepare_mode(interaction.client, guild, session, user.id, mode)
    await _show(interaction.client, guild, message, session)


async def _confirm_buy(interaction: discord.Interaction, banner: discord.Message, session: Session, kind: str, amount: int) -> None:
    guild = interaction.guild
    assert guild is not None
    store = _store(interaction.client)
    cfg = store.config(guild.id)
    if kind not in ("r", "g") or not 1 <= amount <= gp.MAX_BUY:
        await _ephemeral(interaction, f"Puedes comprar de 1 a {gp.MAX_BUY} tiradas de una vez.")
        return
    price = gp.pack_price(kind, amount, cfg)
    coins = store.user(guild.id, interaction.user.id)["coins"]
    what = f"{amount} {'tirada' if amount == 1 else 'tiradas'} de {'cinta' if kind == 'r' else 'gacha'}"
    if kind == "g" and amount == gp.PACK_SIZE:
        what = f"🔥 Oferta: {what} (sueltas costarían {amount * gp.PULL_PRICE} ec)"
    rows = [("Precio", f"{price} ec")]
    if kind == "g" and amount >= gp.PACK_SIZE:
        packs = amount // gp.PACK_SIZE
        rows.append(("Oferta", f"{packs * gp.PACK_SIZE} a {gp.PACK_PRICE} ec cada {gp.PACK_SIZE}"))
    rows += [("Tienes", f"{coins} ec"), ("Te quedan", f"{coins - price} ec") if coins >= price else ("Te faltan", f"{price - coins} ec")]
    view = ConfirmView(
        interaction.user.id,
        title="🛒 Confirmar compra",
        body=f"**{what}**",
        rows=rows,
        confirm_label=f"Comprar por {price} ec",
        can_confirm=coins >= price,
    )

    async def _do(button_interaction: discord.Interaction) -> None:
        error = store.buy(guild.id, button_interaction.user.id, kind, amount)
        if error:
            await button_interaction.response.edit_message(view=ConfirmView.result(f"❌ {error}", RED))
            return
        await button_interaction.response.edit_message(view=ConfirmView.result(f"✅ Comprado: {what}.", GREEN))
        if session.player_id == button_interaction.user.id and session.mode != "idle":
            with suppress(discord.HTTPException):
                await banner.edit(view=build_banner_view(guild, store, session), allowed_mentions=NO_MENTIONS)

    view.on_confirm = _do
    await interaction.response.send_message(view=view, ephemeral=True)


async def _buy_now(interaction: discord.Interaction, banner: discord.Message, session: Session, kind: str, amount: int) -> None:
    """Compra desde el formulario: escribir el número y enviarlo ya es confirmar.
    No hay mensaje aparte: el banner enseña al momento los ecos y tiradas nuevas."""
    guild = interaction.guild
    assert guild is not None
    store = _store(interaction.client)
    error = store.buy(guild.id, interaction.user.id, kind, amount)
    if error:
        await _ephemeral(interaction, f"❌ {error}")
        return
    await interaction.response.defer()
    if session.player_id == interaction.user.id and session.mode != "idle":
        session.touched = time.monotonic()
        with suppress(discord.HTTPException):
            await banner.edit(view=build_banner_view(guild, store, session), allowed_mentions=NO_MENTIONS)


REEL_UNITS = {
    "spins": ("tirada de cinta", "tiradas de cinta"),
    "gacha": ("tirada de gacha", "tiradas de gacha"),
    "pity": ("de pity", "de pity"),
    "recharge": ("recarga de emergencia", "recargas de emergencia"),
}


def _roulette_line(cfg: dict[str, Any], roll: dict[str, Any]) -> str:
    """Una línea con lo que ha dado una tirada de cinta (premio y rareza)."""
    reward, given = roll["reward"], roll["given"]
    mult = int(given.get("mult", 1))
    kind = reward["kind"]
    tag = _rarity_tag(cfg, reward["rarity"])
    if kind == "coins" or (kind == "object" and not given.get("object")):
        text = f"{tag} · **+{given.get('coins', 0)} ec**"
    elif kind in REEL_UNITS:
        n = int(reward.get("n", 1)) * mult
        one, many = REEL_UNITS[kind]
        text = f"{tag} · **+{n} {one if n == 1 else many}**"
    elif kind == "ticket":
        text = f"{tag} · **🚀 Boosted Ticket**"
    elif kind == "don":
        text = f"{tag} · **{gp.TICKET_MULT} o nada**"
    elif kind == "object":
        text = f"{tag} · **◆ {given['name']}** · {given['set']}"
        text += " · ¡nuevo!" if given["new"] else f" · repetido, **+{given['coins']} ec**"
    else:
        text = f"{tag} · **{reward.get('icon', '🎁')} {reward.get('name', 'Premio')}** · un admin te lo dará"
    if roll.get("boost"):
        text += f" · 🚀 boost +{roll['shift']}"
    return text


def _object_reveal(store: gp.GachaponStore, cfg: dict[str, Any], roll: dict[str, Any]) -> dict[str, Any] | None:
    """Si la tirada de cinta da un objeto, lo que enseña la carta al darse la vuelta."""
    given = roll["given"]
    if roll["reward"]["kind"] != "object" or not given.get("object"):
        return None
    return {"id": given["object"], "name": given["name"], "set": given.get("set", ""),
            "rarity": roll["reward"]["rarity"], "image": store.object_image(given["object"])}


def _roulette_result_text(cfg: dict[str, Any], roll: dict[str, Any], pity_added: float) -> str:
    reward, given = roll["reward"], roll["given"]
    lines = [_roulette_line(cfg, roll)]
    kind = reward["kind"]
    if int(given.get("mult", 1)) > 1:
        lines.append(f"-# 🚀 Boosted Ticket: todo ×{gp.TICKET_MULT}.")
    if roll.get("boost"):
        lines.append(f"-# ¡Boost! La cinta se ha empujado {_plural(roll['shift'], 'casilla', 'casillas')} a la derecha.")
    if kind == "don":
        lines.append(f"-# Cobras {cfg['spin_price']} ec o lanzas la moneda: cara, **Boosted Ticket** (tu próxima tirada ×{gp.TICKET_MULT}); cruz, nada.")
    elif kind == "ticket":
        lines.append(f"-# Tu próxima tirada con él vale ×{gp.TICKET_MULT}. Úsalo con el botón **Boosted Ticket**.")
    elif kind == "recharge":
        lines.append(f"-# Úsala cuando tengas menos de {gp.RECHARGE_BELOW} ec: te da {gp.RECHARGE_AMOUNT} ec (botón 🔋 o `.nachapon recarga`).")
    elif kind == "object" and given.get("object") and given["new"]:
        lines.append("-# ¡Objeto nuevo para tu colección! Míralo con `.nachapon coleccion`.")
    if pity_added:
        lines.append(f"-# +{gp_fmt(pity_added)} de pity en el gacha por apostar hoy")
    return "\n".join(lines)


def _reel_history(cfg: dict[str, Any], roll: dict[str, Any]) -> str:
    reward, given = roll["reward"], roll["given"]
    mult = int(given.get("mult", 1))
    if reward["kind"] == "object" and given.get("object"):
        text = f"◆ {given['name']}" + ("" if given["new"] else f" (repetido, {given['coins']} ec)")
    elif reward["kind"] == "coins" or reward["kind"] == "object":
        text = f"{given.get('coins', 0)} ec"
    elif reward["kind"] in REEL_UNITS:
        n = int(reward.get("n", 1)) * mult
        one, many = REEL_UNITS[reward["kind"]]
        text = f"+{n} {one if n == 1 else many}"
    else:
        text = gp.roulette_name(cfg, reward)
    if mult > 1:
        text += f" · 🚀 ×{mult}"
    if roll.get("boost"):
        text += f" · boost +{roll['shift']}"
    return text


def _reel_summary(cfg: dict[str, Any], rolls: list[dict[str, Any]]) -> str:
    """«+38 ec · +2 tiradas · 1 objeto · Boosted Ticket»: lo que da la tirada ×5 en total."""
    coins = sum(int(r["given"].get("coins", 0)) for r in rolls)
    counts: dict[str, int] = {}
    for roll in rolls:
        kind = roll["reward"]["kind"]
        if kind in REEL_UNITS:
            counts[kind] = counts.get(kind, 0) + int(roll["reward"].get("n", 1)) * int(roll["given"].get("mult", 1))
        elif kind in ("object", "ticket", "don", "item") and not (kind == "object" and not roll["given"].get("object")):
            counts[kind] = counts.get(kind, 0) + 1
    parts = [f"+{coins} ec"] if coins else []
    names = {"spins": ("tirada", "tiradas"), "gacha": ("gacha", "gachas"), "pity": ("de pity", "de pity"),
             "recharge": ("recarga", "recargas"), "object": ("objeto", "objetos"), "ticket": ("Boosted Ticket", "Boosted Tickets"),
             "don": (f"{gp.TICKET_MULT} o nada", f"{gp.TICKET_MULT} o nada"), "item": ("premio especial", "premios especiales")}
    for kind, (one, many) in names.items():
        if counts.get(kind):
            n = counts[kind]
            parts.append(f"+{n} {one if n == 1 else many}" if kind in REEL_UNITS else f"{n} {one if n == 1 else many}" if n > 1 else one)
    return " · ".join(parts) or "¡Suerte la próxima!"


async def _play(interaction: discord.Interaction, message: discord.Message, session: Session, animation: anim.Animation, gif_name: str) -> None:
    """Pone el GIF en la pantalla, espera a que termine y deja la imagen final."""
    session.screen = (gif_name, animation.gif)
    await message.edit(view=build_banner_view(interaction.guild, _store(interaction.client), session), attachments=await _screen_files(session))  # type: ignore[arg-type]
    # Discord tarda en bajar el GIF a cada móvil/PC: margen según lo que pese, para que no
    # se cambie por la imagen final antes de que a la gente le haya dado tiempo a verlo.
    await asyncio.sleep(animation.duration_ms / 1000 + 1.5 + len(animation.gif) / 1_000_000)
    session.screen = (gif_name.replace(".gif", ".png"), animation.still)


def _freeze(session: Session, store: gp.GachaponStore, guild_id: int, user_id: int, *, spent: int = 0) -> None:
    """Congela lo que se ve del saldo (ecos y tiradas) hasta que acabe la animación,
    para que el premio no se vea en «Tienes X ec» antes de tiempo. `spent`: lo que ya cuesta la jugada."""
    shown = dict(store.user(guild_id, user_id))
    shown["coins"] = max(0, int(shown["coins"]) - spent)
    session.shown = shown


async def _start(interaction: discord.Interaction, session: Session) -> bool:
    """Comprueba que se puede jugar ahora mismo (sin tirada en marcha ni 10 o nada pendiente)."""
    if session.busy:
        await _ephemeral(interaction, "Espera a que termine la tirada.")
        return False
    if session.double:
        await _ephemeral(interaction, "Primero decide el 10 o nada.")
        return False
    return True


async def _finish(bot: discord.Client, guild: discord.Guild, message: discord.Message, session: Session) -> None:
    session.busy, session.shown = False, None
    session.touched = time.monotonic()
    with suppress(discord.HTTPException):
        await _show(bot, guild, message, session)


async def _spin(interaction: discord.Interaction, message: discord.Message, session: Session, *, boosted: bool = False) -> None:
    guild, bot = interaction.guild, interaction.client
    assert guild is not None
    store = _store(bot)
    if not await _start(interaction, session):
        return
    # La gratis del día va primero y no gasta tiradas compradas (el Boosted Ticket no la toca).
    free = not boosted and store.take_free_spin(guild.id, interaction.user.id)
    if not free and not store.take_token(guild.id, interaction.user.id, "x" if boosted else "r"):
        await _ephemeral(interaction, "No tienes Boosted Tickets." if boosted else "No te quedan tiradas de cinta. Compra con los botones.")
        return
    _freeze(session, store, guild.id, interaction.user.id)
    session.busy, session.last = True, None
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))
    try:
        pity_added = store.claim_daily_pity(guild.id, interaction.user.id)
        roll = store.roll_roulette(guild.id, interaction.user.id, boosted=boosted)
        reward, cfg = roll["reward"], roll["config"]
        mult = int(roll["given"].get("mult", 1))
        animation = await anim_cache.reel(guild.id, cfg, reward, boost=roll["boost"], shift=roll["shift"] or 0, mult=mult,
                                          reveal=_object_reveal(store, cfg, roll))
        await _play(interaction, message, session, animation, "cinta.gif")
        session.double = 1 if reward["kind"] == "don" else 0
        session.last = _roulette_result_text(cfg, roll, pity_added)
        if reward["kind"] != "don":  # el 10 o nada se apunta al decidir
            store.add_history(guild.id, interaction.user.id, "reel", _reel_history(cfg, roll))
        if boosted:
            await _announce(message.channel, f"🚀 <@{interaction.user.id}> ha usado un Boosted Ticket en la cinta: **{_reel_history(cfg, roll)}**.", interaction.user.id)
        elif reward["kind"] in ("gacha", "item", "object", "ticket") and gp.is_rare(cfg, reward["rarity"]):
            await _announce(message.channel, f"🎰 <@{interaction.user.id}> ha sacado **{_reel_history(cfg, roll)}** en la cinta.", interaction.user.id)
    finally:
        await _finish(bot, guild, message, session)


async def _spin_multi(interaction: discord.Interaction, message: discord.Message, session: Session, *, boosted: bool = False) -> None:
    """Tirar ×5 en la cinta: hasta 5 tiradas de golpe, que se giran como cartas.
    Con `boosted`, 5 Boosted Tickets de golpe (solo si tienes 5 o más)."""
    guild, bot = interaction.guild, interaction.client
    assert guild is not None
    store = _store(bot)
    if not await _start(interaction, session):
        return
    if boosted and int(store.user(guild.id, interaction.user.id).get("x_tokens", 0)) < gp.MULTI_MAX:
        await _ephemeral(interaction, f"Necesitas {gp.MULTI_MAX} Boosted Tickets para tirarlos de golpe.")
        return
    free = 0 if boosted else int(store.take_free_spin(guild.id, interaction.user.id))
    count = free + store.take_tokens(guild.id, interaction.user.id, "x" if boosted else "r", gp.MULTI_MAX - free)
    if not count:
        await _ephemeral(interaction, "No tienes Boosted Tickets." if boosted else "No te quedan tiradas de cinta. Compra con los botones.")
        return
    _freeze(session, store, guild.id, interaction.user.id)
    session.busy, session.last = True, None
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))
    try:
        pity_added = store.claim_daily_pity(guild.id, interaction.user.id)
        rolls = [store.roll_roulette(guild.id, interaction.user.id, boosted=boosted) for _ in range(count)]
        cfg = rolls[-1]["config"]
        # En el GIF solo lo que se gana en total (un «×5» grande parecería un multiplicador).
        render = functools.partial(anim.render_super_reel, reveals=[_object_reveal(store, cfg, roll) for roll in rolls])
        animation = await anim_cache.render_now(render, cfg, rolls, _reel_summary(cfg, rolls), "")
        await _play(interaction, message, session, animation, "cinta.gif")
        session.double = sum(1 for roll in rolls if roll["reward"]["kind"] == "don")
        head = f"**🚀 Boosted Ticket ×{count}** · todo ×{gp.TICKET_MULT}" if boosted else f"**Tirada ×{count}**"
        lines = [head] + [_roulette_line(cfg, roll) for roll in rolls]
        if session.double:
            lines.append(f"-# {_plural(session.double, 'premio', 'premios')} de **{gp.TICKET_MULT} o nada**: cobra {cfg['spin_price']} ec o lanza la moneda (Boosted Ticket o nada).")
        if pity_added:
            lines.append(f"-# +{gp_fmt(pity_added)} de pity en el gacha por apostar hoy")
        session.last = "\n".join(lines)
        for roll in rolls:
            if roll["reward"]["kind"] != "don":
                store.add_history(guild.id, interaction.user.id, "reel", _reel_history(cfg, roll))
        best = max(rolls, key=lambda r: gp.rarity_level(cfg, r["reward"]["rarity"]))
        if boosted:
            await _announce(message.channel, f"🚀 <@{interaction.user.id}> ha usado {count} Boosted Tickets de golpe en la cinta: **{_reel_summary(cfg, rolls)}**.", interaction.user.id)
        elif best["reward"]["kind"] in ("gacha", "item", "object", "ticket") and gp.is_rare(cfg, best["reward"]["rarity"]):
            await _announce(message.channel, f"🎰 <@{interaction.user.id}> ha sacado **{_reel_history(cfg, best)}** en una tirada ×{count} de la cinta.", interaction.user.id)
    finally:
        await _finish(bot, guild, message, session)


async def _double(interaction: discord.Interaction, message: discord.Message, session: Session, *, flip: bool) -> None:
    """10 o nada: cobrar el precio de la tirada o lanzar la moneda por un Boosted Ticket."""
    guild, bot = interaction.guild, interaction.client
    assert guild is not None
    store = _store(bot)
    if not session.double or session.busy:
        await _ephemeral(interaction, "No hay ningún 10 o nada pendiente.")
        return
    session.double -= 1
    cfg = store.config(guild.id)
    left = f"\n-# Te {'queda' if session.double == 1 else 'quedan'} {session.double} por decidir." if session.double else ""
    if not flip:
        _, amount = store.settle_double(guild.id, interaction.user.id, flip=False)
        session.last = f"**{gp.TICKET_MULT} o nada** · cobras **+{amount} ec**{left}"
        store.add_history(guild.id, interaction.user.id, "reel", f"{gp.TICKET_MULT} o nada · cobra {amount} ec")
        await interaction.response.edit_message(view=build_banner_view(guild, store, session))
        return
    _freeze(session, store, guild.id, interaction.user.id)
    session.busy = True
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))
    try:
        won, _ = store.settle_double(guild.id, interaction.user.id, flip=True)
        animation = await anim_cache.coin(guild.id, cfg, won)
        await _play(interaction, message, session, animation, "moneda.gif")
        if won:
            session.last = (f"**{gp.TICKET_MULT} o nada** · ¡cara! Te llevas un **🚀 Boosted Ticket**: "
                            f"tu próxima tirada de cinta con él vale ×{gp.TICKET_MULT}.{left}")
            store.add_history(guild.id, interaction.user.id, "reel", f"{gp.TICKET_MULT} o nada · ¡Boosted Ticket!")
            await _announce(message.channel, f"🚀 <@{interaction.user.id}> ha ganado un **Boosted Ticket** en el {gp.TICKET_MULT} o nada.", interaction.user.id)
        else:
            session.last = f"**{gp.TICKET_MULT} o nada** · cruz: **nada**. Otra vez será.{left}"
            store.add_history(guild.id, interaction.user.id, "reel", f"{gp.TICKET_MULT} o nada · nada")
    finally:
        await _finish(bot, guild, message, session)


async def _recharge(interaction: discord.Interaction, message: discord.Message, session: Session) -> None:
    guild = interaction.guild
    assert guild is not None
    store = _store(interaction.client)
    error = store.use_recharge(guild.id, interaction.user.id)
    if error:
        await _ephemeral(interaction, f"❌ {error}")
        return
    session.last = f"🔋 **Recarga de emergencia** · **+{gp.RECHARGE_AMOUNT} ec**"
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))


CASINO_LABELS = {"red": "Rojo", "black": "Negro", "green": "Verde"}
CASINO_DOTS = {"red": "🔴", "black": "⚫", "green": "🟢"}


async def _casino(interaction: discord.Interaction, message: discord.Message, session: Session, color: str) -> None:
    guild, bot = interaction.guild, interaction.client
    assert guild is not None
    store = _store(bot)
    if session.busy:
        await _ephemeral(interaction, "Espera a que termine la tirada.")
        return
    before = store.user(guild.id, interaction.user.id)["coins"]
    result = store.play_casino(guild.id, interaction.user.id, color, session.bet)
    if "error" in result:
        await _ephemeral(interaction, f"❌ {result['error']}")
        return
    _freeze(session, store, guild.id, interaction.user.id)
    session.shown["coins"] = max(0, int(before) - int(result["amount"]))  # type: ignore[index]
    session.busy, session.last = True, None
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))
    try:
        pity_added = store.claim_daily_pity(guild.id, interaction.user.id)
        animation = await anim_cache.casino(result["number"])
        await _play(interaction, message, session, animation, "ruleta.gif")
        number, landed = result["number"], result["color"]
        head = f"{CASINO_DOTS[landed]} **{number} · {CASINO_LABELS[landed]}**"
        if result["won"]:
            session.last = f"{head} · ganas **+{result['payout']} ec**"
        else:
            session.last = f"{head} · pierdes {result['amount']} ec"
        session.last += f"\n-# Apostaste {result['amount']} ec a {CASINO_LABELS[color].lower()}"
        outcome = f"gana {result['payout']} ec" if result["won"] else f"pierde {result['amount']} ec"
        store.add_history(guild.id, interaction.user.id, "casino", f"{CASINO_DOTS[landed]} {number} · {result['amount']} ec a {CASINO_LABELS[color].lower()} · {outcome}")
        if pity_added:
            session.last += f" · +{gp_fmt(pity_added)} de pity en el gacha por apostar hoy"
        if result["won"] and color == "green":
            await _announce(message.channel, f"🟢 <@{interaction.user.id}> ha acertado el verde en la ruleta: **+{result['payout']} ec**.", interaction.user.id)
    finally:
        session.busy, session.shown = False, None
        session.touched = time.monotonic()
        with suppress(discord.HTTPException):
            await _show(bot, guild, message, session)


def _server_names(guild: discord.Guild) -> tuple[list[str], list[str]]:
    """Gente y canales del servidor, para inventar etiquetas («El rey de la cartelera»)."""
    people = [m.display_name for m in guild.members if not m.bot][:300]
    channels = [c.name for c in guild.text_channels][:150]
    return people, channels


def _gacha_label(result: dict[str, Any]) -> str:
    """Nombre que sale en la tarjeta (los objetos llevan su saga)."""
    return gobj.object_label(result) if result.get("object") else result["name"]


def _gacha_line(cfg: dict[str, Any], result: dict[str, Any]) -> str:
    text = f"{_rarity_tag(cfg, result['rarity'])} · **{result['icon']} {result['name']}**"
    if result.get("object"):
        text += f" · {result['set']}"
    if result.get("cosmetic") or result.get("object"):
        text += " · ¡nuevo!" if result.get("new") else f" · repetido, **+{result['coins']} ec**"
    elif result["coins"]:
        text += f" · +{result['coins']} ec"
    return text


def _gacha_history(cfg: dict[str, Any], result: dict[str, Any]) -> str:
    return f"{result['icon']} {_gacha_label(result)} · {gp.rarity(cfg, result['rarity'])['name']}"


def _gacha_card(store: gp.GachaponStore, cfg: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Una carta de la súper tirada ×5 del gacha."""
    rar = gp.rarity(cfg, result["rarity"])
    plain_coins = result["coins"] and not (result.get("object") or result.get("cosmetic"))
    return {
        "rarity": result["rarity"], "big": f"+{result['coins']}" if plain_coins else "",
        "name": result["name"], "sub": result.get("set") or rar["name"],
        "image": store.object_image(result["object"]) if result.get("object") else None,
    }


async def _pull(interaction: discord.Interaction, message: discord.Message, session: Session, *, many: bool = False) -> None:
    """Una tirada de gacha o, con `many`, Tirar ×5 (hasta 5 de golpe, como cartas)."""
    guild, bot = interaction.guild, interaction.client
    assert guild is not None
    store = _store(bot)
    if not await _start(interaction, session):
        return
    count = store.take_tokens(guild.id, interaction.user.id, "g", gp.MULTI_MAX if many else 1)
    if not count:
        await _ephemeral(interaction, f"No te quedan tiradas de gacha. Compra 1 ({gp.PULL_PRICE} ec) o la oferta de {gp.PACK_SIZE} ({gp.PACK_PRICE} ec).")
        return
    _freeze(session, store, guild.id, interaction.user.id)
    session.busy, session.last = True, None
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))
    try:
        names = _server_names(guild)
        results = [store.roll_gacha(guild.id, interaction.user.id, names=names) for _ in range(count)]
        cfg = results[-1]["config"]
        if many and count == gp.MULTI_MAX:
            store.track_event(guild.id, interaction.user.id, "gacha_multi")
        if many:
            pulls = [_gacha_card(store, cfg, result) for result in results]
            animation = await anim_cache.render_now(anim.render_super_gacha, cfg, pulls)
            await _play(interaction, message, session, animation, "gacha.gif")
            lines = [f"**Tirada ×{count}**"] + [_gacha_line(cfg, result) for result in results]
            lines.append(f"-# Pity {gp_fmt(results[-1]['pity'])}/{cfg['hard_pity']}")
        else:
            result = results[0]
            image = store.object_image(result["object"]) if result.get("object") else None
            animation = await anim_cache.star(guild.id, cfg, result["rarity"], _gacha_label(result), image)
            await _play(interaction, message, session, animation, "gacha.gif")
            lines = [_gacha_line(cfg, result)]
            if result.get("new"):
                if result.get("object"):
                    lines.append("-# ¡Objeto nuevo para tu colección! Míralo con `.nachapon coleccion` o en tu inventario.")
                elif result.get("slot") == "title":
                    lines.append("-# ¡Etiqueta nueva! Póntela con **Personalizar** en tu perfil.")
                else:
                    lines.append("-# ¡Nuevo cosmético! Equípalo con **Personalizar** en tu perfil.")
            elif result.get("cosmetic") or result.get("object"):
                lines.append("-# Ya lo tenías: se convierte en ecos.")
        for result in results:
            store.add_history(guild.id, interaction.user.id, "gacha", _gacha_history(cfg, result))
        if any(result["rarity"] == gp.DEST_ID for result in results):
            lines.append("-# ¡Destacado! Ya sales en el banner.")
            await _grant_banner_role(guild, interaction.user, cfg)
            await _announce(message.channel, f"✦ <@{interaction.user.id}> ha ganado **{cfg['banner_name']}** en el gachapon.", interaction.user.id)
            schedule_banner_refresh(bot, guild.id, delay=1)
        else:
            top = [r for r in results if gp.rarity_level(cfg, r["rarity"]) >= len(cfg["rarities"]) - 1]
            if top:
                await _announce(message.channel, f"✨ <@{interaction.user.id}> ha sacado **{_gacha_label(top[0])}** ({gp.rarity(cfg, top[0]['rarity'])['name']}) en el gacha.", interaction.user.id)
        session.last = "\n".join(lines)
    finally:
        await _finish(bot, guild, message, session)


# ---------------------------------------------------------------------------
# Blackjack


def _bj_net(hand: dict[str, Any]) -> int:
    return int(hand["payout"]) - int(hand["bet"])


def _bj_outcome(hand: dict[str, Any]) -> str:
    net = _bj_net(hand)
    return f"gana {net} ec" if net > 0 else "recupera la apuesta" if net == 0 else f"pierde {-net} ec"


def _abandon_bj(store: gp.GachaponStore, guild_id: int, user_id: int) -> None:
    """Turno abandonado con la mano a medias: se planta sola y se paga lo que toque."""
    hand = store.bj_abandoned(guild_id, user_id)
    if hand:
        store.add_history(guild_id, user_id, "bj", f"Se planta solo · {bj.describe(hand)} · {_bj_outcome(hand)}")


async def _blackjack(interaction: discord.Interaction, message: discord.Message, session: Session, action: str) -> None:
    """Repartir, pedir, plantarse o doblar. Mientras juegas, «Foco» (tu mano en grande);
    cuando juega el crupier, «Duelo» (las dos manos frente a frente)."""
    guild, bot = interaction.guild, interaction.client
    assert guild is not None
    store = _store(bot)
    if session.mode != "bj":
        await interaction.response.defer()
        return
    if session.busy:
        await _ephemeral(interaction, "Espera a que terminen de repartir.")
        return
    before = store.bj_hand(guild.id, interaction.user.id)
    coins_before = int(store.user(guild.id, interaction.user.id)["coins"])
    if action == "deal":
        hand = store.bj_deal(guild.id, interaction.user.id, session.bj_bet)
    else:
        hand = store.bj_action(guild.id, interaction.user.id, action)
    if "error" in hand:
        await _ephemeral(interaction, f"❌ {hand['error']}")
        return
    # Lo apostado ya se ve descontado; lo ganado, cuando acaba el reparto.
    stake = int(hand["bet"]) - (int(before["bet"]) if before and action != "deal" else 0)
    _freeze(session, store, guild.id, interaction.user.id)
    session.shown["coins"] = max(0, coins_before - stake)  # type: ignore[index]
    session.busy, session.last = True, None
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))
    try:
        if hand["done"]:
            net = _bj_net(hand)
            big = f"+{net} ec" if net > 0 else "±0" if net == 0 else f"−{-net} ec"
            animation = await anim_cache.render_now(anim.render_bj_duel, hand["player"], hand["dealer"], hand["result"], big, bj.headline(hand))
            await _play(interaction, message, session, animation, "blackjack.gif")
            mark = "🏆" if net > 0 else "🤝" if net == 0 else "💀"
            money = f"**+{net} ec**" if net > 0 else "recuperas la apuesta" if net == 0 else f"**−{-net} ec**"
            session.last = f"{mark} **{bj.describe(hand)}** · {money}"
            if bj.instant(hand) and hand["result"] == "blackjack":
                session.last = f"{mark} **¡Blackjack de salida!** · te devuelve **×1,9** ({hand['payout']} ec)"
            if hand["doubled"]:
                session.last += "\n-# Doblaste la apuesta."
            if bj.instant(hand) and hand["result"] != "blackjack":
                session.last += "\n-# Blackjack de salida: la mano se decide al repartir, sin pedir ni plantarte."
            elif bj.is_natural(hand["dealer"]) and hand["result"] == "lose":
                session.last += "\n-# El crupier tenía blackjack de salida: se descubre al final, y gana a cualquier mano salvo a otro blackjack de salida."
            store.add_history(guild.id, interaction.user.id, "bj", f"{bj.describe(hand)} · {hand['bet']} ec · {_bj_outcome(hand)}")
            if hand["result"] == "blackjack":
                await _announce(message.channel, f"🂡 <@{interaction.user.id}> ha sacado **blackjack** de salida: **+{net} ec**.", interaction.user.id)
        else:
            new_from = 0 if before is None else len(before["player"])
            animation = await anim_cache.render_now(anim.render_bj_focus, hand["player"], hand["dealer"], new_from, hand["bet"])
            await _play(interaction, message, session, animation, "blackjack.gif")
            value, soft = bj.total(hand["player"])
            session.last = f"🃏 Tienes **{value}**{' (blando)' if soft else ''} · el crupier enseña **{bj.rank(hand['dealer'][0])}**"
    finally:
        await _finish(bot, guild, message, session)


async def _announce(channel: discord.abc.Messageable, text: str, user_id: int) -> None:
    with suppress(discord.HTTPException):
        await channel.send(text, allowed_mentions=discord.AllowedMentions(users=[discord.Object(user_id)]))


async def _grant_banner_role(guild: discord.Guild, member: discord.abc.User, cfg: dict[str, Any]) -> None:
    role_id = cfg.get("banner_role_id")
    if not role_id or not isinstance(member, discord.Member):
        return
    role = guild.get_role(int(role_id))
    if role is None:
        return
    with suppress(discord.HTTPException):
        await member.add_roles(role, reason="Gachapon: premio destacado")


# ---------------------------------------------------------------------------
# Comprar, cantidad de la ruleta e historial


def _parse_day(text: str, today: date) -> date | None:
    """«hoy», «mañana», «14/12/2026», «14/12» (este año, o el que viene si ya pasó) o «2026-12-14»."""
    text = text.strip().lower()
    if text in ("hoy", "today"):
        return today
    if text in ("mañana", "manana", "tomorrow"):
        return today + timedelta(days=1)
    try:
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", text):
            year, month, day = map(int, text.split("-"))
            return date(year, month, day)
        match = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2}|\d{4}))?", text)
        if match is None:
            return None
        day, month = int(match[1]), int(match[2])
        if match[3]:
            year = int(match[3])
            return date(year + 2000 if year < 100 else year, month, day)
        value = date(today.year, month, day)
        return value if value >= today else date(today.year + 1, month, day)
    except ValueError:
        return None


def _parse_int(text: str) -> int | None:
    try:
        # Acepta «50», «50 ec», «50 ecos» y el antiguo «50p».
        return int(re.sub(r"\s*(ecos?|ec|p)\s*$", "", text.strip().lower()))
    except ValueError:
        return None


class CasinoBetModal(discord.ui.Modal, title="Apuesta de la ruleta"):
    def __init__(self, banner: discord.Message, session: Session, coins: int) -> None:
        super().__init__(timeout=300)
        self.banner, self.session = banner, session
        self.amount_input = discord.ui.TextInput(max_length=5, default=str(session.bet), placeholder="25")
        self.add_item(discord.ui.Label(
            text="¿Cuánto quieres apostar?",
            description=f"Tienes {coins} ec. De 1 a {gp.CASINO_MAX_BET} ec por tirada.",
            component=self.amount_input,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        amount = _parse_int(self.amount_input.value)
        if amount is None or not 1 <= amount <= gp.CASINO_MAX_BET:
            await _ephemeral(interaction, f"Escribe un número de 1 a {gp.CASINO_MAX_BET}, por ejemplo 25.")
            return
        if self.session.mode != "casino" or self.session.player_id != interaction.user.id:
            await _ephemeral(interaction, "Ya no es tu turno en la ruleta.")
            return
        self.session.bet = amount
        self.session.touched = time.monotonic()
        await interaction.response.defer()
        with suppress(discord.HTTPException):
            await self.banner.edit(view=build_banner_view(guild, _store(interaction.client), self.session), allowed_mentions=NO_MENTIONS)


class BlackjackBetModal(discord.ui.Modal, title="Apuesta del blackjack"):
    def __init__(self, banner: discord.Message, session: Session, coins: int) -> None:
        super().__init__(timeout=300)
        self.banner, self.session = banner, session
        self.amount_input = discord.ui.TextInput(max_length=5, default=str(session.bj_bet), placeholder="10")
        self.add_item(discord.ui.Label(
            text="¿Cuánto apuestas por mano?",
            description=f"Tienes {coins} ec. De 1 a {gp.BJ_MAX_BET} ec. Doblar pide otra vez lo mismo.",
            component=self.amount_input,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        amount = _parse_int(self.amount_input.value)
        if amount is None or not 1 <= amount <= gp.BJ_MAX_BET:
            await _ephemeral(interaction, f"Escribe un número de 1 a {gp.BJ_MAX_BET}, por ejemplo 10.")
            return
        if self.session.mode != "bj" or self.session.player_id != interaction.user.id:
            await _ephemeral(interaction, "Ya no es tu turno en el blackjack.")
            return
        self.session.bj_bet = amount
        self.session.touched = time.monotonic()
        await interaction.response.defer()
        with suppress(discord.HTTPException):
            await self.banner.edit(view=build_banner_view(guild, _store(interaction.client), self.session), allowed_mentions=NO_MENTIONS)


class BuyModal(discord.ui.Modal, title="Comprar tiradas"):
    def __init__(self, banner: discord.Message, session: Session, kind: str, cfg: dict[str, Any]) -> None:
        super().__init__(timeout=300)
        self.banner, self.session, self.kind = banner, session, kind
        if kind == "r":
            price = f"{cfg['spin_price']} ec cada una."
        else:
            price = f"{gp.PULL_PRICE} ec cada una; oferta: cada {gp.PACK_SIZE} cuestan {gp.PACK_PRICE} ec."
        self.amount_input = discord.ui.TextInput(max_length=3, default="1")
        self.add_item(discord.ui.Label(
            text=f"¿Cuántas tiradas de {'cinta' if kind == 'r' else 'gacha'}?",
            description=f"{price} Se cobra al enviar.",
            component=self.amount_input,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        amount = _parse_int(self.amount_input.value)
        if amount is None or not 1 <= amount <= gp.MAX_BUY:
            await _ephemeral(interaction, f"Escribe un número de 1 a {gp.MAX_BUY}.")
            return
        await _buy_now(interaction, self.banner, self.session, self.kind, amount)


GAME_ICONS = {"casino": "🎰", "bj": "🃏", "reel": "🎞️", "gacha": "✦"}
GAME_NAMES = {"casino": "Ruleta", "bj": "Blackjack", "reel": "Cinta", "gacha": "Gacha"}


def build_history_view(guild: discord.Guild, store: gp.GachaponStore, user_id: int | None) -> discord.ui.LayoutView:
    """Tus últimas tiradas (`user_id`) o lo último que ha salido a todo el mundo (None)."""
    rows = store.history(guild.id, user_id, 12)
    box = discord.ui.Container(accent_color=BLURPLE)
    if user_id is None:
        box.add_item(discord.ui.TextDisplay("## 📜 Últimos resultados\n-# Lo último que ha salido en la ruleta, el blackjack, la cinta y el gacha."))
    else:
        box.add_item(discord.ui.TextDisplay("## 📜 Tu historial\n-# Tus últimas tiradas en la ruleta, el blackjack, la cinta y el gacha."))
    _gap(box, line=True, large=True)
    if not rows:
        box.add_item(discord.ui.TextDisplay("Todavía no hay nada."))
    lines = []
    for row in rows:
        who = "" if user_id is not None else f"<@{row['user_id']}> · "
        lines.append(f"{GAME_ICONS.get(row['game'], '·')} **{_clip(row['text'], 80)}**\n-# {who}{GAME_NAMES.get(row['game'], '')} · <t:{row['at']}:R>")
    if lines:
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


# ---------------------------------------------------------------------------
# Estilo de los mensajes: una idea por fila, con su botón al lado y aire entre bloques.
# Nada de párrafos: título grande, filas cortas y separadores grandes.

DOT_EMOJIS = (
    ("🔴", (221, 46, 68)), ("🟠", (244, 144, 12)), ("🟡", (253, 203, 88)), ("🟢", (120, 177, 89)),
    ("🔵", (85, 172, 238)), ("🟣", (170, 142, 214)), ("🟤", (193, 105, 79)), ("⚫", (49, 55, 61)), ("⚪", (230, 231, 232)),
)


def _dot(hex_value: str) -> str:
    """El círculo de color de Discord que más se parece a un color (para las rarezas)."""
    r, g, b = gp.hex_to_rgb(hex_value)
    return min(DOT_EMOJIS, key=lambda item: (item[1][0] - r) ** 2 + (item[1][1] - g) ** 2 + (item[1][2] - b) ** 2)[0]


def _rarity_dot(cfg: dict[str, Any], rarity_id: str) -> str:
    return "✦" if rarity_id == gp.DEST_ID else _dot(gp.rarity(cfg, rarity_id)["color"])


def _often(chance: float) -> str:
    """«40 %» si sale a menudo; «1 de cada 200 tiradas» si es raro."""
    return _pct(chance) if chance >= 0.1 else gp.one_in(chance)


# Novedades del nachapon, de la más nueva a la más vieja. Resumido: lo que nota quien juega.
# Tipos: feature (algo nuevo), change (cambia cómo funciona), balance (pagos y precios), fix (arreglo).
CHANGELOG: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("v1.6 · 25 dic 2026", (
        ("feature", "Los comandos de admin del gachapon los reparte el dueño uno a uno en `.noah staff`, al staff o solo a los admins. Empiezan desactivados para todos."),
        ("change", "Admins: `.nachapon coins` pasa a llamarse `.nachapon set @persona +50` (`-20` resta, `=300` fija el saldo)."),
        ("change", "Blackjack: si el crupier tiene blackjack de salida ya no se dice al repartir; juegas tu mano y se descubre al final (gana a todo salvo a otro blackjack de salida)."),
        ("change", "En la cinta, la casilla del Boosted Ticket pone «BOOSTED» en vez de «×10», para no confundirla con el 10 o nada."),
        ("fix", "La tirada gratis del día se puede usar aunque tengas tiradas de cinta: va primero y no gasta ninguna de las tuyas."),
    )),
    ("v1.5 · 25 dic 2026", (
        ("feature", "Top por categorías: `.nachapon top` con `--pity`, `--tickets` o `--nacha`, y `-n 20` para ver más puestos."),
        ("feature", "`.nachapon top --interactive`: un panel con botones para cambiar de categoría."),
        ("balance", "La ruleta admite apuestas de hasta 5000 ec (antes 1000). El blackjack sigue en 1000."),
    )),
    ("v1.4 · 8 dic 2026", (
        ("balance", "La cinta ya no da pity: esas casillas dan tiradas de gacha (+3 y +10, misma probabilidad)."),
        ("change", "Nada vuelve solo al banner: se sale con Salir o Volver."),
    )),
    ("v1.3 · 7 dic 2026", (
        ("feature", "Boosted Ticket ×5: con 5 Boosted Tickets o más se pueden gastar de golpe."),
        ("feature", "En la cinta, la casilla de un objeto se da la vuelta y muestra cuál es."),
        ("change", "El perfil se abre dentro del banner, con botón para volver. Nueva sección de novedades."),
        ("balance", "El blackjack de salida paga ×1,9, igual que una mano ganada."),
        ("fix", "El aviso de recarga ya no aparece antes de que se resuelva la apuesta."),
        ("fix", "Las etiquetas generadas muestran el nombre completo del usuario."),
    )),
    ("v1.2 · 3 dic 2026", (
        ("feature", "Blackjack, tiradas ×5 en cinta y gacha, objetos coleccionables y etiquetas del servidor."),
        ("feature", "Partidas simultáneas: cada jugador tiene su propia mesa."),
        ("change", "Animaciones más rápidas y ligeras; el saldo se actualiza al terminar la animación."),
        ("balance", "Ajuste de pagos del blackjack y de las recompensas diarias."),
    )),
    ("v1.1 · 2 dic 2026", (
        ("feature", "Recompensas: misiones diarias, rachas semanales e hitos, canjeables desde el perfil."),
        ("feature", "Temporadas con recompensa el día de inicio."),
    )),
    ("v1.0 · 30 nov 2026", (
        ("feature", "Lanzamiento: ecos por tiempo en voz, ruleta, cinta y gacha en un banner compartido."),
        ("feature", "Perfiles personalizables, compras e historial de resultados."),
    )),
)


def build_changelog_view() -> discord.ui.LayoutView:
    box = discord.ui.Container(accent_color=BLURPLE)
    box.add_item(discord.ui.TextDisplay("## Novedades del nachapon"))
    for index, (version, items) in enumerate(CHANGELOG):
        _gap(box, line=index == 0)
        box.add_item(discord.ui.TextDisplay(f"**{version}**\n" + "\n".join(f"`{kind}` {text}" for kind, text in items)))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


def _gap(box: discord.ui.Container, *, line: bool = False, large: bool = False) -> None:
    box.add_item(discord.ui.Separator(visible=line, spacing=discord.SeparatorSpacing.large if large else discord.SeparatorSpacing.small))


def _row(title: str, sub: str, accessory: discord.ui.Item[Any]) -> discord.ui.Section:
    """Una fila: título en negrita, una línea pequeña debajo y un botón a la derecha."""
    return discord.ui.Section(discord.ui.TextDisplay(f"**{title}**" + (f"\n-# {sub}" if sub else "")), accessory=accessory)


def _action(label: str, callback: Any, style: discord.ButtonStyle = discord.ButtonStyle.secondary, disabled: bool = False) -> discord.ui.Button:
    button = discord.ui.Button(label=label, style=style, disabled=disabled)
    button.callback = callback
    return button


# ---------------------------------------------------------------------------
# Confirmaciones (privadas, sin persistencia)


class ConfirmView(discord.ui.LayoutView):
    def __init__(self, owner_id: int, *, title: str, body: str = "", confirm_label: str, can_confirm: bool = True,
                 color: discord.Color = GREEN, note: str = "No se cobra nada hasta que confirmes.",
                 rows: list[tuple[str, str]] | None = None) -> None:
        super().__init__(timeout=120)
        self.owner_id = owner_id
        self.on_confirm: Any = None
        box = discord.ui.Container(accent_color=color)
        box.add_item(discord.ui.TextDisplay(f"## {title}" + (f"\n{body}" if body else "")))
        if rows:
            _gap(box, line=True, large=True)
            box.add_item(discord.ui.TextDisplay("\n".join(f"{label} · **{value}**" for label, value in rows)))
        _gap(box, large=True)
        row = discord.ui.ActionRow()
        confirm = discord.ui.Button(label=confirm_label, style=discord.ButtonStyle.success, disabled=not can_confirm)
        cancel = discord.ui.Button(label="Cancelar", style=discord.ButtonStyle.secondary)
        confirm.callback = self._confirm
        cancel.callback = self._cancel
        row.add_item(confirm)
        row.add_item(cancel)
        box.add_item(row)
        if note:
            box.add_item(discord.ui.TextDisplay(f"-# {note}"))
        self.add_item(box)

    @staticmethod
    def result(text: str, color: discord.Color) -> discord.ui.LayoutView:
        view = discord.ui.LayoutView(timeout=None)
        box = discord.ui.Container(accent_color=color)
        box.add_item(discord.ui.TextDisplay(text))
        view.add_item(box)
        return view

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await _ephemeral(interaction, "Esto no es tuyo.")
            return False
        return True

    async def _confirm(self, interaction: discord.Interaction) -> None:
        self.stop()
        if self.on_confirm is not None:
            await self.on_confirm(interaction)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        self.stop()
        await interaction.response.edit_message(view=ConfirmView.result("Cancelado. No se ha cobrado nada.", GREY))


# ---------------------------------------------------------------------------
# Comandos: un menú con botones que hacen la acción, sin tener que escribir nada


async def _open_profile(bot: discord.Client, guild: discord.Guild, banner: discord.Message | None, session: Session | None,
                        member: discord.abc.User, channel: Any) -> None:
    """El perfil se ve en el propio banner (con «Volver»). Si el banner está en partida, sale aparte."""
    if banner is None or session is None or session.table or session.busy or session.mode not in ("idle", "profile"):
        await send_profile(bot, channel, guild, member)
        return
    if session.mode == "profile" and session.player_id != member.id and _turn_left(session) > 0:
        await send_profile(bot, channel, guild, member)
        return
    session.mode, session.player_id, session.last, session.screen, session.double = "profile", member.id, None, None, 0
    session.touched = time.monotonic()
    await _show(bot, guild, banner, session)


async def _take_turn(interaction: discord.Interaction, banner: discord.Message | None, mode: str) -> None:
    """Coge el turno en el banner desde el que se abrió el menú (o saca uno nuevo)."""
    guild, bot = interaction.guild, interaction.client
    if guild is None:
        return
    notice = await _release_elsewhere(bot, guild, interaction.user.id, exclude=banner.id if banner else None)
    if notice:
        await interaction.response.edit_message(view=ConfirmView.result(notice, GREY))
        return
    if banner is None:
        await interaction.response.edit_message(view=ConfirmView.result("🎮 Ahí va el banner con tu turno.", GREEN))
        await post_banner(bot, interaction.channel, guild, interaction.user, mode)  # type: ignore[arg-type]
        return
    session = _session(banner)
    if session.mode != "idle" and session.player_id != interaction.user.id and (session.busy or _turn_left(session) > 0):
        await interaction.response.edit_message(view=ConfirmView.result("🎲 El banner está ocupado: te abro una mesa propia abajo.", GREEN))
        await _open_table(interaction, mode)
        return
    if session.busy:
        await interaction.response.edit_message(view=ConfirmView.result("Espera a que termine la tirada.", GREY))
        return
    await interaction.response.edit_message(view=ConfirmView.result("🎮 Es tu turno. Mira el banner.", GREEN))
    await _prepare_mode(bot, guild, session, interaction.user.id, mode)
    await _show(bot, guild, banner, session)


# Categorías de `.nachapon top`: clave -> (botón, título, contador del usuario, si está vacío)
TOP_CATEGORIES = {
    "ecos": ("Ecos", "Top de ecos", "coins", "Nadie tiene ecos todavía."),
    "pity": ("Pity", "Top de pity", "pity", "Nadie tiene pity todavía."),
    "tickets": ("Boosted Tickets", "Top de Boosted Tickets", "x_tokens", "Nadie tiene Boosted Tickets todavía."),
    "nacha": ("Gacha", "Top de tiradas de gacha", "g_tokens", "Nadie tiene tiradas de gacha guardadas."),
}
TOP_USAGE = (
    "Usa `.nachapon top [--pity | --tickets | --nacha] [-n <num>] [--interactive]`, "
    "por ejemplo `.nachapon top --pity -n 20`."
)


def _parse_top(text: str) -> tuple[str, int, bool] | None:
    """Flags de `top` -> (categoría, cuántos, interactivo), o None si no se entienden."""
    category: str | None = None
    limit, interactive = TOP_DEFAULT, False
    # Los móviles cambian «--» por una raya larga.
    text = re.sub(r"[—–]", "--", text.lower())
    tokens = re.sub(r"(?<!\S)(--?n)[=\s]*(?=\d)", r"-n ", text).split()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "-n":
            if index >= len(tokens) or not re.fullmatch(r"[0-9]{1,9}", tokens[index]):
                return None
            limit = int(tokens[index])
            index += 1
        elif token in ("--interactive", "-i"):
            interactive = True
        elif token.startswith("--") and token[2:] in TOP_CATEGORIES:
            if category not in (None, token[2:]):
                return None
            category = token[2:]
        else:
            return None
    if limit < 1:
        return None
    return category or "ecos", min(limit, TOP_MAX), interactive


def _top_value(cfg: dict[str, Any], category: str, value: float) -> str:
    if category == "pity":
        return f"**{gp_fmt(float(value))}**/{cfg['hard_pity']}"
    if category == "tickets":
        return f"**{_plural(int(value), 'ticket', 'tickets')}**"
    if category == "nacha":
        return f"**{_plural(int(value), 'tirada', 'tiradas')}**"
    return f"**{int(value)} ec**"


def build_top_view(store: gp.GachaponStore, guild_id: int, category: str, limit: int, owner_id: int | None = None) -> discord.ui.LayoutView:
    """El ranking. Con `owner_id` lleva los botones de categoría (solo los usa esa persona)."""
    _, title, key, empty = TOP_CATEGORIES[category]
    cfg = store.config(guild_id)
    rows = store.top(guild_id, limit, key)
    lines = [f"`#{i}` <@{uid}> · {_top_value(cfg, category, value)}" for i, (uid, value) in enumerate(rows, start=1)] or [empty]
    view = discord.ui.LayoutView(timeout=None)
    box = discord.ui.Container(accent_color=AMBER)
    box.add_item(discord.ui.TextDisplay(f"### {title}\n" + "\n".join(lines)))
    if owner_id is not None:
        _gap(box, line=True)
        box.add_item(discord.ui.ActionRow(*(
            TopButton(name, limit, owner_id, label=label, style=discord.ButtonStyle.primary if name == category else GREY_BUTTON)
            for name, (label, *_) in TOP_CATEGORIES.items()
        )))
    view.add_item(box)
    return view


class TopButton(discord.ui.DynamicItem[discord.ui.Button], template=r"noah:gpt:(?P<category>[a-z]+):(?P<limit>\d+):(?P<user>\d+)"):
    """Cambia la categoría del panel de `top --interactive`. Sigue funcionando tras reiniciar."""

    def __init__(self, category: str, limit: int, user_id: int, *, label: str = "·", style: discord.ButtonStyle = discord.ButtonStyle.secondary) -> None:
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"noah:gpt:{category}:{limit}:{user_id}"))
        self.category, self.limit, self.user_id = category, limit, user_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /) -> "TopButton":
        _ = interaction
        return cls(match["category"], int(match["limit"]), int(match["user"]), label=item.label or "·", style=item.style)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or self.category not in TOP_CATEGORIES:
            return
        try:
            if interaction.user.id != self.user_id:
                await _ephemeral(interaction, "Este panel es de otra persona. Saca el tuyo con `.nachapon top --interactive`.")
                return
            view = build_top_view(_store(interaction.client), interaction.guild.id, self.category, self.limit, self.user_id)
            await interaction.response.edit_message(view=view, allowed_mentions=NO_MENTIONS)
        except Exception:
            log.exception("Error en el panel del top")
            with suppress(discord.HTTPException):
                await _ephemeral(interaction, "❌ Algo ha fallado. Inténtalo de nuevo.")


class CommandsView(discord.ui.LayoutView):
    def __init__(self, bot: discord.Client, guild: discord.Guild, banner: discord.Message | None, admin: bool) -> None:
        super().__init__(timeout=600)
        self.bot, self.guild, self.banner = bot, guild, banner
        cfg = _store(bot).config(guild.id)
        box = discord.ui.Container(accent_color=GREY)
        box.add_item(discord.ui.TextDisplay("## ¿Qué quieres hacer?"))
        _gap(box, line=True, large=True)
        entries = [
            ("👤 Tu perfil", "Tus ecos y lo que llevas puesto", "Abrir", self._profile, GREY_BUTTON),
            ("🎰 Ruleta", "Rojo o negro ×2, verde ×36", "Jugar", self._turn("casino"), GREY_BUTTON),
            ("🃏 Blackjack", "Contra el crupier · ganar paga ×1,9", "Jugar", self._turn("bj"), GREY_BUTTON),
            ("🎞️ Cinta", f"{cfg['spin_price']} ec la tirada · la primera del día gratis", "Jugar", self._turn("reel"), GREY_BUTTON),
            ("✦ Gacha", "Objetos, etiquetas, cosméticos y el destacado", "Jugar", self._turn("gacha"), discord.ButtonStyle.primary),
            ("🗃️ Colección", "Todo lo que ha salido en el servidor", "Ver", self._collection, GREY_BUTTON),
        ]
        if admin:
            entries.append(("🔒 Panel de admin", "Premios, rarezas y precios", "Abrir", self._admin, GREY_BUTTON))
        for index, (title, sub, label, callback, style) in enumerate(entries):
            if index:
                _gap(box)
            box.add_item(_row(title, sub, _action(label, callback, style)))
        _gap(box, line=True, large=True)
        box.add_item(discord.ui.TextDisplay("-# También escribiendo `.nachapon` y el nombre: profile · roulette · blackjack · reel · gacha · collection · recarga · give · top · rules"))
        self.add_item(box)

    async def _profile(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        with suppress(discord.HTTPException):
            await interaction.delete_original_response()
        session = _session(self.banner) if self.banner is not None else None
        await _open_profile(self.bot, self.guild, self.banner, session, interaction.user, interaction.channel)

    def _turn(self, mode: str) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            await _take_turn(interaction, self.banner, mode)

        return _cb

    async def _collection(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(view=CollectionView(self.bot, self.guild, interaction.user.id))

    async def _admin(self, interaction: discord.Interaction) -> None:
        if not _is_admin(interaction.user):
            await _ephemeral(interaction, "Solo los admins pueden abrir el panel.")
            return
        await interaction.response.edit_message(view=AdminPanel(self.bot, self.guild, interaction.user.id))


KIND_ICONS = {"object": "◆", "cosmetic": "🎨", "dest": "✦", "prize": "🎁", "item": "🎁"}


class CollectionView(discord.ui.LayoutView):
    """Todo lo que ha salido en el servidor: de lo más raro a lo más común y, dentro de
    cada rareza, lo que más veces ha salido. Con «Mío» se ve solo lo tuyo."""

    PAGE = 12

    def __init__(self, bot: discord.Client, guild: discord.Guild, user_id: int, page: int = 0, mine: bool = False) -> None:
        super().__init__(timeout=600)
        self.bot, self.guild, self.user_id, self.page, self.mine = bot, guild, user_id, page, mine
        self._build()

    def _build(self) -> None:
        self.clear_items()
        store = _store(self.bot)
        cfg = store.config(self.guild.id)
        rows = store.obtained(self.guild.id)
        if self.mine:
            rows = [r for r in rows if str(self.user_id) in r["users"]]
        pages = max(1, -(-len(rows) // self.PAGE))
        self.page = max(0, min(self.page, pages - 1))
        box = discord.ui.Container(accent_color=_color(cfg["banner_color"]))
        title = "## 🗃️ Tu colección" if self.mine else "## 🗃️ Colección del servidor"
        people = len({uid for r in rows for uid in r["users"]})
        sub = f"{len(rows)} cosas distintas" + ("" if self.mine else f" · {people} personas")
        box.add_item(discord.ui.TextDisplay(f"{title}\n-# {sub} · de lo más raro a lo más común y, dentro, lo que más veces ha salido."))
        _gap(box, line=True, large=True)
        chunk = rows[self.page * self.PAGE:(self.page + 1) * self.PAGE]
        if not chunk:
            box.add_item(discord.ui.TextDisplay("Todavía no ha salido nada."))
        current = None
        lines: list[str] = []
        for row in chunk:
            if row["rarity"] != current:
                current = row["rarity"]
                lines.append(f"\n{_rarity_dot(cfg, current)} **{gp.rarity(cfg, current)['name']}**")
            times = row["count"] if not self.mine else row["users"].get(str(self.user_id), 0)
            who = "" if self.mine else f" · {_plural(len(row['users']), 'persona', 'personas')}"
            lines.append(f"{KIND_ICONS.get(row['kind'], '·')} {_clip(row['name'], 60)} · **×{times}**{who}")
        if lines:
            box.add_item(discord.ui.TextDisplay("\n".join(lines).strip()))
        _gap(box, line=True)
        row = discord.ui.ActionRow()
        row.add_item(_action("◀", self._flip(-1), disabled=self.page == 0))
        row.add_item(_action(f"{self.page + 1}/{pages}", self._noop, disabled=True))
        row.add_item(_action("▶", self._flip(1), disabled=self.page >= pages - 1))
        row.add_item(_action("Todo el servidor" if self.mine else "Solo lo mío", self._toggle))
        box.add_item(row)
        self.add_item(box)

    def _flip(self, step: int) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            self.page += step
            self._build()
            await interaction.response.edit_message(view=self)

        return _cb

    async def _toggle(self, interaction: discord.Interaction) -> None:
        self.mine, self.page = not self.mine, 0
        self.user_id = interaction.user.id
        self._build()
        await interaction.response.edit_message(view=self)

    async def _noop(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()


def build_bets_view(guild: discord.Guild, store: gp.GachaponStore) -> discord.ui.LayoutView:
    bets = store.bets(guild.id)
    box = discord.ui.Container(accent_color=BLURPLE)
    box.add_item(discord.ui.TextDisplay("## 🎲 Apuestas abiertas"))
    _gap(box, line=True, large=True)
    if not bets:
        box.add_item(discord.ui.TextDisplay("Ahora no hay ninguna.\n-# Abre una con **Nueva apuesta** en el banner."))
    for index, bet in enumerate(bets[:7]):
        if index:
            _gap(box)
        pot = sum(gp.bet_pools(bet))
        state = {"open": f"cierra <t:{bet['deadline']}:R>", "review": "esperando para pagar", "frozen": "🔒 congelada"}.get(bet["state"], "")
        if bet.get("message_id"):
            url = f"https://discord.com/channels/{guild.id}/{bet['channel_id']}/{bet['message_id']}"
            button: discord.ui.Button = discord.ui.Button(label="Ver", url=url)
        else:
            button = discord.ui.Button(label="Ver", disabled=True)
        box.add_item(_row(_clip(bet["title"], 80), f"Bote {pot} ec · {state}", button))
    if len(bets) > 7:
        _gap(box, large=True)
        box.add_item(discord.ui.TextDisplay(f"-# Y {len(bets) - 7} más."))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


# ---------------------------------------------------------------------------
# Apuestas

BET_STATE = {
    "open": ("Abierta", BLURPLE),
    "review": ("En revisión", AMBER),
    "frozen": ("Bloqueada", RED),
    "paid": ("Pagada", GREEN),
    "cancelled": ("Cancelada", GREY),
    "refunded": ("Devuelta", GREY),
    "expired": ("Caducada", GREY),
}


def _bar(share: float, width: int = 12) -> str:
    filled = round(share * width)
    return "▰" * filled + "▱" * (width - filled)


def build_bet_view(bet: dict[str, Any]) -> discord.ui.LayoutView:
    label, color = BET_STATE.get(bet["state"], ("", GREY))
    pools = gp.bet_pools(bet)
    total = sum(pools)
    view = discord.ui.LayoutView(timeout=None)
    box = discord.ui.Container(accent_color=color)
    when = f" · cierra <t:{bet['deadline']}:R>" if bet["state"] == "open" else ""
    box.add_item(discord.ui.TextDisplay(f"### {_clip(bet['title'], 200)}\n-# {label} · la abrió <@{bet['creator_id']}>{when} · bote **{total} ec**"))
    box.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
    lines = []
    for index, option in enumerate(bet["options"]):
        share = pools[index] / total if total else 0
        mult = f"×{total / pools[index]:.2f}".replace(".", ",") if pools[index] else "—"
        won = bet["state"] in ("review", "paid") and bet.get("winner") == index
        mark = "✅ " if won else ""
        lines.append(f"{mark}**{_clip(option, 40)}** · `{pools[index]} ec` · {mult}\n`{_bar(share)}`")
    box.add_item(discord.ui.TextDisplay("\n".join(lines)))
    state = bet["state"]
    if state == "open":
        note = "-# Apuesta con los botones. Quien la abrió no puede apostar. ⚑ si alguien hace un mal uso."
    elif state == "review":
        note = f"-# Ganó **{_clip(bet['options'][bet['winner']], 40)}**. Se paga <t:{bet['review_until']}:R> si nadie la bloquea con reportes."
    elif state == "frozen":
        note = "🔒 **Bloqueada por reportes.** El bote está congelado hasta que un admin la revise."
    elif state == "paid":
        winners = sorted(bet.get("payouts", {}).items(), key=lambda x: -x[1])[:6]
        note = "Pagada: " + (", ".join(f"<@{uid}> +{amount} ec" for uid, amount in winners) if winners else "nadie había apostado.")
    else:
        note = "-# Se ha devuelto lo apostado a cada persona."
    box.add_item(discord.ui.TextDisplay(note))
    if state == "open":
        row = discord.ui.ActionRow()
        for index, option in enumerate(bet["options"]):
            row.add_item(BetButton("opt", bet["id"], index, label=_clip(option, 70), style=discord.ButtonStyle.primary))
        box.add_item(row)
        row = discord.ui.ActionRow()
        row.add_item(BetButton("resolve", bet["id"], label="Resolver", style=discord.ButtonStyle.success))
        row.add_item(BetButton("cancel", bet["id"], label="Cancelar", style=discord.ButtonStyle.danger))
        row.add_item(BetButton("report", bet["id"], label="⚑ Reportar", style=discord.ButtonStyle.secondary))
        box.add_item(row)
    elif state == "review":
        row = discord.ui.ActionRow()
        row.add_item(BetButton("report", bet["id"], label="⚑ Reportar", style=discord.ButtonStyle.secondary))
        box.add_item(row)
    elif state == "frozen":
        row = discord.ui.ActionRow()
        row.add_item(BetButton("unlock", bet["id"], label="Desbloquear", style=discord.ButtonStyle.success))
        row.add_item(BetButton("refund", bet["id"], label="Devolver todo", style=discord.ButtonStyle.danger))
        box.add_item(row)
    view.add_item(box)
    return view


async def refresh_bet(bot: discord.Client, guild: discord.Guild, bet_id: int) -> None:
    bet = _store(bot).bet(guild.id, bet_id)
    if bet is None or not bet.get("message_id"):
        return
    channel = guild.get_channel(bet["channel_id"])
    if not isinstance(channel, discord.abc.Messageable):
        return
    with suppress(discord.HTTPException):
        await channel.get_partial_message(bet["message_id"]).edit(view=build_bet_view(bet), allowed_mentions=NO_MENTIONS)  # type: ignore[attr-defined]


class BetButton(discord.ui.DynamicItem[discord.ui.Button], template=r"noah:gpb:(?P<action>[a-z]+):(?P<bet>\d+)(?::(?P<arg>\d+))?"):
    def __init__(self, action: str, bet_id: int, arg: int | None = None, *, label: str = "·", style: discord.ButtonStyle = discord.ButtonStyle.secondary) -> None:
        custom_id = f"noah:gpb:{action}:{bet_id}" + (f":{arg}" if arg is not None else "")
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=custom_id))
        self.action, self.bet_id, self.arg = action, bet_id, arg

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /) -> "BetButton":
        _ = interaction
        arg = int(match["arg"]) if match["arg"] is not None else None
        return cls(match["action"], int(match["bet"]), arg, label=item.label or "·", style=item.style)

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await on_bet_button(interaction, self.action, self.bet_id, self.arg)
        except Exception:
            log.exception("Error en el botón %s de la apuesta %s", self.action, self.bet_id)
            with suppress(discord.HTTPException):
                await _ephemeral(interaction, "❌ Algo ha fallado. Inténtalo de nuevo.")


async def on_bet_button(interaction: discord.Interaction, action: str, bet_id: int, arg: int | None) -> None:
    guild, bot = interaction.guild, interaction.client
    if guild is None:
        return
    store = _store(bot)
    bet = store.bet(guild.id, bet_id)
    if bet is None:
        await _ephemeral(interaction, "Esa apuesta ya no existe.")
        return
    user = interaction.user
    if action == "opt" and arg is not None:
        if user.id == bet["creator_id"]:
            await _ephemeral(interaction, "Quien abre la apuesta no puede apostar en ella.")
            return
        if bet["state"] != "open":
            await _ephemeral(interaction, "Esta apuesta ya no admite más dinero.")
            return
        await interaction.response.send_modal(BetAmountModal(bet_id, arg, bet["options"][arg], store.user(guild.id, user.id)["coins"]))
    elif action == "report":
        error, frozen = store.report_bet(guild.id, bet_id, user.id)
        if error:
            await _ephemeral(interaction, error)
            return
        cfg = store.config(guild.id)
        if frozen:
            await _ephemeral(interaction, "🔒 Apuesta bloqueada. El bote queda congelado hasta que un admin la revise.")
            await refresh_bet(bot, guild, bet_id)
            schedule_banner_refresh(bot, guild.id)
        else:
            count = len((store.bet(guild.id, bet_id) or {}).get("reports", []))
            await _ephemeral(interaction, f"Reporte enviado ({count}/{cfg['reports_to_freeze']}). Con {cfg['reports_to_freeze']} se bloquea.")
    elif action == "resolve":
        if user.id != bet["creator_id"]:
            await _ephemeral(interaction, "Solo quien abrió la apuesta puede resolverla.")
            return
        await interaction.response.send_message(view=ResolveView(bet), ephemeral=True)
    elif action == "cancel":
        if user.id != bet["creator_id"]:
            await _ephemeral(interaction, "Solo quien abrió la apuesta puede cancelarla.")
            return
        view = ConfirmView(user.id, title="Cancelar apuesta", body=f"**{_clip(bet['title'], 120)}**", rows=[("Bote", f"{sum(gp.bet_pools(bet))} ec"), ("Se devuelve", "a cada persona lo suyo")], confirm_label="Cancelar apuesta", color=RED, note="")

        async def _do(button_interaction: discord.Interaction) -> None:
            error = store.cancel_bet(guild.id, bet_id, button_interaction.user.id)
            await button_interaction.response.edit_message(view=ConfirmView.result(f"❌ {error}" if error else "Apuesta cancelada. Se ha devuelto todo.", RED if error else GREY))
            if not error:
                await refresh_bet(bot, guild, bet_id)
                schedule_banner_refresh(bot, guild.id)

        view.on_confirm = _do
        await interaction.response.send_message(view=view, ephemeral=True)
    elif action in ("unlock", "refund"):
        if not _is_admin(user):
            await _ephemeral(interaction, "Solo un admin puede desbloquear o devolver una apuesta bloqueada.")
            return
        error = store.unlock_bet(guild.id, bet_id) if action == "unlock" else store.refund_bet(guild.id, bet_id)
        if error:
            await _ephemeral(interaction, error)
            return
        if action == "unlock":
            store.settle_due_bets(guild.id)
        await _ephemeral(interaction, "Desbloqueada." if action == "unlock" else "Devuelto lo apostado a cada persona.")
        await refresh_bet(bot, guild, bet_id)
        schedule_banner_refresh(bot, guild.id)


class ResolveView(discord.ui.LayoutView):
    def __init__(self, bet: dict[str, Any]) -> None:
        super().__init__(timeout=300)
        self.bet = bet
        box = discord.ui.Container(accent_color=GREEN)
        box.add_item(discord.ui.TextDisplay(f"### ¿Qué ha pasado?\n**{_clip(bet['title'], 150)}**\n-# Tras resolverla hay 1 h para que la gente la reporte antes de pagar."))
        row = discord.ui.ActionRow()
        for index, option in enumerate(bet["options"]):
            button = discord.ui.Button(label=f"Ganó {_clip(option, 60)}", style=discord.ButtonStyle.success)
            button.callback = self._make(index)
            row.add_item(button)
        box.add_item(row)
        self.add_item(box)

    def _make(self, index: int) -> Any:
        async def _resolve(interaction: discord.Interaction) -> None:
            guild = interaction.guild
            assert guild is not None
            error = _store(interaction.client).resolve_bet(guild.id, self.bet["id"], interaction.user.id, index)
            if error:
                await interaction.response.edit_message(view=ConfirmView.result(f"❌ {error}", RED))
                return
            await interaction.response.edit_message(view=ConfirmView.result(f"✅ Resuelta: ganó **{_clip(self.bet['options'][index], 60)}**. Se paga en 1 h si nadie la bloquea.", GREEN))
            await refresh_bet(interaction.client, guild, self.bet["id"])
            schedule_banner_refresh(interaction.client, guild.id)

        return _resolve


class NewBetModal(discord.ui.Modal, title="Nueva apuesta"):
    def __init__(self, guild_id: int) -> None:
        super().__init__(timeout=600)
        self.guild_id = guild_id
        self.title_input = discord.ui.TextInput(max_length=150, placeholder="¿Llega Marco antes de las 22:00?")
        self.options_input = discord.ui.TextInput(max_length=150, default="Sí, No")
        self.hours_input = discord.ui.TextInput(max_length=2, default="24")
        self.add_item(discord.ui.Label(text="Título", component=self.title_input))
        self.add_item(discord.ui.Label(text="Opciones", description="Separadas por comas, de 2 a 4.", component=self.options_input))
        self.add_item(discord.ui.Label(text="Se resuelve en (horas)", description="Como mucho 24. Si no se resuelve, se devuelve todo.", component=self.hours_input))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild, channel = interaction.guild, interaction.channel
        if guild is None or not isinstance(channel, discord.abc.Messageable):
            return
        title = " ".join(self.title_input.value.split())
        options = [" ".join(o.split())[:60] for o in self.options_input.value.split(",") if o.strip()]
        try:
            hours = int(self.hours_input.value.strip())
        except ValueError:
            hours = 0
        if not title:
            await _ephemeral(interaction, "Ponle un título a la apuesta.")
            return
        if not 2 <= len(options) <= gp.MAX_BET_OPTIONS or len(set(o.lower() for o in options)) != len(options):
            await _ephemeral(interaction, "Hacen falta entre 2 y 4 opciones distintas, separadas por comas.")
            return
        if not 1 <= hours <= gp.BET_MAX_HOURS:
            await _ephemeral(interaction, f"Las horas van de 1 a {gp.BET_MAX_HOURS}.")
            return
        store = _store(interaction.client)
        bet = store.create_bet(guild.id, interaction.user.id, title, options, hours)
        await interaction.response.send_message("✅ Apuesta publicada. El banner ya enlaza a ella.", ephemeral=True)
        message = await channel.send(view=build_bet_view(bet), allowed_mentions=NO_MENTIONS)
        store.set_bet_message(guild.id, bet["id"], message.channel.id, message.id)
        schedule_banner_refresh(interaction.client, guild.id, delay=1)


class BetAmountModal(discord.ui.Modal, title="Apostar"):
    def __init__(self, bet_id: int, option: int, option_name: str, coins: int) -> None:
        super().__init__(timeout=300)
        self.bet_id, self.option = bet_id, option
        self.amount_input = discord.ui.TextInput(max_length=7, placeholder="50")
        self.add_item(discord.ui.Label(text=f"Cuánto a «{_clip(option_name, 30)}»", description=f"Tienes {coins} ec.", component=self.amount_input))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        amount = _parse_int(self.amount_input.value)
        if amount is None:
            await _ephemeral(interaction, "Escribe un número, por ejemplo 50.")
            return
        store = _store(interaction.client)
        error = store.place_bet(guild.id, self.bet_id, interaction.user.id, self.option, amount)
        if error:
            await _ephemeral(interaction, f"❌ {error}")
            return
        pity = store.claim_daily_pity(guild.id, interaction.user.id)
        extra = f"\n-# +{gp_fmt(pity)} de pity en el gacha por apostar hoy" if pity else ""
        await _ephemeral(interaction, f"✅ Apostados **{amount} ec**.{extra}")
        await refresh_bet(interaction.client, guild, self.bet_id)
        schedule_banner_refresh(interaction.client, guild.id)


# ---------------------------------------------------------------------------
# Perfil, apuestas, top, reglas


PROFILE_FILE = "perfil.png"


def _look_color(cfg: dict[str, Any], user: dict[str, Any]) -> str:
    value = gp.resolve_look(cfg, user)["color"].get("value") or "#aab1bd"
    return value if value == "rainbow" else (gp.valid_hex(value) or "#aab1bd")


def _showcase_objects(cfg: dict[str, Any], user: dict[str, Any]) -> list[dict[str, Any]]:
    """Objetos de la vitrina: los que ha elegido y, si faltan, los más raros que tenga."""
    owned = {o["id"]: o for o in cfg.get("objects", []) if o["id"] in set(user.get("objects", []))}
    chosen = [owned[oid] for oid in user.get("showcase", []) if oid in owned]
    rest = sorted((o for o in owned.values() if o not in chosen), key=lambda o: (-gp.rarity_level(cfg, o["rarity"]), o["name"].lower()))
    return (chosen + rest)[: gp.SHOWCASE_MAX]


def _showcase(store: gp.GachaponStore, cfg: dict[str, Any], user: dict[str, Any]) -> tuple[tuple[str, str, str, bytes | None], ...]:
    """Vitrina del perfil: primero objetos (con su imagen); si hay sitio, los premios más raros."""
    rows: list[tuple[str, str, str, bytes | None]] = []
    for item in _showcase_objects(cfg, user):
        rar = gp.rarity(cfg, item["rarity"])
        rows.append((item["name"], rar["name"], rar["color"], store.object_image(item["id"])))
    if len(rows) >= 3:
        return tuple(rows)
    object_names = {o["name"] for o in cfg.get("objects", [])}
    seen: set[str] = set()
    for row in sorted(user["inventory"], key=lambda r: -gp.rarity_level(cfg, r["rarity"])):
        if row["name"] in object_names:
            continue
        if row["name"] in seen:
            continue
        seen.add(row["name"])
        item = gp.rarity(cfg, row["rarity"])
        rows.append((row["name"], item["name"], item["color"], None))
        if len(rows) == 3:
            break
    return tuple(rows)


async def render_profile_png(bot: discord.Client, guild: discord.Guild, member: discord.abc.User) -> bytes:
    store = _store(bot)
    cfg = store.config(guild.id)
    user = store.user(guild.id, member.id)
    look = gp.resolve_look(cfg, user)
    avatar = None
    with suppress(discord.HTTPException):
        avatar = await member.display_avatar.with_static_format("png").with_size(256).read()
    data = gpro.ProfileData(
        name=member.display_name,
        avatar=avatar,
        stats=(
            ("Ecos", f"{user['coins']:,} ec".replace(",", ".")),
            ("Horas en VC", f"{user['vc_minutes'] // 60:,} h".replace(",", ".")),
            ("Objetos", f"{len(user.get('objects', []))}/{len(cfg.get('objects', []))}"),
            ("Destacados", str(user["won_banner"])),
        ),
        showcase=_showcase(store, cfg, user),
        rank=store.coin_rank(guild.id, member.id),
        look={slot: item["id"] for slot, item in look.items()},
        color=_look_color(cfg, user),
        title=look["title"]["name"],
    )
    return await asyncio.to_thread(gpro.render_profile, data)


def build_profile_view(guild: discord.Guild, store: gp.GachaponStore, member: discord.abc.User, *, back: bool = False) -> discord.ui.LayoutView:
    """Perfil con su imagen y botones. `back`: se ve dentro del banner y lleva «Volver»."""
    cfg = store.config(guild.id)
    color = _look_color(cfg, store.user(guild.id, member.id))
    box = discord.ui.Container(accent_color=_color("#ff6bd6" if color == "rainbow" else color))
    box.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{PROFILE_FILE}", description=f"Perfil de {member.display_name}")))
    row = discord.ui.ActionRow()
    row.add_item(ProfileButton("edit", member.id, label="Personalizar", style=discord.ButtonStyle.primary))
    row.add_item(ProfileButton("inv", member.id, label="Inventario", style=discord.ButtonStyle.secondary))
    ready = store.claimable_rewards(guild.id, member.id)
    row.add_item(ProfileButton(
        "rew", member.id, label=f"Recompensas · {ready}" if ready else "Recompensas",
        style=discord.ButtonStyle.success if ready else discord.ButtonStyle.secondary,
    ))
    if back:
        row.add_item(_button("back", "Volver", GREY_BUTTON))
    box.add_item(row)
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


async def send_profile(bot: discord.Client, channel: discord.abc.Messageable, guild: discord.Guild, member: discord.abc.User) -> None:
    png = await render_profile_png(bot, guild, member)
    await channel.send(
        view=build_profile_view(guild, _store(bot), member),
        files=[discord.File(io.BytesIO(png), filename=PROFILE_FILE)],
        allowed_mentions=NO_MENTIONS,
    )


class ProfileButton(discord.ui.DynamicItem[discord.ui.Button], template=r"noah:gpp:(?P<action>[a-z]+):(?P<user>\d+)"):
    def __init__(self, action: str, user_id: int, *, label: str = "·", style: discord.ButtonStyle = discord.ButtonStyle.secondary) -> None:
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"noah:gpp:{action}:{user_id}"))
        self.action, self.user_id = action, user_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /) -> "ProfileButton":
        _ = interaction
        return cls(match["action"], int(match["user"]), label=item.label or "·", style=item.style)

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        try:
            if self.action == "inv":
                owner = guild.get_member(self.user_id)
                name = owner.display_name if owner else _member_name(guild, self.user_id)
                await interaction.response.send_message(view=build_inventory_view(_store(interaction.client), guild.id, self.user_id, name), ephemeral=True, allowed_mentions=NO_MENTIONS)
                return
            if self.action == "rew":
                # Cada uno ve y canjea las suyas, aunque pulse en el perfil de otra persona.
                own = interaction.message if interaction.user.id == self.user_id else None
                # Mensaje normal (no efímero); solo quien lo abre puede pulsar sus botones.
                view = RewardsView(interaction.client, guild, interaction.user, own)
                await interaction.response.send_message(view=view, allowed_mentions=NO_MENTIONS)
                view.message = await interaction.original_response()
                return
            if interaction.user.id != self.user_id:
                await _ephemeral(interaction, "Solo puedes personalizar tu propio perfil. Sácalo con `.nachapon profile`.")
                return
            await interaction.response.send_message(view=CustomizeView(interaction.client, guild, interaction.user, interaction.message), ephemeral=True)
        except Exception:
            log.exception("Error en el botón %s del perfil", self.action)
            with suppress(discord.HTTPException):
                await _ephemeral(interaction, "❌ Algo ha fallado. Inténtalo de nuevo.")


class CustomizeView(discord.ui.LayoutView):
    """Panel privado con un desplegable por ranura. Solo enseña lo que ya tienes."""

    def __init__(self, bot: discord.Client, guild: discord.Guild, member: discord.abc.User, profile: discord.Message | None) -> None:
        super().__init__(timeout=600)
        self.bot, self.guild, self.member, self.profile = bot, guild, member, profile
        self._build()

    def _build(self) -> None:
        self.clear_items()
        store = _store(self.bot)
        cfg = store.config(self.guild.id)
        user = store.user(self.guild.id, self.member.id)
        owned = gp.owned_cosmetics(cfg, user)
        look = gp.resolve_look(cfg, user)
        counts = []
        mine_ids = {c["id"] for c in owned}
        for slot, label in gp.SLOTS:
            total = sum(1 for c in cfg["cosmetics"] if c["slot"] == slot and (not c.get("generated") or c["id"] in mine_ids))
            mine = sum(1 for c in owned if c["slot"] == slot)
            counts.append(f"{label} {mine}/{total}")
        box = discord.ui.Container(accent_color=BLURPLE)
        box.add_item(discord.ui.TextDisplay(
            "### Personalizar perfil\n"
            f"-# {' · '.join(counts)}\n-# Solo salen los que tienes. El resto sale en el gacha."
            "\n-# En la **Vitrina** eliges qué objetos se ven en tu perfil."
        ))
        for slot, label in gp.SLOTS:
            # Como mucho 25 por desplegable: lo puesto primero y luego de lo más raro a lo más común.
            mine_slot = sorted((c for c in owned if c["slot"] == slot),
                               key=lambda c: (c["id"] != look[slot]["id"], -gp.rarity_level(cfg, c["rarity"]), c["name"].lower()))
            options = [
                discord.SelectOption(
                    label=_clip(c["name"], 90),
                    value=c["id"],
                    description=f"{label} · {gp.rarity(cfg, c['rarity'])['name']}" + (" · gratis para todos" if c.get("default") else ""),
                    default=c["id"] == look[slot]["id"],
                )
                for c in mine_slot
            ][:25]
            if not options:
                continue
            select: discord.ui.Select[Any] = discord.ui.Select(placeholder=label, options=options, min_values=1, max_values=1)
            select.callback = self._equip(slot, select)
            row = discord.ui.ActionRow()
            row.add_item(select)
            box.add_item(row)
        # Vitrina: qué objetos se ven en el perfil (si no eliges, salen los más raros).
        objects = [o for o in cfg.get("objects", []) if o["id"] in set(user.get("objects", []))]
        if objects:
            shown = {o["id"] for o in _showcase_objects(cfg, user)}
            chosen = set(user.get("showcase", []))
            objects.sort(key=lambda o: (o["id"] not in shown, -gp.rarity_level(cfg, o["rarity"]), o["name"].lower()))
            options = [
                discord.SelectOption(
                    label=_clip(o["name"], 90), value=o["id"],
                    description=_clip(f"{o.get('set') or 'Objeto'} · {gp.rarity(cfg, o['rarity'])['name']}", 100),
                    default=o["id"] in chosen,
                )
                for o in objects[:25]
            ]
            vitrina: discord.ui.Select[Any] = discord.ui.Select(
                placeholder=f"Vitrina: elige hasta {gp.SHOWCASE_MAX} objetos (si no, los más raros)",
                options=options, min_values=0, max_values=min(gp.SHOWCASE_MAX, len(options)),
            )
            vitrina.callback = self._showcase(vitrina)
            row = discord.ui.ActionRow()
            row.add_item(vitrina)
            box.add_item(row)
        self.add_item(box)

    def _showcase(self, select: discord.ui.Select[Any]) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            error = _store(self.bot).set_showcase(self.guild.id, self.member.id, list(select.values))
            if error:
                await _ephemeral(interaction, f"❌ {error}")
                return
            await interaction.response.defer()
            self._build()
            await interaction.edit_original_response(view=self)
            await _refresh_profile(self.bot, self.guild, self.member, self.profile)

        return _cb

    def _equip(self, slot: str, select: discord.ui.Select[Any]) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            error = _store(self.bot).equip(self.guild.id, self.member.id, slot, select.values[0])
            if error:
                await _ephemeral(interaction, f"❌ {error}")
                return
            await interaction.response.defer()
            self._build()
            await interaction.edit_original_response(view=self)
            await _refresh_profile(self.bot, self.guild, self.member, self.profile)

        return _cb


def build_inventory_view(store: gp.GachaponStore, guild_id: int, user_id: int, name: str) -> discord.ui.LayoutView:
    cfg = store.config(guild_id)
    user = store.user(guild_id, user_id)
    owned = {c["id"] for c in gp.owned_cosmetics(cfg, user)}
    box = discord.ui.Container(accent_color=BLURPLE)
    box.add_item(discord.ui.TextDisplay(
        f"## 🎒 Inventario de {_clip(name, 60)}\n"
        f"-# {user['coins']} ec · {user['g_tokens']} tiradas de gacha · {user['r_tokens']} de cinta"
        f" · {user.get('x_tokens', 0)} Boosted Tickets · {user.get('recharges', 0)} recargas de emergencia"
    ))
    _gap(box, line=True, large=True)
    objects = [o for o in cfg.get("objects", []) if o["id"] in set(user.get("objects", []))]
    objects.sort(key=lambda o: (-gp.rarity_level(cfg, o["rarity"]), o["set"], o["name"]))
    head = f"**Objetos** · {len(objects)} de {len(cfg.get('objects', []))}"
    if objects:
        lines = [f"{_rarity_dot(cfg, o['rarity'])} {o['name']} · {o['set']}" for o in objects[:20]]
        if len(objects) > 20:
            lines.append(f"-# Y {len(objects) - 20} más.")
        box.add_item(discord.ui.TextDisplay(head + "\n" + "\n".join(lines)))
    else:
        box.add_item(discord.ui.TextDisplay(head + "\n-# Salen en el gacha y en la cinta."))
    _gap(box, line=True, large=True)
    for index, (slot, label) in enumerate(gp.SLOTS):
        if index:
            _gap(box)
        items = [c for c in cfg["cosmetics"] if c["slot"] == slot and (not c.get("generated") or c["id"] in owned)]
        mine = [c["name"] for c in items if c["id"] in owned]
        box.add_item(discord.ui.TextDisplay(f"**{label}** · {len(mine)} de {len(items)}\n-# {_clip(', '.join(mine), 900)}"))
    object_names = {o["name"] for o in cfg.get("objects", [])}
    prizes = [row for row in user["inventory"]
              if row["name"] not in object_names and not any(row["name"] == gp.cosmetic_title(c) for c in cfg["cosmetics"])]
    if prizes:
        _gap(box, line=True, large=True)
        lines = [f"{_rarity_dot(cfg, row['rarity'])} {_clip(row['name'], 80)}" for row in prizes[:8]]
        if len(prizes) > 8:
            lines.append(f"-# Y {len(prizes) - 8} más.")
        box.add_item(discord.ui.TextDisplay("**Otros premios**\n" + "\n".join(lines)))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


async def _refresh_profile(bot: discord.Client, guild: discord.Guild, member: discord.abc.User, profile: discord.Message | None) -> None:
    """Vuelve a dibujar un perfil ya enviado (ecos, botón de recompensas…). Si el perfil se
    abrió en el banner y el banner ya ha vuelto a lo suyo, no lo pisa."""
    if profile is None:
        return
    back = False
    if profile.id in SESSIONS or any(b["message_id"] == profile.id for b in _store(bot).banners(guild.id)):
        session = SESSIONS.get(profile.id)
        if session is None or session.mode != "profile" or session.player_id != member.id:
            return
        session.touched = time.monotonic()
        back = True
    png = await render_profile_png(bot, guild, member)
    with suppress(discord.HTTPException):
        await profile.edit(
            view=build_profile_view(guild, _store(bot), member, back=back),
            attachments=[discord.File(io.BytesIO(png), filename=PROFILE_FILE)],
            allowed_mentions=NO_MENTIONS,
        )


def _amount(value: int, unit: str) -> str:
    return f"{value:,}".replace(",", ".") + (f" {unit}" if unit else "")


class RewardsView(discord.ui.LayoutView):
    """Misiones de quien lo abre: se completan solas y aquí se canjean."""

    PAGE = 5  # misiones por página: Discord no deja más de 40 piezas en un mensaje

    def __init__(self, bot: discord.Client, guild: discord.Guild, member: discord.abc.User, profile: discord.Message | None) -> None:
        super().__init__(timeout=1800)
        self.bot, self.guild, self.member, self.profile = bot, guild, member, profile
        self.message: discord.Message | None = None
        self.notice = ""
        self.tab: str | None = None  # None: la primera pestaña con algo listo
        self.page = 0
        self._build()

    async def on_timeout(self) -> None:
        # Mensaje público: que no se queden botones que ya no responden.
        if self.message is None:
            return
        for item in self.walk_children():
            if isinstance(item, discord.ui.Button):
                item.disabled = True
        with suppress(discord.HTTPException):
            await self.message.edit(view=self)

    def _row(self, entry: dict[str, Any]) -> discord.ui.Section:
        head = f"{entry['icon']} **{entry['name']}** · +{entry['reward']} ec"
        if entry["kind"] != "daily" and entry["steps"] > 1:
            head += f"\n-# Nivel {min(entry['step'], entry['steps'])} de {entry['steps']}"
        if entry["claimed"] and entry["kind"] == "season":
            state = "✅ Canjeada esta temporada"
        elif entry["claimed"] and entry["kind"] == "weekly":
            state = "✅ Todo canjeado esta semana"
        elif entry["claimed"] and entry["kind"] == "once":
            state = "✅ Canjeada" if entry["steps"] == 1 else "✅ Todos los niveles canjeados"
        elif entry["claimed"]:
            state = "✅ Canjeada hoy"
        elif entry["ready"]:
            state = "🎁 Lista para canjear"
            if entry.get("ready_count", 1) > 1:
                state += f" · y {entry['ready_count'] - 1} nivel{'es' if entry['ready_count'] > 2 else ''} más"
        elif entry.get("note"):
            state = entry["note"]
        elif entry["goal"] == 1:
            state = "Pendiente"
        else:
            share = entry["progress"] / max(1, entry["goal"])
            state = f"`{_bar(share, 10)}` {_amount(entry['progress'], '')}/{_amount(entry['goal'], entry['unit'])}"
        text = f"{head}\n{entry['desc']}\n-# {state}"
        if entry["claimed"]:
            button = discord.ui.Button(label="Canjeada", style=GREY_BUTTON, disabled=True)
        else:
            button = discord.ui.Button(label="Canjear", style=discord.ButtonStyle.success if entry["ready"] else GREY_BUTTON, disabled=not entry["ready"])
            button.callback = self._claim(entry["id"])
        return discord.ui.Section(discord.ui.TextDisplay(text), accessory=button)

    def _build(self) -> None:
        self.clear_items()
        store = _store(self.bot)
        rows = store.rewards(self.guild.id, self.member.id)
        ready = store.claimable_rewards(self.guild.id, self.member.id)
        waiting = {kind: sum(r.get("ready_count", 1) for r in rows if r["kind"] == kind and r["ready"] and not r["claimed"]) for kind, *_ in self.TABS}
        if self.tab is None:
            self.tab = next((kind for kind, *_ in self.TABS if waiting[kind]), self.TABS[0][0])
        box = discord.ui.Container(accent_color=GREEN if ready else AMBER)
        box.add_item(discord.ui.TextDisplay(
            f"## 🎯 Recompensas de {_clip(getattr(self.member, 'display_name', 'ti'), 40)}\n"
            "-# Se completan solas mientras estás por el server. Pulsa Canjear para cobrarlas."
        ))
        if self.notice:
            box.add_item(discord.ui.TextDisplay(self.notice))
        tabs = discord.ui.ActionRow()
        for kind, label, _note in self.TABS:
            button = discord.ui.Button(
                label=f"{label} · {waiting[kind]}" if waiting[kind] else label,
                style=discord.ButtonStyle.primary if kind == self.tab else GREY_BUTTON,
            )
            button.callback = self._open_tab(kind)
            tabs.add_item(button)
        box.add_item(tabs)
        _gap(box, line=True, large=True)
        note = next(n for kind, _label, n in self.TABS if kind == self.tab)
        entries = [r for r in rows if r["kind"] == self.tab]
        # Primero lo que se puede canjear, luego lo que está a medias y al final lo ya canjeado.
        entries.sort(key=lambda r: (0 if r["ready"] and not r["claimed"] else 2 if r["claimed"] else 1))
        pages = max(1, math.ceil(len(entries) / self.PAGE))
        self.page = max(0, min(self.page, pages - 1))
        if pages > 1:
            note += f"\nPágina {self.page + 1} de {pages}"
        box.add_item(discord.ui.TextDisplay(f"-# {note}"))
        for entry in entries[self.page * self.PAGE : (self.page + 1) * self.PAGE]:
            _gap(box)
            box.add_item(self._row(entry))
        _gap(box, line=True, large=True)
        row = discord.ui.ActionRow()
        if pages > 1:
            back = discord.ui.Button(label="◀", style=GREY_BUTTON, disabled=self.page == 0)
            back.callback = self._turn_page(-1)
            row.add_item(back)
            forward = discord.ui.Button(label="▶", style=GREY_BUTTON, disabled=self.page >= pages - 1)
            forward.callback = self._turn_page(1)
            row.add_item(forward)
        claim_all = discord.ui.Button(
            label=f"Canjear todo ({ready})" if ready else "Nada que canjear",
            style=discord.ButtonStyle.success if ready else GREY_BUTTON,
            disabled=not ready,
        )
        claim_all.callback = self._claim_all
        row.add_item(claim_all)
        box.add_item(row)
        self.add_item(box)

    TABS = (
        ("daily", "Diarias", f"Cada día salen {rw.DAILY_COUNT} al azar, de 15 a 35 ec según lo difíciles. Vuelven a las 00:00: si no las canjeas ese día, se pierden."),
        ("weekly", "Semanales", "Rachas y retos de lunes a domingo, por niveles. El lunes vuelven a cero."),
        ("once", "Metas", "Una vez cada nivel. Cuenta también lo que hiciste antes."),
        ("season", "Temporada", "Una vez por temporada. Las tiradas cuentan solo el día que empieza; se canjea hasta la siguiente."),
    )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.member.id:
            await _ephemeral(interaction, "Esto no es tuyo.")
            return False
        return True

    def _open_tab(self, kind: str) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            self.tab, self.notice, self.page = kind, "", 0
            self._build()
            await interaction.response.edit_message(view=self)

        return _cb

    def _turn_page(self, step: int) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            self.page, self.notice = self.page + step, ""
            self._build()
            await interaction.response.edit_message(view=self)

        return _cb

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item[Any]) -> None:
        log.exception("Error en las recompensas", exc_info=error)
        with suppress(discord.HTTPException):
            await _ephemeral(interaction, "❌ Algo ha fallado. Inténtalo de nuevo.")

    async def _after(self, interaction: discord.Interaction, notice: str, paid: bool) -> None:
        self.notice = notice
        self._build()
        await interaction.response.edit_message(view=self)
        if paid:
            log.info("Recompensas en %s: %s %s", self.guild.id, self.member.id, notice)
            await _refresh_profile(self.bot, self.guild, self.member, self.profile)
            schedule_banner_refresh(self.bot, self.guild.id)

    def _claim(self, reward_id: str) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            error, amount = _store(self.bot).claim_reward(self.guild.id, self.member.id, reward_id)
            if error:
                await self._after(interaction, f"❌ {error}", False)
                return
            coins = _store(self.bot).user(self.guild.id, self.member.id)["coins"]
            await self._after(interaction, f"🎁 **+{amount} ec** · ahora tienes {_amount(coins, 'ec')}.", True)

        return _cb

    async def _claim_all(self, interaction: discord.Interaction) -> None:
        count, total = _store(self.bot).claim_all_rewards(self.guild.id, self.member.id)
        if not count:
            await self._after(interaction, "No hay nada listo para canjear.", False)
            return
        coins = _store(self.bot).user(self.guild.id, self.member.id)["coins"]
        what = "1 recompensa" if count == 1 else f"{count} recompensas"
        await self._after(interaction, f"🎁 **+{total} ec** por {what} · ahora tienes {_amount(coins, 'ec')}.", True)


def build_rules_view(cfg: dict[str, Any]) -> discord.ui.LayoutView:
    box = discord.ui.Container(accent_color=_color(cfg["banner_color"]))
    box.add_item(discord.ui.TextDisplay("## Cómo funciona"))
    _gap(box, line=True, large=True)

    # Gacha: una línea por rareza, de la más rara a la más común.
    lines = [f"### ✦ Gacha\n-# {gp.PULL_PRICE} ec la tirada · 🔥 oferta: {gp.PACK_SIZE} por {gp.PACK_PRICE} ec · Tirar ×{gp.MULTI_MAX} de golpe"]
    lines.append(f"✦ **{_clip(cfg['banner_name'], 60)}** · {gp.one_in(gp.base_chance(cfg))}")
    for item in reversed(cfg["rarities"]):
        chance = gp.gacha_rarity_chance(cfg, item["id"])
        if chance <= 0:
            continue
        pool = gp.gacha_pool(cfg, item["id"])
        prizes = [p["name"] for p in pool if p["type"] == "prize"][:3]
        looks = sum(1 for p in pool if p["type"] == "cosmetic")
        if looks:
            prizes.append(f"{looks} {'cosmético' if looks == 1 else 'cosméticos'}")
        things = sum(1 for p in pool if p["type"] == "object")
        if things:
            prizes.append(f"{things} {'objeto' if things == 1 else 'objetos'}")
        lines.append(f"{_dot(item['color'])} **{item['name']}** · {_often(chance)}" + (f"\n-# {_clip(', '.join(prizes), 120)}" if prizes else ""))
    box.add_item(discord.ui.TextDisplay("\n".join(lines)))
    _gap(box)
    soft = round(cfg["hard_pity"] * 0.75)
    box.add_item(discord.ui.TextDisplay(
        f"🛡️ **Pity** · a las {cfg['hard_pity']} tiradas sin el destacado, te toca seguro.\n"
        f"-# Desde la tirada {soft} cada vez es más fácil. Apostar un día te suma +{gp_fmt(cfg['daily_pity'])}."
    ))
    looks_chance = sum(gp.item_chance(cfg, r["id"], "cosmetic") for r in cfg["rarities"])
    if looks_chance > 0:
        _gap(box)
        repeated = " · ".join(f"{_dot(r['color'])} {gp.duplicate_coins(cfg, r['id'])} ec" for r in cfg["rarities"])
        box.add_item(discord.ui.TextDisplay(
            f"🎨 **Cosméticos y etiquetas** para tu perfil · {gp.one_in(looks_chance)}\n"
            f"-# Algunas etiquetas se inventan con gente y canales del server. Si ya lo tienes, se cambia por ecos: {repeated}"
        ))
    objects_chance = sum(gp.item_chance(cfg, r["id"], "object") for r in cfg["rarities"])
    if objects_chance > 0:
        _gap(box)
        repeated = " · ".join(f"{_dot(r['color'])} {gp.duplicate_object_coins(cfg, r['id'])} ec" for r in cfg["rarities"])
        box.add_item(discord.ui.TextDisplay(
            f"◆ **Objetos coleccionables** ({len(cfg.get('objects', []))}: Pokémon, Valorant, Genshin, Dark Souls, anime…) · {gp.one_in(objects_chance)}\n"
            f"-# Repetidos, se cambian por ecos: {repeated}"
        ))
    _gap(box, line=True, large=True)

    # Cinta
    total = gp.roulette_total(cfg)
    lines = [f"### 🎞️ Cinta\n-# {cfg['spin_price']} ec la tirada · la primera del día gratis · nunca sale vacía"]
    for reward in sorted(cfg["roulette"], key=lambda r: -gp.rarity_level(cfg, r["rarity"])):
        lines.append(f"{_rarity_dot(cfg, reward['rarity'])} {gp.roulette_name(cfg, reward)} · {_pct(max(0, reward['weight']) / total)}")
    lines.append(
        f"-# 🚀 **Boost**: empuja la cinta 1 o 2 casillas y te llevas la de después. "
        f"**{gp.TICKET_MULT} o nada**: cobras {cfg['spin_price']} ec o lanzas la moneda por un **Boosted Ticket** "
        f"(una tirada que vale ×{gp.TICKET_MULT}). **Recarga de emergencia**: +{gp.RECHARGE_AMOUNT} ec cuando tengas menos de {gp.RECHARGE_BELOW}."
    )
    box.add_item(discord.ui.TextDisplay("\n".join(lines)))
    _gap(box, line=True, large=True)

    # Ruleta
    slots = len(gp.CASINO_WHEEL)
    reds = len(gp.CASINO_RED)
    box.add_item(discord.ui.TextDisplay(
        f"### 🎰 Ruleta\n-# Apuestas de 1 a {gp.CASINO_MAX_BET} ec, la cantidad que quieras\n"
        f"🔴 Rojo o ⚫ negro · paga **×2** · sale el {_pct(reds / slots)}\n"
        f"🟢 Verde · paga **×{gp.CASINO_GREEN_MULT}** · sale el {_pct(1 / slots)}"
    ))
    _gap(box, line=True, large=True)
    box.add_item(discord.ui.TextDisplay(
        f"### 🃏 Blackjack\n-# Apuestas de 1 a {gp.BJ_MAX_BET} ec · {bj.DECKS} barajas\n"
        "Gana quien se acerque más a 21 sin pasarse. El crupier pide hasta 17 y se planta.\n"
        "-# Ganar paga ×1,9 (también con blackjack de salida) · empate, te devuelve la apuesta · doblar solo con las dos primeras · sin dividir.\n"
        "-# Si el crupier tiene blackjack de salida, juegas tu mano igual y se descubre al final."
    ))
    _gap(box, line=True, large=True)

    # Ecos y apuestas
    box.add_item(discord.ui.TextDisplay(
        f"### 🪙 Ecos\n{cfg['coins_per_hour']} ec por hora en VC, con al menos otra persona y sin ensordecer."
    ))
    _gap(box)
    # Las diarias de hoy solo se ven en Recompensas.
    dailies = f"**Diarias** · cada día salen {rw.DAILY_COUNT} al azar, de 15 a 35 ec según lo difíciles. Míralas en Recompensas."
    # Las semanales y las metas, en una línea cada una (el detalle está en Recompensas).
    ladders = "\n".join(
        f"{lad.icon} **{lad.name}** · +{lad.reward} ec" + (" por nivel" if len(lad.tiers) > 1 else "")
        + f" · {' / '.join(_amount(g, '') for g in lad.tiers)} {lad.unit}".rstrip()
        for lad in rw.LADDERS
    )
    season = cfg.get("season_start")
    when = f"el {rw.season_label(season)}" if season else "cuando la anuncie un admin"
    season_line = (
        f"{rw.SEASON_ICON} **{rw.SEASON_NAME}** · +{rw.SEASON_REWARD} ec una vez por temporada\n"
        f"-# {rw.SEASON_DESC} Próxima: {when}."
    )
    box.add_item(discord.ui.TextDisplay(_clip_block(
        f"### 🎯 Recompensas\nSe completan solas y se canjean desde tu perfil.\n{dailies}\n\n**Semanales y metas**\n{ladders}\n{season_line}"
    )))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


def ai_guide_text(cfg: dict[str, Any]) -> str:
    """Cómo funciona el nachapon, en texto plano para Noah AI.

    Un glosario de los términos del juego más las mismas reglas que enseña `.nachapon rules`
    (sacadas de la config del servidor, así que precios y probabilidades están al día).
    Hay que llamarla con un bucle de asyncio en marcha: monta la vista de las reglas.
    """
    glossary = "\n".join((
        "Guía del Gachapon / Nachapon (el juego de Noah). Se abre con `.nachapon` o `.noah gachapon`.",
        "",
        "Glosario:",
        f"- Ecos (ec): la moneda del juego. Se ganan estando en VC con al menos otra persona y sin ensordecer ({cfg['coins_per_hour']} ec por hora) y con las Recompensas del perfil.",
        "- Banner: la pantalla compartida que saca `.nachapon`. Todos ven en directo quién juega y qué le sale. "
        f"Juega una persona cada vez (el turno); si quien juega no pulsa nada en {TURN_IDLE_SECONDS} s, otra persona puede quedárselo. Nada se cierra solo: se sale con Salir o Volver.",
        f"- Destacado: el premio estrella del banner (ahora «{cfg['banner_name']}»). Solo sale en el gacha.",
        f"- Gacha: tiradas que sueltan premios por rareza (cosméticos, etiquetas, objetos coleccionables y el destacado). {gp.PULL_PRICE} ec la tirada, oferta de {gp.PACK_SIZE} por {gp.PACK_PRICE} ec, y «Tirar ×{gp.MULTI_MAX}» para tirar {gp.MULTI_MAX} de golpe. Las «tiradas de gacha» son tiradas guardadas para usar ahí.",
        f"- Pity: contador de tiradas de gacha sin el destacado. Al llegar a {cfg['hard_pity']} toca seguro; desde el 75 % es cada vez más fácil. Apostar un día también suma un poco.",
        f"- Cinta: una ruleta de premios (ecos, tiradas de gacha, recargas, objetos, Boost, Boosted Ticket…). {cfg['spin_price']} ec la tirada y nunca sale vacía. Las «tiradas de cinta» son tiradas compradas para usar ahí.",
        "- Tirada gratis: la primera tirada de cinta de cada día es gratis. El botón pone «Tirar gratis»; se usa antes que las tuyas y no gasta ninguna.",
        f"- Boosted Ticket: una tirada de cinta que multiplica por {gp.TICKET_MULT} lo que toque. Se consigue en la cinta (la casilla «BOOSTED») o ganando el «{gp.TICKET_MULT} o nada». "
        f"Se gasta con su botón en la cinta; con {gp.MULTI_MAX} o más se pueden gastar de golpe (Boosted Ticket ×{gp.MULTI_MAX}). No usa la tirada gratis.",
        f"- {gp.TICKET_MULT} o nada: una casilla de la cinta. Eliges cobrar {cfg['spin_price']} ec o lanzar una moneda (50 %): si sale bien te llevas un Boosted Ticket; si no, nada.",
        "- Boost: una casilla de la cinta que la empuja 1 o 2 casillas más; te llevas la de después.",
        f"- Recarga de emergencia: se gana en la cinta y se guarda. Si te quedan menos de {gp.RECHARGE_BELOW} ec, gastas una y recibes +{gp.RECHARGE_AMOUNT} ec "
        "(botón 🔋 Recarga del banner o `.nachapon recarga`). Sin recargas guardadas no se puede usar.",
        "- Rarezas: cada premio tiene una rareza (de común a la más rara). Los cosméticos y objetos repetidos se cambian por ecos.",
        "- Cosméticos y etiquetas: decoran tu perfil (`.nachapon profile` → Personalizar). Algunas etiquetas se inventan con gente y canales del server.",
        "- Objetos coleccionables: figuritas (Pokémon, Valorant, Genshin, Dark Souls, anime…) que se coleccionan; `.nachapon collection` enseña lo que ha salido en el server.",
        f"- Ruleta (casino): apuestas de 1 a {gp.CASINO_MAX_BET} ec a rojo, negro o verde.",
        f"- Blackjack: apuestas de 1 a {gp.BJ_MAX_BET} ec contra el crupier.",
        "- Doblar (blackjack): con las dos primeras cartas puedes doblar la apuesta; recibes una sola carta más y te plantas. No se puede dividir ni hay seguro.",
        "- Apuestas entre la gente: cualquiera abre una desde el banner con Nueva apuesta (una pregunta, p. ej. «¿Llega Marco antes de las 22:00?», "
        f"sus opciones, p. ej. «Sí, No», y de 1 a {gp.BET_MAX_HOURS} h para apostar). Los demás ponen los ecos que quieran en una opción; quien la abre no puede apostar en ella. "
        "Al cerrar, quien la abrió elige la opción ganadora (o la cancela mientras está abierta y se devuelve todo). "
        f"Después hay {gp.BET_REVIEW_SECONDS // 3600} h de revisión en la que se puede reportar si el resultado parece falso; "
        f"con {cfg.get('reports_to_freeze', 2)} reportes se congela hasta que un admin la revise. "
        "El bote se reparte entre quienes acertaron, en proporción a lo que puso cada uno; si nadie acertó, o la apuesta caduca sin resolverse, cada uno recupera lo suyo. "
        "`.nachapon bets` lista las abiertas.",
        "- Comprar: desde la cinta y el gacha se compran tiradas con ecos (botón Comprar).",
        "- Historial: un botón del banner que enseña tus últimas jugadas.",
        "- Perfil (`.nachapon profile [@usuario]`): una imagen con tus ecos, colección y cosméticos. "
        "Personalizar abre un panel privado con un desplegable por ranura para equipar los cosméticos y la etiqueta que ya tienes; en la Vitrina eliges qué objetos se ven. "
        "Recompensas enseña las misiones y deja canjearlas.",
        "- Recompensas: misiones diarias (salen unas cuantas al azar cada día), semanales y metas, que se completan solas jugando y se canjean en el perfil por ecos. "
        "La temporada da un premio extra una vez cuando empieza (la fija un admin).",
        "- Pasar ecos: `.nachapon give @usuario <cantidad>` le pasa ecos a otra persona; pide confirmación.",
        "- Top: `.nachapon top` (ecos) con `--pity`, `--tickets` (Boosted Tickets) o `--nacha` (tiradas de gacha); `-n 20` enseña más puestos y `--interactive` abre un panel para cambiar de categoría.",
        "- Colección: `.nachapon collection` enseña todo lo que ha salido en el server, de lo más raro a lo más común.",
        "- Novedades: el banner tiene una sección con los cambios de cada versión del juego.",
    ))
    view = build_rules_view(cfg)
    rules = [item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay)]
    body = "\n\n".join(rules).replace("-# ", "").replace("**", "")
    return f"{glossary}\n\nReglas y probabilidades actuales (lo mismo que `.nachapon rules`):\n{body}"


def _clip_block(text: str, limit: int = 3900) -> str:
    """Un TextDisplay admite 4000 caracteres: si se pasa, se corta por líneas."""
    if len(text) <= limit:
        return text
    lines, size = [], 0
    for line in text.split("\n"):
        if size + len(line) + 1 > limit - 40:
            lines.append("-# …y más en `.nachapon profile` → Recompensas.")
            break
        lines.append(line)
        size += len(line) + 1
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Panel de admin (privado)

SECTIONS = (
    ("banner", "✦ Banner", "Destacado, pity, imagen y rol"),
    ("gacha", "🎁 Premios del gacha", "Lo que puede tocar al tirar"),
    ("cinta", "🎞️ Cinta", "Premios de la cinta y cuánto salen"),
    ("cosmeticos", "🎨 Cosméticos", "Marcos, fondos, colores y etiquetas"),
    ("objetos", "◆ Objetos", "Coleccionables, imágenes y a quién quitárselos"),
    ("rarezas", "⭐ Rarezas", "Colores y cuánto sale cada una"),
    ("economia", "🪙 Ecos", "Ecos por hora y precios"),
)
KIND_LABELS = {
    "coins": "Ecos", "spins": "Tiradas de cinta", "gacha": "Tiradas de gacha",
    "recharge": "Recarga de emergencia", "object": "Objeto al azar", "ticket": "Boosted Ticket",
    "don": "10 o nada", "boost": "Boost (empuja 1 o 2)", "item": "Premio especial",
}
COUNTED_KINDS = ("spins", "gacha", "pity", "recharge", "ticket")  # los que dan «n» de algo
PAGE_SIZE = 6


def _weight_for(chance: float, others: float) -> float | None:
    """Peso con el que algo sale con probabilidad `chance` (0-1) si el resto suma `others`."""
    if not 0 < chance < 1:
        return None
    if others <= 0:
        return 1.0
    return round(chance * others / (1 - chance), 6)


def _parse_pct(text: str) -> float | None:
    try:
        return float(text.replace(",", ".").replace("%", "").strip())
    except ValueError:
        return None


class AdminPanel(discord.ui.LayoutView):
    """Panel por filas: un desplegable de secciones, una fila por cosa con su botón y,
    al pulsar «Ver», una ficha con lo que se puede hacer con ella."""

    def __init__(self, bot: discord.Client, guild: discord.Guild, owner_id: int, section: str = "banner") -> None:
        super().__init__(timeout=900)
        self.bot, self.guild, self.owner_id = bot, guild, owner_id
        self.section = section
        self.detail: str | None = None  # id de lo que se está viendo en ficha
        self.page = 0
        self.cos_slot = "arch"  # ranura que se ve en Cosméticos
        self._build()

    @property
    def store(self) -> gp.GachaponStore:
        return _store(self.bot)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not _is_admin(interaction.user):
            await _ephemeral(interaction, "Solo los admins pueden usar este panel.")
            return False
        return True

    # estructura -------------------------------------------------------------

    def _build(self) -> None:
        self.clear_items()
        cfg = self.store.config(self.guild.id)
        box = discord.ui.Container(accent_color=RED)
        if self.detail is not None and getattr(self, f"_detail_{self.section}")(box, cfg):
            self.add_item(box)
            return
        self.detail = None
        box.add_item(discord.ui.TextDisplay("## Panel del gachapon\n-# Solo lo ves tú. Lo que cambies se aplica al momento."))
        box.add_item(self._section_select())
        _gap(box, line=True, large=True)
        getattr(self, f"_page_{self.section}")(box, cfg)
        self.add_item(box)

    def _section_select(self) -> discord.ui.ActionRow:
        select: discord.ui.Select[Any] = discord.ui.Select(
            options=[discord.SelectOption(label=label, value=key, description=desc, default=key == self.section) for key, label, desc in SECTIONS],
            min_values=1,
            max_values=1,
        )

        async def _cb(interaction: discord.Interaction) -> None:
            self.section, self.detail, self.page = select.values[0], None, 0
            await self.refresh(interaction)

        select.callback = _cb
        row = discord.ui.ActionRow()
        row.add_item(select)
        return row

    async def refresh(self, interaction: discord.Interaction) -> None:
        self._build()
        if interaction.response.is_done():
            await interaction.edit_original_response(view=self)
        else:
            await interaction.response.edit_message(view=self)

    def _open(self, key: str) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            self.detail = key
            await self.refresh(interaction)

        return _cb

    async def _back(self, interaction: discord.Interaction) -> None:
        self.detail = None
        await self.refresh(interaction)

    def _flip(self, step: int) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            self.page = max(0, self.page + step)
            await self.refresh(interaction)

        return _cb

    def _slice(self, items: list[Any], size: int = PAGE_SIZE) -> list[Any]:
        pages = max(1, -(-len(items) // size))
        self.page = min(self.page, pages - 1)
        return items[self.page * size : (self.page + 1) * size]

    def _rows(self, box: discord.ui.Container, rows: list[tuple[str, str, discord.ui.Button]]) -> None:
        for index, (title, sub, button) in enumerate(rows):
            if index:
                _gap(box)
            box.add_item(_row(title, sub, button))

    def _footer(self, box: discord.ui.Container, total: int, buttons: list[discord.ui.Button], size: int = PAGE_SIZE) -> None:
        row = discord.ui.ActionRow()
        for button in buttons:
            row.add_item(button)
        pages = max(1, -(-total // size))
        if pages > 1:
            row.add_item(_action("◀", self._flip(-1), disabled=self.page == 0))
            row.add_item(discord.ui.Button(label=f"{self.page + 1} de {pages}", disabled=True))
            row.add_item(_action("▶", self._flip(1), disabled=self.page >= pages - 1))
        if row.children:
            _gap(box, line=True, large=True)
            box.add_item(row)

    def _card(self, box: discord.ui.Container, title: str, lines: list[str], buttons: list[discord.ui.Button], note: str = "") -> bool:
        """Ficha de una cosa: título, sus datos fila a fila y los botones."""
        box.add_item(discord.ui.TextDisplay(f"## {title}"))
        _gap(box, line=True, large=True)
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
        _gap(box, large=True)
        row = discord.ui.ActionRow()
        for button in [*buttons, _action("Volver", self._back)]:
            row.add_item(button)
        box.add_item(row)
        if note:
            box.add_item(discord.ui.TextDisplay(f"-# {note}"))
        return True

    # secciones --------------------------------------------------------------

    def _page_banner(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        role_id = cfg.get("banner_role_id")
        image = ("De fondo en el banner" if cfg["image_mode"] == "fondo" else "Encima del banner") if cfg["has_image"] else "Sin imagen"
        self._rows(box, [
            (f"✦ {_clip(cfg['banner_name'], 60)}", f"Destacado · {gp.one_in(gp.base_chance(cfg))} · color {cfg['banner_color']}", _action("Editar", self._edit_banner)),
            ("📝 Descripción", _clip(cfg.get("banner_desc") or "", 100) or "Sin descripción", _action("Editar", self._edit_desc)),
            ("🛡️ Pity", f"Seguro a las {cfg['hard_pity']} tiradas · apostar un día suma +{gp_fmt(cfg['daily_pity'])}", _action("Editar", self._edit_banner)),
            ("🖼️ Imagen", image, _action("Cambiar" if cfg["has_image"] else "Subir", self._upload_image)),
            ("🏷️ Rol al ganarlo", f"<@&{role_id}>" if role_id else "Ninguno", _action("Quitar", self._clear_role, disabled=not role_id)),
            ("🏆 Ganadores", self._winners_line(), _action("Ver", self._open("winners"))),
        ])
        _gap(box)
        roles = discord.ui.ActionRow()
        select: discord.ui.RoleSelect[Any] = discord.ui.RoleSelect(placeholder="Elegir el rol que se da al ganar", min_values=1, max_values=1)

        async def _role(interaction: discord.Interaction) -> None:
            role_obj = select.values[0]
            me = self.guild.me
            if me is None or role_obj >= me.top_role or role_obj.managed:
                await _ephemeral(interaction, "No puedo dar ese rol: tiene que estar por debajo del mío y no ser de un bot.")
                return
            self.store.update_config(self.guild.id, banner_role_id=role_obj.id)
            await self.refresh(interaction)

        select.callback = _role
        roles.add_item(select)
        box.add_item(roles)
        if cfg["has_image"]:
            self._footer(box, 0, [_action("Quitar imagen", self._remove_image, discord.ButtonStyle.danger)])
        box.add_item(discord.ui.TextDisplay(f"-# Con el pity, de media toca en unas {round(gp.expected_hours(cfg))} h en VC."))

    def _winners_line(self) -> str:
        rows = self.store.banner_winners(self.guild.id)
        if not rows:
            return "Nadie ha ganado el destacado todavía"
        total = sum(times for _, times in rows)
        return f"{_plural(len(rows), 'persona', 'personas')} · {_plural(total, 'vez', 'veces')} en total"

    def _detail_banner(self, box: discord.ui.Container, cfg: dict[str, Any]) -> bool:
        if self.detail != "winners":
            return False
        rows = self.store.banner_winners(self.guild.id)
        lines = [f"`#{i}` <@{uid}> · **{_plural(times, 'vez', 'veces')}**" for i, (uid, times) in enumerate(rows[:30], start=1)]
        if not lines:
            lines = ["Nadie lo ha ganado todavía."]
        recent = self.store.winners(self.guild.id)[:5]
        if recent:
            lines.append("\n**Últimos**")
            lines += [f"<@{w['user_id']}> · {_clip(w.get('prize', cfg['banner_name']), 40)} · <t:{w['at']}:R>" for w in recent]
        return self._card(box, f"🏆 Ganadores de {_clip(cfg['banner_name'], 60)}", lines, [], "Cuenta todas las veces que a cada persona le ha tocado el destacado.")

    def _prize_chance(self, cfg: dict[str, Any], prize: dict[str, Any]) -> float:
        same = sum(1 for g in cfg["gacha"] if g["rarity"] == prize["rarity"])
        return gp.item_chance(cfg, prize["rarity"], "prize") / max(1, same)

    def _page_gacha(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        box.add_item(discord.ui.TextDisplay(f"-# {gp.PULL_PRICE} ec la tirada · {gp.PACK_SIZE} por {gp.PACK_PRICE} ec · los cosméticos van en su propia sección"))
        _gap(box)
        prizes = sorted(cfg["gacha"], key=lambda g: -gp.rarity_level(cfg, g["rarity"]))
        rows = []
        for prize in self._slice(prizes):
            sub = f"{_rarity_dot(cfg, prize['rarity'])} {gp.rarity(cfg, prize['rarity'])['name']} · {_often(self._prize_chance(cfg, prize))}"
            rows.append((f"{prize.get('icon', '🎁')} {_clip(prize['name'], 60)}", sub, _action("Ver", self._open(str(prize["id"])))))
        self._rows(box, rows)
        self._footer(box, len(prizes), [_action("Añadir premio", self._gacha_modal(None), discord.ButtonStyle.success)])

    def _detail_gacha(self, box: discord.ui.Container, cfg: dict[str, Any]) -> bool:
        prize = next((g for g in cfg["gacha"] if str(g["id"]) == self.detail), None)
        if prize is None:
            return False
        lines = [
            f"Rareza · {_rarity_dot(cfg, prize['rarity'])} **{gp.rarity(cfg, prize['rarity'])['name']}**",
            f"Sale · **{_often(self._prize_chance(cfg, prize))}**",
        ]
        if prize.get("coins"):
            lines.append(f"Da · **{prize['coins']} ec**")
        buttons = [
            _action("Editar", self._gacha_modal(self.detail), discord.ButtonStyle.primary),
            _action("Borrar", self._delete("gacha"), discord.ButtonStyle.danger),
        ]
        return self._card(box, f"{prize.get('icon', '🎁')} {_clip(prize['name'], 80)}", lines, buttons, "Los premios de una misma rareza salen igual de a menudo.")

    def _page_cinta(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        box.add_item(discord.ui.TextDisplay(f"-# {cfg['spin_price']} ec la tirada · la primera del día gratis · nunca sale vacía"))
        _gap(box)
        total = gp.roulette_total(cfg)
        rewards = sorted(cfg["roulette"], key=lambda r: -gp.rarity_level(cfg, r["rarity"]))
        rows = []
        for reward in self._slice(rewards):
            sub = f"{_rarity_dot(cfg, reward['rarity'])} {gp.rarity(cfg, reward['rarity'])['name']} · {_pct(max(0, reward['weight']) / total)}"
            rows.append((_clip(gp.roulette_name(cfg, reward), 60), sub, _action("Ver", self._open(str(reward["id"])))))
        self._rows(box, rows)
        self._footer(box, len(rewards), [_action("Añadir premio", self._roulette_modal(None), discord.ButtonStyle.success)])

    def _detail_cinta(self, box: discord.ui.Container, cfg: dict[str, Any]) -> bool:
        reward = next((r for r in cfg["roulette"] if str(r["id"]) == self.detail), None)
        if reward is None:
            return False
        lines = [
            f"Tipo · **{KIND_LABELS.get(reward['kind'], reward['kind'])}**",
            f"Rareza · {_rarity_dot(cfg, reward['rarity'])} **{gp.rarity(cfg, reward['rarity'])['name']}**",
            f"Sale · **{_pct(max(0, reward['weight']) / gp.roulette_total(cfg))}** de las veces",
        ]
        buttons = [
            _action("Editar", self._roulette_modal(self.detail), discord.ButtonStyle.primary),
            _action("Borrar", self._delete("roulette"), discord.ButtonStyle.danger),
        ]
        return self._card(box, _clip(gp.roulette_name(cfg, reward), 80), lines, buttons, "Si cambias cuánto sale, el resto se reparte lo que queda.")

    def _cosmetic_chance(self, cfg: dict[str, Any], item: dict[str, Any]) -> float:
        if item.get("default") or not item.get("gacha"):
            return 0.0
        same = sum(1 for p in gp.gacha_pool(cfg, item["rarity"]) if p["type"] == "cosmetic")
        return gp.item_chance(cfg, item["rarity"], "cosmetic") / max(1, same)

    def _page_cosmeticos(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        slot = self.cos_slot
        share = float(cfg.get("cosmetic_share", gp.DEFAULT_COSMETIC_SHARE))
        box.add_item(_row("Frecuencia", f"El {_pct(share)} de lo que sale en cada rareza es un cosmético", _action("Editar", self._cosmetic_share)))
        _gap(box)
        slots = discord.ui.ActionRow()
        slot_select: discord.ui.Select[Any] = discord.ui.Select(
            options=[discord.SelectOption(label=label, value=key, default=key == slot) for key, label in gp.SLOTS], min_values=1, max_values=1
        )

        async def _pick_slot(interaction: discord.Interaction) -> None:
            self.cos_slot, self.page = slot_select.values[0], 0
            await self.refresh(interaction)

        slot_select.callback = _pick_slot
        slots.add_item(slot_select)
        box.add_item(slots)
        _gap(box)
        # Las etiquetas inventadas con gente y canales van al final.
        items = sorted((c for c in cfg["cosmetics"] if c["slot"] == slot), key=lambda c: bool(c.get("generated")))
        rows = []
        for item in self._slice(items, 5):
            if item.get("default"):
                sub = "Gratis para todos"
            elif item.get("gacha"):
                sub = f"{_rarity_dot(cfg, item['rarity'])} {gp.rarity(cfg, item['rarity'])['name']} · {_often(self._cosmetic_chance(cfg, item))}"
            else:
                sub = f"{_rarity_dot(cfg, item['rarity'])} {gp.rarity(cfg, item['rarity'])['name']} · 🚫 no sale en el gacha"
            name = ("🎲 " if item.get("generated") else "✏️ " if item.get("custom") else "") + _clip(item["name"], 60)
            rows.append((name, sub, _action("Ver", self._open(item["id"]))))
        self._rows(box, rows)
        new = []
        if slot in gp.CUSTOM_SLOTS:
            new.append(_action("Nuevo color" if slot == "color" else "Nueva etiqueta", self._cosmetic_new, discord.ButtonStyle.success))
        self._footer(box, len(items), new, 5)

    def _detail_cosmeticos(self, box: discord.ui.Container, cfg: dict[str, Any]) -> bool:
        item = gp.cosmetic(cfg, self.detail or "")
        if item is None:
            return False
        lines = [f"Tipo · **{gp.SLOT_NAMES[item['slot']]}**" + (" · inventada con gente y canales" if item.get("generated") else "")]
        if item["slot"] == "color" and item.get("value") and item["value"] != "rainbow":
            lines.append(f"Color · **{item['value']}**")
        if item.get("default"):
            lines.append("**Gratis para todos.** No sale en el gacha.")
        else:
            lines.append(f"Rareza · {_rarity_dot(cfg, item['rarity'])} **{gp.rarity(cfg, item['rarity'])['name']}**")
            lines.append(f"En el gacha · **{_often(self._cosmetic_chance(cfg, item))}**" if item.get("gacha") else "En el gacha · **no sale**")
        buttons = []
        if not item.get("default"):
            owners = self.store.owners(self.guild.id, item["id"])
            lines.append(f"Lo tienen · **{_plural(len(owners), 'persona', 'personas')}**")
            buttons.append(_action("Cambiar rareza", self._cosmetic_rarity, discord.ButtonStyle.primary))
            if not item.get("generated"):
                buttons.append(_action("Sacar del gacha" if item.get("gacha") else "Meter en el gacha", self._cosmetic_toggle))
            buttons.append(_action("Quitar a todos", self._remove_all, discord.ButtonStyle.danger, disabled=not owners))
        if item.get("custom"):
            buttons.append(_action("Borrar", self._cosmetic_delete, discord.ButtonStyle.danger))
        note = "Para quitárselo a una persona: `.nachapon quitar nombre @persona`." if not item.get("default") else ""
        return self._card(box, _clip(item["name"], 80), lines, buttons, note)

    def _object_chance(self, cfg: dict[str, Any], item: dict[str, Any]) -> float:
        if not item.get("gacha"):
            return 0.0
        same = sum(1 for p in gp.gacha_pool(cfg, item["rarity"]) if p["type"] == "object")
        return gp.item_chance(cfg, item["rarity"], "object") / max(1, same)

    def _page_objetos(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        share = float(cfg.get("object_share", gp.DEFAULT_OBJECT_SHARE))
        objects = cfg.get("objects", [])
        missing = sum(1 for o in objects if self.store.object_image(o["id"]) is None)
        box.add_item(_row("Frecuencia", f"El {_pct(share)} de lo que sale en cada rareza es un objeto", _action("Editar", self._object_share)))
        _gap(box)
        sets = sorted({o["set"] for o in objects})
        current = getattr(self, "obj_set", None)
        if current not in sets:
            current = self.obj_set = sets[0] if sets else None
        if sets:
            row = discord.ui.ActionRow()
            select: discord.ui.Select[Any] = discord.ui.Select(
                options=[discord.SelectOption(label=name, value=name, default=name == current,
                                              description=_plural(sum(1 for o in objects if o["set"] == name), "objeto", "objetos")) for name in sets[:25]],
                min_values=1, max_values=1,
            )

            async def _pick(interaction: discord.Interaction) -> None:
                self.obj_set, self.page = select.values[0], 0
                await self.refresh(interaction)

            select.callback = _pick
            row.add_item(select)
            box.add_item(row)
            _gap(box)
        items = sorted((o for o in objects if o["set"] == current), key=lambda o: (-gp.rarity_level(cfg, o["rarity"]), o["name"]))
        rows = []
        for item in self._slice(items, 5):
            sub = f"{_rarity_dot(cfg, item['rarity'])} {gp.rarity(cfg, item['rarity'])['name']} · " + (
                _often(self._object_chance(cfg, item)) if item.get("gacha") else "🚫 no sale")
            if self.store.object_image(item["id"]) is None:
                sub += " · sin imagen"
            rows.append((_clip(item["name"], 60), sub, _action("Ver", self._open(item["id"]))))
        self._rows(box, rows)
        self._footer(box, len(items), [_action("Volver a bajar imágenes", self._object_sync)], 5)
        box.add_item(discord.ui.TextDisplay(
            f"-# {len(objects)} objetos · {missing} sin imagen todavía. Las imágenes se bajan solas al arrancar el bot; "
            "si alguna falla, pon tú la dirección en su ficha."
        ))

    def _detail_objetos(self, box: discord.ui.Container, cfg: dict[str, Any]) -> bool:
        item = gp.game_object(cfg, self.detail or "")
        if item is None:
            return False
        owners = self.store.owners(self.guild.id, item["id"])
        has_image = self.store.object_image(item["id"]) is not None
        lines = [
            f"Saga · **{item['set']}**",
            f"Rareza · {_rarity_dot(cfg, item['rarity'])} **{gp.rarity(cfg, item['rarity'])['name']}**",
            f"En el gacha · **{_often(self._object_chance(cfg, item))}**" if item.get("gacha") else "En el gacha · **no sale**",
            f"Imagen · **{'descargada' if has_image else 'falta'}**" + (f" · {_clip(item['url'], 80)}" if item.get("url") else ""),
            f"Lo tienen · **{_plural(len(owners), 'persona', 'personas')}**" + (": " + ", ".join(f"<@{u}>" for u in owners[:10]) if owners else ""),
        ]
        buttons = [
            _action("Cambiar rareza", self._object_rarity, discord.ButtonStyle.primary),
            _action("Sacar del gacha" if item.get("gacha") else "Meter en el gacha", self._object_toggle),
            _action("Imagen", self._object_url),
            _action("Quitar a todos", self._remove_all, discord.ButtonStyle.danger, disabled=not owners),
        ]
        return self._card(box, _clip(gobj.object_label(item), 80), lines, buttons,
                          "Para quitárselo a una persona: `.nachapon quitar nombre @persona`.")

    async def _object_share(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        current = float(cfg.get("object_share", gp.DEFAULT_OBJECT_SHARE)) * 100
        fields = {"share": ("% de cada rareza que son objetos", gp_fmt(current), 5)}

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            value = _parse_pct(modal.value("share"))
            if value is None or not 0 <= value <= 100:
                return "Escribe un número del 0 al 100, por ejemplo 33."
            self.store.update_config(self.guild.id, object_share=value / 100)
            return None

        await interaction.response.send_modal(FormModal("Frecuencia de objetos", fields, _save, self))

    async def _object_rarity(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        item = gp.game_object(cfg, self.detail or "")
        if item is None:
            return
        rarities = [(r["id"], r["name"]) for r in cfg["rarities"]]

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            return self.store.update_object(self.guild.id, item["id"], rarity=modal.choice("rarity"))

        await interaction.response.send_modal(FormModal(_clip(f"Rareza de {item['name']}", 45), {}, _save, self, choices={"rarity": ("Rareza", rarities, item["rarity"])}))

    async def _object_toggle(self, interaction: discord.Interaction) -> None:
        item = gp.game_object(self.store.config(self.guild.id), self.detail or "")
        if item is None:
            return
        error = self.store.update_object(self.guild.id, item["id"], gacha=not item.get("gacha"))
        if error:
            await _ephemeral(interaction, f"❌ {error}")
            return
        self._changed()
        await self.refresh(interaction)

    async def _object_url(self, interaction: discord.Interaction) -> None:
        item = gp.game_object(self.store.config(self.guild.id), self.detail or "")
        if item is None:
            return
        fields = {"url": ("Dirección de la imagen (vacío: la de siempre)", item.get("url") or "", 400)}
        store, folder = self.store, self.store.objects_dir

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            url = modal.value("url").strip() or None
            if url and not re.match(r"https?://", url):
                return "La dirección tiene que empezar por http:// o https://."
            error = store.update_object(self.guild.id, item["id"], url=url)
            if error:
                return error
            await modal_interaction.response.defer()  # bajar la imagen puede tardar más de 3 s
            fetched = await asyncio.to_thread(gobj.fetch_image, {**item, "url": url}, folder)
            return f"No se pudo bajar la imagen ({fetched})." if fetched else None

        await interaction.response.send_modal(FormModal(_clip(f"Imagen de {item['name']}", 45), fields, _save, self))

    async def _object_sync(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        objects = self.store.config(self.guild.id).get("objects", [])
        failed = await asyncio.to_thread(gobj.sync_images, objects, self.store.objects_dir)
        text = "✅ Imágenes al día." if not failed else f"⚠️ {_plural(len(failed), 'imagen no se ha', 'imágenes no se han')} podido bajar. Pon la dirección a mano en su ficha."
        await interaction.followup.send(text, ephemeral=True)
        self._changed()
        await self.refresh(interaction)

    async def _remove_all(self, interaction: discord.Interaction) -> None:
        """Quita lo que se está viendo (objeto o cosmético) a todo el mundo, tras confirmar."""
        cfg = self.store.config(self.guild.id)
        item = gp.game_object(cfg, self.detail or "") or gp.cosmetic(cfg, self.detail or "")
        if item is None:
            return
        owners = self.store.owners(self.guild.id, item["id"])
        name = gp.thing_title(item)
        view = ConfirmView(
            interaction.user.id, title="🗑️ Quitar a todos", body=f"**{_clip(name, 80)}**",
            rows=[("Lo tienen", _plural(len(owners), "persona", "personas"))],
            confirm_label="Quitar a todos", color=RED, note="No se devuelve nada. Se puede volver a dar con `.nachapon cosmetic`.",
        )

        async def _do(button_interaction: discord.Interaction) -> None:
            removed = self.store.remove_from_all(self.guild.id, item["id"])
            log.info("Gachapon en %s: %s quita %s a %s personas", self.guild.id, button_interaction.user.id, item["id"], removed)
            await button_interaction.response.edit_message(view=ConfirmView.result(f"🗑️ Quitado **{_clip(name, 80)}** a {_plural(removed, 'persona', 'personas')}.", GREY))

        view.on_confirm = _do
        await interaction.response.send_message(view=view, ephemeral=True)

    def _page_rarezas(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        box.add_item(discord.ui.TextDisplay("-# De la más común a la más rara. Su color es el de la estrella del gacha."))
        _gap(box)
        rows = []
        for item in self._slice(list(cfg["rarities"])):
            chance = gp.gacha_rarity_chance(cfg, item["id"])
            rows.append((f"{_dot(item['color'])} {item['name']}  {_stars(item['stars'])}", _often(chance) if chance > 0 else "No sale en el gacha", _action("Ver", self._open(item["id"]))))
        self._rows(box, rows)
        _gap(box)
        box.add_item(_row("✦ Destacado", f"{gp.one_in(gp.base_chance(cfg))} · siempre la más rara", _action("Editar", self._edit_banner)))
        self._footer(box, len(cfg["rarities"]), [_action("Añadir rareza", self._rarity_modal(None), discord.ButtonStyle.success)])

    def _detail_rarezas(self, box: discord.ui.Container, cfg: dict[str, Any]) -> bool:
        index = next((i for i, r in enumerate(cfg["rarities"]) if r["id"] == self.detail), None)
        if index is None:
            return False
        item = cfg["rarities"][index]
        chance = gp.gacha_rarity_chance(cfg, item["id"])
        prizes = sum(1 for g in cfg["gacha"] if g["rarity"] == item["id"])
        looks = sum(1 for c in cfg["cosmetics"] if c["rarity"] == item["id"] and not c.get("default"))
        reel = sum(1 for r in cfg["roulette"] if r["rarity"] == item["id"])
        lines = [
            f"Color · **{item['color']}** · {_stars(item['stars'])}",
            f"En el gacha · **{_often(chance)}**" if chance > 0 else "En el gacha · **no sale**",
            f"Tiene · {prizes} premios · {looks} cosméticos · {reel} en la cinta",
        ]
        buttons = [
            _action("Editar", self._rarity_modal(item["id"]), discord.ButtonStyle.primary),
            _action("Más común", self._move(-1), disabled=index == 0),
            _action("Más rara", self._move(1), disabled=index == len(cfg["rarities"]) - 1),
            _action("Borrar", self._delete("rarity"), discord.ButtonStyle.danger),
        ]
        return self._card(box, f"{_dot(item['color'])} {item['name']}", lines, buttons, "Si cambias cuánto sale, las demás se reparten lo que queda.")

    def _page_economia(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        self._rows(box, [
            ("🪙 Ecos por hora en VC", f"{cfg['coins_per_hour']} ec · con al menos otra persona y sin ensordecer", _action("Editar", self._edit_economy)),
            ("🎞️ Precio de la cinta", f"{cfg['spin_price']} ec la tirada", _action("Editar", self._edit_economy)),
        ])
        _gap(box, line=True, large=True)
        box.add_item(discord.ui.TextDisplay(
            f"-# El gacha cuesta siempre {gp.PULL_PRICE} ec, o la oferta de {gp.PACK_SIZE} por {gp.PACK_PRICE} ec.\n"
            "-# Ecos a mano: `.nachapon set @persona +50` (también - o =)."
        ))

    # acciones ---------------------------------------------------------------

    def _changed(self) -> None:
        _banner_cache.pop(self.guild.id, None)
        schedule_banner_refresh(self.bot, self.guild.id, delay=1)
        # La config ha cambiado: se preparan las animaciones nuevas en segundo plano.
        anim_cache.prewarm(self.guild.id, self.store.config(self.guild.id), image_for=self.store.object_image)

    async def _edit_banner(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        fields = {
            "name": ("Premio destacado", cfg["banner_name"], 60),
            "color": ("Color (hex, p. ej. #f5c451)", cfg["banner_color"], 7),
            "hours": ("Horas en VC de media para que toque", str(cfg["hours"]), 5),
            "pity": ("Pity: seguro a las … tiradas", str(cfg["hard_pity"]), 5),
            "daily": ("Pity extra por día apostando", gp_fmt(cfg["daily_pity"]), 4),
        }

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            color = gp.valid_hex(modal.value("color"))
            if color is None:
                return "El color tiene que ser hexadecimal, por ejemplo #f5c451."
            try:
                hours = int(modal.value("hours"))
                pity = int(modal.value("pity"))
                daily = float(modal.value("daily").replace(",", "."))
            except ValueError:
                return "Las horas y el pity tienen que ser números enteros."
            if not modal.value("name"):
                return "Ponle un nombre al premio."
            if not 10 <= hours <= 100000 or not 10 <= pity <= 100000 or not 0 <= daily <= 50:
                return "Las horas y el pity van de 10 a 100000; el pity diario, de 0 a 50."
            self.store.update_config(self.guild.id, banner_name=modal.value("name"), banner_color=color, hours=hours, hard_pity=pity, daily_pity=daily)
            return None

        await interaction.response.send_modal(FormModal("Banner", fields, _save, self))

    async def _edit_desc(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        fields = {"desc": ("Texto bajo el nombre (vacío = nada)", cfg.get("banner_desc", ""), 120)}

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            self.store.update_config(self.guild.id, banner_desc=modal.value("desc"))
            return None

        await interaction.response.send_modal(FormModal("Descripción del banner", fields, _save, self))

    async def _upload_image(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ImageModal(self))

    async def _remove_image(self, interaction: discord.Interaction) -> None:
        self.store.remove_image(self.guild.id)
        self._changed()
        await self.refresh(interaction)

    async def _clear_role(self, interaction: discord.Interaction) -> None:
        self.store.update_config(self.guild.id, banner_role_id=None)
        await self.refresh(interaction)

    async def _edit_economy(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        fields = {
            "rate": ("Ecos por hora en VC", str(cfg["coins_per_hour"]), 4),
            "spin": ("Precio de la cinta", str(cfg["spin_price"]), 5),
            "reports": ("Reportes para congelar una apuesta", str(cfg["reports_to_freeze"]), 2),
        }

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            try:
                rate, spin, reports = int(modal.value("rate")), int(modal.value("spin")), int(modal.value("reports"))
            except ValueError:
                return "Todo tienen que ser números enteros."
            if not 1 <= rate <= 1000 or not 1 <= spin <= 100000 or not 1 <= reports <= 20:
                return "Ecos por hora de 1 a 1000, precio de 1 a 100000 y reportes de 1 a 20."
            self.store.update_config(self.guild.id, coins_per_hour=rate, spin_price=spin, reports_to_freeze=reports)
            return None

        await interaction.response.send_modal(FormModal("Ecos y precios", fields, _save, self))

    def _rarity_modal(self, rarity_id: str | None) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            cfg = self.store.config(self.guild.id)
            current = next((r for r in cfg["rarities"] if r["id"] == rarity_id), None) if rarity_id else None
            chance = gp.gacha_rarity_chance(cfg, rarity_id) * 100 if rarity_id else 5.0
            fields = {
                "name": ("Nombre", current["name"] if current else "", 24),
                "color": ("Color (hex, p. ej. #4ef0c8)", current["color"] if current else "#4ef0c8", 7),
                "stars": ("Estrellas (1 a 6)", str(current["stars"]) if current else "3", 1),
                "chance": ("Probabilidad en el gacha (%) · 0 = no sale", f"{chance:.3g}".replace(".", ","), 7),
            }

            async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
                color = gp.valid_hex(modal.value("color"))
                pct = _parse_pct(modal.value("chance"))
                try:
                    stars = int(modal.value("stars"))
                except ValueError:
                    return "Las estrellas tienen que ser un número del 1 al 6."
                if not modal.value("name"):
                    return "Ponle un nombre a la rareza."
                if color is None:
                    return "El color tiene que ser hexadecimal, por ejemplo #4ef0c8."
                if not 1 <= stars <= 6:
                    return "Las estrellas van de 1 a 6."
                if pct is None or not 0 <= pct < 100:
                    return "La probabilidad tiene que ser un número de 0 a 99, por ejemplo 12,5."
                fresh = self.store.config(self.guild.id)
                if current is not None and modal.value("chance") == fields["chance"][1]:
                    # No han tocado la probabilidad: se deja tal cual (sin redondeos).
                    return self.store.save_rarity(self.guild.id, rarity_id, {"name": modal.value("name"), "color": color, "stars": stars, "weight": current["weight"]})
                others = sum(float(r["weight"]) for r in gp.gacha_rarities(fresh) if r["id"] != rarity_id)
                share = pct / 100 / max(1e-9, 1 - gp.base_chance(fresh))
                if pct == 0:
                    weight = 0.0
                else:
                    weight = _weight_for(share, others)  # type: ignore[assignment]
                    if weight is None:
                        return "Es demasiado alta: no dejaría sitio al resto de rarezas."
                return self.store.save_rarity(self.guild.id, rarity_id, {"name": modal.value("name"), "color": color, "stars": stars, "weight": weight})

            await interaction.response.send_modal(FormModal("Rareza", fields, _save, self))

        return _cb

    def _gacha_modal(self, reward_id: str | None) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            cfg = self.store.config(self.guild.id)
            current = next((g for g in cfg["gacha"] if str(g["id"]) == reward_id), None) if reward_id else None
            fields = {
                "name": ("Nombre", current["name"] if current else "", 60),
                "icon": ("Emoji", current.get("icon", "🎁") if current else "🎁", 8),
                "coins": ("Ecos que da (0 si es otra cosa)", str(current.get("coins", 0)) if current else "0", 6),
            }
            rarities = [(r["id"], r["name"]) for r in cfg["rarities"]]

            async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
                try:
                    coins = int(modal.value("coins") or 0)
                except ValueError:
                    return "Los ecos tienen que ser un número entero."
                if not modal.value("name"):
                    return "Ponle un nombre al premio."
                if coins < 0:
                    return "Los ecos no pueden ser negativos."
                data = {"rarity": modal.choice("rarity"), "icon": modal.value("icon") or "🎁", "name": modal.value("name"), "coins": coins}
                return self.store.save_reward(self.guild.id, "gacha", int(reward_id) if reward_id else None, data)

            modal = FormModal("Premio del gacha", fields, _save, self, choices={"rarity": ("Rareza (decide cuánto sale)", rarities, current["rarity"] if current else rarities[0][0])})
            await interaction.response.send_modal(modal)

        return _cb

    def _roulette_modal(self, reward_id: str | None) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            cfg = self.store.config(self.guild.id)
            current = next((r for r in cfg["roulette"] if str(r["id"]) == reward_id), None) if reward_id else None
            value = ""
            if current is not None:
                value = gp_fmt(current["mult"]) if current["kind"] == "coins" else str(current.get("n", "1"))
            chance = max(0, current["weight"]) / gp.roulette_total(cfg) * 100 if current else 5.0
            fields = {
                "value": ("Cuánto da (ecos: × precio; si no, cuántos)", value or "1", 6),
                "name": ("Nombre (solo premio especial)", current.get("name", "") if current else "", 60),
                "chance": ("Probabilidad (%)", f"{chance:.3g}".replace(".", ","), 7),
            }
            kinds = list(KIND_LABELS.items())
            rarities = [(r["id"], r["name"]) for r in cfg["rarities"]] + [(gp.DEST_ID, "Destacado")]

            async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
                kind = modal.choice("kind")
                pct = _parse_pct(modal.value("chance"))
                try:
                    number = float((modal.value("value") or "0").replace(",", "."))
                except ValueError:
                    return "«Cuánto da» tiene que ser un número."
                if pct is None or not 0 < pct < 100:
                    return "La probabilidad tiene que ser un número mayor que 0 y menor que 100."
                others = sum(max(0.0, float(r["weight"])) for r in self.store.config(self.guild.id)["roulette"] if str(r["id"]) != reward_id)
                unchanged = current is not None and modal.value("chance") == fields["chance"][1]
                weight = current["weight"] if unchanged else _weight_for(pct / 100, others)  # type: ignore[index]
                if weight is None:
                    return "Esa probabilidad no deja sitio al resto de premios."
                data: dict[str, Any] = {"kind": kind, "rarity": modal.choice("rarity"), "weight": weight}
                if kind == "coins":
                    if number < 0.1:
                        return "Tiene que dar al menos 0,1 veces el precio: ningún premio puede dar 0."
                    data["mult"] = number
                elif kind in COUNTED_KINDS:
                    if number < 1:
                        return "Tiene que dar al menos 1."
                    data["n"] = int(number)
                elif kind == "item":
                    if not modal.value("name"):
                        return "Ponle un nombre al premio especial."
                    data["name"], data["icon"] = modal.value("name"), "🎁"
                return self.store.save_reward(self.guild.id, "roulette", int(reward_id) if reward_id else None, data)

            modal = FormModal(
                "Premio de la cinta",
                fields,
                _save,
                self,
                choices={
                    "kind": ("Tipo", kinds, current["kind"] if current else "coins"),
                    "rarity": ("Rareza (color de la casilla)", rarities, current["rarity"] if current else rarities[0][0]),
                },
            )
            await interaction.response.send_modal(modal)

        return _cb

    def _move(self, step: int) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            if self.detail:
                self.store.move_rarity(self.guild.id, self.detail, step)
                self._changed()
            await self.refresh(interaction)

        return _cb

    def _delete(self, what: str) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            if self.detail is None:
                return
            if what == "rarity":
                error = self.store.delete_rarity(self.guild.id, self.detail)
            else:
                error = self.store.delete_reward(self.guild.id, what, int(self.detail))
            if error:
                await _ephemeral(interaction, f"❌ {error}")
                return
            self._changed()
            self.detail = None
            await self.refresh(interaction)

        return _cb

    async def _cosmetic_share(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        current = float(cfg.get("cosmetic_share", gp.DEFAULT_COSMETIC_SHARE)) * 100
        fields = {"share": ("% de cada rareza que son cosméticos", gp_fmt(current), 5)}

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            value = _parse_pct(modal.value("share"))
            if value is None or not 0 <= value <= 100:
                return "Escribe un número del 0 al 100, por ejemplo 27."
            self.store.update_config(self.guild.id, cosmetic_share=value / 100)
            return None

        await interaction.response.send_modal(FormModal("Frecuencia de cosméticos", fields, _save, self))

    async def _cosmetic_rarity(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        item = gp.cosmetic(cfg, self.detail or "")
        if item is None:
            return
        rarities = [(r["id"], r["name"]) for r in cfg["rarities"]]

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            return self.store.update_cosmetic(self.guild.id, item["id"], rarity=modal.choice("rarity"))

        await interaction.response.send_modal(FormModal(_clip(f"Rareza de {item['name']}", 45), {}, _save, self, choices={"rarity": ("Rareza", rarities, item["rarity"])}))

    async def _cosmetic_toggle(self, interaction: discord.Interaction) -> None:
        item = gp.cosmetic(self.store.config(self.guild.id), self.detail or "")
        if item is None:
            return
        error = self.store.update_cosmetic(self.guild.id, item["id"], gacha=not item.get("gacha"))
        if error:
            await _ephemeral(interaction, f"❌ {error}")
            return
        self._changed()
        await self.refresh(interaction)

    async def _cosmetic_delete(self, interaction: discord.Interaction) -> None:
        error = self.store.delete_cosmetic(self.guild.id, self.detail or "")
        if error:
            await _ephemeral(interaction, f"❌ {error}")
            return
        self._changed()
        self.detail = None
        await self.refresh(interaction)

    async def _cosmetic_new(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        slot = self.cos_slot
        rarities = [(r["id"], r["name"]) for r in cfg["rarities"]]
        fields = {"name": ("Nombre" if slot == "color" else "Etiqueta", "", 24)}
        if slot == "color":
            fields["hex"] = ("Color (hex, p. ej. #ff4fd8)", "#ff4fd8", 7)

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            name = modal.value("name")
            if not name:
                return "Ponle un nombre."
            value = None
            if slot == "color":
                value = gp.valid_hex(modal.value("hex"))
                if value is None:
                    return "El color tiene que ser hexadecimal, por ejemplo #ff4fd8."
            return self.store.add_cosmetic(self.guild.id, slot, name, modal.choice("rarity"), value)

        title = "Nuevo color" if slot == "color" else "Nueva etiqueta"
        await interaction.response.send_modal(FormModal(title, fields, _save, self, choices={"rarity": ("Rareza", rarities, rarities[0][0])}))


class FormModal(discord.ui.Modal):
    """Formulario genérico del panel: campos de texto y desplegables."""

    def __init__(self, title: str, fields: dict[str, tuple[str, str, int]], on_save: Any, panel: AdminPanel,
                 choices: dict[str, tuple[str, list[tuple[str, str]], str]] | None = None) -> None:
        super().__init__(title=title, timeout=600)
        self.on_save, self.panel = on_save, panel
        self.inputs: dict[str, discord.ui.TextInput[Any]] = {}
        self.selects: dict[str, discord.ui.Select[Any]] = {}
        for key, (label, options, current) in (choices or {}).items():
            select: discord.ui.Select[Any] = discord.ui.Select(
                options=[discord.SelectOption(label=name, value=value, default=value == current) for value, name in options[:25]],
                min_values=1,
                max_values=1,
            )
            self.selects[key] = select
            self.add_item(discord.ui.Label(text=label, component=select))
        for key, (label, default, max_length) in fields.items():
            if len(self.inputs) + len(self.selects) >= 5:
                break
            text_input = discord.ui.TextInput(default=default or None, max_length=max_length, required=False)
            self.inputs[key] = text_input
            self.add_item(discord.ui.Label(text=label, component=text_input))

    def value(self, key: str) -> str:
        return " ".join((self.inputs[key].value or "").split()) if key in self.inputs else ""

    def choice(self, key: str) -> str:
        select = self.selects[key]
        return select.values[0] if select.values else next((o.value for o in select.options if o.default), select.options[0].value)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        error = await self.on_save(self, interaction)
        if error:
            await _ephemeral(interaction, f"❌ {error}")
            return
        self.panel._changed()
        await self.panel.refresh(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Error en un formulario del gachapon", exc_info=error)
        with suppress(discord.HTTPException):
            await _ephemeral(interaction, "❌ No se ha podido guardar. Inténtalo de nuevo.")


class ImageModal(discord.ui.Modal, title="Imagen del banner"):
    def __init__(self, panel: AdminPanel) -> None:
        super().__init__(timeout=600)
        self.panel = panel
        cfg = panel.store.config(panel.guild.id)
        self.upload = discord.ui.FileUpload(required=True, min_values=1, max_values=1)
        self.mode: discord.ui.Select[Any] = discord.ui.Select(
            options=[
                discord.SelectOption(label="Fondo del PNG (con los ganadores encima)", value="fondo", default=cfg["image_mode"] == "fondo"),
                discord.SelectOption(label="Imagen aparte, encima del banner", value="aparte", default=cfg["image_mode"] == "aparte"),
            ],
            min_values=1,
            max_values=1,
        )
        self.add_item(discord.ui.Label(text="Imagen", description="PNG o JPG de menos de 8 MB. Se recorta a 960×600.", component=self.upload))
        self.add_item(discord.ui.Label(text="Uso", component=self.mode))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = self.panel.guild
        files = self.upload.values
        if not files:
            await _ephemeral(interaction, "❌ Falta la imagen.")
            return
        attachment = files[0]
        if attachment.size > MAX_UPLOAD or not (attachment.content_type or "").startswith("image/"):
            await _ephemeral(interaction, "❌ Tiene que ser una imagen de menos de 8 MB.")
            return
        await interaction.response.defer()
        try:
            data = await attachment.read()
            png = await asyncio.to_thread(art.normalize_upload, data)
        except Exception:
            await interaction.followup.send("❌ No he podido abrir esa imagen.", ephemeral=True)
            return
        self.panel.store.save_image(guild.id, png)
        mode = self.mode.values[0] if self.mode.values else "fondo"
        self.panel.store.update_config(guild.id, image_mode=mode)
        self.panel._changed()
        await self.panel.refresh(interaction)


class AdminOpenView(discord.ui.LayoutView):
    def __init__(self, bot: discord.Client) -> None:
        super().__init__(timeout=600)
        box = discord.ui.Container(accent_color=RED)
        box.add_item(discord.ui.TextDisplay("### Panel del gachapon\n-# Pulsa para abrirlo. Solo lo verás tú."))
        row = discord.ui.ActionRow()
        button = discord.ui.Button(label="Abrir panel", style=discord.ButtonStyle.danger)

        async def _open(interaction: discord.Interaction) -> None:
            if interaction.guild is None or not _is_admin(interaction.user):
                await _ephemeral(interaction, "Solo los admins pueden abrir el panel.")
                return
            await interaction.response.send_message(view=AdminPanel(bot, interaction.guild, interaction.user.id), ephemeral=True, allowed_mentions=NO_MENTIONS)

        button.callback = _open
        row.add_item(button)
        box.add_item(row)
        self.add_item(box)


DEST_KEY = "__dest__"  # el premio destacado en el menú de `.nachapon cosmetic`


class ThingSearchModal(discord.ui.Modal, title="Buscar cosmético u objeto"):
    def __init__(self, view: "ThingsView") -> None:
        super().__init__(timeout=300)
        self.view = view
        self.query_input = discord.ui.TextInput(max_length=60, default=view.query or None, placeholder="Pikachu, Marco Laurel, Valorant…")
        self.add_item(discord.ui.Label(
            text="¿Qué buscas?",
            description="Vale una parte del nombre o la saga, sin tildes ni mayúsculas.",
            component=self.query_input,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        self.view.search(self.query_input.value)
        await interaction.response.edit_message(view=self.view)


class ThingsView(discord.ui.LayoutView):
    """Menú de admin de `.nachapon cosmetic`: busca un cosmético, etiqueta u objeto y
    dáselo o quítaselo a una persona, a varias o a todo el mundo."""

    RESULTS = 25

    def __init__(self, bot: discord.Client, guild: discord.Guild, owner_id: int, query: str = "") -> None:
        super().__init__(timeout=900)
        self.bot, self.guild, self.owner_id = bot, guild, owner_id
        self.query = ""
        self.results: list[dict[str, Any]] = []
        self.selected: str | None = None
        self.mode: str | None = None  # «give», «take» o «all» (confirmar quitar a todos)
        self.notice = ""
        if query.strip():
            self.search(query, build=False)
        self._build()

    @property
    def store(self) -> gp.GachaponStore:
        return _store(self.bot)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id or not _is_admin(interaction.user, "cosmetic"):
            await _ephemeral(interaction, "Este menú es de quien lo abrió (y solo para admins).")
            return False
        return True

    # datos ------------------------------------------------------------------

    def _dest(self) -> dict[str, Any]:
        cfg = self.store.config(self.guild.id)
        return {"thing": "dest", "id": DEST_KEY, "name": cfg["banner_name"], "rarity": gp.DEST_ID}

    def _owners(self, thing_id: str) -> list[int]:
        if thing_id == DEST_KEY:
            return [uid for uid, _ in self.store.banner_winners(self.guild.id)]
        return self.store.owners(self.guild.id, thing_id)

    @staticmethod
    def _title(item: dict[str, Any]) -> str:
        return f"✦ {item['name']}" if item.get("thing") == "dest" else gp.thing_title(item)

    def _popular(self) -> list[dict[str, Any]]:
        """Sin búsqueda: lo que más gente tiene ahora mismo."""
        cfg = self.store.config(self.guild.id)
        things = [{"thing": "cosmetic", **c} for c in cfg.get("cosmetics", []) if not c.get("default")]
        things += [{"thing": "object", **o} for o in cfg.get("objects", [])]
        counts = {t["id"]: len(self._owners(t["id"])) for t in things}
        things = [t for t in things if counts[t["id"]]]
        things.sort(key=lambda t: (-counts[t["id"]], -gp.rarity_level(cfg, t["rarity"]), self._title(t).lower()))
        return [self._dest(), *things][: self.RESULTS]

    def search(self, query: str, build: bool = True) -> None:
        self.query = query.strip()
        cfg = self.store.config(self.guild.id)
        found = gp.find_things(cfg, self.query) if self.query else []
        if self.query:
            # También por saga («valorant», «pokémon»…).
            wanted = gp._plain(self.query)
            seen = {f["id"] for f in found}
            found += [{"thing": "object", **o} for o in cfg.get("objects", []) if o["id"] not in seen and wanted in gp._plain(o["set"])]
            if wanted in gp._plain(cfg["banner_name"]) or wanted in ("destacado", "dest"):
                found.insert(0, self._dest())
        self.results = found[: self.RESULTS]
        self.selected = self.results[0]["id"] if len(self.results) == 1 else None
        self.mode = None
        self.notice = "" if self.results or not self.query else f"No hay nada que se llame «{_clip(self.query, 40)}»."
        if build:
            self._build()

    def _item(self) -> dict[str, Any] | None:
        if self.selected is None:
            return None
        if self.selected == DEST_KEY:
            return self._dest()
        cfg = self.store.config(self.guild.id)
        found = gp.game_object(cfg, self.selected)
        if found is not None:
            return {"thing": "object", **found}
        found = gp.cosmetic(cfg, self.selected)
        return {"thing": "cosmetic", **found} if found is not None else None

    @staticmethod
    def _kind(item: dict[str, Any]) -> str:
        if item["thing"] == "dest":
            return "Premio destacado del banner"
        if item["thing"] == "object":
            return f"Objeto · {item['set']}"
        return gp.SLOT_NAMES.get(item["slot"], "Cosmético")

    # vista ------------------------------------------------------------------

    def _build(self) -> None:
        self.clear_items()
        cfg = self.store.config(self.guild.id)
        box = discord.ui.Container(accent_color=RED)
        box.add_item(discord.ui.TextDisplay(
            "## 🛠️ Cosméticos y objetos\n-# Pulsa **✦ Destacado** para el premio del banner, o busca algo, y dáselo o quítaselo a una persona, a varias o a todo el mundo. Solo lo ves tú."
        ))
        row = discord.ui.ActionRow()
        row.add_item(_action("✦ Destacado", self._pick_dest, discord.ButtonStyle.primary))
        row.add_item(_action("🔎 Buscar", self._open_search))
        if self.query:
            row.add_item(_action("Limpiar búsqueda", self._clear))
        box.add_item(row)
        if self.notice:
            box.add_item(discord.ui.TextDisplay(self.notice))
        _gap(box, line=True, large=True)

        results = self.results if self.query else self._popular()
        if results:
            head = f"**{len(results)} resultados** para «{_clip(self.query, 40)}»" if self.query else "**Lo que más gente tiene**"
            if self.query and len(results) == self.RESULTS:
                head += " · afina la búsqueda para ver más"
            box.add_item(discord.ui.TextDisplay(head))
            select: discord.ui.Select[Any] = discord.ui.Select(
                placeholder="Elige uno",
                options=[
                    discord.SelectOption(
                        label=_clip(self._title(t), 95), value=t["id"], default=t["id"] == self.selected,
                        description=_clip(f"{self._kind(t)} · {gp.rarity(cfg, t['rarity'])['name']} · "
                                          f"{_plural(len(self._owners(t['id'])), 'persona', 'personas')}", 95),
                    )
                    for t in results
                ],
                min_values=1, max_values=1,
            )

            async def _pick(interaction: discord.Interaction) -> None:
                self.selected, self.mode, self.notice = select.values[0], None, ""
                self._build()
                await interaction.response.edit_message(view=self)

            select.callback = _pick
            pick_row = discord.ui.ActionRow()
            pick_row.add_item(select)
            box.add_item(pick_row)
        elif not self.query:
            box.add_item(discord.ui.TextDisplay("-# Nadie tiene nada todavía. Pulsa **Buscar** para encontrar lo que quieras dar."))

        item = self._item()
        if item is not None:
            _gap(box, line=True, large=True)
            owners = self._owners(item["id"])
            if item["thing"] == "dest":
                times = dict(self.store.banner_winners(self.guild.id))
                who = ", ".join(f"<@{u}> ×{times[u]}" for u in owners[:15])
            else:
                who = ", ".join(f"<@{u}>" for u in owners[:15])
            who += f" y {len(owners) - 15} más" if len(owners) > 15 else ""
            box.add_item(discord.ui.TextDisplay(
                f"### {_clip(self._title(item), 80)}\n"
                f"{self._kind(item)} · {_rarity_dot(cfg, item['rarity'])} {gp.rarity(cfg, item['rarity'])['name']}\n"
                f"Lo tienen · **{_plural(len(owners), 'persona', 'personas')}**" + (f"\n-# {who}" if owners else "")
            ))
            if self.mode in ("give", "take"):
                users: discord.ui.UserSelect[Any] = discord.ui.UserSelect(
                    placeholder="¿A quién se lo das?" if self.mode == "give" else "¿A quién se lo quitas?", min_values=1, max_values=10,
                )
                users.callback = self._apply(users)
                user_row = discord.ui.ActionRow()
                user_row.add_item(users)
                box.add_item(user_row)
                cancel = discord.ui.ActionRow()
                cancel.add_item(_action("Cancelar", self._cancel))
                box.add_item(cancel)
            elif self.mode == "all":
                box.add_item(discord.ui.TextDisplay(f"⚠️ ¿Quitárselo a las **{len(owners)}** personas que lo tienen? No se devuelve nada."))
                confirm = discord.ui.ActionRow()
                confirm.add_item(_action("Sí, quitar a todos", self._remove_all, discord.ButtonStyle.danger))
                confirm.add_item(_action("Cancelar", self._cancel))
                box.add_item(confirm)
            else:
                actions = discord.ui.ActionRow()
                actions.add_item(_action("Dar a…", self._set_mode("give"), discord.ButtonStyle.success))
                actions.add_item(_action("Quitar a…", self._set_mode("take"), disabled=not owners))
                actions.add_item(_action("Quitar a todos", self._set_mode("all"), discord.ButtonStyle.danger, disabled=not owners))
                box.add_item(actions)
        self.add_item(box)

    # acciones ----------------------------------------------------------------

    async def _pick_dest(self, interaction: discord.Interaction) -> None:
        self.selected, self.mode, self.notice = DEST_KEY, None, ""
        self._build()
        await interaction.response.edit_message(view=self)

    async def _open_search(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ThingSearchModal(self))

    async def _clear(self, interaction: discord.Interaction) -> None:
        self.query, self.results, self.selected, self.mode, self.notice = "", [], None, None, ""
        self._build()
        await interaction.response.edit_message(view=self)

    def _set_mode(self, mode: str) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            self.mode, self.notice = mode, ""
            self._build()
            await interaction.response.edit_message(view=self)

        return _cb

    async def _cancel(self, interaction: discord.Interaction) -> None:
        self.mode = None
        self._build()
        await interaction.response.edit_message(view=self)

    def _apply(self, users: "discord.ui.UserSelect[Any]") -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            item = self._item()
            if item is None or self.mode not in ("give", "take"):
                await interaction.response.defer()
                return
            give = self.mode == "give"
            lines = []
            for member in users.values:
                if member.bot:
                    lines.append(f"{member.mention}: ❌ es un bot")
                    continue
                if item["thing"] == "dest":
                    lines.append(f"{member.mention}: {await self._grant_dest(member, give)}")
                    continue
                error = self.store.grant_thing(self.guild.id, member.id, item["id"], give=give)
                lines.append(f"{member.mention}: {'❌ ' + error if error else '✅ dado' if give else '✅ quitado'}")
            log.info("Gachapon en %s: %s %s %s a %s", self.guild.id, interaction.user.id, "da" if give else "quita",
                     item["id"], [m.id for m in users.values])
            self.mode = None
            self.notice = f"**{_clip(self._title(item), 60)}**\n" + "\n".join(lines)
            self._build()
            await interaction.response.edit_message(view=self, allowed_mentions=NO_MENTIONS)

        return _cb

    async def _remove_all(self, interaction: discord.Interaction) -> None:
        item = self._item()
        if item is None:
            return
        if item["thing"] == "dest":
            people = self.store.remove_banner_from_all(self.guild.id)
            for uid in people:
                await self._banner_role(self.guild.get_member(uid), give=False)
            self._banner_changed()
            removed = len(people)
        else:
            removed = self.store.remove_from_all(self.guild.id, item["id"])
        log.info("Gachapon en %s: %s quita %s a %s personas", self.guild.id, interaction.user.id, item["id"], removed)
        self.mode = None
        self.notice = f"🗑️ Quitado **{_clip(self._title(item), 60)}** a {_plural(removed, 'persona', 'personas')}."
        self._build()
        await interaction.response.edit_message(view=self, allowed_mentions=NO_MENTIONS)

    # el destacado ---------------------------------------------------------------

    async def _grant_dest(self, member: discord.abc.User, give: bool) -> str:
        """Da o quita una vez el destacado, con su rol y el banner al día."""
        error, left = self.store.grant_banner(self.guild.id, member.id, give)
        if error:
            return f"❌ {error}"
        if give:
            await self._banner_role(member, give=True)
        elif left == 0:
            await self._banner_role(member, give=False)
        self._banner_changed()
        return f"✅ {'dado' if give else 'quitado'} · lo tiene {_plural(left, 'vez', 'veces')}"

    async def _banner_role(self, member: Any, give: bool) -> None:
        if not isinstance(member, discord.Member):
            return
        if give:
            await _grant_banner_role(self.guild, member, self.store.config(self.guild.id))
            return
        role_id = self.store.config(self.guild.id).get("banner_role_id")
        role = self.guild.get_role(int(role_id)) if role_id else None
        if role is not None and role in member.roles:
            with suppress(discord.HTTPException):
                await member.remove_roles(role, reason="Gachapon: un admin le quita el destacado")

    def _banner_changed(self) -> None:
        """Los ganadores salen en el banner: se vuelve a dibujar."""
        _banner_cache.pop(self.guild.id, None)
        schedule_banner_refresh(self.bot, self.guild.id, delay=1)


# ---------------------------------------------------------------------------
# Registro


async def _warm_up(bot: discord.Client) -> None:
    """Al arrancar: baja las imágenes de los objetos que falten (en segundo plano) y luego
    prepara las animaciones de cada servidor (y las 37 de la ruleta, una vez)."""
    store = _store(bot)
    objects: dict[str, dict[str, Any]] = {}
    for guild_id in store.guild_ids():
        for item in store.config(guild_id).get("objects", []):
            objects.setdefault(item["id"], item)
    try:
        await asyncio.to_thread(gobj.sync_images, list(objects.values()), store.objects_dir)
    except Exception:
        log.exception("No se pudieron bajar las imágenes de los objetos del gachapon")
    for index, guild_id in enumerate(store.guild_ids()):
        anim_cache.prewarm(guild_id, store.config(guild_id), include_casino=index == 0, image_for=store.object_image)


def register_gachapon_commands(bot: commands.Bot, noah_group: commands.Group) -> None:
    @tasks.loop(seconds=60)
    async def gachapon_tick() -> None:
        store = _store(bot)
        # Ecos: un minuto para cada persona en un canal con al menos otra persona.
        for guild_id, rooms in _voice_rooms(bot).items():
            earners = [member for members in rooms if len(members) >= 2 for member in members]
            if earners:
                store.add_vc_minute(guild_id, earners)
        # Apuestas que se pagan o caducan.
        for guild_id in store.guild_ids():
            changed = store.settle_due_bets(guild_id)
            guild = bot.get_guild(guild_id)
            if changed and guild is not None:
                for bet in changed:
                    await refresh_bet(bot, guild, bet["id"])
                schedule_banner_refresh(bot, guild_id)

    @gachapon_tick.error
    async def gachapon_tick_error(error: BaseException) -> None:
        log.exception("Error en el bucle del gachapon", exc_info=error)
        gachapon_tick.restart()

    @bot.listen("on_message")
    async def _gachapon_greeting(message: discord.Message) -> None:
        # Misión «Buenos días»: un saludo por la mañana en cualquier canal.
        if message.guild is None or message.author.bot or not message.content or message.content.startswith("."):
            return
        if rw.is_greeting(message.content):
            _store(bot).mark_greeting(message.guild.id, message.author.id)

    @bot.listen("on_ready")
    async def _gachapon_ready() -> None:
        if not getattr(bot, "_noah_gachapon_items", False):
            bot._noah_gachapon_items = True  # type: ignore[attr-defined]
            bot.add_dynamic_items(BannerButton, BetButton, ProfileButton, TopButton)
            asyncio.create_task(_warm_up(bot))
        if not gachapon_tick.is_running():
            gachapon_tick.start()

    async def _send_banner(ctx: commands.Context, mode: str = "idle") -> None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return
        if mode != "idle":
            notice = await _release_elsewhere(bot, ctx.guild, ctx.author.id)
            if notice:
                await ctx.reply(notice, mention_author=False)
                return
        async with ctx.typing():
            await post_banner(bot, ctx.channel, ctx.guild, ctx.author if mode != "idle" else None, mode)

    # Todo vive dentro del grupo: `.noah gachapon <sub>` y su atajo `.nachapon <sub>`.
    # Un comando de discord.py solo puede tener un padre, así que cada subcomando se
    # registra dos veces a partir de la misma función.

    async def banner(ctx: commands.Context) -> None:
        await _send_banner(ctx)

    async def help_(ctx: commands.Context) -> None:
        await send_help(ctx, "gachapon")

    async def rules(ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        await ctx.send(view=build_rules_view(_store(bot).config(ctx.guild.id)), allowed_mentions=NO_MENTIONS)

    async def admin(ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        if not _is_admin(ctx.author):
            await ctx.send(DENIED)
            return
        await ctx.send(view=AdminOpenView(bot))

    async def roulette(ctx: commands.Context) -> None:
        await _send_banner(ctx, "casino")

    async def reel(ctx: commands.Context) -> None:
        await _send_banner(ctx, "reel")

    async def gacha(ctx: commands.Context) -> None:
        await _send_banner(ctx, "gacha")

    async def blackjack(ctx: commands.Context) -> None:
        await _send_banner(ctx, "bj")

    async def collection(ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        await ctx.send(view=CollectionView(bot, ctx.guild, ctx.author.id), allowed_mentions=NO_MENTIONS)

    async def recharge(ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        store = _store(bot)
        error = store.use_recharge(ctx.guild.id, ctx.author.id)
        if error:
            await ctx.send(f"❌ {error}")
            return
        user = store.user(ctx.guild.id, ctx.author.id)
        await ctx.send(f"🔋 {ctx.author.mention} usa una recarga de emergencia: **+{gp.RECHARGE_AMOUNT} ec** (ahora tiene {user['coins']} ec).", allowed_mentions=NO_MENTIONS)

    async def winners(ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        if not _is_admin(ctx.author, "winners"):
            await ctx.send(DENIED)
            return
        store = _store(bot)
        cfg = store.config(ctx.guild.id)
        rows = store.banner_winners(ctx.guild.id)
        lines = [f"`#{i}` <@{uid}> · **{_plural(times, 'vez', 'veces')}**" for i, (uid, times) in enumerate(rows[:25], start=1)]
        view = discord.ui.LayoutView(timeout=None)
        box = discord.ui.Container(accent_color=_color(cfg["banner_color"]))
        box.add_item(discord.ui.TextDisplay(f"### 🏆 Ganadores de {_clip(cfg['banner_name'], 60)}\n" + ("\n".join(lines) or "Nadie lo ha ganado todavía.")))
        view.add_item(box)
        await ctx.send(view=view, allowed_mentions=NO_MENTIONS)

    async def remove_cmd(ctx: commands.Context, *, query: str = "") -> None:
        """Quita un objeto, etiqueta o cosmético a una persona (`@persona`) o a todos (`todos`)."""
        if ctx.guild is None:
            return
        if not _is_admin(ctx.author, "quitar"):
            await ctx.send(DENIED)
            return
        usage = "Usa `.nachapon quitar <nombre> @persona` o `.nachapon quitar <nombre> todos`, p. ej. `.nachapon quitar Pikachu todos`."
        members = ctx.message.mentions
        everyone = bool(re.search(r"\b(todos|all|everyone)\s*$", query, re.IGNORECASE))
        name = re.sub(r"<@!?\d+>", "", query)
        name = re.sub(r"\b(todos|all|everyone)\s*$", "", name, flags=re.IGNORECASE).strip()
        if not name or (not members and not everyone):
            await ctx.send(usage)
            return
        store = _store(bot)
        found = gp.find_things(store.config(ctx.guild.id), name)
        if not found:
            await ctx.send(f"❌ No hay nada que se llame «{_clip(name, 40)}». Míralo en `.nachapon admin` → Objetos o Cosméticos.")
            return
        if len(found) > 1:
            names = ", ".join(f"`{gp.thing_title(f)}`" for f in found[:8])
            await ctx.send(f"Hay varios que encajan: {names}. Escribe el nombre completo.")
            return
        item = found[0]
        title = gp.thing_title(item)
        if everyone:
            owners = store.owners(ctx.guild.id, item["id"])
            view = ConfirmView(
                ctx.author.id, title="🗑️ Quitar a todos", body=f"**{_clip(title, 80)}**",
                rows=[("Lo tienen", _plural(len(owners), "persona", "personas"))], confirm_label="Quitar a todos",
                color=RED, can_confirm=bool(owners), note="No se devuelve nada.",
            )
            guild = ctx.guild

            async def _do(interaction: discord.Interaction) -> None:
                removed = store.remove_from_all(guild.id, item["id"])
                log.info("Gachapon en %s: %s quita %s a %s personas", guild.id, interaction.user.id, item["id"], removed)
                await interaction.response.edit_message(view=ConfirmView.result(f"🗑️ {interaction.user.mention} ha quitado **{_clip(title, 80)}** a {_plural(removed, 'persona', 'personas')}.", GREY), allowed_mentions=NO_MENTIONS)

            view.on_confirm = _do
            await ctx.send(view=view, allowed_mentions=NO_MENTIONS)
            return
        done = []
        for member in members:
            error = store.grant_thing(ctx.guild.id, member.id, item["id"], give=False)
            done.append(f"{member.mention}: {'❌ ' + error if error else '✅ quitado'}")
        log.info("Gachapon en %s: %s quita %s a %s", ctx.guild.id, ctx.author.id, item["id"], [m.id for m in members])
        await ctx.send(f"🛠️ **{_clip(title, 80)}**\n" + "\n".join(done), allowed_mentions=NO_MENTIONS)

    async def profile(ctx: commands.Context, member: discord.Member | None = None) -> None:
        if ctx.guild is None:
            return
        target = member or ctx.author
        async with ctx.typing():
            await send_profile(bot, ctx.channel, ctx.guild, target)

    async def bets(ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        await ctx.send(view=build_bets_view(ctx.guild, _store(bot)), allowed_mentions=NO_MENTIONS)

    async def top(ctx: commands.Context, *, flags: str = "") -> None:
        if ctx.guild is None:
            return
        parsed = _parse_top(flags)
        if parsed is None:
            await ctx.send(f"❌ {TOP_USAGE}")
            return
        category, limit, interactive = parsed
        view = build_top_view(_store(bot), ctx.guild.id, category, limit, ctx.author.id if interactive else None)
        await ctx.send(view=view, allowed_mentions=NO_MENTIONS)

    async def give(ctx: commands.Context, member: discord.Member | None = None, amount: int | None = None) -> None:
        if ctx.guild is None:
            return
        if member is None or amount is None or amount <= 0:
            await ctx.send("Usa `.nachapon give @persona cantidad`, por ejemplo `.nachapon give @Marco 50`.")
            return
        if member.bot or member.id == ctx.author.id:
            await ctx.send("❌ Elige a otra persona.")
            return
        store = _store(bot)
        coins = store.user(ctx.guild.id, ctx.author.id)["coins"]
        view = ConfirmView(
            ctx.author.id,
            title="🪙 Confirmar envío",
            body=f"**{amount} ec** para {member.mention}",
            rows=[("Tienes", f"{coins} ec"), ("Te quedan", f"{coins - amount} ec") if coins >= amount else ("Te faltan", f"{amount - coins} ec")],
            note="No se envía nada hasta que confirmes.",
            confirm_label=f"Enviar ({amount} ec)",
            can_confirm=coins >= amount,
        )
        guild = ctx.guild

        async def _do(interaction: discord.Interaction) -> None:
            error = store.transfer(guild.id, interaction.user.id, member.id, amount)
            if error:
                await interaction.response.edit_message(view=ConfirmView.result(f"❌ {error}", RED), allowed_mentions=NO_MENTIONS)
                return
            await interaction.response.edit_message(view=ConfirmView.result(f"✅ <@{interaction.user.id}> le ha pasado **{amount} ec** a {member.mention}.", GREEN), allowed_mentions=NO_MENTIONS)

        view.on_confirm = _do
        await ctx.send(view=view, allowed_mentions=NO_MENTIONS)

    async def set_coins(ctx: commands.Context, member: discord.Member | None = None, change: str | None = None) -> None:
        """Ajuste manual de ecos (solo admins): +50 suma, -20 resta, =300 fija."""
        if ctx.guild is None:
            return
        if not _is_admin(ctx.author, "coins"):
            await ctx.send(DENIED)
            return
        store = _store(bot)
        if member is None:
            await ctx.send("Usa `.nachapon set @persona +50`, `-20` o `=300`. Sin cantidad, te digo su saldo.")
            return
        if change is None:
            await ctx.send(f"{member.mention} tiene **{store.user(ctx.guild.id, member.id)['coins']} ec**.", allowed_mentions=NO_MENTIONS)
            return
        match = re.fullmatch(r"([+\-=]?)\s*(\d{1,9})p?", change.strip())
        if match is None:
            await ctx.send("❌ La cantidad va así: `+50` suma, `-20` resta, `=300` fija el saldo.")
            return
        op = match[1] or "+"
        before, after = store.adjust_coins(ctx.guild.id, member.id, op, int(match[2]))
        diff = after - before
        log.info("Ajuste de ecos en %s: %s cambia a %s de %s a %s", ctx.guild.id, ctx.author.id, member.id, before, after)
        await ctx.send(
            f"🛠️ {ctx.author.mention} ha ajustado los ecos de {member.mention}: "
            f"{before} ec → **{after} ec** ({'+' if diff >= 0 else ''}{diff} ec).",
            allowed_mentions=NO_MENTIONS,
        )

    async def cosmetic_cmd(ctx: commands.Context, member: discord.Member | None = None, action: str | None = None, *, query: str = "") -> None:
        """Dar o quitar cosméticos a mano (solo admins). Sin acción, lista lo que tiene."""
        if ctx.guild is None:
            return
        if not _is_admin(ctx.author, "cosmetic"):
            await ctx.send(DENIED)
            return
        usage = "Usa `.nachapon cosmetic` para el menú, o `.nachapon cosmetic @persona give Marco Laurel` / `take Marco Laurel`."
        if member is None:
            # Sin persona: el menú con buscador (lo que se escriba detrás es la búsqueda).
            search = " ".join(part for part in (action or "", query) if part)
            await ctx.send(view=ThingsView(bot, ctx.guild, ctx.author.id, search), allowed_mentions=NO_MENTIONS)
            return
        store = _store(bot)
        cfg = store.config(ctx.guild.id)
        if action is None:
            user = store.user(ctx.guild.id, member.id)
            owned = [gp.cosmetic_title(c) for c in gp.owned_cosmetics(cfg, user) if not c.get("default")]
            owned += [gobj.object_label(o) for o in cfg.get("objects", []) if o["id"] in user.get("objects", [])]
            text = ", ".join(owned) if owned else "solo los gratis para todos"
            await ctx.send(_clip(f"{member.mention} tiene: {text}.", 1900), allowed_mentions=NO_MENTIONS)
            return
        action = action.lower()
        if action not in ("give", "take") or not query:
            await ctx.send(usage)
            return
        found = gp.find_things(cfg, query)
        if not found:
            await ctx.send(f"❌ No hay nada que se llame «{_clip(query, 40)}». Míralo en `.nachapon admin` → Cosméticos u Objetos.")
            return
        if len(found) > 1:
            names = ", ".join(f"`{gp.thing_title(c)}`" for c in found[:8])
            await ctx.send(f"Hay varios que encajan: {names}. Escribe el nombre completo.")
            return
        item = found[0]
        error = store.grant_thing(ctx.guild.id, member.id, item["id"], give=action == "give")
        if error:
            await ctx.send(f"❌ {error}")
            return
        verb = "le ha dado" if action == "give" else "le ha quitado"
        log.info("Cosmético en %s: %s %s %s a %s", ctx.guild.id, ctx.author.id, action, item["id"], member.id)
        await ctx.send(f"🛠️ {ctx.author.mention} {verb} **{gp.thing_title(item)}** a {member.mention}.", allowed_mentions=NO_MENTIONS)

    async def season(ctx: commands.Context, *, when: str = "") -> None:
        """Día en que empieza la nueva temporada (solo admins)."""
        if ctx.guild is None:
            return
        if not _is_admin(ctx.author, "season"):
            await ctx.send(DENIED)
            return
        store = _store(bot)
        current = store.season(ctx.guild.id)
        when = when.strip().lower()
        if not when:
            text = f"La nueva temporada empieza el **{rw.season_label(current)}**." if current else "No hay fecha de nueva temporada."
            await ctx.send(f"🌅 {text}\n-# Cámbiala con `.nachapon season 14/12/2026`, `hoy` o `mañana`. Con `off` la quitas.")
            return
        if when in ("off", "none", "quitar", "borrar"):
            store.set_season(ctx.guild.id, None)
            log.info("Temporada en %s: %s la quita", ctx.guild.id, ctx.author.id)
            await ctx.send(f"🛠️ {ctx.author.mention} ha quitado la fecha de nueva temporada.", allowed_mentions=NO_MENTIONS)
            return
        day = _parse_day(when, date.fromisoformat(gp.today_key()))
        if day is None:
            await ctx.send("❌ No entiendo esa fecha. Usa `14/12/2026`, `14/12`, `2026-12-14`, `hoy` o `mañana`.")
            return
        if day.isoformat() < gp.today_key():
            await ctx.send("❌ Esa fecha ya ha pasado. Elige hoy o un día futuro.")
            return
        store.set_season(ctx.guild.id, day.isoformat())
        log.info("Temporada en %s: %s la fija el %s", ctx.guild.id, ctx.author.id, day.isoformat())
        await ctx.send(
            f"🌅 {ctx.author.mention} ha fijado la nueva temporada el **{rw.season_label(day.isoformat())}**.\n"
            f"-# Ese día, quien tire a la ruleta, a la cinta y al gacha gana **{rw.SEASON_REWARD} ec** en Recompensas.",
            allowed_mentions=NO_MENTIONS,
        )

    subcommands = {
        "season": season,
        "set": set_coins,
        "cosmetic": cosmetic_cmd,
        "roulette": roulette,
        "blackjack": blackjack,
        "bj": blackjack,
        "reel": reel,
        "gacha": gacha,
        "profile": profile,
        "perfil": profile,
        "collection": collection,
        "coleccion": collection,
        "recarga": recharge,
        "quitar": remove_cmd,
        "winners": winners,
        "bets": bets,
        "give": give,
        "top": top,
        "rules": rules,
        "admin": admin,
        "help": help_,
    }
    groups = (
        noah_group.group(name="gachapon", invoke_without_command=True)(banner),
        bot.group(name="nachapon", invoke_without_command=True)(banner),
    )
    for group in groups:
        for name, callback in subcommands.items():
            group.command(name=name)(callback)
