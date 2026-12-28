"""Quién es staff y qué comandos restringidos puede usar cada nivel.

Todos los comandos que no son para todo el mundo están en `PERMISSIONS`. Cada uno se
puede activar o desactivar por separado para los admins y para el staff desde `.noah staff`:

- Dueños (del servidor y de Noah): siempre pueden todo, así nadie se queda fuera.
- Staff (personas y roles elegidos en el panel): todo desactivado hasta que se les dé.
- Admins: siempre lo mismo que el staff, más los extras que se les den solo a ellos.

Lo que no tiene ni admins ni staff es «solo del dueño»: así empieza todo. Los permisos con
`bot_owner` son del dueño de Noah, no del servidor: solo él los ve en el panel y los reparte.

Aparte están las delegaciones: un rol (p. ej. RRPP) puede usar `.noah roles` solo para unos
roles concretos (p. ej. Lista), siempre por debajo del suyo. Ver `delegated_roles`.

Un permiso nuevo en `PERMISSIONS` aparece solo en el panel y en la ayuda. `autogami vault`
no está aquí a propósito: enseña tokens con los que se entra en cuentas de otras personas.

Los módulos preguntan con `can(user, "modulo.permiso")`, sin necesitar el bot.
"""

import json
import os
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import discord

DENIED = "❌ No tienes permiso para usar esto. Los permisos los reparte el dueño con `.noah staff`."

ADMIN = "admin"
STAFF = "staff"

_ADMINISTRATOR = ("administrator",)
_MANAGE_GUILD = ("administrator", "manage_guild")
_MANAGE_ROLES = ("administrator", "manage_roles")


@dataclass(frozen=True, slots=True)
class Permission:
    key: str  # «modulo.permiso»: se guarda en staff.json, no cambiarlo
    label: str  # cómo se llama en el panel
    text: str
    # Comandos que abre, sin el punto. La ayuda los usa para enseñar solo lo que puedes usar.
    commands: tuple[str, ...] = ()
    # Permisos de Discord que cuentan como «admin» para esto (basta con uno).
    admin_perms: tuple[str, ...] = _ADMINISTRATOR
    context_menu: bool = False  # también está en clic derecho → Aplicaciones
    bot_owner: bool = False  # del dueño de Noah, no del dueño del servidor

    @property
    def module(self) -> str:
        return self.key.partition(".")[0]


def _p(
    key: str,
    label: str,
    text: str,
    *commands: str,
    admin: tuple[str, ...] = _ADMINISTRATOR,
    menu: bool = False,
    bot_owner: bool = False,
) -> Permission:
    return Permission(key, label, text, tuple(f"noah {name}" for name in commands), admin, menu, bot_owner)


# Módulos del panel, en orden: clave → (emoji, nombre).
MODULES: dict[str, tuple[str, str]] = {
    "general": ("⚙️", "General"),
    "ai": ("🖤", "Noah AI"),
    "mod": ("🔨", "Moderación"),
    "guard": ("🛡️", "Guard"),
    "roles": ("🏷️", "Roles"),
    "council": ("🏛️", "Consejo"),
    "vc": ("🎙️", "Voz"),
    "tts": ("🗣️", "TTS"),
    "confess": ("🤫", "Confesiones"),
    "billboard": ("🎬", "Cartelera"),
    "sports": ("⚽", "Eventos deportivos"),
    "gachapon": ("🎰", "Gachapon"),
    "presentations": ("👋", "Presentaciones"),
    "waifu": ("⛩️", "Waifu"),
    "autogami": ("🎴", "Autogami"),
    "autobump": ("📣", "Autobump"),
    "ruleboard": ("📜", "Normas"),
    "stickers": ("📌", "Stickers"),
    "rrpp": ("🤝", "RRPP"),
    "shell": ("🖥️", "Shell"),
}

