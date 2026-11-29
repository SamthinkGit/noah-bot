"""`.noah gachapon` (alias `.nachapon`): casino con monedas que se ganan en VC.

El banner es una pantalla compartida: quien pulsa **Ruleta** o **Gacha** toma el turno
y todo el canal ve en directo su tirada en ese mismo mensaje. Al salir (o tras un rato
sin jugar) vuelve el banner con los ganadores y las apuestas en marcha.

- Monedas: estar en VC con al menos otra persona, sin ensordecer, da `coins_per_hour`.
- Ruleta: tiradas compradas (la primera del día gratis); ningún premio da 0.
- Gacha: tiradas de 10p o 12 por 100p, con pity y un premio destacado que elige el admin.
- Apuestas: bote común; las resuelve quien las abre y el resto puede reportarlas.

Toda compra pide confirmación. El admin lo configura todo con `.noah gachapon admin` y
cualquiera puede verlo con `.noah gachapon rules`.

Todos los comandos son subcomandos del grupo (`.noah gachapon roulette`, `profile`,
`bets`, `give`, `top`…) y `.nachapon` es su atajo con los mismos subcomandos.
"""

import asyncio
import io
import logging
import re
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

import discord
from discord.ext import commands, tasks

from noah_bot.commands.vc_stats import _voice_rooms
from noah_bot.modules import gachapon as gp
from noah_bot.modules import gachapon_art as art
from noah_bot.modules import gachapon_profile as gpro
from noah_bot.modules.bot_context import get_bot_context
from noah_bot.modules.help_ui import HelpEntry, HelpModule, HelpSection, register_help, send_help

log = logging.getLogger(__name__)
NO_MENTIONS = discord.AllowedMentions.none()
TURN_IDLE_SECONDS = 90  # el turno se suelta solo tras este rato sin pulsar nada
BANNER_FILE = "gachapon.png"
EXTRA_FILE = "gachapon_arte.png"
GREEN = discord.Color(0x3ECF8E)
GREY = discord.Color(0x80848E)
RED = discord.Color(0xDA373C)
BLURPLE = discord.Color(0x5865F2)
AMBER = discord.Color(0xF0B232)
MAX_UPLOAD = 8 * 1024 * 1024

