import asyncio
from dataclasses import dataclass, field

from discord.ext import commands

from noah_bot.modules.ai import AiResponder
from noah_bot.modules.ai_settings import AiSettingsStore
from noah_bot.modules.autogami import AutogamiTokenStore
from noah_bot.modules.billboard import BillboardStore
from noah_bot.modules.confessions import ConfessionsStore
from noah_bot.modules.council import CouncilStore
from noah_bot.modules.daily_stats import DailyStatsManager
from noah_bot.modules.discord_formatter import UserEmojiManager
from noah_bot.modules.gachapon import GachaponStore
from noah_bot.modules.guard import GuardStore
from noah_bot.modules.leaderboard import Leaderboard
from noah_bot.modules.modlog import ModlogStore
from noah_bot.modules.monitor import MonitorStore
from noah_bot.modules.presentations import PresentationsStore
from noah_bot.modules.rrpp import RrppStore
from noah_bot.modules.rules import RulesStore
from noah_bot.modules.sports import SportsStore
from noah_bot.modules.stickers import StickersStore
from noah_bot.modules.spotify_player import (
    SpotifyAccessStore,
    SpotifyGuildState,
    SpotifyPlayer,
)
from noah_bot.modules.steallist import StealList
from noah_bot.modules.tts import TTSVoiceStore
from noah_bot.modules.voice_manager import VoiceManager
from noah_bot.modules.voice_social import VoiceSocialStore
from noah_bot.modules.message_activity import MessageActivityStore
from noah_bot.modules.waifu_game import WaifuGameManager


@dataclass(slots=True)
class BotContext:
    leaderboard: Leaderboard = field(default_factory=Leaderboard)
    emoji_manager: UserEmojiManager = field(default_factory=UserEmojiManager)
    ai_responder: AiResponder = field(default_factory=AiResponder)
    steallist: StealList = field(default_factory=StealList)
    autogami_tokens: AutogamiTokenStore = field(default_factory=AutogamiTokenStore)
    voice_manager: VoiceManager = field(default_factory=VoiceManager)
    voice_social: VoiceSocialStore = field(default_factory=VoiceSocialStore)
    message_activity: MessageActivityStore = field(default_factory=MessageActivityStore)
    ai_settings: AiSettingsStore = field(default_factory=AiSettingsStore)
    tts_voices: TTSVoiceStore = field(default_factory=TTSVoiceStore)
    presentations: PresentationsStore = field(default_factory=PresentationsStore)
    guard: GuardStore = field(default_factory=GuardStore)
    rrpp: RrppStore = field(default_factory=RrppStore)
    confessions: ConfessionsStore = field(default_factory=ConfessionsStore)
    billboard: BillboardStore = field(default_factory=BillboardStore)
    sports: SportsStore = field(default_factory=SportsStore)
    council: CouncilStore = field(default_factory=CouncilStore)
    monitor: MonitorStore = field(default_factory=MonitorStore)
    modlog: ModlogStore = field(default_factory=ModlogStore)
    rules: RulesStore = field(default_factory=RulesStore)
    stickers: StickersStore = field(default_factory=StickersStore)
    gachapon: GachaponStore = field(default_factory=GachaponStore)
    waifu_manager: WaifuGameManager = field(
        default_factory=lambda: WaifuGameManager(json_path="waifu_game.json")
    )
    daily_stats: DailyStatsManager = field(default_factory=DailyStatsManager)
    spotify_player: SpotifyPlayer = field(default_factory=SpotifyPlayer)
    spotify_access: SpotifyAccessStore = field(default_factory=SpotifyAccessStore)
    spotify_states: dict[int, SpotifyGuildState] = field(default_factory=dict)
    spotify_mirror_tasks: dict[int, asyncio.Task] = field(default_factory=dict)
    autobump_tasks: dict[int, asyncio.Task] = field(default_factory=dict)
    autogami_claim_messages: dict[int, int] = field(default_factory=dict)
    autogami_chest_messages: dict[int, str] = field(default_factory=dict)
    tts_greet_sessions: dict[int, int] = field(default_factory=dict)
    timeit_sessions: dict[int, float] = field(default_factory=dict)
    latest_time_it: float | None = None


def create_bot_context() -> BotContext:
    context = BotContext()
    # Los módulos de IA antiguos usan la misma API key y modelo que Noah AI.
    context.ai_responder.attach_settings(context.ai_settings)
    return context


def get_bot_context(bot: commands.Bot) -> BotContext:
    context = getattr(bot, "noah_context", None)
    if context is None:
        raise RuntimeError("Bot context has not been initialized.")
    return context


def is_guard_active(bot: commands.Bot, guild_id: int | None) -> bool:
    """Indica si el protocolo de contingencia está activo en el servidor."""
    if guild_id is None:
        return False
    return get_bot_context(bot).guard.is_active(guild_id)
