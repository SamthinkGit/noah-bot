"""`.noah staff`: quién es staff y qué comandos puede usar cada nivel.

Solo lo abren el dueño del servidor y el de Noah: si pudiera un admin, se devolvería
a sí mismo lo que se le hubiera quitado.
"""

import logging
from typing import Any

import discord
from discord.ext import commands

from noah_bot.commands.confess import refresh_panel_text
from noah_bot.modules import app_menus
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
MAX_DELEGATED = 25  # ídem
NO_MENTIONS = discord.AllowedMentions.none()
OWNER = "owner"  # tercer menú: lo que no tienen ni el staff ni los admins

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
                    "Todo empieza siendo solo del dueño. Los **admins** tienen siempre lo mismo que el **staff**, "
                    "más los extras que les des. "
                    "En cada módulo marcas lo que puede usar cada uno; se guarda al momento.\n"
                    "En **Roles** también puedes dejar que un rol (p. ej. RRPP) ajuste solo unos roles concretos "
                    "(p. ej. Lista), siempre por debajo del suyo."
                ),
            ),
        ),
        note="Los dueños siempre pueden usarlo todo",
    )
)


def _row(*items: discord.ui.Item[Any]) -> discord.ui.ActionRow:
    row = discord.ui.ActionRow()
    for item in items:
        row.add_item(item)
    return row


