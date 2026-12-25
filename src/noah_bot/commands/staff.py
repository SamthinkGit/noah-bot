"""`.noah staff`: quién es staff y qué comandos puede usar cada nivel.

Solo lo abren el dueño del servidor y el de Noah: si pudiera un admin, se devolvería
a sí mismo lo que se le hubiera quitado.
"""

import logging
from typing import Any

import discord
from discord.ext import commands

from noah_bot.modules import staff as st
from noah_bot.modules.help_ui import (
    NOAH_COLOR,
    HelpEntry,
    HelpModule,
    HelpSection,
    register_help,
    send_help,
)

log = logging.getLogger(__name__)

PANEL_TIMEOUT = 900
MAX_STAFF = 25  # límite de un menú de Discord
NO_MENTIONS = discord.AllowedMentions.none()

HELP = register_help(
    HelpModule(
        key="staff",
        emoji="🔑",
        name="Staff y permisos",
        summary="Quién es staff y qué comandos pueden usar los admins y el staff",
        description="Elige quién cuenta como staff y qué comandos restringidos puede usar cada nivel.",
        staff=True,
        sections=(
            HelpSection(
                "Panel",
                (HelpEntry(".noah staff", "Abre el panel (solo el dueño del servidor o el de Noah)."),),
                text=(
                    "Los **admins** empiezan con todo activado y el **staff** sin nada. "
                    "En cada módulo marcas lo que puede usar cada uno; se guarda al momento."
                ),
            ),
        ),
        note="Los dueños siempre pueden usarlo todo",
    )
)


async def load_owners(bot: commands.Bot) -> None:
    """Guarda quién es dueño de Noah (`is_owner` lo consulta a Discord la primera vez)."""
    if bot.user is None:
        return
    await bot.is_owner(bot.user)
    owners = set(bot.owner_ids or ())
    if bot.owner_id is not None:
        owners.add(bot.owner_id)
    st.set_bot_owners(owners)


def _row(*items: discord.ui.Item[Any]) -> discord.ui.ActionRow:
    row = discord.ui.ActionRow()
    for item in items:
        row.add_item(item)
    return row


