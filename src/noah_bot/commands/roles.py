"""Gestión rápida de los miembros de un rol.

- `.noah roles [@rol]`: panel para elegir un rol, ver quién lo tiene, añadir o quitar
  personas (o a todos los de otro rol) y vaciarlo.
- Clic derecho en un mensaje → Aplicaciones → **Reacciones a rol**: añade o quita un rol
  a todos los que hayan reaccionado a ese mensaje.

Hace falta el permiso `roles` de `.noah staff`, o que ahí le hayan dado a uno de tus roles unos roles
concretos (entonces solo se ven y se tocan esos). Como en Discord, nadie puede tocar roles que estén a
la altura o por encima del suyo.
"""

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import discord
from discord.ext import commands

from noah_bot.modules.app_menus import add_menu
from noah_bot.modules.help_ui import (
    HelpEntry,
    HelpModule,
    HelpSection,
    register_help,
    send_help,
)
from noah_bot.modules.staff import DENIED, can, delegated_roles

MENU_NAME = "Reacciones a rol"
PANEL_COLOR = discord.Color.from_rgb(180, 108, 255)
PANEL_TIMEOUT = 600
MEMBERS_PER_PAGE = 30
PROGRESS_SECONDS = 4
MAX_OPTIONS = 25  # límite de un menú de Discord
NO_MENTIONS = discord.AllowedMentions.none()

HELP = register_help(
    HelpModule(
        key="roles",
        emoji="🏷️",
        name="Roles",
        summary="Añadir y quitar miembros de un rol, también por reacciones",
        description="Cambia quién tiene un rol sin ir persona por persona.",
        staff=True,
        sections=(
            HelpSection(
                "Panel",
                (HelpEntry(".noah roles [@rol]", "Abre el panel; con un rol, directamente en ese."),),
                text=(
                    "Elige el rol y verás quién lo tiene. Después elige personas u otros roles "
                    "(cuentan todos sus miembros) y pulsa **Añadir** o **Quitar**. "
                    "**Vaciar rol** se lo quita a todos."
                ),
            ),
            HelpSection(
                "Clic derecho en un mensaje → Aplicaciones",
                text=(
                    f"**{MENU_NAME}**: añade o quita un rol a todos los que hayan reaccionado. "
                    "Si hay varios emojis puedes quedarte solo con algunos."
                ),
            ),
        ),
        note=(
            "El dueño decide en .noah staff quién puede usarlo y si es para todos los roles o solo para algunos. "
            "El rol debe estar por debajo del tuyo y del de Noah"
        ),
    )
)


# ---------------------------------------------------------------------------
# Utilidades


def _can_manage(user: discord.abc.User | None) -> bool:
    return isinstance(user, discord.Member) and (can(user, "roles.manage") or bool(delegated_roles(user)))


def _limited_roles(user: discord.Member) -> list[discord.Role] | None:
    """Los únicos roles que puede ajustar `user`; None si no está limitado a unos concretos."""
    return None if can(user, "roles.manage") else delegated_roles(user)


def role_problem(role: discord.Role, actor: discord.Member) -> str | None:
    """Por qué `actor` no puede cambiar los miembros de `role` con Noah (None si puede)."""
    guild = role.guild
    if role.is_default():
        return "@everyone lo tiene todo el mundo: no se puede cambiar."
    if role.managed:
        return "Ese rol lo gestiona una integración (bot, boosts…): no se puede cambiar a mano."
    limited = _limited_roles(actor)
    if limited is not None and role not in limited:
        return "Ese rol no está entre los que puedes ajustar."
    if not guild.me.guild_permissions.manage_roles:
        return "Noah no tiene el permiso *Gestionar roles*."
    if not role.is_assignable():
        return "Ese rol está por encima del de Noah: sube el rol de Noah en los ajustes del servidor."
    if actor.id != guild.owner_id and actor.top_role <= role:
        return "Ese rol está a la altura o por encima del tuyo."
    return None


async def _ensure_members(guild: discord.Guild) -> None:
    """Sin la lista completa de miembros, `role.members` se quedaría corto."""
    if not guild.chunked:
        await guild.chunk()


