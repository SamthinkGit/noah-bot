"""`.noah rrpp quote` y el emoji de sus citas. Archivado.

El aviso a los RRPP cuando alguien reacciona a una cita sigue activo en
`src/noah_bot/commands/rrpp.py`: las citas que ya existen siguen avisando. Esto solo
creaba citas nuevas y elegía su emoji.

Para reactivarlo: llama a `register_rrpp_quote_command(rrpp_group)` desde
`register_rrpp_commands` y, si quieres volver a elegir el emoji, añade al panel un
botón "Emoji" que abra `RrppEmojiModal(panel)` (y el campo "Emoji" en su embed).
"""

from contextlib import suppress
from typing import Any

import discord
from discord.ext import commands

from noah_bot.commands.rrpp import is_rrpp_admin
from noah_bot.modules.bot_context import get_bot_context
from noah_bot.modules.discord_formatter import build_quote_embed


class RrppEmojiModal(discord.ui.Modal, title="Emoji de la reacción RRPP"):
    def __init__(self, panel: Any) -> None:
        super().__init__()
        self.panel = panel
        self.emoji_input = discord.ui.TextInput(
            label="Emoji (Unicode o emoji del servidor)",
            placeholder="📩  ·  :nombre_emoji:  ·  <:nombre:id>",
            default=panel.store.get_emoji(panel.guild.id),
            max_length=100,
        )
        self.add_item(self.emoji_input)

    def _resolve(self, raw: str) -> str:
        raw = raw.strip()
        name = raw.strip(":")
        custom = discord.utils.get(self.panel.guild.emojis, name=name)
        if custom is not None:
            return str(custom)
        return raw

    async def on_submit(self, interaction: discord.Interaction) -> None:
        emoji = self._resolve(self.emoji_input.value)
        message = self.panel.message or interaction.message
        try:
            if message is None:
                raise discord.HTTPException
            await message.add_reaction(emoji)
            with suppress(discord.HTTPException):
                await message.remove_reaction(emoji, self.panel.guild.me)
        except (discord.HTTPException, TypeError):
            await interaction.response.send_message(
                f"❌ No puedo usar `{emoji}` como reacción. Usa un emoji Unicode o uno de este servidor.",
                ephemeral=True,
            )
            return

        self.panel.store.set_emoji(self.panel.guild.id, emoji)
        await self.panel.refresh(interaction)


def register_rrpp_quote_command(rrpp: commands.Group) -> None:
    @rrpp.command()
    async def quote(
        ctx: commands.Context, user: discord.Member | discord.User | None = None
    ) -> None:
        if ctx.guild is None:
            await ctx.send("❌ Este comando solo funciona dentro de un servidor.")
            return
        if not is_rrpp_admin(ctx.author):
            await ctx.send("❌ Solo los administradores pueden usar este comando.")
            return

        store = get_bot_context(ctx.bot).rrpp
        role_id = store.get_role_id(ctx.guild.id)
        channel_id = store.get_channel_id(ctx.guild.id)
        if (
            role_id is None
            or ctx.guild.get_role(role_id) is None
            or channel_id is None
            or ctx.guild.get_channel(channel_id) is None
        ):
            await ctx.send("❌ Primero configura el rol y el canal RRPP con `.noah rrpp config`.")
            return

        if user is None:
            await ctx.send("❌ Usa `.noah rrpp quote <user>` respondiendo a un mensaje.")
            return

        if not ctx.message.reference:
            await ctx.send("❌ Tienes que responder a un mensaje para citarlo.")
            return

        try:
            replied_msg = await ctx.channel.fetch_message(ctx.message.reference.message_id)
        except discord.NotFound:
            await ctx.send("❌ No encuentro el mensaje original.")
            return

        if not replied_msg.content.strip():
            await ctx.send("❌ El mensaje no tiene texto que citar.")
            return

        emoji = store.get_emoji(ctx.guild.id)
        sent_message = await ctx.send(embed=build_quote_embed(user, replied_msg))

        try:
            await sent_message.add_reaction(emoji)
        except discord.HTTPException:
            with suppress(discord.HTTPException):
                await sent_message.delete()
            await ctx.send(
                f"❌ No puedo reaccionar con {emoji}. Cambia el emoji en `.noah rrpp config`."
            )
            return

        store.add_message(ctx.guild.id, ctx.channel.id, sent_message.id, user.id, emoji)

        with suppress(discord.Forbidden, discord.NotFound, discord.HTTPException):
            await ctx.message.delete()
        with suppress(discord.Forbidden, discord.NotFound, discord.HTTPException):
            await replied_msg.delete()

    @quote.error
    async def _rrpp_quote_error(ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, (commands.MemberNotFound, commands.UserNotFound)):
            await ctx.send(f"❌ {error}")