class StaffPanel(discord.ui.LayoutView):
    def __init__(self, guild: discord.Guild, author_id: int) -> None:
        super().__init__(timeout=PANEL_TIMEOUT)
        self.guild = guild
        self.author_id = author_id
        self.module: str | None = None
        self.notice = ""
        self.message: discord.Message | None = None
        self.render()

    # -- Pintado --

    def render(self) -> None:
        self.clear_items()
        box = discord.ui.Container(accent_color=NOAH_COLOR)
        if self.module is None:
            self._render_home(box)
        else:
            self._render_module(box, self.module)
        if self.notice:
            box.add_item(discord.ui.Separator())
            box.add_item(discord.ui.TextDisplay(self.notice))
        self.add_item(box)

    def _render_home(self, box: discord.ui.Container) -> None:
        store = st.get_store()
        # Quien se ha ido o los roles borrados no se enseñan (y se limpian al guardar).
        users = [uid for uid in store.users(self.guild.id) if self.guild.get_member(uid) is not None]
        roles = [rid for rid in store.roles(self.guild.id) if self.guild.get_role(rid) is not None]
        names = [f"<@&{rid}>" for rid in roles] + [f"<@{uid}>" for uid in users]
        box.add_item(
            discord.ui.TextDisplay(
                "## 🔑 Staff y permisos\n"
                f"**Staff:** {' '.join(names) or 'nadie todavía'}\n"
                "-# Elige personas y roles. Se guarda al momento."
            )
        )
        select = discord.ui.MentionableSelect(
            placeholder="Personas y roles que son staff",
            min_values=0,
            max_values=MAX_STAFF,
            default_values=[
                *(discord.SelectDefaultValue(id=rid, type=discord.SelectDefaultValueType.role) for rid in roles),
                *(discord.SelectDefaultValue(id=uid, type=discord.SelectDefaultValueType.user) for uid in users),
            ],
        )

        async def on_staff(interaction: discord.Interaction) -> None:
            await self._save_staff(interaction, select.values)

        select.callback = on_staff
        box.add_item(_row(select))
        box.add_item(discord.ui.Separator())

        lines = []
        for module, (emoji, name) in st.MODULES.items():
            permissions = st.module_permissions(module)
            counts = [
                sum(store.allowed(self.guild.id, tier, permission.key) for permission in permissions)
                for tier in (st.ADMIN, st.STAFF)
            ]
            total = len(permissions)
            lines.append(f"{emoji} **{name}** · admins {counts[0]}/{total} · staff {counts[1]}/{total}")
        box.add_item(discord.ui.TextDisplay("**Comandos activados**\n" + "\n".join(lines)))
        box.add_item(self._module_select())

    def _render_module(self, box: discord.ui.Container, module: str) -> None:
        store = st.get_store()
        emoji, name = st.MODULES[module]
        permissions = st.module_permissions(module)

        def mark(tier: str, key: str) -> str:
            return "✅" if store.allowed(self.guild.id, tier, key) else "❌"

        lines = [
            f"**{permission.label}** · admins {mark(st.ADMIN, permission.key)} · staff {mark(st.STAFF, permission.key)}\n"
            f"-# {permission.text}"
            for permission in permissions
        ]
        box.add_item(discord.ui.TextDisplay(f"## {emoji} {name}\n" + "\n".join(lines)))
        box.add_item(discord.ui.Separator())
        for tier, title in ((st.ADMIN, "Los admins pueden usar"), (st.STAFF, "El staff puede usar")):
            box.add_item(discord.ui.TextDisplay(f"**{title}**"))
            box.add_item(self._permission_select(tier, module, permissions))
        notes = []
        if any(permission.context_menu for permission in permissions):
            notes.append(
                "Las opciones de clic derecho → Aplicaciones, Discord solo se las enseña a los admins. Para que el staff "
                "las vea: Ajustes del servidor → Integraciones → Noah, y añade el rol en cada una."
            )
        if module == "council":
            notes.append("El staff que no sea admin solo ve el canal del consejo si tiene el rol del consejo.")
        if module == "ai":
            notes.append("El modo admin deja leer canales privados y los chats de otras personas con Noah.")
        if notes:
            box.add_item(discord.ui.TextDisplay("\n".join(f"-# {note}" for note in notes)))
        box.add_item(discord.ui.Separator())
        box.add_item(self._module_select())
        back = discord.ui.Button(label="Volver", emoji="◀️", style=discord.ButtonStyle.secondary)
        back.callback = self._on_back
        box.add_item(_row(back))

    def _module_select(self) -> discord.ui.ActionRow:
        select = discord.ui.Select(
            placeholder="Elige un módulo para ajustar sus comandos",
            options=[
                discord.SelectOption(label=name, value=module, emoji=emoji, default=module == self.module)
                for module, (emoji, name) in st.MODULES.items()
            ],
        )

        async def on_module(interaction: discord.Interaction) -> None:
            self.module = select.values[0]
            await self.refresh(interaction)

        select.callback = on_module
        return _row(select)

    def _permission_select(self, tier: str, module: str, permissions: list[st.Permission]) -> discord.ui.ActionRow:
        store = st.get_store()
        select = discord.ui.Select(
            placeholder="Nada",
            min_values=0,
            max_values=len(permissions),
            options=[
                discord.SelectOption(
                    label=permission.label,
                    value=permission.key,
                    description=permission.text[:100],
                    default=store.allowed(self.guild.id, tier, permission.key),
                )
                for permission in permissions
            ],
        )

        async def on_change(interaction: discord.Interaction) -> None:
            store.set_module(self.guild.id, tier, module, select.values)
            log.info("Permisos en %s: %s deja a %s en %s con %s", self.guild.id, interaction.user.id, tier, module, select.values)
            await self.refresh(interaction, "✅ Guardado.")

        select.callback = on_change
        return _row(select)

    # -- Acciones --

    async def _save_staff(
        self, interaction: discord.Interaction, values: list[discord.Member | discord.User | discord.Role]
    ) -> None:
        roles = [value for value in values if isinstance(value, discord.Role)]
        people = [value for value in values if not isinstance(value, discord.Role)]
        st.get_store().set_members(
            self.guild.id,
            [person.id for person in people if not person.bot],
            [role.id for role in roles if not role.is_default()],
        )
        log.info("Staff en %s: %s lo deja en %s", self.guild.id, interaction.user.id, [value.id for value in values])
        notice = "✅ Staff guardado."
        if any(role.is_default() for role in roles):
            notice += "\n⚠️ @everyone no puede ser staff: no lo he guardado."
        if any(person.bot for person in people):
            notice += "\n⚠️ Los bots no pueden ser staff: no los he guardado."
        await self.refresh(interaction, notice)

    async def _on_back(self, interaction: discord.Interaction) -> None:
        self.module = None
        await self.refresh(interaction)

    async def refresh(self, interaction: discord.Interaction, notice: str = "") -> None:
        self.notice = notice
        self.render()
        await interaction.response.edit_message(view=self, allowed_mentions=NO_MENTIONS)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.author_id and st.is_owner(interaction.user):
            return True
        await interaction.response.send_message("❌ Este panel solo lo puede usar quien lo abrió.", ephemeral=True)
        return False

    async def on_timeout(self) -> None:
        if self.message is None:
            return
        view = discord.ui.LayoutView()
        box = discord.ui.Container(accent_color=NOAH_COLOR)
        box.add_item(discord.ui.TextDisplay("-# Panel de staff cerrado. Ábrelo con `.noah staff`."))
        view.add_item(box)
        try:
            await self.message.edit(view=view)
        except discord.HTTPException:
            pass


def register_staff_commands(bot: commands.Bot, noah_group: commands.Group) -> None:
    @bot.listen("on_ready")
    async def _staff_ready() -> None:
        await load_owners(bot)

    @noah_group.group(name="staff", invoke_without_command=True)
    async def staff(ctx: commands.Context) -> None:
        if ctx.guild is None:
            await ctx.send("❌ Este comando solo funciona dentro de un servidor.")
            return
        if not st.is_owner(ctx.author):
            await ctx.send("❌ Solo el dueño del servidor o el de Noah puede ajustar el staff y los permisos.")
            return
        view = StaffPanel(ctx.guild, ctx.author.id)
        view.message = await ctx.send(view=view, allowed_mentions=NO_MENTIONS)

    @staff.command(name="help")
    async def staff_help(ctx: commands.Context) -> None:
        await send_help(ctx, "staff")