@dataclass(slots=True)
class ApplyResult:
    changed: int = 0
    unchanged: int = 0
    failed: list[str] = field(default_factory=list)

    def summary(self, role: discord.Role, add: bool) -> str:
        verb = "añadidas a" if add else "quitadas de"
        text = f"✅ {self.changed} persona(s) {verb} {role.mention}."
        if self.unchanged:
            text += f" {self.unchanged} ya {'lo tenían' if add else 'no lo tenían'}."
        if self.failed:
            shown = ", ".join(self.failed[:15])
            extra = f" y {len(self.failed) - 15} más" if len(self.failed) > 15 else ""
            text += f"\n⚠️ No he podido cambiar a: {shown}{extra}"
        return text


async def apply_role(
    role: discord.Role,
    members: Iterable[discord.Member],
    *,
    add: bool,
    reason: str,
    progress: Callable[[int, int], Awaitable[None]] | None = None,
) -> ApplyResult:
    result = ApplyResult()
    pending: list[discord.Member] = []
    for member in members:
        if (member.get_role(role.id) is not None) == add:
            result.unchanged += 1
        else:
            pending.append(member)

    last_update = time.monotonic()
    for index, member in enumerate(pending, start=1):
        try:
            if add:
                await member.add_roles(role, reason=reason)
            else:
                await member.remove_roles(role, reason=reason)
            result.changed += 1
        except discord.HTTPException:
            result.failed.append(member.mention)
        if progress is not None and time.monotonic() - last_update >= PROGRESS_SECONDS:
            await progress(index, len(pending))
            last_update = time.monotonic()
    return result


def _button(
    label: str,
    callback: Callable[[discord.Interaction], Awaitable[None]],
    *,
    emoji: str | None = None,
    style: discord.ButtonStyle = discord.ButtonStyle.secondary,
    disabled: bool = False,
) -> discord.ui.Button:
    button = discord.ui.Button(label=label, emoji=emoji, style=style, disabled=disabled)
    button.callback = callback
    return button


def _row(*items: discord.ui.Item[Any]) -> discord.ui.ActionRow:
    row = discord.ui.ActionRow()
    for item in items:
        row.add_item(item)
    return row


def _note_view(text: str) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView()
    box = discord.ui.Container(accent_color=PANEL_COLOR)
    box.add_item(discord.ui.TextDisplay(text))
    view.add_item(box)
    return view


# ---------------------------------------------------------------------------
# Base común de los dos paneles