HELP = register_help(
    HelpModule(
        key="gachapon",
        emoji="🎰",
        name="Gachapon",
        summary="Monedas por estar en VC, ruleta, gacha con banner y apuestas",
        description=(
            "Estar en VC con más gente da monedas (10 h = 100p). Se gastan en la ruleta, en el "
            "gacha y en apuestas con bote común. El banner es una pantalla compartida: todos ven "
            "en directo quién tira y qué le sale."
        ),
        sections=(
            HelpSection(
                "Jugar",
                (
                    HelpEntry(".noah gachapon", "Saca el banner en este canal."),
                    HelpEntry(".noah gachapon roulette", "Saca el banner y coge el turno de ruleta."),
                    HelpEntry(".noah gachapon gacha", "Saca el banner y coge el turno de gacha."),
                    HelpEntry(".noah gachapon profile [@usuario]", "Tu perfil en imagen. Con Personalizar equipas los cosméticos que te han salido."),
                    HelpEntry(".noah gachapon bets", "Apuestas en marcha, con enlace a cada una."),
                    HelpEntry(".noah gachapon give @usuario <cantidad>", "Pasa monedas a otra persona (pide confirmación)."),
                    HelpEntry(".noah gachapon top", "Quién tiene más monedas."),
                    HelpEntry(".noah gachapon rules", "Rarezas, premios y probabilidades actuales."),
                ),
                text="-# Atajo: `.nachapon` en lugar de `.noah gachapon`, p. ej. `.nachapon roulette`.",
            ),
            HelpSection(
                "Admin",
                (
                    HelpEntry(".noah gachapon admin", "Panel para editar banner, rarezas, premios y precios.", staff=True),
                    HelpEntry(
                        ".noah gachapon coins @usuario [+50|-20|=300]",
                        "Ajusta a mano las monedas de alguien (sin cantidad, enseña su saldo).",
                        staff=True,
                    ),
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


def _is_admin(user: discord.abc.User | None) -> bool:
    if not isinstance(user, discord.Member):
        return False
    perms = user.guild_permissions
    return user.id == user.guild.owner_id or perms.administrator or perms.manage_guild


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
    mode: str = "idle"  # idle | roulette | gacha
    player_id: int | None = None
    busy: bool = False
    double: bool = False  # doble o nada esperando decisión
    last: str | None = None
    screen: tuple[str, bytes] | None = None  # imagen que se ve ahora en la pantalla
    touched: float = field(default_factory=time.monotonic)


SESSIONS: dict[int, Session] = {}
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
        cfg["banner_name"], cfg["banner_color"], cfg["image_mode"], cfg["has_image"], cfg["hours"],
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


def _bets_text(guild: discord.Guild, store: gp.GachaponStore) -> str:
    bets = store.bets(guild.id)
    if not bets:
        return "-# No hay apuestas en marcha. Abre una con **Nueva apuesta**."
    lines = ["**Apuestas en marcha**"]
    for bet in bets[:6]:
        pot = sum(gp.bet_pools(bet))
        title = _link_text(_clip(bet["title"], 70))
        mark = " 🔒" if bet["state"] == "frozen" else " ⏳" if bet["state"] == "review" else ""
        if bet.get("message_id"):
            url = f"https://discord.com/channels/{guild.id}/{bet['channel_id']}/{bet['message_id']}"
            lines.append(f"[{title}]({url}){mark} · `{pot}p`")
        else:
            lines.append(f"{title}{mark} · `{pot}p`")
    if len(bets) > 6:
        lines.append(f"-# y {len(bets) - 6} más · `.nachapon bets`")
    return "\n".join(lines)


def _button(action: str, label: str, style: discord.ButtonStyle, arg: str | None = None, disabled: bool = False) -> "BannerButton":
    return BannerButton(action, arg, label=label, style=style, disabled=disabled)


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
        box.add_item(discord.ui.TextDisplay(_bets_text(guild, store)))
        row = discord.ui.ActionRow()
        row.add_item(_button("bet", "Nueva apuesta", discord.ButtonStyle.success))
        row.add_item(_button("roulette", "Ruleta", discord.ButtonStyle.secondary))
        row.add_item(_button("gacha", "Gacha", discord.ButtonStyle.primary))
        row.add_item(_button("commands", "Comandos", discord.ButtonStyle.secondary))
        box.add_item(row)
        view.add_item(box)
        return view

    roulette = session.mode == "roulette"
    user = store.user(guild.id, session.player_id or 0)
    box = discord.ui.Container(accent_color=GREEN if roulette else _color(cfg["banner_color"]))
    box.add_item(discord.ui.TextDisplay(f"🔴 **En directo** · juega <@{session.player_id}> · {'Ruleta' if roulette else 'Gacha'}"))
    if session.screen is not None:
        box.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{session.screen[0]}")))
    if session.last:
        box.add_item(discord.ui.TextDisplay(session.last))
    if roulette:
        tokens = user["r_tokens"]
        info = f"-# {tokens} {'tirada' if tokens == 1 else 'tiradas'} de ruleta · {user['coins']}p · la primera del día es gratis"
    else:
        tokens = user["g_tokens"]
        info = (
            f"-# Pity {gp_fmt(user['pity'])}/{cfg['hard_pity']} · {tokens} {'tirada' if tokens == 1 else 'tiradas'} de gacha · "
            f"{user['coins']}p"
        )
    box.add_item(discord.ui.TextDisplay(info))
    row = discord.ui.ActionRow()
    if session.busy:
        row.add_item(_button("busy", "Girando…" if roulette else "Abriendo…", discord.ButtonStyle.secondary, disabled=True))
    elif session.double:
        row.add_item(_button("cash", f"Cobrar {cfg['spin_price']}p", discord.ButtonStyle.secondary))
        row.add_item(_button("flip", "Lanzar moneda", discord.ButtonStyle.danger))
    elif roulette:
        price = cfg["spin_price"]
        row.add_item(_button("spin", f"Tirar ({tokens})", discord.ButtonStyle.success, disabled=tokens <= 0))
        row.add_item(_button("buy", f"Comprar 1 ({price}p)", discord.ButtonStyle.secondary, arg="r1"))
        row.add_item(_button("buy", f"Comprar 5 ({price * 5}p)", discord.ButtonStyle.secondary, arg="r5"))
        row.add_item(_button("exit", "Salir", discord.ButtonStyle.secondary))
    else:
        row.add_item(_button("pull", f"Tirar ({tokens})", discord.ButtonStyle.primary, disabled=tokens <= 0))
        row.add_item(_button("buy", f"Comprar 1 ({gp.PULL_PRICE}p)", discord.ButtonStyle.secondary, arg="g1"))
        row.add_item(_button("buy", f"Comprar {gp.PACK_SIZE} ({gp.PACK_PRICE}p)", discord.ButtonStyle.secondary, arg=f"g{gp.PACK_SIZE}"))
        row.add_item(_button("exit", "Salir", discord.ButtonStyle.secondary))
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
    files = await _idle_files(bot, guild) if session.mode == "idle" else await _screen_files(session)
    await message.edit(view=build_banner_view(guild, store, session), attachments=files, allowed_mentions=NO_MENTIONS)


async def post_banner(bot: discord.Client, channel: discord.abc.Messageable, guild: discord.Guild, player: discord.Member | None = None, mode: str = "idle") -> discord.Message:
    store = _store(bot)
    session = Session(guild.id, getattr(channel, "id", 0))
    if player is not None and mode != "idle":
        await _prepare_mode(bot, guild, session, player.id, mode)
        files = await _screen_files(session)
    else:
        files = await _idle_files(bot, guild)
    message = await channel.send(view=build_banner_view(guild, store, session), files=files, allowed_mentions=NO_MENTIONS)
    SESSIONS[message.id] = session
    store.add_banner(guild.id, message.channel.id, message.id)
    return message


async def _prepare_mode(bot: discord.Client, guild: discord.Guild, session: Session, user_id: int, mode: str) -> None:
    store = _store(bot)
    cfg = store.config(guild.id)
    session.mode, session.player_id = mode, user_id
    session.busy = session.double = False
    session.last = None
    session.touched = time.monotonic()
    if mode == "roulette":
        if store.claim_free_spin(guild.id, user_id):
            session.last = "🎁 La primera tirada de ruleta del día es gratis: ya la tienes."
        still = await asyncio.to_thread(art.render_roulette_still, cfg)
        session.screen = ("ruleta.png", still)
    else:
        still = await asyncio.to_thread(art.render_star_still, cfg)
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
    if action == "commands":
        await interaction.response.send_message(view=build_commands_view(_is_admin(user)), ephemeral=True)
        return
    if action == "bet":
        await interaction.response.send_modal(NewBetModal(guild.id))
        return
    if action in ("roulette", "gacha"):
        await _enter(interaction, session, action)
        return

    # A partir de aquí, solo quien tiene el turno.
    if session.mode == "idle":
        await _ephemeral(interaction, "Esta pantalla ya no está en partida. Pulsa **Ruleta** o **Gacha**.")
        return
    if session.player_id != user.id and not (action == "exit" and _is_admin(user)):
        await _ephemeral(interaction, f"Ahora juega <@{session.player_id}>. El turno se libera al salir o tras {TURN_IDLE_SECONDS} s sin jugar.")
        return
    session.touched = time.monotonic()
    if action == "exit":
        if session.busy:
            await _ephemeral(interaction, "Espera a que termine la tirada.")
            return
        session.mode, session.player_id, session.last, session.double, session.screen = "idle", None, None, False, None
        await interaction.response.defer()
        await _show(bot, guild, message, session)
    elif action == "buy" and arg:
        await _confirm_buy(interaction, message, session, arg[0], int(arg[1:]))
    elif action == "spin":
        await _spin(interaction, message, session)
    elif action == "pull":
        await _pull(interaction, message, session)
    elif action in ("cash", "flip"):
        await _double(interaction, message, session, flip=action == "flip")


async def _enter(interaction: discord.Interaction, session: Session, mode: str) -> None:
    guild, message, user = interaction.guild, interaction.message, interaction.user
    assert guild is not None and message is not None
    if session.mode != "idle" and session.player_id != user.id and _turn_left(session) > 0:
        await _ephemeral(interaction, f"Ahora juega <@{session.player_id}>. Te toca cuando salga o en {_turn_left(session)} s si deja de jugar.")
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
    if (kind, amount) not in (("r", 1), ("r", 5), ("g", 1), ("g", gp.PACK_SIZE)):
        await _ephemeral(interaction, "Esa compra no existe.")
        return
    price = gp.pack_price(kind, amount, cfg)
    coins = store.user(guild.id, interaction.user.id)["coins"]
    what = f"{amount} {'tirada' if amount == 1 else 'tiradas'} de {'ruleta' if kind == 'r' else 'gacha'}"
    if kind == "g" and amount == gp.PACK_SIZE:
        what += " (oferta)"
    view = ConfirmView(
        interaction.user.id,
        title="Confirmar compra",
        body=f"**{what}**\nPrecio {price}p · " + (f"te quedan {coins - price}p" if coins >= price else f"te faltan {price - coins}p"),
        confirm_label=f"Comprar {amount} ({price}p)",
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


def _roulette_result_text(cfg: dict[str, Any], reward: dict[str, Any], pity_added: float) -> str:
    kind = reward["kind"]
    tag = _rarity_tag(cfg, reward["rarity"])
    if kind == "coins":
        text = f"{tag} · **+{gp.roulette_value(cfg, reward)}p**"
    elif kind == "spins":
        text = f"{tag} · **{gp.roulette_name(cfg, reward)}**"
    elif kind == "gacha":
        text = f"{tag} · **+{gp.roulette_name(cfg, reward)}**"
    elif kind == "don":
        text = (
            f"{tag} · **Doble o nada**: cobras {cfg['spin_price']}p o lanzas la moneda "
            f"({cfg['spin_price'] * 2}p o {gp.roulette_minimum(cfg)}p)"
        )
    else:
        text = f"{tag} · **{reward.get('icon', '🎁')} {reward.get('name', 'Premio')}** · un admin te lo dará"
    if pity_added:
        text += f"\n-# +{gp_fmt(pity_added)} de pity en el gacha por apostar hoy"
    return text


async def _play(interaction: discord.Interaction, message: discord.Message, session: Session, animation: art.Animation, gif_name: str) -> None:
    """Pone el GIF en la pantalla, espera a que termine y deja la imagen final."""
    session.screen = (gif_name, animation.gif)
    await message.edit(view=build_banner_view(interaction.guild, _store(interaction.client), session), attachments=await _screen_files(session))  # type: ignore[arg-type]
    await asyncio.sleep(animation.duration_ms / 1000 + 1.2)
    session.screen = (gif_name.replace(".gif", ".png"), animation.still)


async def _spin(interaction: discord.Interaction, message: discord.Message, session: Session) -> None:
    guild, bot = interaction.guild, interaction.client
    assert guild is not None
    store = _store(bot)
    if session.busy:
        await _ephemeral(interaction, "Espera a que termine la tirada.")
        return
    if session.double:
        await _ephemeral(interaction, "Primero decide el doble o nada.")
        return
    if not store.take_token(guild.id, interaction.user.id, "r"):
        await _ephemeral(interaction, "No te quedan tiradas de ruleta. Compra con los botones.")
        return
    session.busy, session.last = True, None
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))
    try:
        pity_added = store.claim_daily_pity(guild.id, interaction.user.id)
        roll = store.roll_roulette(guild.id, interaction.user.id)
        reward, cfg = roll["reward"], roll["config"]
        animation = await asyncio.to_thread(art.render_roulette, cfg, reward)
        await _play(interaction, message, session, animation, "ruleta.gif")
        session.double = reward["kind"] == "don"
        session.last = _roulette_result_text(cfg, reward, pity_added)
        if reward["kind"] in ("gacha", "item") and gp.is_rare(cfg, reward["rarity"]):
            await _announce(message.channel, f"🎰 <@{interaction.user.id}> ha sacado **{gp.roulette_name(cfg, reward)}** en la ruleta.", interaction.user.id)
    finally:
        session.busy = False
        session.touched = time.monotonic()
        with suppress(discord.HTTPException):
            await _show(bot, guild, message, session)


async def _double(interaction: discord.Interaction, message: discord.Message, session: Session, *, flip: bool) -> None:
    guild, bot = interaction.guild, interaction.client
    assert guild is not None
    store = _store(bot)
    if not session.double or session.busy:
        await _ephemeral(interaction, "No hay ningún doble o nada pendiente.")
        return
    session.double = False
    cfg = store.config(guild.id)
    if not flip:
        _, amount = store.settle_double(guild.id, interaction.user.id, flip=False)
        session.last = f"**Doble o nada** · cobras **+{amount}p**"
        await interaction.response.edit_message(view=build_banner_view(guild, store, session))
        return
    session.busy = True
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))
    try:
        won, amount = store.settle_double(guild.id, interaction.user.id, flip=True)
        animation = await asyncio.to_thread(art.render_coin, won, f"{gp.roulette_minimum(cfg)}p")
        await _play(interaction, message, session, animation, "moneda.gif")
        session.last = f"**Doble o nada** · {'¡doble!' if won else 'te quedas el mínimo'} **+{amount}p**"
    finally:
        session.busy = False
        session.touched = time.monotonic()
        with suppress(discord.HTTPException):
            await _show(bot, guild, message, session)


async def _pull(interaction: discord.Interaction, message: discord.Message, session: Session) -> None:
    guild, bot = interaction.guild, interaction.client
    assert guild is not None
    store = _store(bot)
    if session.busy:
        await _ephemeral(interaction, "Espera a que termine la tirada.")
        return
    if not store.take_token(guild.id, interaction.user.id, "g"):
        await _ephemeral(interaction, f"No te quedan tiradas de gacha. Compra 1 ({gp.PULL_PRICE}p) o {gp.PACK_SIZE} ({gp.PACK_PRICE}p).")
        return
    session.busy, session.last = True, None
    await interaction.response.edit_message(view=build_banner_view(guild, store, session))
    try:
        result = store.roll_gacha(guild.id, interaction.user.id)
        cfg = result["config"]
        animation = await asyncio.to_thread(art.render_star, cfg, result)
        await _play(interaction, message, session, animation, "gacha.gif")
        coins = f" · +{result['coins']}p" if result["coins"] else ""
        session.last = f"{_rarity_tag(cfg, result['rarity'])} · **{result['icon']} {result['name']}**{coins}"
        if result.get("cosmetic"):
            if result.get("new"):
                session.last += "\n-# ¡Nuevo cosmético! Equípalo con **Personalizar** en `.nachapon profile`."
            else:
                session.last += "\n-# Ya lo tenías: se convierte en monedas."
        if result["rarity"] == gp.DEST_ID:
            session.last += "\n-# ¡Destacado! Ya sales en el banner."
            await _grant_banner_role(guild, interaction.user, cfg)
            await _announce(message.channel, f"✦ <@{interaction.user.id}> ha ganado **{cfg['banner_name']}** en el gachapon.", interaction.user.id)
            schedule_banner_refresh(bot, guild.id, delay=1)
        elif gp.rarity_level(cfg, result["rarity"]) >= len(cfg["rarities"]) - 1:
            await _announce(message.channel, f"✨ <@{interaction.user.id}> ha sacado **{result['name']}** ({gp.rarity(cfg, result['rarity'])['name']}) en el gacha.", interaction.user.id)
    finally:
        session.busy = False
        session.touched = time.monotonic()
        with suppress(discord.HTTPException):
            await _show(bot, guild, message, session)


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
# Confirmaciones (privadas, sin persistencia)


class ConfirmView(discord.ui.LayoutView):
    def __init__(self, owner_id: int, *, title: str, body: str, confirm_label: str, can_confirm: bool = True,
                 color: discord.Color = GREEN, note: str = "No se cobra nada hasta que confirmes.") -> None:
        super().__init__(timeout=120)
        self.owner_id = owner_id
        self.on_confirm: Any = None
        box = discord.ui.Container(accent_color=color)
        box.add_item(discord.ui.TextDisplay(f"### {title}\n{body}" + (f"\n-# {note}" if note else "")))
        row = discord.ui.ActionRow()
        confirm = discord.ui.Button(label=confirm_label, style=discord.ButtonStyle.success, disabled=not can_confirm)
        cancel = discord.ui.Button(label="Cancelar", style=discord.ButtonStyle.secondary)
        confirm.callback = self._confirm
        cancel.callback = self._cancel
        row.add_item(confirm)
        row.add_item(cancel)
        box.add_item(row)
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
# Comandos (lista privada)

COMMANDS_LIST = (
    (".nachapon", "Sacar el banner en este canal"),
    (".nachapon profile [@usuario]", "Tu perfil en imagen; personalízalo con tus cosméticos"),
    (".nachapon bets", "Apuestas en marcha, con enlace a cada una"),
    (".nachapon give @usuario 50", "Pasar monedas a otra persona"),
    (".nachapon roulette", "Sacar el banner con tu turno de ruleta"),
    (".nachapon gacha", "Sacar el banner con tu turno de gacha"),
    (".nachapon top", "Quién tiene más monedas"),
    (".nachapon rules", "Rarezas, premios y probabilidades actuales"),
)


def build_commands_view(admin: bool) -> discord.ui.LayoutView:
    lines = [f"`{usage}`\n-# {text}" for usage, text in COMMANDS_LIST]
    if admin:
        lines.append("`.nachapon admin` 🔒\n-# Panel para editar banner, rarezas, premios y precios")
        lines.append("`.nachapon coins @usuario +50` 🔒\n-# Ajustar a mano las monedas de alguien (+, - o =)")
    view = discord.ui.LayoutView(timeout=None)
    box = discord.ui.Container(accent_color=GREY)
    box.add_item(discord.ui.TextDisplay("### Comandos\n-# `.nachapon` es el atajo de `.noah gachapon`.\n" + "\n".join(lines)))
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
    box.add_item(discord.ui.TextDisplay(f"### {_clip(bet['title'], 200)}\n-# {label} · la abrió <@{bet['creator_id']}>{when} · bote **{total}p**"))
    box.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
    lines = []
    for index, option in enumerate(bet["options"]):
        share = pools[index] / total if total else 0
        mult = f"×{total / pools[index]:.2f}".replace(".", ",") if pools[index] else "—"
        won = bet["state"] in ("review", "paid") and bet.get("winner") == index
        mark = "✅ " if won else ""
        lines.append(f"{mark}**{_clip(option, 40)}** · `{pools[index]}p` · {mult}\n`{_bar(share)}`")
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
        note = "Pagada: " + (", ".join(f"<@{uid}> +{amount}p" for uid, amount in winners) if winners else "nadie había apostado.")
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
        view = ConfirmView(user.id, title="Cancelar apuesta", body=f"**{_clip(bet['title'], 120)}**\nSe devolverá a cada persona lo que puso.", confirm_label="Cancelar apuesta", color=RED, note="")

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
        self.add_item(discord.ui.Label(text=f"Cuánto a «{_clip(option_name, 30)}»", description=f"Tienes {coins}p.", component=self.amount_input))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        try:
            amount = int(self.amount_input.value.strip().rstrip("pP"))
        except ValueError:
            await _ephemeral(interaction, "Escribe un número, por ejemplo 50.")
            return
        store = _store(interaction.client)
        error = store.place_bet(guild.id, self.bet_id, interaction.user.id, self.option, amount)
        if error:
            await _ephemeral(interaction, f"❌ {error}")
            return
        pity = store.claim_daily_pity(guild.id, interaction.user.id)
        extra = f"\n-# +{gp_fmt(pity)} de pity en el gacha por apostar hoy" if pity else ""
        await _ephemeral(interaction, f"✅ Apostados **{amount}p**.{extra}")
        await refresh_bet(interaction.client, guild, self.bet_id)
        schedule_banner_refresh(interaction.client, guild.id)


# ---------------------------------------------------------------------------
# Perfil, apuestas, top, reglas


PROFILE_FILE = "perfil.png"


def _look_color(cfg: dict[str, Any], user: dict[str, Any]) -> str:
    value = gp.resolve_look(cfg, user)["color"].get("value") or "#aab1bd"
    return value if value == "rainbow" else (gp.valid_hex(value) or "#aab1bd")


def _showcase(cfg: dict[str, Any], user: dict[str, Any]) -> tuple[tuple[str, str, str], ...]:
    """Los 3 premios más raros del inventario (sin repetir nombre)."""
    seen: set[str] = set()
    rows = []
    for row in sorted(user["inventory"], key=lambda r: -gp.rarity_level(cfg, r["rarity"])):
        if row["name"] in seen:
            continue
        seen.add(row["name"])
        item = gp.rarity(cfg, row["rarity"])
        rows.append((row["name"], item["name"], item["color"]))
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
            ("Monedas", f"{user['coins']:,}p".replace(",", ".")),
            ("Horas en VC", f"{user['vc_minutes'] // 60:,} h".replace(",", ".")),
            ("Pity", f"{gp_fmt(user['pity'])}/{cfg['hard_pity']}"),
            ("Destacados", str(user["won_banner"])),
        ),
        showcase=_showcase(cfg, user),
        rank=store.coin_rank(guild.id, member.id),
        look={slot: item["id"] for slot, item in look.items()},
        color=_look_color(cfg, user),
        title=look["title"]["name"],
    )
    return await asyncio.to_thread(gpro.render_profile, data)


