"""Apagar Noah sin dejar nada vivo detrás.

`os._exit` mata el proceso del bot y sus hilos, pero NO a los procesos hijos (ffmpeg de
Spotify/TTS, ffprobe de jarvis…). En Windows esos hijos se quedan huérfanos y pueden
mantener abiertos ficheros como `out.log`, de modo que el bucle que relanza el bot no
consigue volver a arrancarlo.

Dos defensas:

* `bind_children_to_process()` (al arrancar): mete el proceso en un *Job Object* de
  Windows con `KILL_ON_JOB_CLOSE`. Cuando el bot muere, por lo que sea (kill, crash,
  cerrar la ventana…), Windows mata también a todos sus hijos.
* `shutdown_bot()` (en `.noah kill`): cierra de forma ordenada (voz, hilos de dibujo,
  conexión con Discord), mata a los hijos que queden, vacía los logs y sale. Si algo se
  cuelga, un temporizador fuerza la salida igualmente.
"""

import asyncio
import logging
import os
import sys
import threading

import psutil
from discord.ext import commands

log = logging.getLogger(__name__)

SHUTDOWN_TIMEOUT = 10.0  # segundos antes de forzar la salida si algo se cuelga
_job_handle = None  # se mantiene abierto mientras viva el proceso; no cerrar


def bind_children_to_process() -> None:
    """Hace que los procesos hijos mueran con el bot (solo Windows)."""
    global _job_handle
    if os.name != "nt" or _job_handle is not None:
        return

    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_ulonglong)
                for name in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job_object_extended_limit_information = 9
        job_object_limit_kill_on_job_close = 0x2000

        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = job_object_limit_kill_on_job_close
        if not kernel32.SetInformationJobObject(
            job,
            job_object_extended_limit_information,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            raise ctypes.WinError(ctypes.get_last_error())

        if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())

        _job_handle = job
    except Exception:  # nunca impedir el arranque por esto
        log.warning("No se pudo atar los procesos hijos al bot", exc_info=True)


def kill_child_processes() -> None:
    """Mata todos los procesos que cuelgan del bot (ffmpeg, ffprobe…)."""
    try:
        children = psutil.Process().children(recursive=True)
    except psutil.Error:
        return

    for child in children:
        try:
            child.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(children, timeout=3)


def _flush_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except (OSError, ValueError):
            pass


def hard_exit(code: int = 0) -> None:
    kill_child_processes()
    logging.shutdown()
    _flush_streams()
    os._exit(code)


def _arm_watchdog(code: int) -> None:
    timer = threading.Timer(SHUTDOWN_TIMEOUT, hard_exit, args=(code,))
    timer.daemon = True
    timer.start()


async def _step(name: str, coro, timeout: float = 3.0) -> None:
    try:
        await asyncio.wait_for(coro, timeout)
    except Exception:
        log.warning("Apagado: falló '%s'", name, exc_info=True)


async def shutdown_bot(bot: commands.Bot, code: int = 0) -> None:
    """Apaga el bot ordenadamente y sale del proceso. No vuelve."""
    _arm_watchdog(code)

    from noah_bot.modules.bot_context import get_bot_context
    from noah_bot.modules.gachapon_cache import shutdown_render_pool

    context = get_bot_context(bot)
    try:
        context.monitor.save()
    except Exception:
        log.warning("Apagado: no se pudo guardar el monitor", exc_info=True)
    try:
        context.message_activity.save(force=True)
        context.voice_social.save(force=True)
    except Exception:
        log.warning("Apagado: no se pudo guardar la actividad de mensajes y voz", exc_info=True)

    # Noah Shell: avisar a los clientes, cerrar el túnel y guardar la actividad.
    shell = getattr(bot, "noah_shell", None)
    if shell is not None:
        await _step("cerrar Noah Shell", shell.stop("Noah se está apagando."))
        try:
            shell.activity.save(force=True)
        except Exception:
            log.warning("Apagado: no se pudo guardar la actividad del shell", exc_info=True)

    # Salir de los canales de voz dispara los `after` que cierran ffmpeg.
    for voice_client in list(bot.voice_clients):
        await _step("desconectar voz", voice_client.disconnect(force=True))

    for state in list(context.spotify_states.values()):
        playback = getattr(state, "playback", None)
        if playback is not None:
            try:
                playback.close()
            except Exception:
                pass

    shutdown_render_pool()
    await _step("cerrar conexión con Discord", bot.close(), timeout=5.0)
    hard_exit(code)