class _RoleView(discord.ui.LayoutView):
    closed_text = "-# Panel de roles cerrado."

    def __init__(self, guild: discord.Guild, owner: discord.Member, *, ephemeral: bool) -> None:
        super().__init__(timeout=PANEL_TIMEOUT)
        self.guild = guild
        self.owner = owner
        self.ephemeral = ephemeral
        limited = _limited_roles(owner)
        # Si solo puede ajustar un rol, no hay nada que elegir.
        self.role_id: int | None = limited[0].id if limited is not None and len(limited) == 1 else None
        self.notice = ""
        self.busy = False
        self.message: discord.Message | None = None

    @property
    def role(self) -> discord.Role | None:
        return self.guild.get_role(self.role_id) if self.role_id is not None else None

    def render(self) -> None:
        raise NotImplementedError

    def _role_select(self, placeholder: str) -> discord.ui.ActionRow:
        role = self.role
        limited = _limited_roles(self.owner)
        select: discord.ui.Select | discord.ui.RoleSelect
        if limited and len(limited) <= MAX_OPTIONS:
            select = discord.ui.Select(
                placeholder=placeholder,
                options=[
                    discord.SelectOption(label=item.name, value=str(item.id), default=item == role) for item in limited
                ],
                disabled=self.busy,
            )
        else:
            select = discord.ui.RoleSelect(
                placeholder=placeholder,
                default_values=[role] if role is not None else [],
                disabled=self.busy,
            )

        async def callback(interaction: discord.Interaction) -> None:
            value = select.values[0] if select.values else None
            self.role_id = value.id if isinstance(value, discord.Role) else int(value) if value else None
            await self.on_role_changed(interaction)

        select.callback = callback
        return _row(select)

    async def on_role_changed(self, interaction: discord.Interaction) -> None:
        await self.refresh(interaction)

    def _add_notice(self, box: discord.ui.Container) -> None:
        if self.notice:
            box.add_item(discord.ui.Separator())
            box.add_item(discord.ui.TextDisplay(self.notice))

    async def refresh(self, interaction: discord.Interaction, notice: str = "") -> None:
        self.notice = notice
        self.render()
        await interaction.response.edit_message(view=self, allowed_mentions=NO_MENTIONS)

    async def _edit(self, interaction: discord.Interaction, view: discord.ui.LayoutView) -> None:
        """Edita el panel durante un cambio largo.

        El público se edita como mensaje normal porque el token de la interacción caduca a
        los 15 minutos; el privado solo se puede editar con ese token.
        """
        try:
            if self.ephemeral or self.message is None:
                await interaction.edit_original_response(view=view, allowed_mentions=NO_MENTIONS)
            else:
                await self.message.edit(view=view, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            pass

    async def run(self, interaction: discord.Interaction, members: list[discord.Member], *, add: bool) -> None:
        role = self.role
        if role is None:
            await self.refresh(interaction, "⚠️ Ese rol ya no existe.")
            return
        problem = role_problem(role, interaction.user)
        if problem is not None:
            await self.refresh(interaction, f"⚠️ {problem}")
            return

        self.busy = True
        verb = "Añadiendo" if add else "Quitando"

        async def progress(done: int, total: int) -> None:
            self.notice = f"⏳ {verb}… {done}/{total}"
            self.render()
            await self._edit(interaction, self)

        notice = "❌ Algo ha fallado a mitad del cambio. Revisa quién tiene el rol."
        try:
            await self.refresh(interaction, f"⏳ {verb}…")
            result = await apply_role(
                role,
                members,
                add=add,
                reason=f"Panel de roles ({interaction.user})",
                progress=progress,
            )
            notice = result.summary(role, add)
            if result.changed:
                # Los cambios llegan a la caché por el gateway, un instante después.
                await asyncio.sleep(1)
        finally:
            self.busy = False
            self.notice = notice
            if self.is_finished():
                await self._edit(interaction, _note_view(f"{notice}\n{self.closed_text}"))
            else:
                self.render()
                await self._edit(interaction, self)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        text = None
        if interaction.user.id != self.owner.id:
            text = "❌ Este panel no es tuyo. Abre el tuyo con `.noah roles`."
        elif not _can_manage(interaction.user):
            text = DENIED
        elif self.busy:
            text = "⏳ Espera a que termine el cambio en curso."
        if text is None:
            self.owner = interaction.user
            return True
        await interaction.response.send_message(text, ephemeral=True)
        return False

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item[Any]) -> None:
        text = "❌ Algo ha fallado. Inténtalo de nuevo."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except discord.HTTPException:
            pass
        await super().on_error(interaction, error, item)

    async def on_timeout(self) -> None:
        # Si hay un cambio en marcha, `run` deja el resultado al terminar.
        if self.message is None or self.busy:
            return
        try:
            await self.message.edit(view=_note_view(self.closed_text))
        except discord.HTTPException:
            pass

    async def _on_close(self, interaction: discord.Interaction) -> None:
        self.stop()
        await interaction.response.edit_message(view=_note_view(self.closed_text))


# ---------------------------------------------------------------------------
# .noah roles


