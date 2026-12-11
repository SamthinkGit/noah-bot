from contextlib import suppress
from typing import Any

import discord
from discord.ext import commands

from noah_bot.commands.presentations import build_presentation_embed, find_presentation
from noah_bot.modules.bot_context import get_bot_context
from noah_bot.modules.rrpp import RrppStore
from noah_bot.modules.help_ui import HelpEntry, HelpModule, HelpSection, register_help, send_help


SELECT_LIMIT = 25
FIELD_LIMIT = 1024
RRPP_COLOR = discord.Color.from_rgb(235, 69, 158)


def is_rrpp_admin(member: discord.abc.User) -> bool:
    return (
        isinstance(member, discord.Member)
        and member.guild_permissions.administrator
    )


def _emoji_matches(stored: str, emoji: discord.PartialEmoji) -> bool:
    expected = discord.PartialEmoji.from_str(stored)
    if expected.id is not None or emoji.id is not None:
        return expected.id == emoji.id
    return (expected.name or "").replace("️", "") == (emoji.name or "").replace(
        "️", ""
    )


def _jump_url(guild_id: int, channel_id: Any, message_id: int) -> str:
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


def clip_lines(lines: list[str], empty: str) -> str:
    if not lines:
        return empty

    kept: list[str] = []
    length = 0
    for index, line in enumerate(lines):
        more_line = f"… y {len(lines) - index} más"
        if length + len(line) + 1 + len(more_line) > FIELD_LIMIT:
            kept.append(more_line)
            break
        kept.append(line)
        length += len(line) + 1
    return "\n".join(kept)


def _role_problem(guild: discord.Guild, role: discord.Role) -> str | None:
    """Devuelve por qué Noah no puede gestionar el rol, o None si puede."""
    me = guild.me
    if role.managed or role.is_default():
        return f"El rol {role.mention} lo gestiona Discord o una integración."
    if not (me.guild_permissions.administrator or me.guild_permissions.manage_roles):
        return "Me falta el permiso **Gestionar roles**."
    if role >= me.top_role:
        return f"El rol {role.mention} está por encima de mi rol más alto."
    return None


HELP = register_help(
    HelpModule(
        key="rrpp",
        emoji="🤝",
        name="RRPP",
        summary="Fichas y avisos para los RRPP",
        description=(
            "Los RRPP pueden inspeccionar a cualquier miembro y reciben un aviso cuando "
            "alguien reacciona a una cita RRPP."
        ),
        sections=(
            HelpSection(
                "Fichas",
                (
                    HelpEntry(
                        ".noah rrpp inspect [@user]",
                        "Cuenta, verificación, presentación, primeros mensajes y voz. 👤 Buscar elige a quién.",
                    ),
                ),
            ),
            HelpSection(
                "Admin",
                (
                    HelpEntry(".noah rrpp config", "Rol RRPP, miembros, canal de avisos y citas activas."),
                ),
                staff=True,
            ),
        ),
    )
)