PERMISSIONS: dict[str, Permission] = {
    permission.key: permission
    for permission in (
        _p("general.mute", "mute / unmute", "Mutear o desmutear a todos en tu VC", "mute", "unmute"),
        _p("general.setlist", "setlist", "Cambiar quién tiene el rol Lista", "setlist"),
        _p("general.kill", "kill", "Apagar Noah", "kill"),
        Permission("general.debug_history", ".debug_history", "Prueba que lee todo el canal", ("debug_history",)),
        _p("ai.config", "ai config", "Modelo, API key, canales y límites", "ai config"),
        _p("ai.chats", "ai chats", "Ver los últimos chats y cerrar los de otros", "ai chats"),
        _p("ai.full", "Modo admin en los chats", "Leer cualquier canal, chats y auditoría; sin límite"),
        _p("mod.view", "Ver expedientes", "mod flags, user, notes y case",
           "mod flags", "mod user", "mod notes", "mod case", menu=True),
        _p("mod.flag", "Marcar mensaje", "Marcar un mensaje como infracción", menu=True),
        _p("mod.delete", "Eliminar y marcar", "Borrar un mensaje guardando copia", menu=True),
        _p("mod.evidence", "Guardar evidencia", "Guardar un mensaje sin contar infracción", menu=True),
        _p("mod.note", "mod note", "Añadir notas sobre alguien", "mod note", menu=True),
        _p("mod.remove", "mod remove", "Retirar un caso del expediente", "mod remove"),
        _p("mod.config", "mod config", "Elegir el canal de logs", "mod config"),
        _p("guard.start", "guard start", "Activar el protocolo de contingencia", "guard start"),
        _p("guard.stop", "guard stop", "Desactivarlo y restaurar el servidor", "guard stop"),
        _p("guard.retry", "guard retry", "Reintentar permisos pendientes", "guard retry"),
        _p("guard.drill", "guard drill", "Simulacros", "guard drill"),
        _p("guard.status", "guard status", "Ver el estado", "guard status"),
        _p("guard.stats", "guard stats", "Resumen de la contingencia", "guard stats"),
        _p("guard.joins", "guard joins", "Entradas durante la contingencia", "guard joins"),
        _p("guard.user", "guard user", "Detalle de un usuario", "guard user"),
        _p("guard.suspects", "guard suspects", "Lista de sospechosos", "guard suspects"),
        _p("guard.ban", "guard ban", "Banear en bloque", "guard ban"),
        _p("guard.kick", "guard kick", "Expulsar en bloque", "guard kick"),
        _p("guard.config", "guard config", "Autorizados y ajustes de Guard", "guard config"),
        _p("roles.manage", "roles", "Añadir y quitar roles por debajo del suyo", "roles", admin=_MANAGE_ROLES, menu=True),
        _p("council.manage", "Gestionar el consejo", "init, list, poll, meet, exclude, finish y ver votos",
           "council init", "council list", "council poll", "council meet", "council exclude", "council finish"),
        _p("council.config", "council config", "Rol y canales del consejo", "council config"),
        _p("vc.setminutes", "vc setminutes", "Fijar los minutos de alguien", "vc setminutes"),
        _p("vc.startleveling", "vc startleveling", "Activar los niveles por horas", "vc startleveling"),
        _p("vc.banchannel", "vc banchannel", "Excluir un canal del conteo", "vc banchannel"),
        _p("vc.alertmessages", "vc alertmessages", "Canal de las alertas de nivel", "vc alertmessages"),
        _p("vc.testalert", "vc testalert", "Alerta de prueba", "vc testalert"),
        _p("tts.addvoice", "tts addvoice", "Añadir una voz", "tts addvoice"),
        _p("tts.delvoice", "tts delvoice", "Borrar una voz", "tts delvoice"),
        _p("tts.setvoice", "tts setvoice", "Elegir la voz activa", "tts setvoice"),
        _p("confess.config", "confess config", "Canales y panel de confesiones", "confess config"),
        _p("confess.sticky", "confess sticky", "Panel fijo abajo del todo", "confess sticky"),
        _p("confess.limit", "confess limit", "Límite diario por persona", "confess limit"),
        _p("confess.who", "confess who", "Ver quién escribió cada confesión", "confess who", bot_owner=True),
        _p("shell.use", "shell init / stop / status", "Leer el servidor entero desde la terminal",
           "shell init", "shell stop", "shell status", bot_owner=True),
        _p("billboard.edit", "billboard edit", "Editar la cartelera (además del rol editor)", "billboard edit"),
        _p("billboard.config", "billboard config", "Canal del panel y rol editor", "billboard config"),
        _p("sports.edit", "sports edit", "Editar los eventos (además del rol editor)", "sports edit"),
        _p("sports.config", "sports config", "Canal del panel y rol editor", "sports config"),
        _p("gachapon.admin", "gachapon admin", "Panel entero: premios, precios, partidas…", "gachapon admin", admin=_MANAGE_GUILD),
        _p("gachapon.coins", "gachapon set", "Ajustar los ecos de alguien", "gachapon set", admin=_MANAGE_GUILD),
        _p("gachapon.cosmetic", "gachapon cosmetic", "Dar o quitar cosméticos y objetos", "gachapon cosmetic", admin=_MANAGE_GUILD),
        _p("gachapon.quitar", "gachapon quitar", "Quitar algo a alguien o a todos", "gachapon quitar", admin=_MANAGE_GUILD),
        _p("gachapon.winners", "gachapon winners", "Quién ha ganado el banner", "gachapon winners", admin=_MANAGE_GUILD),
        _p("gachapon.season", "gachapon season", "Fecha de la nueva temporada", "gachapon season", admin=_MANAGE_GUILD),
        _p("presentations.setchannel", "presentations setchannel", "Canal de presentaciones", "presentations setchannel"),
        _p("presentations.complete", "presentations complete", "Marcar a alguien como presentado", "presentations complete"),
        _p("presentations.toggle", "presentations enable / disable", "Activar o quitar la obligación",
           "presentations enable", "presentations disable"),
        _p("presentations.sticky", "presentations sticky", "Mensaje fijo con la plantilla", "presentations sticky"),
        _p("presentations.status", "presentations status", "Ver la configuración", "presentations status"),
        _p("presentations.list", "presentations list", "Quién falta por presentarse", "presentations list"),
        _p("waifu.setplayers", "waifu setplayers", "Elegir los jugadores de la partida", "waifu setplayers"),
        _p("waifu.setpeacefulmode", "waifu setpeacefulmode", "Retirar a alguien durante un año", "waifu setpeacefulmode"),
        _p("waifu.forcedojo", "waifu forcedojo", "Hacer aparecer un dojo", "waifu forcedojo"),
        _p("autogami.chestconfig", "autogami chestconfig", "Emoji para abrir cofres", "autogami chestconfig"),
        _p("autobump.start", "autobump", "Activarlo en un canal", "autobump"),
        _p("autobump.stop", "autobump stop", "Desactivarlo", "autobump stop"),
        _p("autobump.debug", "autobump debug", "Diagnóstico del bump", "autobump debug"),
        _p("ruleboard.config", "ruleboard config", "Editar y publicar las normas", "ruleboard config", admin=_MANAGE_GUILD),
        _p("stickers.set", "stickers set", "Poner un sticker en un canal", "stickers set", admin=_MANAGE_GUILD),
        _p("stickers.remove", "stickers remove", "Quitar un sticker", "stickers remove", admin=_MANAGE_GUILD),
        _p("rrpp.config", "rrpp config", "Panel de RRPP", "rrpp config"),
        _p("rrpp.inspect", "rrpp inspect", "Inspeccionar con los datos de admin (además de los RRPP)", "rrpp inspect"),
    )
}