class RolesPanelView(_RoleView):
    closed_text = "-# Panel de roles cerrado. Ábrelo con `.noah roles`."

    def __init__(self, guild: discord.Guild, owner: discord.Member, role: discord.Role | None = None) -> None:
        super().__init__(guild, owner, ephemeral=False)
        if role is not None:
            self.role_id = role.id
        self.user_ids: list[int] = []
        self.group_ids: list[int] = []  # otros roles elegidos: cuentan todos sus miembros
        self.page = 0
        self.confirm_empty = False
        self.render()

    def targets(self) -> list[discord.Member]:
        found: dict[int, discord.Member] = {}
        for user_id in self.user_ids:
            member = self.guild.get_member(user_id)
            if member is not None:
                found[member.id] = member
        for role_id in self.group_ids:
            group = self.guild.get_role(role_id)
            if group is not None:
                found.update((member.id, member) for member in group.members)
        return list(found.values())

    def render(self) -> None:
        self.clear_items()
        role = self.role
        color = role.color if role is not None and role.color.value else PANEL_COLOR
        box = discord.ui.Container(accent_color=color)
        if role is None:
            box.add_item(discord.ui.TextDisplay("## 🏷️ Roles\n-# Elige el rol que quieres ajustar."))
            box.add_item(self._role_select("Elige un rol"))
            box.add_item(_row(_button("Cerrar", self._on_close, emoji="✖️", disabled=self.busy)))
            self._add_notice(box)
            self.add_item(box)
            return

        members = sorted(role.members, key=lambda member: member.display_name.casefold())
        pages = max(1, math.ceil(len(members) / MEMBERS_PER_PAGE))
        self.page = min(max(self.page, 0), pages - 1)
        start = self.page * MEMBERS_PER_PAGE
        shown = members[start : start + MEMBERS_PER_PAGE]
        listing = " ".join(member.mention for member in shown) or "-# Nadie tiene este rol."
        page_text = f" · página {self.page + 1}/{pages}" if pages > 1 else ""

        box.add_item(discord.ui.TextDisplay(f"## 🏷️ Roles\n{role.mention} · **{len(members)}** miembro(s){page_text}"))
        box.add_item(self._role_select("Elige un rol"))
        box.add_item(discord.ui.TextDisplay(listing))
        if pages > 1:
            box.add_item(
                _row(
                    _button("Anterior", self._on_prev, emoji="◀️", disabled=self.busy or self.page == 0),
                    _button("Siguiente", self._on_next, emoji="▶️", disabled=self.busy or self.page >= pages - 1),
                )
            )
        box.add_item(discord.ui.Separator())

        problem = role_problem(role, self.owner)
        if problem is not None:
            box.add_item(discord.ui.TextDisplay(f"⚠️ {problem}"))
            box.add_item(_row(_button("Cerrar", self._on_close, emoji="✖️", disabled=self.busy)))
            self._add_notice(box)
            self.add_item(box)
            return

        targets = self.targets()
        have = sum(member.get_role(role.id) is not None for member in targets)
        if targets or self.group_ids:
            hint = f"Selección: **{len(targets)}** persona(s), {have} ya con el rol."
        else:
            hint = "-# Elige personas, u otro rol para contar a todos sus miembros."
        box.add_item(discord.ui.TextDisplay(hint))

        user_type = discord.SelectDefaultValueType.user
        role_type = discord.SelectDefaultValueType.role
        select = discord.ui.MentionableSelect(
            placeholder="Personas o roles que añadir o quitar",
            min_values=0,
            max_values=25,
            default_values=[
                *(discord.SelectDefaultValue(id=value, type=user_type) for value in self.user_ids),
                *(discord.SelectDefaultValue(id=value, type=role_type) for value in self.group_ids),
            ],
            disabled=self.busy,
        )

        async def on_targets(interaction: discord.Interaction) -> None:
            groups = [value for value in select.values if isinstance(value, discord.Role)]
            self.group_ids = [group.id for group in groups if not group.is_default()]
            self.user_ids = [value.id for value in select.values if not isinstance(value, discord.Role)]
            self.confirm_empty = False
            ignored = any(group.is_default() for group in groups)
            await self.refresh(interaction, "⚠️ @everyone no cuenta como selección." if ignored else "")

        select.callback = on_targets
        box.add_item(_row(select))
        box.add_item(
            _row(
                _button(
                    "Añadir",
                    self._on_add,
                    emoji="➕",
                    style=discord.ButtonStyle.success,
                    disabled=self.busy or have == len(targets),
                ),
                _button(
                    "Quitar",
                    self._on_remove,
                    emoji="➖",
                    style=discord.ButtonStyle.danger,
                    disabled=self.busy or have == 0,
                ),
                _button(
                    f"¿Quitar a los {len(members)}? Pulsa otra vez" if self.confirm_empty else "Vaciar rol",
                    self._on_empty,
                    emoji="🧹",
                    style=discord.ButtonStyle.danger if self.confirm_empty else discord.ButtonStyle.secondary,
                    disabled=self.busy or not members,
                ),
                _button("Cerrar", self._on_close, emoji="✖️", disabled=self.busy),
            )
        )
        self._add_notice(box)
        self.add_item(box)

    async def on_role_changed(self, interaction: discord.Interaction) -> None:
        self.page = 0
        self.confirm_empty = False
        await self.refresh(interaction)

    async def _turn(self, interaction: discord.Interaction, delta: int) -> None:
        self.page += delta
        self.confirm_empty = False
        await self.refresh(interaction)

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        await self._turn(interaction, -1)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        await self._turn(interaction, 1)

    async def _change(self, interaction: discord.Interaction, *, add: bool) -> None:
        members = self.targets()
        self.user_ids, self.group_ids = [], []
        self.confirm_empty = False
        await self.run(interaction, members, add=add)

    async def _on_add(self, interaction: discord.Interaction) -> None:
        await self._change(interaction, add=True)

    async def _on_remove(self, interaction: discord.Interaction) -> None:
        await self._change(interaction, add=False)

    async def _on_empty(self, interaction: discord.Interaction) -> None:
        if not self.confirm_empty:
            self.confirm_empty = True
            await self.refresh(interaction)
            return
        self.confirm_empty = False
        role = self.role
        await self.run(interaction, list(role.members) if role is not None else [], add=False)


