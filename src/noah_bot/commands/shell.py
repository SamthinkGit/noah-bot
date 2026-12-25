"""`.noah shell init|stop|status`: Noah en la terminal (solo el dueño del bot).

`init` abre un servidor WebSocket de solo lectura detrás de un túnel https y
manda por DM el comando para conectarse con el cliente (`uv run noah-shell`).
`stop` lo cierra y echa a quien esté conectado.
"""

from __future__ import annotations

import contextlib
import re
import time

import discord
from discord.ext import commands, tasks

from noah_bot.modules.bot_context import get_bot_context
from noah_bot.modules.help_ui import HelpEntry, HelpModule, HelpSection, register_help, send_help
from noah_bot.modules.shell_activity import ShellActivityStore
from noah_bot.modules.shell_serialize import message_dict
from noah_bot.modules.shell_server import DEFAULT_HOURS, MAX_HOURS, ShellError, ShellServer, ShellSession
from noah_bot.modules.shell_tunnel import TunnelError
from noah_bot.modules.staff import DENIED, can, load_owners

SHELL_COLOR = discord.Color.from_rgb(57, 197, 187)
HOURS_PATTERN = re.compile(r"^(\d+(?:[.,]\d+)?)\s*(h|m|min)?$", re.IGNORECASE)

HELP = register_help(
    HelpModule(
        key="shell",
        emoji="🖥️",
        name="Shell",
        summary="Noah en tu terminal: servidores, canales, mensajes, búsqueda y voz",
        description=(
            "Un Discord minimalista de solo lectura en la terminal. Solo para el dueño del bot y quien él autorice. "
            "El acceso llega por DM y funciona desde cualquier sitio (túnel https)."
        ),
        sections=(
            HelpSection(
                "Dueño del bot",
                (
                    HelpEntry(".noah shell init [horas]", "Abre la shell y te manda el acceso por DM (24 h por defecto)."),
                    HelpEntry(".noah shell stop", "Cierra la shell y desconecta a todos."),
                    HelpEntry(".noah shell status", "Si está abierta, la URL, quién está conectado y cuándo caduca."),
                ),
            ),
        ),
        staff=True,
    )
)


def _parse_hours(text: str) -> float:
    text = text.strip()
    if not text:
        return DEFAULT_HOURS
    match = HOURS_PATTERN.match(text)
    if not match:
        raise ValueError
    value = float(match.group(1).replace(",", "."))
    if (match.group(2) or "h").lower() in ("m", "min"):
        value /= 60
    if value <= 0:
        raise ValueError
    return min(value, MAX_HOURS)


def _connect_command(url: str, token: str) -> str:
    return f"uv run noah-shell {url} --token {token}"


def _access_embed(server: ShellServer) -> discord.Embed:
    info = server.tunnel_info
    assert info is not None and server.token is not None
    embed = discord.Embed(
        title="Noah Shell abierta",
        description=(
            "Desde la carpeta de `noah-bot` en tu ordenador:\n"
            f"```bash\n{_connect_command(info.url, server.token)}\n```"
            "Es tu llave: no la compartas. `.noah shell stop` la invalida."
        ),
        color=SHELL_COLOR,
    )
    embed.add_field(name="URL", value=info.url, inline=False)
    embed.add_field(name="Túnel", value=info.provider)
    embed.add_field(name="Caduca", value=f"<t:{int(server.expires_at)}:R>")
    embed.set_footer(text="Solo lectura · el token también va dentro del comando")
    return embed


async def _owner_only(ctx: commands.Context) -> bool:
    """Solo el dueño de Noah, salvo que se lo haya dado a alguien en `.noah staff`."""
    await load_owners(ctx.bot)
    if can(ctx.author, "shell.use"):
        return True
    await ctx.send(DENIED, delete_after=8)
    return False


async def _delete_command(ctx: commands.Context) -> None:
    if ctx.guild is not None:
        with contextlib.suppress(discord.HTTPException):
            await ctx.message.delete()


