"""Convierte objetos de discord.py en JSON para Noah Shell (solo lectura)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import discord

CHANNEL_MENTION = re.compile(r"<#(\d+)>")
ROLE_MENTION = re.compile(r"<@&(\d+)>")
USER_MENTION = re.compile(r"<@!?(\d+)>")
REPLY_SNIPPET = 140


def iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


def color_hex(color: discord.Colour | None) -> str | None:
    if color is None or color.value == 0:
        return None
    return f"#{color.value:06x}"


def _avatar(user: discord.abc.User) -> str | None:
    with_avatar = getattr(user, "display_avatar", None)
    return str(with_avatar.url) if with_avatar is not None else None


def user_dict(user: discord.abc.User | None, guild: discord.Guild | None = None) -> dict[str, Any]:
    if user is None:
        return {"id": "0", "name": "desconocido", "username": "desconocido", "color": None, "bot": False}
    member = user if isinstance(user, discord.Member) else (guild.get_member(user.id) if guild else None)
    shown = member or user
    return {
        "id": str(user.id),
        "name": shown.display_name,
        "username": user.name,
        "color": color_hex(member.color) if member is not None else None,
        "bot": bool(user.bot),
        "avatar": _avatar(shown),
        "owner": bool(guild is not None and guild.owner_id == user.id),
    }


def _emoji_text(emoji: Any) -> str:
    if isinstance(emoji, str):
        return emoji
    name = getattr(emoji, "name", None)
    if getattr(emoji, "id", None):
        return f":{name}:"
    return str(name or emoji)


def _embed_dict(embed: discord.Embed) -> dict[str, Any]:
    raw = embed.to_dict()
    return {
        "type": raw.get("type"),
        "title": raw.get("title"),
        "url": raw.get("url"),
        "description": raw.get("description"),
        "color": f"#{raw['color']:06x}" if isinstance(raw.get("color"), int) else None,
        "author": (raw.get("author") or {}).get("name"),
        "provider": (raw.get("provider") or {}).get("name"),
        "fields": [
            {"name": field.get("name", ""), "value": field.get("value", ""), "inline": bool(field.get("inline"))}
            for field in raw.get("fields", [])
        ],
        "footer": (raw.get("footer") or {}).get("text"),
        "timestamp": raw.get("timestamp"),
        "image": (raw.get("image") or {}).get("url"),
        "thumbnail": (raw.get("thumbnail") or {}).get("url"),
        "video": (raw.get("video") or {}).get("url"),
    }


def _mention_maps(guild: discord.Guild | None, text: str, message: discord.Message | None = None) -> dict[str, Any]:
    users: dict[str, dict[str, Any]] = {}
    channels: dict[str, str] = {}
    roles: dict[str, dict[str, Any]] = {}
    if message is not None:
        for user in message.mentions:
            users[str(user.id)] = {"name": getattr(user, "display_name", user.name), "color": None}
    for match in USER_MENTION.finditer(text):
        uid = match.group(1)
        if uid in users or guild is None:
            continue
        member = guild.get_member(int(uid))
        if member is not None:
            users[uid] = {"name": member.display_name, "color": color_hex(member.color)}
    if guild is not None:
        for match in CHANNEL_MENTION.finditer(text):
            channel = guild.get_channel_or_thread(int(match.group(1)))
            if channel is not None:
                channels[match.group(1)] = channel.name
        for match in ROLE_MENTION.finditer(text):
            role = guild.get_role(int(match.group(1)))
            if role is not None:
                roles[match.group(1)] = {"name": role.name, "color": color_hex(role.color)}
    return {"users": users, "channels": channels, "roles": roles}


def message_dict(message: discord.Message) -> dict[str, Any]:
    guild = message.guild
    content = message.content or ""
    system = None
    if message.type not in (discord.MessageType.default, discord.MessageType.reply):
        try:
            system = message.system_content
        except Exception:  # noqa: BLE001 - system_content falla con tipos nuevos
            system = None

    reference = None
    if message.reference is not None and message.type == discord.MessageType.reply:
        resolved = message.reference.resolved
        if isinstance(resolved, discord.Message):
            snippet = (resolved.content or "").replace("\n", " ")
            if not snippet and resolved.attachments:
                snippet = "[adjunto]"
            elif not snippet and resolved.embeds:
                snippet = "[embed]"
            reference = {
                "message_id": str(resolved.id),
                "channel_id": str(resolved.channel.id),
                "author": user_dict(resolved.author, guild),
                "content": snippet[:REPLY_SNIPPET],
            }
        else:
            reference = {
                "message_id": str(message.reference.message_id or ""),
                "channel_id": str(message.reference.channel_id or ""),
                "author": None,
                "content": "mensaje original borrado",
            }

    forwarded = None
    snapshots = getattr(message, "message_snapshots", None) or []
    if snapshots:
        snap = snapshots[0]
        forwarded = {
            "content": getattr(snap, "content", "") or "",
            "attachments": [a.filename for a in getattr(snap, "attachments", [])],
            "embeds": [_embed_dict(e) for e in getattr(snap, "embeds", [])],
        }

    mention_text = content + "".join(
        (e.description or "") + "".join(f.value or "" for f in e.fields) for e in message.embeds
    )
    thread = getattr(message, "thread", None)

    return {
        "id": str(message.id),
        "channel_id": str(message.channel.id),
        "guild_id": str(guild.id) if guild else None,
        "created_at": iso(message.created_at),
        "edited_at": iso(message.edited_at),
        "author": user_dict(message.author, guild),
        "webhook": message.webhook_id is not None,
        "content": content,
        "system": system,
        "pinned": message.pinned,
        "reference": reference,
        "forwarded": forwarded,
        "mentions": _mention_maps(guild, mention_text, message),
        "mention_everyone": message.mention_everyone,
        "attachments": [
            {
                "filename": a.filename,
                "url": a.url,
                "size": a.size,
                "content_type": a.content_type,
                "width": a.width,
                "height": a.height,
                "spoiler": a.is_spoiler(),
                "description": a.description,
            }
            for a in message.attachments
        ],
        "embeds": [_embed_dict(e) for e in message.embeds],
        "stickers": [s.name for s in message.stickers],
        "reactions": [{"emoji": _emoji_text(r.emoji), "count": r.count} for r in message.reactions],
        "thread": {"id": str(thread.id), "name": thread.name, "count": thread.message_count} if thread else None,
        "poll": _poll_dict(message),
    }


def _poll_dict(message: discord.Message) -> dict[str, Any] | None:
    poll = getattr(message, "poll", None)
    if poll is None:
        return None
    try:
        return {
            "question": str(poll.question),
            "answers": [{"text": a.text or "", "votes": a.vote_count} for a in poll.answers],
            "closed": bool(poll.is_finalised()),
        }
    except Exception:  # noqa: BLE001
        return {"question": str(getattr(poll, "question", "encuesta")), "answers": [], "closed": False}


CHANNEL_KIND = {
    discord.ChannelType.text: "text",
    discord.ChannelType.news: "news",
    discord.ChannelType.voice: "voice",
    discord.ChannelType.stage_voice: "stage",
    discord.ChannelType.forum: "forum",
    discord.ChannelType.media: "forum",
    discord.ChannelType.public_thread: "thread",
    discord.ChannelType.private_thread: "thread",
    discord.ChannelType.news_thread: "thread",
}


def channel_dict(channel: Any) -> dict[str, Any]:
    kind = CHANNEL_KIND.get(channel.type, "other")
    data: dict[str, Any] = {
        "id": str(channel.id),
        "name": channel.name,
        "kind": kind,
        "position": getattr(channel, "position", 0),
        "topic": getattr(channel, "topic", None),
        "nsfw": bool(getattr(channel, "nsfw", False)),
        "last_message_id": str(channel.last_message_id) if getattr(channel, "last_message_id", None) else None,
        "category_id": str(channel.category_id) if getattr(channel, "category_id", None) else None,
    }
    if kind in ("voice", "stage"):
        data["members"] = [
            {"id": str(m.id), "name": m.display_name, "color": color_hex(m.color)} for m in channel.members
        ]
        data["user_limit"] = getattr(channel, "user_limit", 0)
        data["bitrate"] = getattr(channel, "bitrate", 0)
    if kind == "thread":
        data["parent_id"] = str(channel.parent_id) if channel.parent_id else None
        data["archived"] = bool(getattr(channel, "archived", False))
        data["message_count"] = getattr(channel, "message_count", None)
    return data


def channels_tree(guild: discord.Guild) -> list[dict[str, Any]]:
    """Categorías en orden de Discord, con sus canales y los hilos activos de cada uno."""
    threads: dict[int, list[discord.Thread]] = {}
    for thread in guild.threads:
        if not thread.archived and thread.parent_id is not None:
            threads.setdefault(thread.parent_id, []).append(thread)

    result: list[dict[str, Any]] = []
    for category, channels in guild.by_category():
        items = []
        for channel in channels:
            if isinstance(channel, discord.CategoryChannel):
                continue
            data = channel_dict(channel)
            children = sorted(threads.get(channel.id, []), key=lambda t: t.id, reverse=True)[:8]
            data["threads"] = [channel_dict(t) for t in children]
            items.append(data)
        result.append(
            {
                "id": str(category.id) if category else None,
                "name": category.name if category else None,
                "channels": items,
            }
        )
    return result


def member_dict(member: discord.Member) -> dict[str, Any]:
    return {
        "id": str(member.id),
        "name": member.display_name,
        "username": member.name,
        "color": color_hex(member.color),
        "bot": member.bot,
        "top_role": member.top_role.name if member.top_role and not member.top_role.is_default() else None,
        "joined_at": iso(member.joined_at),
    }