# ---------------------------------------------------------------------------
# Clic derecho en un mensaje: reacciones a rol


async def collect_reactions(message: discord.Message) -> dict[str, set[int]]:
    """Quién ha reaccionado con cada emoji (sin bots), incluidas las superreacciones."""
    found: dict[str, set[int]] = {}
    for reaction in message.reactions:
        users: set[int] = set()
        kinds = []
        if reaction.normal_count:
            kinds.append(discord.ReactionType.normal)
        if reaction.burst_count:
            kinds.append(discord.ReactionType.burst)
        for kind in kinds:
            async for user in reaction.users(type=kind):
                if not user.bot:
                    users.add(user.id)
        if users:
            found[str(reaction.emoji)] = users
    return found


class ReactionRoleView(_RoleView):
    closed_text = "-# Listo, puedes descartar este mensaje."

    def __init__(
        self,
        client: discord.Client,
        guild: discord.Guild,
        owner: discord.Member,
        jump_url: str,
        reactions: dict[str, set[int]],
    ) -> None:
        super().__init__(guild, owner, ephemeral=True)
        self.client = client
        self.jump_url = jump_url
        self.reactions = reactions
        self.emojis: list[str] = []  # vacío = todos
        self.render()

    def targets(self) -> list[discord.Member]:
        ids: set[int] = set()
        for emoji in self.emojis or self.reactions:
            ids |= self.reactions[emoji]
        members = (self.guild.get_member(user_id) for user_id in ids)
        return [member for member in members if member is not None]

    def _emoji_option(self, value: str, count: int) -> discord.SelectOption:
        emoji = discord.PartialEmoji.from_str(value)
        label = f"{count} persona(s)"
        if emoji.id is not None and self.client.get_emoji(emoji.id) is None:
            # Discord rechaza el panel entero si lleva un emoji de un servidor donde no está Noah.
            return discord.SelectOption(label=f":{emoji.name}: {label}", value=value, default=value in self.emojis)
        return discord.SelectOption(label=label, value=value, emoji=emoji, default=value in self.emojis)

    def render(self) -> None:
        self.clear_items()
        role = self.role
        targets = self.targets()
        used = self.emojis or list(self.reactions)
        summary = " · ".join(f"{emoji} {len(self.reactions[emoji])}" for emoji in used)

        box = discord.ui.Container(accent_color=PANEL_COLOR)
        box.add_item(
            discord.ui.TextDisplay(
                f"## 🏷️ {MENU_NAME}\n**{len(targets)}** persona(s) han reaccionado a "
                f"[este mensaje]({self.jump_url})\n{summary}\n-# Sin contar bots ni a quien ya no está."
            )
        )
        if len(self.reactions) > 1:
            select = discord.ui.Select(
                placeholder="Todos los emojis (elige para filtrar)",
                min_values=0,
                max_values=min(25, len(self.reactions)),
                options=[
                    self._emoji_option(emoji, len(users))
                    for emoji, users in list(self.reactions.items())[:25]
                ],
                disabled=self.busy,
            )

            async def on_emojis(interaction: discord.Interaction) -> None:
                self.emojis = list(select.values)
                await self.refresh(interaction)

            select.callback = on_emojis
            box.add_item(_row(select))
        box.add_item(self._role_select("Elige el rol"))

        problem = role_problem(role, self.owner) if role is not None else None
        have = sum(member.get_role(role.id) is not None for member in targets) if role is not None else 0
        if problem is not None:
            box.add_item(discord.ui.TextDisplay(f"⚠️ {problem}"))
        elif role is not None:
            box.add_item(discord.ui.TextDisplay(f"{have} ya tienen {role.mention}, {len(targets) - have} no."))
        blocked = self.busy or role is None or problem is not None
        box.add_item(
            _row(
                _button(
                    "Añadir al rol",
                    self._on_add,
                    emoji="➕",
                    style=discord.ButtonStyle.success,
                    disabled=blocked or have == len(targets),
                ),
                _button(
                    "Quitar del rol",
                    self._on_remove,
                    emoji="➖",
                    style=discord.ButtonStyle.danger,
                    disabled=blocked or have == 0,
                ),
            )
        )
        self._add_notice(box)
        self.add_item(box)

    async def _on_add(self, interaction: discord.Interaction) -> None:
        await self.run(interaction, self.targets(), add=True)

    async def _on_remove(self, interaction: discord.Interaction) -> None:
        await self.run(interaction, self.targets(), add=False)