def _build_panel_embed(guild: discord.Guild, store: RrppStore) -> discord.Embed:
    role_id = store.get_role_id(guild.id)
    role = guild.get_role(role_id) if role_id is not None else None
    channel_id = store.get_channel_id(guild.id)
    channel = guild.get_channel(channel_id) if channel_id is not None else None

    embed = discord.Embed(
        title="Panel RRPP",
        description=(
            "Elige el rol RRPP, quién es RRPP y el canal donde llegan los avisos. "
            "El selector de miembros da o quita el rol (marca la lista completa)."
        ),
        color=RRPP_COLOR,
    )
    embed.add_field(
        name="Rol",
        value=role.mention if role is not None else "Sin configurar",
        inline=True,
    )
    embed.add_field(
        name="Canal de avisos",
        value=channel.mention if channel is not None else "Sin configurar",
        inline=True,
    )

    if role is not None:
        members = sorted(role.members, key=lambda member: member.display_name.casefold())
        embed.add_field(
            name=f"RRPPs ({len(members)})",
            value=clip_lines([member.mention for member in members], "Nadie."),
            inline=False,
        )
        problem = _role_problem(guild, role)
        if problem is not None:
            embed.add_field(name="⚠️ No puedo asignar el rol", value=problem, inline=False)

    message_lines: list[str] = []
    for message_id, payload in store.list_messages(guild.id):
        notified = payload.get("notified_users")
        count = len(notified) if isinstance(notified, list) else 0
        created_at = int(payload.get("created_at", 0))
        message_lines.append(
            f"[Cita de <@{payload.get('quoted_user_id')}>]"
            f"({_jump_url(guild.id, payload.get('channel_id'), message_id)}) · "
            f"<t:{created_at}:d> · {payload.get('emoji')} `{count}` avisos"
        )
    embed.add_field(
        name=f"Citas activas ({len(message_lines)})",
        value=clip_lines(message_lines, "Ninguna."),
        inline=False,
    )
    embed.set_footer(text="Reaccionar a una cita activa avisa a los RRPP en el canal de avisos.")
    return embed