class StaffPanel(discord.ui.LayoutView):
    def __init__(self, guild: discord.Guild, author: discord.abc.User) -> None:
        super().__init__(timeout=PANEL_TIMEOUT)
        self.guild = guild
        self.author_id = author.id
        # Lo que es del dueño de Noah solo lo ve (y lo reparte) él.
        shown = {
            module: [p for p in st.module_permissions(module) if st.is_bot_owner(author) or not p.bot_owner]
            for module in st.MODULES
        }
        self.modules = {module: permissions for module, permissions in shown.items() if permissions}
        self.module: str | None = None
        self.manager_id: int | None = None  # módulo Roles: a quién se le están eligiendo roles
        self.notice = ""
        self.confirm_clear = False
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
        for module, permissions in self.modules.items():
            emoji, name = st.MODULES[module]
            counts = [
                sum(store.allowed(self.guild.id, tier, permission.key) for permission in permissions)
                for tier in (st.ADMIN, st.STAFF)
            ]
            total = len(permissions)
            reserved = sum(store.owner_only(self.guild.id, permission.key) for permission in permissions)
            crown = f" · 👑 {reserved}" if reserved else ""
            lines.append(f"{emoji} **{name}** · admins {counts[0]}/{total} · staff {counts[1]}/{total}{crown}")
        box.add_item(discord.ui.TextDisplay("**Comandos activados**\n" + "\n".join(lines) + "\n-# 👑 solo el dueño"))
        box.add_item(self._module_select())
        box.add_item(discord.ui.Separator())
        if self.confirm_clear:
            box.add_item(
                discord.ui.TextDisplay(
                    "**¿Quitar todos los permisos a los admins y al staff?**\n"
                    "-# También a los roles que pueden ajustar otros roles.\n"
                    "-# Todo quedará solo para el dueño. La lista de staff no cambia. No se puede deshacer."
                )
            )
            confirm = discord.ui.Button(label="Sí, quitar todo", style=discord.ButtonStyle.danger)
            confirm.callback = self._on_clear
            cancel = discord.ui.Button(label="Cancelar", style=discord.ButtonStyle.secondary)
            cancel.callback = self._on_back
            box.add_item(_row(confirm, cancel))
        else:
            granted = bool(store.delegations(self.guild.id)) or any(
                not store.owner_only(self.guild.id, permission.key)
                for permissions in self.modules.values()
                for permission in permissions
            )
            clear = discord.ui.Button(
                label="Quitar todos los permisos",
                emoji="🧹",
                style=discord.ButtonStyle.danger,
                disabled=not granted,
            )
            clear.callback = self._on_ask_clear
            box.add_item(_row(clear))

    def _render_module(self, box: discord.ui.Container, module: str) -> None:
        store = st.get_store()
        emoji, name = st.MODULES[module]
        permissions = self.modules[module]

        def marks(key: str) -> str:
            if store.owner_only(self.guild.id, key):
                return "👑 solo el dueño"
            admin, staff = ("✅" if store.allowed(self.guild.id, tier, key) else "❌" for tier in (st.ADMIN, st.STAFF))
            return f"admins {admin} · staff {staff}"

        lines = [
            f"**{permission.label}** · {marks(permission.key)}\n-# {permission.text}"
            for permission in permissions
        ]
        box.add_item(discord.ui.TextDisplay(f"## {emoji} {name}\n" + "\n".join(lines)))
        box.add_item(discord.ui.Separator())
        for tier, title in (
            (st.STAFF, "El staff puede usar**\n-# Los admins también."),
            (st.ADMIN, "Extra solo para los admins**\n-# Además de lo que tenga el staff."),
        ):
            choices = [
                permission
                for permission in permissions
                if tier == st.STAFF or not store.allowed(self.guild.id, st.STAFF, permission.key)
            ]
            if choices:
                box.add_item(discord.ui.TextDisplay(f"**{title}"))
                box.add_item(self._permission_select(tier, choices))
        box.add_item(discord.ui.TextDisplay("**👑 Solo el dueño**\n-# Lo que quites de aquí pasa a los admins."))
        box.add_item(self._permission_select(OWNER, permissions))
        if module == "roles":
            self._render_delegations(box)
        notes = []
        if any(permission.context_menu for permission in permissions):
            notes.append("Los admins ven siempre las opciones de clic derecho → Aplicaciones; el resto, las que le actives.")
            if any(p.context_menu and app_menus.required_permission(self.guild, p.key) is None for p in permissions):
                notes.append(
                    "Ahora mismo alguna la ve todo el mundo, aunque solo le funciona a quien se la has dado: esa gente no tiene "
                    "ningún permiso de Discord en común que la distinga. Dale uno a sus roles (p. ej. *Gestionar apodos*) y se ocultarán al resto."
                )
        if module == "council":
            notes.append("El staff que no sea admin solo ve el canal del consejo si tiene el rol del consejo.")
        if module == "confess" and any(permission.bot_owner for permission in permissions):
            notes.append(
                "`confess who` también enseña quién escribió las confesiones antiguas, enviadas cuando ponía que solo lo "
                "veías tú. Si lo das, el formulario y el panel avisan de quién puede verlo."
            )
        if module == "shell":
            notes.append(
                "La shell lee todos los canales que ve Noah, en todos sus servidores. Si se la quitas a alguien, usa "
                "`.noah shell stop`: su token sigue valiendo hasta entonces."
            )
        if module == "ai":
            notes.append("El modo admin deja leer canales privados y los chats de otras personas con Noah.")
        if notes:
            box.add_item(discord.ui.TextDisplay("\n".join(f"-# {note}" for note in notes)))
        box.add_item(discord.ui.Separator())
        box.add_item(self._module_select())
        back = discord.ui.Button(label="Volver", emoji="◀️", style=discord.ButtonStyle.secondary)
        back.callback = self._on_back
        box.add_item(_row(back))

    def _render_delegations(self, box: discord.ui.Container) -> None:
        """Roles que pueden usar `.noah roles` solo para algunos roles."""
        delegations = {
            manager: [target for target_id in targets if (target := self.guild.get_role(target_id)) is not None]
            for manager_id, targets in st.get_store().delegations(self.guild.id).items()
            if (manager := self.guild.get_role(manager_id)) is not None
        }
        lines: list[str] = []
        for manager, targets in sorted(delegations.items(), reverse=True):
            shown = [
                target.mention if target < manager else f"{target.mention} (⚠️ no está por debajo: no cuenta)"
                for target in targets[:10]
            ]
            if len(targets) > 10:
                shown.append(f"y {len(targets) - 10} más")
            if shown:
                lines.append(f"{manager.mention} → {', '.join(shown)}")
        # Un mensaje admite 4000 caracteres en total.
        kept: list[str] = []
        for line in lines:
            if sum(map(len, kept)) + len(line) > 2000:
                kept.append(f"… y {len(lines) - len(kept)} más")
                break
            kept.append(line)
        box.add_item(discord.ui.Separator())
        box.add_item(
            discord.ui.TextDisplay(
                "**Roles que solo pueden ajustar algunos roles**\n"
                + ("\n".join(kept) or "Ninguno todavía.")
                + "\n-# Elige un rol y después los que puede dar y quitar. Solo valen los que estén por debajo del suyo."
            )
        )
        manager = self.guild.get_role(self.manager_id) if self.manager_id is not None else None
        manager_select = discord.ui.RoleSelect(
            placeholder="Rol que podrá ajustar otros (p. ej. RRPP)",
            default_values=[manager] if manager is not None else [],
        )

        async def on_manager(interaction: discord.Interaction) -> None:
            role = manager_select.values[0]
            self.manager_id = None if role.is_default() else role.id
            await self.refresh(interaction, "⚠️ @everyone no puede ajustar roles." if role.is_default() else "")

        manager_select.callback = on_manager
        box.add_item(_row(manager_select))
        if manager is None:
            return
        target_select = discord.ui.RoleSelect(
            placeholder=f"Roles que puede ajustar {manager.name}"[:150],
            min_values=0,
            max_values=MAX_DELEGATED,
            default_values=delegations.get(manager, []),
        )

        async def on_targets(interaction: discord.Interaction) -> None:
            await self._save_delegation(interaction, manager.id, target_select.values)

        target_select.callback = on_targets
        box.add_item(_row(target_select))

    def _module_select(self) -> discord.ui.ActionRow:
        select = discord.ui.Select(
            placeholder="Elige un módulo para ajustar sus comandos",
            options=[
                discord.SelectOption(label=name, value=module, emoji=emoji, default=module == self.module)
                for module, (emoji, name) in st.MODULES.items()
                if module in self.modules
            ],
        )

        async def on_module(interaction: discord.Interaction) -> None:
            self.module = select.values[0]
            self.manager_id = None
            await self.refresh(interaction)

        select.callback = on_module
        return _row(select)

    def _permission_select(self, tier: str, permissions: list[st.Permission]) -> discord.ui.ActionRow:
        store = st.get_store()

        def active(key: str) -> bool:
            if tier == OWNER:
                return store.owner_only(self.guild.id, key)
            if tier == st.ADMIN:
                return store.admin_extra(self.guild.id, key)
            return store.allowed(self.guild.id, tier, key)

        select = discord.ui.Select(
            placeholder="Nada",
            min_values=0,
            max_values=len(permissions),
            options=[
                discord.SelectOption(
                    label=permission.label,
                    value=permission.key,
                    description=permission.text[:100],
                    default=active(permission.key),
                )
                for permission in permissions
            ],
        )

        async def on_change(interaction: discord.Interaction) -> None:
            changes = {permission.key: permission.key in select.values for permission in permissions}
            if tier == OWNER:
                store.set_owner_only(self.guild.id, changes)
            else:
                store.set_allowed(self.guild.id, tier, changes)
            log.info("Permisos en %s: %s cambia %s a %s", self.guild.id, interaction.user.id, tier, changes)
            await self.refresh(interaction, "✅ Guardado.")
            await app_menus.sync_guild(interaction.client, self.guild)
            if "confess.who" in changes:
                await refresh_panel_text(interaction.client, self.guild.id)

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
        await app_menus.sync_guild(interaction.client, self.guild)

    async def _save_delegation(
        self, interaction: discord.Interaction, manager_id: int, values: list[discord.Role]
    ) -> None:
        manager = self.guild.get_role(manager_id)
        if manager is None:
            self.manager_id = None
            await self.refresh(interaction, "⚠️ Ese rol ya no existe.")
            return
        higher = [role for role in values if role >= manager]
        unusable = [role for role in values if role < manager and (role.is_default() or role.managed)]
        saved = [role for role in values if role not in higher and role not in unusable]
        st.get_store().set_delegation(self.guild.id, manager.id, [role.id for role in saved])
        log.info(
            "Roles en %s: %s deja a %s ajustar %s",
            self.guild.id, interaction.user.id, manager.id, [role.id for role in saved],
        )
        if saved:
            notice = f"✅ {manager.mention} puede ajustar {len(saved)} rol(es) con `.noah roles`."
        else:
            notice = f"✅ {manager.mention} no tiene ningún rol que ajustar."
        if higher:
            names = ", ".join(role.mention for role in higher)
            notice += f"\n⚠️ No guardado, no está por debajo de {manager.mention}: {names}"
        if unusable:
            names = ", ".join(role.mention for role in unusable)
            notice += f"\n⚠️ No guardado, lo gestiona Discord o una integración: {names}"
        if blocked := [role for role in saved if not role.is_assignable()]:
            names = ", ".join(role.mention for role in blocked)
            notice += f"\n⚠️ Noah no puede darlo: necesita *Gestionar roles* y tener su rol por encima: {names}"
        await self.refresh(interaction, notice)
        await app_menus.sync_guild(interaction.client, self.guild)

    async def _on_ask_clear(self, interaction: discord.Interaction) -> None:
        await self.refresh(interaction, confirm_clear=True)

    async def _on_clear(self, interaction: discord.Interaction) -> None:
        keys = [permission.key for permissions in self.modules.values() for permission in permissions]
        st.get_store().set_owner_only(self.guild.id, dict.fromkeys(keys, True))
        st.get_store().clear_delegations(self.guild.id)
        log.info("Permisos en %s: %s se los quita todos a admins y staff", self.guild.id, interaction.user.id)
        await self.refresh(interaction, "✅ Permisos quitados: ahora todo es solo del dueño.")
        await app_menus.sync_guild(interaction.client, self.guild)
        if "confess.who" in keys:
            await refresh_panel_text(interaction.client, self.guild.id)

    async def _on_back(self, interaction: discord.Interaction) -> None:
        self.module = None
        self.manager_id = None
        await self.refresh(interaction)

    async def refresh(self, interaction: discord.Interaction, notice: str = "", *, confirm_clear: bool = False) -> None:
        self.notice = notice
        self.confirm_clear = confirm_clear  # cualquier otra acción cancela la confirmación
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
    app_menus.install(bot)

    @bot.listen("on_ready")
    async def _staff_ready() -> None:
        await st.load_owners(bot)

    @noah_group.group(name="staff", invoke_without_command=True)
    async def staff(ctx: commands.Context) -> None:
        if ctx.guild is None:
            await ctx.send("❌ Este comando solo funciona dentro de un servidor.")
            return
        await st.load_owners(bot)
        if not st.is_owner(ctx.author):
            await ctx.send("❌ Solo el dueño del servidor o el de Noah puede ajustar el staff y los permisos.")
            return
        view = StaffPanel(ctx.guild, ctx.author)
        view.message = await ctx.send(view=view, allowed_mentions=NO_MENTIONS)

    @staff.command(name="help")
    async def staff_help(ctx: commands.Context) -> None:
        await send_help(ctx, "staff")