def module_permissions(module: str) -> list[Permission]:
    return [permission for permission in PERMISSIONS.values() if permission.module == module]


# ---------------------------------------------------------------------------
# Persistencia


class StaffStore:
    """`staff.json`: por servidor, el staff y lo que se ha cambiado respecto a lo normal."""

    def __init__(self, json_path: str = "staff.json") -> None:
        self._path = Path(json_path)
        self._lock = threading.RLock()
        self._state = self._load()

    def _load(self) -> dict[str, Any]:
        state: Any = {}
        if self._path.exists():
            try:
                state = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                state = {}
        if not isinstance(state, dict):
            state = {}
        state.setdefault("guilds", {})
        return state

    def _save(self) -> None:
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def _read(self, guild_id: int, field: str) -> list[Any]:
        return self._state["guilds"].get(str(guild_id), {}).get(field, [])

    def _write(self, guild_id: int, **fields: Any) -> None:
        with self._lock:
            self._state["guilds"].setdefault(str(guild_id), {}).update(fields)
            self._save()

    # -- Quién es staff --

    def users(self, guild_id: int) -> list[int]:
        return list(self._read(guild_id, "users"))

    def roles(self, guild_id: int) -> list[int]:
        return list(self._read(guild_id, "roles"))

    def set_members(self, guild_id: int, users: Iterable[int], roles: Iterable[int]) -> None:
        self._write(guild_id, users=sorted(set(users)), roles=sorted(set(roles)))

    # -- Qué puede cada nivel --

    def allowed(self, guild_id: int, tier: str, key: str) -> bool:
        """Lo que tiene el staff lo tienen también los admins."""
        if key in self._read(guild_id, "staff_on"):
            return True
        return tier == ADMIN and self.admin_extra(guild_id, key)

    def admin_extra(self, guild_id: int, key: str) -> bool:
        """Dado a los admins aparte de lo que tenga el staff."""
        return key in self._read(guild_id, "admin_on")

    def owner_only(self, guild_id: int, key: str) -> bool:
        return not self.allowed(guild_id, ADMIN, key)

    def set_allowed(self, guild_id: int, tier: str, changes: dict[str, bool]) -> None:
        """Activa o desactiva para `tier` los permisos de `changes`; el resto no se toca."""
        field = "admin_on" if tier == ADMIN else "staff_on"
        with self._lock:
            keys = set(self._read(guild_id, field))
            for key, value in changes.items():
                (keys.add if value else keys.discard)(key)
            self._write(guild_id, **{field: sorted(keys)})

    def set_owner_only(self, guild_id: int, changes: dict[str, bool]) -> None:
        """Reserva permisos al dueño; los que dejan de estarlo pasan a los admins."""
        with self._lock:
            reserved = [key for key, value in changes.items() if value]
            released = [key for key, value in changes.items() if not value and self.owner_only(guild_id, key)]
            self.set_allowed(guild_id, STAFF, dict.fromkeys(reserved, False))
            self.set_allowed(guild_id, ADMIN, dict.fromkeys(reserved, False) | dict.fromkeys(released, True))

    # -- Roles que pueden ajustar otros roles --

    def delegations(self, guild_id: int) -> dict[int, list[int]]:
        """Rol que gestiona → roles que puede ajustar."""
        stored = self._read(guild_id, "role_delegations") or {}
        return {int(manager): list(targets) for manager, targets in stored.items()}

    def set_delegation(self, guild_id: int, manager_id: int, target_ids: Iterable[int]) -> None:
        """Deja a `manager_id` ajustar solo `target_ids`; sin ninguno, se le retira."""
        with self._lock:
            stored = {str(manager): targets for manager, targets in self.delegations(guild_id).items()}
            stored.pop(str(manager_id), None)
            if targets := sorted(set(target_ids)):
                stored[str(manager_id)] = targets
            self._write(guild_id, role_delegations=stored)

    def clear_delegations(self, guild_id: int) -> None:
        self._write(guild_id, role_delegations={})