def build_profile_view(guild: discord.Guild, store: gp.GachaponStore, member: discord.abc.User) -> discord.ui.LayoutView:
    cfg = store.config(guild.id)
    color = _look_color(cfg, store.user(guild.id, member.id))
    box = discord.ui.Container(accent_color=_color("#ff6bd6" if color == "rainbow" else color))
    box.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{PROFILE_FILE}", description=f"Perfil de {member.display_name}")))
    row = discord.ui.ActionRow()
    row.add_item(ProfileButton("edit", member.id, label="Personalizar", style=discord.ButtonStyle.primary))
    row.add_item(ProfileButton("inv", member.id, label="Inventario", style=discord.ButtonStyle.secondary))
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
        for slot, label in gp.SLOTS:
            total = sum(1 for c in cfg["cosmetics"] if c["slot"] == slot)
            mine = sum(1 for c in owned if c["slot"] == slot)
            counts.append(f"{label} {mine}/{total}")
        box = discord.ui.Container(accent_color=BLURPLE)
        box.add_item(discord.ui.TextDisplay(
            "### Personalizar perfil\n"
            f"-# {' · '.join(counts)}\n-# Solo salen los que tienes. El resto sale en el gacha."
        ))
        for slot, label in gp.SLOTS:
            options = [
                discord.SelectOption(
                    label=_clip(c["name"], 90),
                    value=c["id"],
                    description=f"{label} · {gp.rarity(cfg, c['rarity'])['name']}" + (" · de serie" if c.get("default") else ""),
                    default=c["id"] == look[slot]["id"],
                )
                for c in owned
                if c["slot"] == slot
            ][:25]
            if not options:
                continue
            select: discord.ui.Select[Any] = discord.ui.Select(placeholder=label, options=options, min_values=1, max_values=1)
            select.callback = self._equip(slot, select)
            row = discord.ui.ActionRow()
            row.add_item(select)
            box.add_item(row)
        self.add_item(box)

    def _equip(self, slot: str, select: discord.ui.Select[Any]) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            error = _store(self.bot).equip(self.guild.id, self.member.id, slot, select.values[0])
            if error:
                await _ephemeral(interaction, f"❌ {error}")
                return
            await interaction.response.defer()
            self._build()
            await interaction.edit_original_response(view=self)
            if self.profile is not None:
                png = await render_profile_png(self.bot, self.guild, self.member)
                with suppress(discord.HTTPException):
                    await self.profile.edit(
                        view=build_profile_view(self.guild, _store(self.bot), self.member),
                        attachments=[discord.File(io.BytesIO(png), filename=PROFILE_FILE)],
                        allowed_mentions=NO_MENTIONS,
                    )

        return _cb