async def _build_notice(
    bot: commands.Bot,
    guild: discord.Guild,
    member: discord.Member,
    role: discord.Role,
    record: dict[str, Any],
) -> tuple[str, list[discord.Embed]]:
    content = (
        f"{role.mention} {member.mention} ha reaccionado al mensaje RRPP "
        f"de <@{record.get('quoted_user_id')}>. ¡Podéis contactar con esta persona!"
    )

    embed = discord.Embed(
        color=member.color if member.color.value else RRPP_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Usuario", value=f"{member.mention}\n`{member.id}`", inline=False)

    if member.joined_at is not None:
        joined = int(member.joined_at.timestamp())
        embed.add_field(
            name="Entró al servidor",
            value=f"<t:{joined}:F>\n<t:{joined}:R>",
            inline=True,
        )
    created = int(member.created_at.timestamp())
    embed.add_field(
        name="Cuenta creada",
        value=f"<t:{created}:F>\n<t:{created}:R>",
        inline=True,
    )

    presentations = get_bot_context(bot).presentations
    presentation: discord.Message | None = None
    if presentations.get_channel_id(guild.id) is None:
        status = "Presentaciones sin configurar"
    elif not presentations.has_completed(guild.id, member.id):
        status = "❌ Sin presentar"
    else:
        presentation = await find_presentation(presentations, guild, member.id)
        status = (
            "✅ Presentado (abajo)"
            if presentation is not None
            else "✅ Presentado, pero no encuentro su mensaje"
        )
    embed.add_field(name="Presentación", value=status, inline=False)

    embeds = [embed]
    if presentation is not None:
        embeds.append(build_presentation_embed(member, presentation))
    return content, embeds


class RrppPanelView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        guild: discord.Guild,
        author_id: int,
    ) -> None:
        super().__init__(timeout=300)
        self.bot = bot
        self.guild = guild
        self.author_id = author_id
        self.store = get_bot_context(bot).rrpp
        self.message: discord.Message | None = None

        role_id = self.store.get_role_id(guild.id)
        self.role = guild.get_role(role_id) if role_id is not None else None
        self.shown_member_ids: set[int] = set()
        self._add_items()

    def _add_button(self, label: str, callback: Any) -> None:
        button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, row=4)
        button.callback = callback
        self.add_item(button)

    def _add_channel_select(
        self, channel_id: int | None, placeholder: str, row: int, callback: Any
    ) -> None:
        channel = self.guild.get_channel(channel_id) if channel_id is not None else None
        select = discord.ui.ChannelSelect(
            placeholder=placeholder,
            channel_types=[discord.ChannelType.text],
            min_values=1,
            max_values=1,
            default_values=[channel] if channel is not None else [],
            row=row,
        )

        async def _on_select(interaction: discord.Interaction) -> None:
            await callback(interaction, select.values[0].id)

        select.callback = _on_select
        self.add_item(select)

    def _add_items(self) -> None:
        guild = self.guild
        self.role_select = discord.ui.RoleSelect(
            placeholder="Rol RRPP",
            min_values=1,
            max_values=1,
            default_values=[self.role] if self.role is not None else [],
            row=0,
        )
        self.role_select.callback = self._on_role
        self.add_item(self.role_select)

        # Solo se pueden quitar los que aparecen marcados por defecto en el selector.
        if self.role is not None:
            shown = sorted(
                self.role.members, key=lambda member: member.display_name.casefold()
            )[:SELECT_LIMIT]
            self.shown_member_ids = {member.id for member in shown}
            self.member_select = discord.ui.UserSelect(
                placeholder="Miembros RRPP (marca la lista completa)",
                min_values=0,
                max_values=SELECT_LIMIT,
                default_values=shown,
                row=1,
            )
            self.member_select.callback = self._on_members
            self.add_item(self.member_select)

        self._add_channel_select(
            self.store.get_channel_id(guild.id), "Canal oculto de avisos", 2, self._on_channel
        )

        messages = self.store.list_messages(guild.id)[:SELECT_LIMIT]
        if messages:
            options: list[discord.SelectOption] = []
            for message_id, payload in messages:
                quoted = guild.get_member(int(payload.get("quoted_user_id", 0)))
                quoted_name = quoted.display_name if quoted is not None else "usuario"
                channel_obj = guild.get_channel(int(payload.get("channel_id", 0)))
                channel_name = f"#{channel_obj.name}" if channel_obj is not None else "canal"
                notified = payload.get("notified_users")
                count = len(notified) if isinstance(notified, list) else 0
                options.append(
                    discord.SelectOption(
                        label=f"Cita de {quoted_name}"[:100],
                        description=f"{channel_name} · {count} avisos"[:100],
                        value=str(message_id),
                    )
                )
            self.message_select = discord.ui.Select(
                placeholder="Desactivar una cita RRPP",
                min_values=1,
                max_values=1,
                options=options,
                row=3,
            )
            self.message_select.callback = self._on_message_disable
            self.add_item(self.message_select)

        self._add_button("Cerrar", self._close)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Solo quien ha abierto el panel puede usarlo.",
                ephemeral=True,
            )
            return False
        return True

    async def refresh(self, interaction: discord.Interaction) -> None:
        view = RrppPanelView(self.bot, self.guild, self.author_id)
        view.message = self.message
        self.stop()
        embed = _build_panel_embed(self.guild, self.store)
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=view)
        else:
            await interaction.response.edit_message(embed=embed, view=view)

    async def _on_role(self, interaction: discord.Interaction) -> None:
        role = self.role_select.values[0]
        if role.is_default():
            await interaction.response.send_message(
                "❌ No puedes usar @everyone como rol RRPP.", ephemeral=True
            )
            return
        self.store.set_role(self.guild.id, role.id)
        await self.refresh(interaction)

    async def _on_channel(self, interaction: discord.Interaction, channel_id: int) -> None:
        self.store.set_channel(self.guild.id, channel_id)
        await self.refresh(interaction)

    async def _on_members(self, interaction: discord.Interaction) -> None:
        role = self.role
        if role is None:
            await self.refresh(interaction)
            return

        problem = _role_problem(self.guild, role)
        if problem is not None:
            await interaction.response.send_message(f"❌ {problem}", ephemeral=True)
            return

        await interaction.response.defer()
        selected_ids = {user.id for user in self.member_select.values}
        current_ids = {member.id for member in role.members}
        to_add = selected_ids - current_ids
        to_remove = self.shown_member_ids - selected_ids

        failed: list[str] = []
        reason = f"Panel RRPP ({interaction.user})"
        for user_id in to_add:
            member = self.guild.get_member(user_id)
            if member is None or member.bot:
                failed.append(f"<@{user_id}>")
                continue
            try:
                await member.add_roles(role, reason=reason)
            except discord.HTTPException:
                failed.append(member.mention)

        for user_id in to_remove:
            member = self.guild.get_member(user_id)
            if member is None:
                continue
            try:
                await member.remove_roles(role, reason=reason)
            except discord.HTTPException:
                failed.append(member.mention)

        await self.refresh(interaction)
        if failed:
            await interaction.followup.send(
                f"⚠️ No he podido cambiar el rol de: {', '.join(failed)}",
                ephemeral=True,
            )

    async def _on_message_disable(self, interaction: discord.Interaction) -> None:
        message_id = int(self.message_select.values[0])
        record = self.store.get_message(self.guild.id, message_id)
        self.store.remove_message(self.guild.id, message_id)

        if record is not None:
            channel = self.guild.get_channel(int(record.get("channel_id", 0)))
            if isinstance(channel, discord.TextChannel):
                with suppress(discord.HTTPException):
                    message = await channel.fetch_message(message_id)
                    await message.remove_reaction(record.get("emoji"), self.guild.me)

        await self.refresh(interaction)

    async def _close(self, interaction: discord.Interaction) -> None:
        self.stop()
        await interaction.response.edit_message(view=None)

    async def on_timeout(self) -> None:
        if self.message is not None:
            with suppress(discord.HTTPException):
                await self.message.edit(view=None)