# Las comprobaciones de los módulos solo reciben a la persona, no el bot: por eso el
# almacén es único para todo el proceso.
_store: StaffStore | None = None
_bot_owner_ids: set[int] = set()


def get_store() -> StaffStore:
    global _store
    if _store is None:
        _store = StaffStore()
    return _store


def set_bot_owners(user_ids: Iterable[int]) -> None:
    _bot_owner_ids.clear()
    _bot_owner_ids.update(user_ids)


async def load_owners(bot: Any) -> None:
    """Guarda quién es dueño de Noah (`is_owner` solo lo consulta a Discord la primera vez)."""
    if bot.user is None:
        return
    await bot.is_owner(bot.user)
    set_bot_owners({*(bot.owner_ids or ()), *([bot.owner_id] if bot.owner_id is not None else [])})


# ---------------------------------------------------------------------------
# Comprobaciones


def is_bot_owner(user: discord.abc.User | None) -> bool:
    return user is not None and user.id in _bot_owner_ids


def is_owner(user: discord.abc.User | None) -> bool:
    """Dueño del servidor o de Noah: siempre puede todo (menos lo `bot_owner`, que es del de Noah)."""
    if user is None:
        return False
    if is_bot_owner(user):
        return True
    return isinstance(user, discord.Member) and user.id == user.guild.owner_id