def build_inventory_view(store: gp.GachaponStore, guild_id: int, user_id: int, name: str) -> discord.ui.LayoutView:
    cfg = store.config(guild_id)
    user = store.user(guild_id, user_id)
    owned = {c["id"] for c in gp.owned_cosmetics(cfg, user)}
    lines = [f"### Inventario de {name}"]
    for slot, label in gp.SLOTS:
        items = [c for c in cfg["cosmetics"] if c["slot"] == slot]
        mine = [c["name"] for c in items if c["id"] in owned]
        lines.append(f"**{label}** · {len(mine)}/{len(items)}\n-# {', '.join(mine)}")
    prizes = [row for row in user["inventory"] if not any(row["name"] == gp.cosmetic_title(c) for c in cfg["cosmetics"])]
    if prizes:
        lines.append("**Otros premios**\n" + "\n".join(f"-# {_rarity_tag(cfg, row['rarity'])} · {row['name']}" for row in prizes[:8]))
    lines.append(f"-# {user['coins']}p · {user['g_tokens']} tiradas de gacha · {user['r_tokens']} de ruleta")
    view = discord.ui.LayoutView(timeout=None)
    box = discord.ui.Container(accent_color=BLURPLE)
    box.add_item(discord.ui.TextDisplay("\n".join(lines)[:3900]))
    view.add_item(box)
    return view