async def _open_reaction_panel(interaction: discord.Interaction, message: discord.Message) -> None:
    guild = interaction.guild
    if guild is None or not _can_manage(interaction.user):
        await interaction.response.send_message(DENIED, ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        # El mensaje que manda la interacción puede venir sin las reacciones al día.
        message = await message.channel.fetch_message(message.id)
        reactions = await collect_reactions(message)
    except discord.HTTPException:
        await interaction.followup.send(
            "❌ No puedo leer las reacciones: Noah necesita *Ver canal* y *Leer el historial* aquí.",
            ephemeral=True,
        )
        return
    if not reactions:
        await interaction.followup.send("Nadie ha reaccionado a ese mensaje (sin contar bots).", ephemeral=True)
        return
    await _ensure_members(guild)
    view = ReactionRoleView(interaction.client, guild, interaction.user, message.jump_url, reactions)
    view.message = await interaction.followup.send(
        view=view, ephemeral=True, wait=True, allowed_mentions=NO_MENTIONS
    )


# ---------------------------------------------------------------------------
# Registro


def register_roles_commands(bot: commands.Bot, noah_group: commands.Group) -> None:
    add_menu(bot, MENU_NAME, "roles.manage", _open_reaction_panel)

    @noah_group.command(name="roles")
    async def roles(ctx: commands.Context, *, name: str = "") -> None:
        name = name.strip()
        if name.lower() == "help":
            await send_help(ctx, "roles")
            return
        if ctx.guild is None or not _can_manage(ctx.author):
            await ctx.send(DENIED)
            return
        role = None
        if name:
            try:
                role = await commands.RoleConverter().convert(ctx, name)
            except commands.RoleNotFound:
                wanted = name.lstrip("@").casefold()
                role = discord.utils.find(lambda item: item.name.casefold() == wanted, ctx.guild.roles)
                if role is None:
                    await ctx.send(
                        "❌ No encuentro ese rol. Usa `.noah roles` y elígelo en el panel.",
                    )
                    return
        await _ensure_members(ctx.guild)
        view = RolesPanelView(ctx.guild, ctx.author, role)
        view.message = await ctx.send(view=view, allowed_mentions=NO_MENTIONS)