def register_rrpp_commands(bot: commands.Bot, noah_group: commands.Group) -> commands.Group:
    @bot.listen("on_raw_reaction_add")
    async def _handle_rrpp_reaction(payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None or bot.user is None or payload.user_id == bot.user.id:
            return

        store = get_bot_context(bot).rrpp
        record = store.get_message(payload.guild_id, payload.message_id)
        if record is None or not _emoji_matches(str(record.get("emoji")), payload.emoji):
            return

        guild = bot.get_guild(payload.guild_id)
        if guild is None:
            return

        role_id = store.get_role_id(guild.id)
        channel_id = store.get_channel_id(guild.id)
        role = guild.get_role(role_id) if role_id is not None else None
        channel = guild.get_channel(channel_id) if channel_id is not None else None
        if role is None or not isinstance(channel, discord.TextChannel):
            return

        member = payload.member or guild.get_member(payload.user_id)
        if member is None:
            return

        if not store.mark_notified(guild.id, payload.message_id, member.id):
            return

        content, embeds = await _build_notice(bot, guild, member, role, record)
        try:
            await channel.send(
                content,
                embeds=embeds,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=False, roles=[role]
                ),
            )
        except discord.HTTPException:
            store.unmark_notified(guild.id, payload.message_id, member.id)

    @bot.listen("on_raw_message_delete")
    async def _forget_rrpp_message(payload: discord.RawMessageDeleteEvent) -> None:
        if payload.guild_id is not None:
            get_bot_context(bot).rrpp.remove_message(payload.guild_id, payload.message_id)

    async def _check_admin(ctx: commands.Context) -> bool:
        if ctx.guild is None:
            await ctx.send("❌ Este comando solo funciona dentro de un servidor.")
            return False

        if not is_rrpp_admin(ctx.author):
            await ctx.send("❌ Solo los administradores pueden usar este comando.")
            return False

        return True

    @noah_group.group(invoke_without_command=True)
    async def rrpp(ctx: commands.Context) -> None:
        await send_help(ctx, "rrpp")

    @rrpp.command()
    async def help(ctx: commands.Context) -> None:
        await send_help(ctx, "rrpp")

    @rrpp.command()
    async def config(ctx: commands.Context) -> None:
        if not await _check_admin(ctx):
            return

        view = RrppPanelView(ctx.bot, ctx.guild, ctx.author.id)
        store = get_bot_context(ctx.bot).rrpp
        view.message = await ctx.send(embed=_build_panel_embed(ctx.guild, store), view=view)

    return rrpp