def build_rules_view(cfg: dict[str, Any]) -> discord.ui.LayoutView:
    box = discord.ui.Container(accent_color=_color(cfg["banner_color"]))
    gacha_lines = [f"✦ **{cfg['banner_name']}** · Destacado · {_pct(gp.base_chance(cfg))}"]
    for item in reversed(cfg["rarities"]):
        chance = gp.gacha_rarity_chance(cfg, item["id"])
        pool = gp.gacha_pool(cfg, item["id"])
        prizes = [p["name"] for p in pool if p["type"] == "prize"]
        looks = sum(1 for p in pool if p["type"] == "cosmetic")
        if looks:
            prizes.append(f"{looks} {'cosmético' if looks == 1 else 'cosméticos'}")
        gacha_lines.append(f"{_stars(item['stars'])} **{item['name']}** · {_pct(chance)}" + (f"\n-# {', '.join(prizes)}" if prizes else "\n-# sin premios"))
    odds = " · ".join(
        f"{r['name'].lower()} {gp.one_in(gp.item_chance(cfg, r['id'], 'cosmetic'))}"
        for r in cfg["rarities"]
        if gp.item_chance(cfg, r["id"], "cosmetic") > 0
    )
    if odds:
        gacha_lines.append(f"🎨 **Cosméticos** · {odds}.")
    repeated = " · ".join(f"{r['name'].lower()} {gp.duplicate_coins(cfg, r['id'])}p" for r in cfg["rarities"])
    gacha_lines.append(f"-# Cosméticos repetidos se convierten en monedas: {repeated}.")
    box.add_item(
        discord.ui.TextDisplay(
            "### Reglas del gachapon\n"
            f"**Gacha** · {gp.PULL_PRICE}p por tirada u oferta de {gp.PACK_SIZE} por {gp.PACK_PRICE}p. "
            f"Seguro a las {cfg['hard_pity']} tiradas (≈ {round(gp.expected_hours(cfg))} h en VC de media).\n"
            + "\n".join(gacha_lines)
        )
    )
    total = gp.roulette_total(cfg)
    roulette_lines = [
        f"{_stars(gp.rarity(cfg, r['rarity'])['stars'])} {gp.roulette_name(cfg, r)} · {_pct(max(0, r['weight']) / total)}"
        for r in sorted(cfg["roulette"], key=lambda r: -gp.rarity_level(cfg, r["rarity"]))
    ]
    box.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
    box.add_item(discord.ui.TextDisplay(f"**Ruleta** · {cfg['spin_price']}p por tirada, la primera del día gratis. Nunca da 0.\n" + "\n".join(roulette_lines)))
    box.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
    box.add_item(
        discord.ui.TextDisplay(
            f"**Monedas** · {cfg['coins_per_hour']}p por hora en VC con al menos otra persona y sin ensordecer.\n"
            f"**Apuestas** · máx. {gp.BET_MAX_HOURS} h. Las resuelve quien las abre; tras resolver hay 1 h de revisión. "
            f"Con {cfg['reports_to_freeze']} reportes se bloquean hasta que un admin las revise.\n"
            f"-# Apostar un día suma +{gp_fmt(cfg['daily_pity'])} de pity en el gacha."
        )
    )
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


# ---------------------------------------------------------------------------
# Panel de admin (privado)

TABS = (("banner", "Banner"), ("rarezas", "Rarezas"), ("gacha", "Gacha"), ("ruleta", "Ruleta"), ("cosmeticos", "Cosméticos"), ("economia", "Economía"))
KIND_LABELS = {"coins": "Monedas", "spins": "Tiradas de ruleta", "gacha": "Tiradas de gacha", "don": "Doble o nada", "item": "Premio especial"}


