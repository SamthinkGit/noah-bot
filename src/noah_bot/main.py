import os
import traceback

from dotenv import load_dotenv

from noah_bot.bootreport import BootReporter

# discord y los comandos se importan dentro de las funciones: si algo falla al
# importarlos, el informe de arranque (privado por Discord) también lo cuenta.


def load_token() -> str:
    load_dotenv()
    token = os.getenv("DISCORD_BOT_TOKEN")

    if not token:
        raise RuntimeError("DISCORD_BOT_TOKEN not found in .env")

    return token


def create_intents():
    import discord

    intents = discord.Intents.default()
    intents.message_content = True
    intents.members = True
    intents.voice_states = True
    return intents


def create_bot():
    from discord.ext import commands

    from noah_bot.commands import register_commands
    from noah_bot.modules.bot_context import create_bot_context

    bot = commands.Bot(command_prefix=".", intents=create_intents())
    bot.noah_context = create_bot_context()
    register_commands(bot)
    return bot


def _attach_report(bot, report: BootReporter) -> None:
    started = False

    @bot.listen("on_ready")
    async def _boot_report_ready() -> None:
        nonlocal started
        report.mark_ready()
        if not started:
            started = True
            bot.loop.create_task(report.heartbeat())


def main() -> None:
    token = load_token()
    report = BootReporter(token)
    report.install()
    try:
        bot = create_bot()
        _attach_report(bot, report)
        bot.run(token)
    except KeyboardInterrupt:
        raise
    except BaseException as error:
        if not isinstance(error, SystemExit) or error.code not in (0, None):
            report.crash(type(error).__name__, traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
