"""Opciones de clic derecho → Aplicaciones, visibles también para el staff.

Discord no deja que un bot diga «enséñalo a este rol»: solo «a quien tenga este permiso de
Discord». Por eso, cuando el staff puede usar una opción, se busca un permiso que tenga todo
el staff y no tenga @everyone, y se publica con ese. Si no hay ninguno, la opción se enseña a
todo el mundo. Verla no da derecho a usarla: cada una comprueba `can(...)` al pulsarla.

Se publican por servidor (cada uno tiene su staff). En el árbol local siguen siendo globales:
discord.py busca ahí cuando no encuentra el comando en el servidor.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from noah_bot.modules import staff as st

log = logging.getLogger(__name__)

# A igualdad de gente que lo tiene, se prefiere el permiso que va antes.
_PREFERRED = (
    "administrator", "manage_guild", "ban_members", "kick_members", "moderate_members", "manage_messages",
    "manage_roles", "manage_channels", "view_audit_log", "manage_nicknames", "mute_members", "deafen_members",
    "move_members", "mention_everyone",
)

_menus: dict[str, str] = {}  # nombre de la opción → permiso de Noah
_published: dict[int, dict[str, int | None]] = {}  # lo último publicado en cada servidor
_global_cleared = False
_lock = asyncio.Lock()


def add_menu(bot: commands.Bot, name: str, key: str, callback: Callable[..., Awaitable[Any]]) -> None:
    menu = app_commands.ContextMenu(name=name, callback=callback)
    bot.tree.add_command(menu)
    _menus[name] = key


def required_permission(guild: discord.Guild, key: str) -> int | None:
    """Permiso de Discord que hace falta para ver la opción; None si la ve todo el mundo."""
    base = discord.Permissions(**{st.PERMISSIONS[key].admin_perms[-1]: True}).value
    store = st.get_store()
    everyone = guild.default_role.permissions
    role_ids: set[int] = set()
    groups: list[discord.Permissions] = []
    if store.allowed(guild.id, st.STAFF, key):
        role_ids.update(store.roles(guild.id))
        groups += [
            member.guild_permissions
            for user_id in store.users(guild.id)
            if (member := guild.get_member(user_id)) is not None
        ]
    delegates = set(store.delegations(guild.id)) if key == "roles.manage" else set()
    role_ids |= delegates
    groups += [role.permissions for role_id in role_ids if (role := guild.get_role(role_id)) is not None]
    if not groups:
        return base
    if delegates and store.allowed(guild.id, st.ADMIN, key):
        # Quien ya la veía por el permiso normal no debe perderla al delegar en otro rol.
        groups += [role.permissions for role in guild.roles if role.permissions.value & base]
    shared = discord.Permissions.all().value & ~everyone.value
    for permissions in groups:
        if not permissions.administrator:  # un admin lo ve siempre
            shared &= permissions.value
    if shared & base:
        return base
    if not shared:
        return None

    names = [name for name, _ in discord.Permissions.all() if getattr(discord.Permissions(shared), name)]
    names.sort(key=lambda name: _PREFERRED.index(name) if name in _PREFERRED else len(_PREFERRED))
    outsiders = [
        member.guild_permissions
        for member in guild.members
        if not member.bot and not st.is_listed_staff(member) and not any(member.get_role(rid) for rid in delegates)
    ]
    best = min(names, key=lambda name: sum(getattr(permissions, name) for permissions in outsiders))
    return discord.Permissions(**{best: True}).value


async def sync_guild(bot: commands.Bot, guild: discord.Guild) -> bool:
    """Publica las opciones en el servidor si ha cambiado quién debe verlas."""
    async with _lock:
        wanted = {name: required_permission(guild, key) for name, key in _menus.items()}
        if _published.get(guild.id) == wanted:
            return True
        payload = []
        for menu in bot.tree.walk_commands(type=discord.AppCommandType.message):
            payload.append(menu.to_dict(bot.tree))
        for menu in bot.tree.walk_commands(type=discord.AppCommandType.user):
            payload.append(menu.to_dict(bot.tree))
        for item in payload:
            required = wanted[item["name"]]
            item["default_member_permissions"] = None if required is None else str(required)
            for field in ("dm_permission", "contexts", "integration_types"):  # solo para comandos globales
                item.pop(field, None)
        try:
            await bot.http.bulk_upsert_guild_commands(bot.application_id, guild.id, payload)
        except discord.HTTPException as error:
            log.warning("No se han podido publicar las opciones de clic derecho en %s: %s", guild.id, error)
            return False
        _published[guild.id] = wanted
        log.info("Opciones de clic derecho en %s: %s", guild.id, wanted)
        return True


async def sync_all(bot: commands.Bot) -> None:
    global _global_cleared
    results = [await sync_guild(bot, guild) for guild in list(bot.guilds)]
    if _global_cleared or not all(results):
        return
    # Las versiones anteriores las publicaban globales: saldrían dos veces.
    try:
        await bot.http.bulk_upsert_global_commands(bot.application_id, [])
        _global_cleared = True
    except discord.HTTPException as error:
        log.warning("No se han podido retirar las opciones globales antiguas: %s", error)


def _watched_roles(guild_id: int) -> set[int]:
    store = st.get_store()
    return {*store.roles(guild_id), *store.delegations(guild_id)}


def install(bot: commands.Bot) -> None:
    @bot.listen("on_ready")
    async def _menus_ready() -> None:
        await sync_all(bot)

    @bot.listen("on_guild_join")
    async def _menus_guild_join(guild: discord.Guild) -> None:
        await sync_guild(bot, guild)

    @bot.listen("on_guild_role_update")
    async def _menus_role_update(before: discord.Role, after: discord.Role) -> None:
        watched = after.is_default() or after.id in _watched_roles(after.guild.id)
        if watched and before.permissions != after.permissions:
            await sync_guild(bot, after.guild)

    @bot.listen("on_guild_role_delete")
    async def _menus_role_delete(role: discord.Role) -> None:
        if role.id in _watched_roles(role.guild.id):
            await sync_guild(bot, role.guild)

    @bot.listen("on_member_update")
    async def _menus_member_update(before: discord.Member, after: discord.Member) -> None:
        if before.roles != after.roles and after.id in st.get_store().users(after.guild.id):
            await sync_guild(bot, after.guild)