class AdminPanel(discord.ui.LayoutView):
    def __init__(self, bot: discord.Client, guild: discord.Guild, owner_id: int, tab: str = "banner", selected: str | None = None) -> None:
        super().__init__(timeout=900)
        self.bot, self.guild, self.owner_id = bot, guild, owner_id
        self.tab, self.selected = tab, selected
        self.cos_slot = "arch"  # ranura que se ve en la pestaña Cosméticos
        self._build()

    @property
    def store(self) -> gp.GachaponStore:
        return _store(self.bot)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not _is_admin(interaction.user):
            await _ephemeral(interaction, "Solo los admins pueden usar este panel.")
            return False
        return True

    def _btn(self, label: str, callback: Any, style: discord.ButtonStyle = discord.ButtonStyle.secondary, disabled: bool = False) -> discord.ui.Button:
        button = discord.ui.Button(label=label, style=style, disabled=disabled)
        button.callback = callback
        return button

    def _build(self) -> None:
        self.clear_items()
        cfg = self.store.config(self.guild.id)
        box = discord.ui.Container(accent_color=RED)
        box.add_item(discord.ui.TextDisplay("## Panel del gachapon\n-# Solo lo ves tú. Los cambios se aplican al momento y son públicos en `.noah gachapon rules`."))
        # Una fila admite 5 botones: las pestañas van en dos filas de 3.
        for start in range(0, len(TABS), 3):
            tabs = discord.ui.ActionRow()
            for key, label in TABS[start : start + 3]:
                tabs.add_item(self._btn(label, self._go(key), discord.ButtonStyle.primary if key == self.tab else discord.ButtonStyle.secondary))
            box.add_item(tabs)
        box.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        getattr(self, f"_tab_{self.tab}")(box, cfg)
        self.add_item(box)

    def _go(self, tab: str) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            await self.refresh(interaction, tab=tab, selected=None)

        return _cb

    async def refresh(self, interaction: discord.Interaction, *, tab: str | None = None, selected: str | None = "keep") -> None:
        if tab is not None:
            self.tab = tab
        if selected != "keep":
            self.selected = selected
        self._build()
        if interaction.response.is_done():
            await interaction.edit_original_response(view=self)
        else:
            await interaction.response.edit_message(view=self)

    def _select(self, placeholder: str, options: list[discord.SelectOption]) -> discord.ui.ActionRow:
        row = discord.ui.ActionRow()
        if not options:
            return row
        select: discord.ui.Select[Any] = discord.ui.Select(placeholder=placeholder, options=options[:25], min_values=1, max_values=1)

        async def _cb(interaction: discord.Interaction) -> None:
            await self.refresh(interaction, selected=select.values[0])

        select.callback = _cb
        row.add_item(select)
        return row

    # pestañas ---------------------------------------------------------------

    def _tab_banner(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        role = f"<@&{cfg['banner_role_id']}>" if cfg.get("banner_role_id") else "ninguno"
        image = ("sí · " + ("fondo del PNG" if cfg["image_mode"] == "fondo" else "imagen aparte")) if cfg["has_image"] else "no"
        box.add_item(
            discord.ui.TextDisplay(
                f"**Premio destacado** · {cfg['banner_name']} · color `{cfg['banner_color']}`\n"
                f"**Rol que se da al ganarlo** · {role}\n"
                f"**Imagen** · {image}\n"
                f"**Probabilidad** · {_pct(gp.base_chance(cfg))} por tirada (≈ {cfg['hours']} h en VC sin pity)\n"
                f"**Media real con pity** · ≈ {round(gp.expected_hours(cfg))} h · seguro a las {cfg['hard_pity']} tiradas\n"
                f"**Pity por día apostando** · +{gp_fmt(cfg['daily_pity'])}"
            )
        )
        row = discord.ui.ActionRow()
        row.add_item(self._btn("Editar banner", self._edit_banner, discord.ButtonStyle.primary))
        row.add_item(self._btn("Subir imagen", self._upload_image))
        row.add_item(self._btn("Quitar imagen", self._remove_image, disabled=not cfg["has_image"]))
        row.add_item(self._btn("Sin rol", self._clear_role, disabled=not cfg.get("banner_role_id")))
        box.add_item(row)
        roles = discord.ui.ActionRow()
        select: discord.ui.RoleSelect[Any] = discord.ui.RoleSelect(placeholder="Rol que se da al ganar el destacado", min_values=1, max_values=1)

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

    def _tab_rarezas(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        lines = ["-# De menor a mayor. La estrella del gacha sube de color siguiendo este orden."]
        for item in cfg["rarities"]:
            in_gacha = len(gp.gacha_pool(cfg, item["id"]))
            in_roulette = sum(1 for r in cfg["roulette"] if r["rarity"] == item["id"])
            lines.append(
                f"{_stars(item['stars'])} **{item['name']}** `{item['color']}` · peso {gp_fmt(item['weight'])} → "
                f"{_pct(gp.gacha_rarity_chance(cfg, item['id']))} · {in_gacha} en gacha · {in_roulette} en ruleta"
            )
        lines.append(f"{_stars(gp.destacado(cfg)['stars'])} **Destacado** · color y probabilidad en Banner")
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
        box.add_item(self._select("Elige una rareza", [discord.SelectOption(label=r["name"], value=r["id"], default=r["id"] == self.selected) for r in cfg["rarities"]]))
        row = discord.ui.ActionRow()
        has = self.selected is not None and any(r["id"] == self.selected for r in cfg["rarities"])
        row.add_item(self._btn("Añadir", self._rarity_modal(None), discord.ButtonStyle.success))
        row.add_item(self._btn("Editar", self._rarity_modal(self.selected), disabled=not has))
        row.add_item(self._btn("↑", self._move(-1), disabled=not has))
        row.add_item(self._btn("↓", self._move(1), disabled=not has))
        row.add_item(self._btn("Borrar", self._delete("rarity"), discord.ButtonStyle.danger, disabled=not has))
        box.add_item(row)

    def _tab_gacha(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        lines = [f"-# {gp.PULL_PRICE}p por tirada u oferta de {gp.PACK_SIZE} por {gp.PACK_PRICE}p. Dentro de cada rareza todos los premios salen igual."]
        lines.append(f"✦ **Destacado** · {cfg['banner_name']} · {_pct(gp.base_chance(cfg))}")
        for item in reversed(cfg["rarities"]):
            pool = gp.gacha_pool(cfg, item["id"])
            prizes = [p for p in pool if p["type"] == "prize"]
            looks = len(pool) - len(prizes)
            chance = gp.gacha_rarity_chance(cfg, item["id"])
            lines.append(f"**{item['name']}** · {_pct(chance)}")
            prize_chance = gp.item_chance(cfg, item["id"], "prize")
            for prize in prizes:
                coins = f" · da {prize['coins']}p" if prize.get("coins") else ""
                lines.append(f"-# {prize.get('icon', '◆')} {prize['name']}{coins} · {_pct(prize_chance / len(prizes))}")
            if looks:
                look_chance = gp.item_chance(cfg, item["id"], "cosmetic")
                lines.append(f"-# 🎨 {looks} {'cosmético' if looks == 1 else 'cosméticos'} · algún cosmético {gp.one_in(look_chance)} (pestaña Cosméticos)")
        box.add_item(discord.ui.TextDisplay("\n".join(lines)[:3500]))
        options = [
            discord.SelectOption(label=_clip(g["name"], 90), value=str(g["id"]), description=gp.rarity(cfg, g["rarity"])["name"], default=str(g["id"]) == self.selected)
            for g in cfg["gacha"]
        ]
        box.add_item(self._select("Elige una recompensa", options))
        has = self.selected is not None and any(str(g["id"]) == self.selected for g in cfg["gacha"])
        row = discord.ui.ActionRow()
        row.add_item(self._btn("Añadir", self._gacha_modal(None), discord.ButtonStyle.success))
        row.add_item(self._btn("Editar", self._gacha_modal(self.selected), disabled=not has))
        row.add_item(self._btn("Borrar", self._delete("gacha"), discord.ButtonStyle.danger, disabled=not has))
        box.add_item(row)

    def _tab_ruleta(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        total = gp.roulette_total(cfg)
        lines = [f"-# {cfg['spin_price']}p por tirada, la primera del día gratis. Ningún premio puede dar 0."]
        for reward in sorted(cfg["roulette"], key=lambda r: -gp.rarity_level(cfg, r["rarity"])):
            lines.append(f"{_stars(gp.rarity(cfg, reward['rarity'])['stars'])} {gp.roulette_name(cfg, reward)} · {gp.rarity(cfg, reward['rarity'])['name']} · peso {gp_fmt(reward['weight'])} → {_pct(max(0, reward['weight']) / total)}")
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
        options = [
            discord.SelectOption(label=_clip(gp.roulette_name(cfg, r), 90), value=str(r["id"]), description=f"{KIND_LABELS[r['kind']]} · {gp.rarity(cfg, r['rarity'])['name']}", default=str(r["id"]) == self.selected)
            for r in cfg["roulette"]
        ]
        box.add_item(self._select("Elige una recompensa", options))
        has = self.selected is not None and any(str(r["id"]) == self.selected for r in cfg["roulette"])
        row = discord.ui.ActionRow()
        row.add_item(self._btn("Añadir", self._roulette_modal(None), discord.ButtonStyle.success))
        row.add_item(self._btn("Editar", self._roulette_modal(self.selected), disabled=not has))
        row.add_item(self._btn("Borrar", self._delete("roulette"), discord.ButtonStyle.danger, disabled=not has))
        box.add_item(row)

    def _tab_cosmeticos(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        slot = self.cos_slot
        items = [c for c in cfg["cosmetics"] if c["slot"] == slot]
        share = float(cfg.get("cosmetic_share", gp.DEFAULT_COSMETIC_SHARE))
        odds = " · ".join(
            f"{r['name'].lower()} {gp.one_in(gp.item_chance(cfg, r['id'], 'cosmetic'))}" for r in cfg["rarities"]
        )
        lines = [
            f"**Frecuencia** · {_pct(share)} de cada rareza son cosméticos: {odds}.",
            "-# Cada cosmético tiene su rareza y sale en el gacha si está dentro. Los de serie los tiene todo el mundo. "
            "Colores y títulos se pueden crear; el resto viene dibujado en el bot.",
        ]
        for c in items:
            if c.get("default"):
                state = "de serie"
            else:
                state = f"{gp.rarity(cfg, c['rarity'])['name']}" + ("" if c.get("gacha") else " · 🚫 fuera del gacha")
            extra = f" `{c['value']}`" if slot == "color" and c.get("value") and c["value"] != "rainbow" else ""
            lines.append(f"{'✏️ ' if c.get('custom') else ''}**{c['name']}**{extra} · {state}")
        box.add_item(discord.ui.TextDisplay(f"**{gp.SLOT_NAMES[slot]}**\n" + "\n".join(lines)))
        slots = discord.ui.ActionRow()
        slot_select: discord.ui.Select[Any] = discord.ui.Select(
            options=[discord.SelectOption(label=label, value=key, default=key == slot) for key, label in gp.SLOTS], min_values=1, max_values=1
        )

        async def _pick_slot(interaction: discord.Interaction) -> None:
            self.cos_slot = slot_select.values[0]
            await self.refresh(interaction, selected=None)

        slot_select.callback = _pick_slot
        slots.add_item(slot_select)
        box.add_item(slots)
        box.add_item(self._select("Elige un cosmético", [
            discord.SelectOption(label=_clip(c["name"], 90), value=c["id"], description="de serie" if c.get("default") else gp.rarity(cfg, c["rarity"])["name"], default=c["id"] == self.selected)
            for c in items
        ]))
        current = next((c for c in items if c["id"] == self.selected), None)
        row = discord.ui.ActionRow()
        row.add_item(self._btn("Cambiar rareza", self._cosmetic_rarity, discord.ButtonStyle.primary, disabled=current is None))
        in_gacha = bool(current and current.get("gacha"))
        row.add_item(self._btn("Sacar del gacha" if in_gacha else "Meter en el gacha", self._cosmetic_toggle, disabled=current is None or bool(current.get("default"))))
        row.add_item(self._btn("Borrar", self._cosmetic_delete, discord.ButtonStyle.danger, disabled=not (current and current.get("custom"))))
        box.add_item(row)
        row = discord.ui.ActionRow()
        row.add_item(self._btn("Frecuencia", self._cosmetic_share))
        if slot in gp.CUSTOM_SLOTS:
            row.add_item(self._btn("Nuevo color" if slot == "color" else "Nuevo título", self._cosmetic_new, discord.ButtonStyle.success))
        box.add_item(row)

    async def _cosmetic_share(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        current = float(cfg.get("cosmetic_share", gp.DEFAULT_COSMETIC_SHARE)) * 100
        fields = {"share": ("% de cada rareza que son cosméticos", gp_fmt(current), 5)}

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            try:
                value = float(modal.value("share").replace(",", ".").rstrip("%"))
            except ValueError:
                return "Escribe un número del 0 al 100, por ejemplo 27."
            if not 0 <= value <= 100:
                return "Tiene que estar entre 0 y 100."
            self.store.update_config(self.guild.id, cosmetic_share=value / 100)
            return None

        await interaction.response.send_modal(FormModal("Frecuencia de cosméticos", fields, _save, self))

    async def _cosmetic_rarity(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        item = gp.cosmetic(cfg, self.selected or "")
        if item is None:
            return
        rarities = [(r["id"], r["name"]) for r in cfg["rarities"]]

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            return self.store.update_cosmetic(self.guild.id, item["id"], rarity=modal.choice("rarity"))

        await interaction.response.send_modal(FormModal(_clip(f"Rareza de {item['name']}", 45), {}, _save, self, choices={"rarity": ("Rareza", rarities, item["rarity"])}))

    async def _cosmetic_toggle(self, interaction: discord.Interaction) -> None:
        item = gp.cosmetic(self.store.config(self.guild.id), self.selected or "")
        if item is None:
            return
        error = self.store.update_cosmetic(self.guild.id, item["id"], gacha=not item.get("gacha"))
        if error:
            await _ephemeral(interaction, f"❌ {error}")
            return
        await self.refresh(interaction)

    async def _cosmetic_delete(self, interaction: discord.Interaction) -> None:
        error = self.store.delete_cosmetic(self.guild.id, self.selected or "")
        if error:
            await _ephemeral(interaction, f"❌ {error}")
            return
        await self.refresh(interaction, selected=None)

    async def _cosmetic_new(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        slot = self.cos_slot
        rarities = [(r["id"], r["name"]) for r in cfg["rarities"]]
        fields = {"name": ("Nombre" if slot == "color" else "Título", "", 24)}
        if slot == "color":
            fields["hex"] = ("Color (hex)", "#ff4fd8", 7)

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

        title = "Nuevo color" if slot == "color" else "Nuevo título"
        await interaction.response.send_modal(FormModal(title, fields, _save, self, choices={"rarity": ("Rareza", rarities, rarities[0][0])}))

    def _tab_economia(self, box: discord.ui.Container, cfg: dict[str, Any]) -> None:
        box.add_item(
            discord.ui.TextDisplay(
                f"**Monedas por hora en VC** · {cfg['coins_per_hour']}p (con al menos otra persona y sin ensordecer)\n"
                f"**Precio de la ruleta** · {cfg['spin_price']}p por tirada\n"
                f"**Reportes para bloquear una apuesta** · {cfg['reports_to_freeze']}\n"
                f"-# El gacha cuesta {gp.PULL_PRICE}p por tirada u oferta de {gp.PACK_SIZE} por {gp.PACK_PRICE}p."
            )
        )
        row = discord.ui.ActionRow()
        row.add_item(self._btn("Editar", self._edit_economy, discord.ButtonStyle.primary))
        box.add_item(row)

    # acciones ---------------------------------------------------------------

    def _changed(self) -> None:
        _banner_cache.pop(self.guild.id, None)
        schedule_banner_refresh(self.bot, self.guild.id, delay=1)

    async def _edit_banner(self, interaction: discord.Interaction) -> None:
        cfg = self.store.config(self.guild.id)
        fields = {
            "name": ("Premio destacado", cfg["banner_name"], 60),
            "color": ("Color (hex)", cfg["banner_color"], 7),
            "hours": ("Horas en VC de media para que toque", str(cfg["hours"]), 5),
            "pity": ("Pity: tiradas hasta que es seguro", str(cfg["hard_pity"]), 5),
            "daily": ("Pity por día apostando", gp_fmt(cfg["daily_pity"]), 4),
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
                return "Horas y pity tienen que ser números enteros."
            if not modal.value("name"):
                return "Ponle un nombre al premio."
            if not 10 <= hours <= 100000 or not 10 <= pity <= 100000 or not 0 <= daily <= 50:
                return "Horas y pity van de 10 a 100000; el pity diario, de 0 a 50."
            self.store.update_config(self.guild.id, banner_name=modal.value("name"), banner_color=color, hours=hours, hard_pity=pity, daily_pity=daily)
            return None

        await interaction.response.send_modal(FormModal("Banner", fields, _save, self))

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
            "rate": ("Monedas por hora en VC", str(cfg["coins_per_hour"]), 4),
            "spin": ("Precio de la ruleta", str(cfg["spin_price"]), 5),
            "reports": ("Reportes para bloquear una apuesta", str(cfg["reports_to_freeze"]), 2),
        }

        async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
            try:
                rate, spin, reports = int(modal.value("rate")), int(modal.value("spin")), int(modal.value("reports"))
            except ValueError:
                return "Todo tienen que ser números enteros."
            if not 1 <= rate <= 1000 or not 1 <= spin <= 100000 or not 1 <= reports <= 20:
                return "Monedas por hora de 1 a 1000, precio de 1 a 100000 y reportes de 1 a 20."
            self.store.update_config(self.guild.id, coins_per_hour=rate, spin_price=spin, reports_to_freeze=reports)
            return None

        await interaction.response.send_modal(FormModal("Economía", fields, _save, self))

    def _rarity_modal(self, rarity_id: str | None) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            cfg = self.store.config(self.guild.id)
            current = next((r for r in cfg["rarities"] if r["id"] == rarity_id), None) if rarity_id else None
            fields = {
                "name": ("Nombre", current["name"] if current else "", 24),
                "color": ("Color (hex)", current["color"] if current else "#4ef0c8", 7),
                "stars": ("Estrellas (1 a 6)", str(current["stars"]) if current else "3", 1),
                "weight": ("Peso en el gacha (0 = no sale)", gp_fmt(current["weight"]) if current else "5", 6),
            }

            async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
                color = gp.valid_hex(modal.value("color"))
                try:
                    stars = int(modal.value("stars"))
                    weight = float(modal.value("weight").replace(",", "."))
                except ValueError:
                    return "Estrellas y peso tienen que ser números."
                if not modal.value("name"):
                    return "Ponle un nombre a la rareza."
                if color is None:
                    return "El color tiene que ser hexadecimal, por ejemplo #4ef0c8."
                if not 1 <= stars <= 6 or weight < 0:
                    return "Las estrellas van de 1 a 6 y el peso no puede ser negativo."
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
                "coins": ("Monedas que da (0 si es otra cosa)", str(current.get("coins", 0)) if current else "0", 6),
            }
            rarities = [(r["id"], r["name"]) for r in cfg["rarities"]]

            async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
                try:
                    coins = int(modal.value("coins") or 0)
                except ValueError:
                    return "Las monedas tienen que ser un número entero."
                if not modal.value("name"):
                    return "Ponle un nombre a la recompensa."
                if coins < 0:
                    return "Las monedas no pueden ser negativas."
                data = {"rarity": modal.choice("rarity"), "icon": modal.value("icon") or "🎁", "name": modal.value("name"), "coins": coins}
                return self.store.save_reward(self.guild.id, "gacha", int(reward_id) if reward_id else None, data)

            modal = FormModal("Recompensa del gacha", fields, _save, self, choices={"rarity": ("Rareza", rarities, current["rarity"] if current else rarities[0][0])})
            await interaction.response.send_modal(modal)

        return _cb

    def _roulette_modal(self, reward_id: str | None) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            cfg = self.store.config(self.guild.id)
            current = next((r for r in cfg["roulette"] if str(r["id"]) == reward_id), None) if reward_id else None
            value = ""
            if current is not None:
                value = gp_fmt(current["mult"]) if current["kind"] == "coins" else str(current.get("n", ""))
            fields = {
                "value": ("Valor (multiplicador o nº de tiradas)", value or "1", 6),
                "name": ("Nombre (solo premio especial)", current.get("name", "") if current else "", 60),
                "weight": ("Peso (probabilidad relativa)", gp_fmt(current["weight"]) if current else "5", 6),
            }
            kinds = list(KIND_LABELS.items())
            rarities = [(r["id"], r["name"]) for r in cfg["rarities"]] + [(gp.DEST_ID, "Destacado")]

            async def _save(modal: "FormModal", modal_interaction: discord.Interaction) -> str | None:
                kind = modal.choice("kind")
                try:
                    weight = float(modal.value("weight").replace(",", "."))
                    number = float((modal.value("value") or "0").replace(",", "."))
                except ValueError:
                    return "Valor y peso tienen que ser números."
                if weight <= 0:
                    return "El peso tiene que ser mayor que 0."
                data: dict[str, Any] = {"kind": kind, "rarity": modal.choice("rarity"), "weight": weight}
                if kind == "coins":
                    if number < 0.1:
                        return "El multiplicador mínimo es 0,1: ningún premio puede dar 0."
                    data["mult"] = number
                elif kind in ("spins", "gacha"):
                    if number < 1:
                        return "Tiene que dar al menos 1 tirada."
                    data["n"] = int(number)
                elif kind == "item":
                    if not modal.value("name"):
                        return "Ponle un nombre al premio especial."
                    data["name"], data["icon"] = modal.value("name"), "🎁"
                return self.store.save_reward(self.guild.id, "roulette", int(reward_id) if reward_id else None, data)

            modal = FormModal(
                "Recompensa de la ruleta",
                fields,
                _save,
                self,
                choices={
                    "kind": ("Tipo", kinds, current["kind"] if current else "coins"),
                    "rarity": ("Rareza", rarities, current["rarity"] if current else rarities[0][0]),
                },
            )
            await interaction.response.send_modal(modal)

        return _cb

    def _move(self, step: int) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            if self.selected:
                self.store.move_rarity(self.guild.id, self.selected, step)
                self._changed()
            await self.refresh(interaction)

        return _cb

    def _delete(self, what: str) -> Any:
        async def _cb(interaction: discord.Interaction) -> None:
            if self.selected is None:
                return
            if what == "rarity":
                error = self.store.delete_rarity(self.guild.id, self.selected)
            else:
                error = self.store.delete_reward(self.guild.id, what, int(self.selected))
            if error:
                await _ephemeral(interaction, f"❌ {error}")
                return
            self._changed()
            await self.refresh(interaction, selected=None)

        return _cb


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


# ---------------------------------------------------------------------------
# Registro


def register_gachapon_commands(bot: commands.Bot, noah_group: commands.Group) -> None:
    @tasks.loop(seconds=60)
    async def gachapon_tick() -> None:
        store = _store(bot)
        # Monedas: un minuto para cada persona en un canal con al menos otra persona.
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
        # Turnos abandonados: vuelve el banner.
        now = time.monotonic()
        for message_id, session in list(SESSIONS.items()):
            if session.mode == "idle" or session.busy or now - session.touched < TURN_IDLE_SECONDS:
                continue
            guild = bot.get_guild(session.guild_id)
            channel = guild.get_channel(session.channel_id) if guild else None
            session.mode, session.player_id, session.last, session.double, session.screen = "idle", None, None, False, None
            if guild is not None and isinstance(channel, discord.abc.Messageable):
                with suppress(discord.HTTPException):
                    await _show(bot, guild, channel.get_partial_message(message_id), session)  # type: ignore[attr-defined]

    @gachapon_tick.error
    async def gachapon_tick_error(error: BaseException) -> None:
        log.exception("Error en el bucle del gachapon", exc_info=error)
        gachapon_tick.restart()

    @bot.listen("on_ready")
    async def _gachapon_ready() -> None:
        if not getattr(bot, "_noah_gachapon_items", False):
            bot._noah_gachapon_items = True  # type: ignore[attr-defined]
            bot.add_dynamic_items(BannerButton, BetButton, ProfileButton)
        if not gachapon_tick.is_running():
            gachapon_tick.start()

    async def _send_banner(ctx: commands.Context, mode: str = "idle") -> None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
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
            await ctx.send("❌ Solo los admins pueden configurar el gachapon.")
            return
        await ctx.send(view=AdminOpenView(bot))

    async def roulette(ctx: commands.Context) -> None:
        await _send_banner(ctx, "roulette")

    async def gacha(ctx: commands.Context) -> None:
        await _send_banner(ctx, "gacha")

    async def profile(ctx: commands.Context, member: discord.Member | None = None) -> None:
        if ctx.guild is None:
            return
        target = member or ctx.author
        async with ctx.typing():
            await send_profile(bot, ctx.channel, ctx.guild, target)

    async def bets(ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        view = discord.ui.LayoutView(timeout=None)
        box = discord.ui.Container(accent_color=BLURPLE)
        box.add_item(discord.ui.TextDisplay(_bets_text(ctx.guild, _store(bot))))
        view.add_item(box)
        await ctx.send(view=view, allowed_mentions=NO_MENTIONS)

    async def top(ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        rows = _store(bot).top(ctx.guild.id, 10)
        lines = [f"`#{i}` <@{uid}> · **{coins}p**" for i, (uid, coins) in enumerate(rows, start=1)] or ["Nadie tiene monedas todavía."]
        view = discord.ui.LayoutView(timeout=None)
        box = discord.ui.Container(accent_color=AMBER)
        box.add_item(discord.ui.TextDisplay("### Top de monedas\n" + "\n".join(lines)))
        view.add_item(box)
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
            title="Confirmar envío",
            body=f"**{amount}p para {member.mention}**\n" + (f"Te quedan {coins - amount}p" if coins >= amount else f"Te faltan {amount - coins}p"),
            confirm_label=f"Enviar ({amount}p)",
            can_confirm=coins >= amount,
        )
        guild = ctx.guild

        async def _do(interaction: discord.Interaction) -> None:
            error = store.transfer(guild.id, interaction.user.id, member.id, amount)
            if error:
                await interaction.response.edit_message(view=ConfirmView.result(f"❌ {error}", RED), allowed_mentions=NO_MENTIONS)
                return
            await interaction.response.edit_message(view=ConfirmView.result(f"✅ <@{interaction.user.id}> le ha pasado **{amount}p** a {member.mention}.", GREEN), allowed_mentions=NO_MENTIONS)

        view.on_confirm = _do
        await ctx.send(view=view, allowed_mentions=NO_MENTIONS)

    async def coins(ctx: commands.Context, member: discord.Member | None = None, change: str | None = None) -> None:
        """Ajuste manual de monedas (solo admins): +50 suma, -20 resta, =300 fija."""
        if ctx.guild is None:
            return
        if not _is_admin(ctx.author):
            await ctx.send("❌ Solo los admins pueden ajustar monedas.")
            return
        store = _store(bot)
        if member is None:
            await ctx.send("Usa `.nachapon coins @persona +50`, `-20` o `=300`. Sin cantidad, te digo su saldo.")
            return
        if change is None:
            await ctx.send(f"{member.mention} tiene **{store.user(ctx.guild.id, member.id)['coins']}p**.", allowed_mentions=NO_MENTIONS)
            return
        match = re.fullmatch(r"([+\-=]?)\s*(\d{1,9})p?", change.strip())
        if match is None:
            await ctx.send("❌ La cantidad va así: `+50` suma, `-20` resta, `=300` fija el saldo.")
            return
        op = match[1] or "+"
        before, after = store.adjust_coins(ctx.guild.id, member.id, op, int(match[2]))
        diff = after - before
        log.info("Ajuste de monedas en %s: %s cambia a %s de %s a %s", ctx.guild.id, ctx.author.id, member.id, before, after)
        await ctx.send(
            f"🛠️ {ctx.author.mention} ha ajustado las monedas de {member.mention}: "
            f"{before}p → **{after}p** ({'+' if diff >= 0 else ''}{diff}p).",
            allowed_mentions=NO_MENTIONS,
        )

    subcommands = {
        "coins": coins,
        "roulette": roulette,
        "gacha": gacha,
        "profile": profile,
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