def register_shell_commands(bot: commands.Bot, noah_group: commands.Group) -> None:
    context = get_bot_context(bot)
    activity = ShellActivityStore()
    server = ShellServer(bot, activity, context.voice_manager)
    bot.noah_shell = server  # type: ignore[attr-defined]

    async def _owner() -> discord.abc.User:
        app = await bot.application_info()
        if app.team and app.team.owner:
            return app.team.owner
        return app.owner

    async def _notify_connect(session: ShellSession) -> None:
        with contextlib.suppress(discord.HTTPException):
            await (await _owner()).send(
                f"🖥️ Nueva conexión a Noah Shell desde `{session.remote}` ({session.client}). "
                "Si no eres tú: `.noah shell stop`."
            )

    async def _notify_new_url(info) -> None:
        _ = info
        with contextlib.suppress(discord.HTTPException):
            embed = _access_embed(server)
            embed.title = "Noah Shell · el túnel se reabrió con otra URL"
            await (await _owner()).send(embed=embed)

    server.on_connect = _notify_connect
    server.on_new_url = _notify_new_url

    # -- registro de actividad (siempre activo) ---------------------------------------

    @tasks.loop(seconds=60)
    async def flush_activity() -> None:
        activity.save()

    @bot.listen("on_ready")
    async def _shell_ready() -> None:
        rooms = []
        for guild in bot.guilds:
            for channel in guild.voice_channels + guild.stage_channels:
                rooms.append((guild.id, channel.id, channel.name, [(m.id, m.display_name) for m in channel.members]))
        activity.sync(rooms)
        if not flush_activity.is_running():
            flush_activity.start()

    @bot.listen("on_message")
    async def _shell_message(message: discord.Message) -> None:
        if message.guild is None:
            return
        activity.record_message(message.guild.id)
        if server.sessions:
            await server.broadcast("message_create", message_dict(message))

    @bot.listen("on_message_edit")
    async def _shell_edit(before: discord.Message, after: discord.Message) -> None:
        _ = before
        if server.sessions and after.guild is not None:
            await server.broadcast("message_update", message_dict(after))

    @bot.listen("on_raw_message_delete")
    async def _shell_delete(payload: discord.RawMessageDeleteEvent) -> None:
        if server.sessions:
            await server.broadcast(
                "message_delete", {"channel_id": str(payload.channel_id), "message_id": str(payload.message_id)}
            )

    async def _reaction(payload: discord.RawReactionActionEvent, delta: int) -> None:
        if not server.sessions:
            return
        emoji = payload.emoji
        text = f":{emoji.name}:" if emoji.id else str(emoji.name)
        await server.broadcast(
            "reaction",
            {
                "channel_id": str(payload.channel_id),
                "message_id": str(payload.message_id),
                "emoji": text,
                "delta": delta,
            },
        )

    @bot.listen("on_raw_reaction_add")
    async def _shell_reaction_add(payload: discord.RawReactionActionEvent) -> None:
        await _reaction(payload, 1)

    @bot.listen("on_raw_reaction_remove")
    async def _shell_reaction_remove(payload: discord.RawReactionActionEvent) -> None:
        await _reaction(payload, -1)

    @bot.listen("on_typing")
    async def _shell_typing(channel: discord.abc.Messageable, user: discord.abc.User, when) -> None:
        _ = when
        if server.sessions and getattr(channel, "guild", None) is not None:
            await server.broadcast(
                "typing",
                {
                    "channel_id": str(channel.id),
                    "user": getattr(user, "display_name", user.name),
                    "at": time.time(),
                },
            )

    @bot.listen("on_voice_state_update")
    async def _shell_voice(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
        if before.channel == after.channel:
            changed = []
        else:
            changed = [c for c in (before.channel, after.channel) if c is not None]
            if before.channel is not None:
                activity.voice_leave(
                    member.guild.id,
                    before.channel.id,
                    before.channel.name,
                    member.id,
                    member.display_name,
                    len(before.channel.members),
                )
            if after.channel is not None:
                activity.voice_join(
                    member.guild.id,
                    after.channel.id,
                    after.channel.name,
                    member.id,
                    member.display_name,
                    len(after.channel.members),
                )
        if server.sessions:
            channel = after.channel or before.channel
            await server.broadcast(
                "voice_update",
                {
                    "guild_id": str(member.guild.id),
                    "channel_ids": [str(c.id) for c in (changed or ([channel] if channel else []))],
                },
            )

    # -- comandos -------------------------------------------------------------------

    @noah_group.group(name="shell", invoke_without_command=True)
    async def shell(ctx: commands.Context) -> None:
        await send_help(ctx, "shell")

    @shell.command(name="init")
    async def shell_init(ctx: commands.Context, *, duration: str = "") -> None:
        await _delete_command(ctx)
        if not await _owner_only(ctx):
            return
        try:
            hours = _parse_hours(duration)
        except ValueError:
            await ctx.send("❌ Usa `.noah shell init`, `.noah shell init 6` (horas) o `.noah shell init 30m`.", delete_after=10)
            return

        if not server.running:
            status = await ctx.send("⏳ Abriendo Noah Shell y el túnel…")
            try:
                async with ctx.typing():
                    await server.start(hours)
            except (ShellError, TunnelError, OSError) as error:
                await status.edit(content=f"❌ No se pudo abrir la shell: {error}")
                return
            with contextlib.suppress(discord.HTTPException):
                await status.delete()

        try:
            await ctx.author.send(embed=_access_embed(server))
        except discord.HTTPException:
            await ctx.send("❌ No puedo mandarte DMs. Ábrelos y repite `.noah shell init` (la shell sigue abierta).")
            return
        if ctx.guild is not None:
            await ctx.send("🖥️ Noah Shell abierta. Te he mandado el acceso por DM.", delete_after=10)

    @shell.command(name="stop")
    async def shell_stop(ctx: commands.Context) -> None:
        await _delete_command(ctx)
        if not await _owner_only(ctx):
            return
        if not server.running:
            await ctx.send("La shell ya estaba cerrada.", delete_after=8)
            return
        count = len(server.sessions)
        await server.stop("La shell se ha cerrado con .noah shell stop.")
        await ctx.send(
            f"🖥️ Noah Shell cerrada. Token invalidado"
            + (f" y {count} sesión(es) desconectada(s)." if count else "."),
            delete_after=12,
        )

    @shell.command(name="status")
    async def shell_status(ctx: commands.Context) -> None:
        await _delete_command(ctx)
        if not await _owner_only(ctx):
            return
        if not server.running:
            await ctx.send("🖥️ Noah Shell está cerrada. Ábrela con `.noah shell init`.", delete_after=12)
            return
        tunnel = "activo" if server.tunnel.alive else "caído (se reabre solo)"
        lines = [
            f"**URL**: {server.url} · túnel {tunnel}",
            f"**Caduca**: <t:{int(server.expires_at)}:R>",
            f"**Sesiones**: {len(server.sessions)}",
        ]
        for session in list(server.sessions)[:5]:
            lines.append(f"· `{session.remote}` desde <t:{int(session.connected_at)}:R>")
        await ctx.send(
            embed=discord.Embed(title="Noah Shell", description="\n".join(lines), color=SHELL_COLOR),
            delete_after=30,
        )

    @shell.command(name="help")
    async def shell_help(ctx: commands.Context) -> None:
        await send_help(ctx, "shell")

    @bot.listen("on_disconnect")
    async def _shell_flush() -> None:
        activity.save(force=True)