def is_admin(user: discord.abc.User | None, permission: Permission | None = None) -> bool:
    if not isinstance(user, discord.Member):
        return False
    names = permission.admin_perms if permission is not None else _ADMINISTRATOR
    granted = user.guild_permissions
    return any(getattr(granted, name) for name in names)


def is_listed_staff(user: discord.abc.User | None) -> bool:
    """Está en la lista de staff (como persona o por uno de sus roles)."""
    if not isinstance(user, discord.Member) or user.bot:
        return False
    store = get_store()
    if user.id in store.users(user.guild.id):
        return True
    role_ids = set(store.roles(user.guild.id))
    return any(role.id in role_ids for role in user.roles)


def can(user: discord.abc.User | None, key: str) -> bool:
    permission = PERMISSIONS[key]
    if is_bot_owner(user) or (not permission.bot_owner and is_owner(user)):
        return True
    if not isinstance(user, discord.Member):
        return False
    store = get_store()
    if store.allowed(user.guild.id, ADMIN, key) and is_admin(user, permission):
        return True
    return store.allowed(user.guild.id, STAFF, key) and is_listed_staff(user)


def delegated_roles(user: discord.abc.User | None) -> list[discord.Role]:
    """Roles que `user` puede ajustar porque se lo han dado a alguno de los suyos.

    Se compara con el rol que tiene la delegación, no con el más alto de la persona, y cada
    vez: si alguien reordena los roles, uno que quede por encima deja de contar.
    """
    if not isinstance(user, discord.Member) or user.bot:
        return []
    delegations = get_store().delegations(user.guild.id)
    found: set[discord.Role] = set()
    for manager in user.roles:
        for target_id in delegations.get(manager.id, ()):
            target = user.guild.get_role(target_id)
            if target is not None and target < manager:
                found.add(target)
    return sorted(found, reverse=True)


def can_any(user: discord.abc.User | None, module: str) -> bool:
    return any(can(user, permission.key) for permission in module_permissions(module))


def permission_for_usage(usage: str) -> Permission | None:
    """El permiso de una línea de la ayuda (`.noah vc banchannel #canal`), si lo tiene."""
    text = usage.lstrip(".")
    if text.startswith("nachapon"):
        text = "noah gachapon" + text.removeprefix("nachapon")
    best: tuple[int, Permission] | None = None
    for permission in PERMISSIONS.values():
        for command in permission.commands:
            if (text == command or text.startswith(command + " ")) and (best is None or len(command) > best[0]):
                best = (len(command), permission)
    return best[1] if best is not None else None
