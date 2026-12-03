"""Informe de arranque y de errores por mensaje privado de Discord.

Para cuando no hay acceso a la consola del servidor donde corre el bot. Solo usa la
biblioteca estándar y la API REST de Discord con el token del bot, así que funciona
aunque el bot no llegue a conectarse (o ni siquiera a importar sus comandos).

Sin configurar nada, los fallos salen en el canal donde se juega al gachapon (el del
último banner) y, si no se puede, por privado a quien es dueño de la aplicación del bot.
Con NOAH_REPORT_CHANNEL_ID en el .env, en ese canal. El «arrancado» va solo por privado
(para no llenar el canal de juego en cada reinicio).

- Al arrancar bien: versión (commit), Python y lo que ha tardado.
- Si el arranque falla: la traza completa del error, en un .txt adjunto.
- Si en 3 minutos no ha llegado a conectarse: qué está haciendo cada hilo en ese momento.
- Si después se queda colgado (el bucle del bot sin responder 60 s): lo mismo.
- Errores que se registren mientras funciona (agrupados, como mucho uno cada minuto).

Además, cada informe con traza se manda a ntfy.sh (servicio público de notificaciones,
sin registro; los mensajes se borran solos en unas horas), al tema NTFY_TOPIC, para poder
leerlo desde fuera de Discord. Antes se borran el token y cualquier variable del
entorno que parezca secreta.

NOAH_BOOT_REPORT=0 en el .env lo apaga.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import platform
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

API = "https://discord.com/api/v10"
READY_TIMEOUT = 180  # s sin conectarse -> informe de cuelgue
LOOP_STALL = 60  # s con el bucle del bot sin responder -> informe de cuelgue
ERROR_EVERY = 60  # s entre informes de errores en marcha
STATE_FILE = Path(".noah_boot_report")  # para no repetir la misma traza en bucle

NTFY_URL = "https://ntfy.sh"
NTFY_TOPIC = "noah-bot-trazas-4662c3493e18186d"
SECRET_HINTS = ("TOKEN", "KEY", "SECRET", "PASSWORD", "PASS", "WEBHOOK", "COOKIE", "AUTH")

log = logging.getLogger(__name__)


def _redact(text: str, extra: tuple[str, ...] = ()) -> str:
    """Quita el token y los valores de variables del entorno que parezcan secretas."""
    secrets = [v for k, v in os.environ.items() if any(h in k.upper() for h in SECRET_HINTS) and len(v) >= 8]
    for value in sorted({*secrets, *[e for e in extra if e and len(e) >= 8]}, key=len, reverse=True):
        text = text.replace(value, "[oculto]")
    return text


def send_outside(title: str, text: str) -> bool:
    """Manda la traza a ntfy.sh (fuera de Discord). Si es larga, va como archivo adjunto."""
    try:
        body = text.encode("utf-8", "replace")
        headers = {"Title": title.encode("ascii", "ignore").decode()[:200] or "Noah", "User-Agent": "noah-bot"}
        if len(body) > 3500:
            headers["Filename"] = "traza.txt"
        req = urllib.request.Request(f"{NTFY_URL}/{NTFY_TOPIC}", data=body, method="PUT" if "Filename" in headers else "POST",
                                     headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read()
        return True
    except Exception as exc:
        print(f"[bootreport] no se pudo mandar la traza fuera de Discord: {exc!r}", file=sys.stderr)
        return False


def _git_version() -> str:
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%h %s"], capture_output=True, text=True, timeout=5,
                             cwd=Path(__file__).resolve().parents[2])
        return out.stdout.strip() or "desconocida"
    except Exception:
        return "desconocida"


def _all_stacks() -> str:
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = []
    for ident, frame in sys._current_frames().items():
        parts.append(f"--- Hilo {names.get(ident, ident)} ---\n" + "".join(traceback.format_stack(frame)))
    return "\n".join(parts)


class _Ring(logging.Handler):
    """Guarda las últimas líneas del registro y avisa de los errores."""

    def __init__(self, reporter: "BootReporter") -> None:
        super().__init__(logging.INFO)
        self.reporter = reporter
        self.lines: collections.deque[str] = collections.deque(maxlen=120)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:
            return
        self.lines.append(line)
        if record.levelno >= logging.ERROR and not record.name.startswith(__name__):
            self.reporter.queue_error(line)


class BootReporter:
    def __init__(self, token: str) -> None:
        self.token = token
        self.enabled = os.getenv("NOAH_BOOT_REPORT", "1") != "0"
        self.started = time.monotonic()
        self.ready = threading.Event()
        self.version = _git_version()
        self.ring = _Ring(self)
        self.loop_beat = time.monotonic()
        self.loop_alive = False
        self._channel: str | None = os.getenv("NOAH_REPORT_CHANNEL_ID") or None
        self._dm: str | None = None
        self._errors: list[str] = []
        self._errors_lock = threading.Lock()
        self._last_error_sent = 0.0
        self._stall_reported = False

    # -- envío ------------------------------------------------------------------

    def _request(self, method: str, path: str, body: bytes | None = None, content_type: str = "application/json") -> Any:
        req = urllib.request.Request(API + path, data=body, method=method, headers={
            "Authorization": f"Bot {self.token}",
            "User-Agent": "DiscordBot (noah-bot, 1.0)",
            "Content-Type": content_type,
        })
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = resp.read()
        return json.loads(data) if data else None

    @staticmethod
    def _game_channels() -> list[str]:
        """Canales con banners del gachapon (el último primero), leídos de gachapon.json."""
        try:
            state = json.loads(Path("gachapon.json").read_text("utf-8"))
        except Exception:
            return []
        out: list[str] = []
        for guild in (state.get("guilds") or {}).values():
            for banner in reversed((guild or {}).get("banners") or []):
                cid = str(banner.get("channel_id") or "")
                if cid and cid not in out:
                    out.append(cid)
        return out

    def _post(self, channel: str, text: str, attachment: str | None, name: str) -> None:
        payload = {"content": text[:1900], "allowed_mentions": {"parse": []}}
        if attachment is None:
            self._request("POST", f"/channels/{channel}/messages", json.dumps(payload).encode())
            return
        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
            f"Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"{name}\"\r\n"
            f"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        ).encode() + attachment.encode("utf-8", "replace") + f"\r\n--{boundary}--\r\n".encode()
        self._request("POST", f"/channels/{channel}/messages", body, f"multipart/form-data; boundary={boundary}")

    def _owner_dm(self) -> str | None:
        if self._dm:
            return self._dm
        app = self._request("GET", "/oauth2/applications/@me")
        owner = (app.get("team") or {}).get("owner_user_id") or (app.get("owner") or {}).get("id")
        if not owner:
            return None
        dm = self._request("POST", "/users/@me/channels", json.dumps({"recipient_id": str(owner)}).encode())
        self._dm = dm["id"]
        return self._dm

    def send(self, text: str, attachment: str | None = None, name: str = "noah-traza.txt", *, public: bool = True) -> None:
        """Manda un mensaje (y un .txt con todo, si hay): al canal del gachapon (o el del .env) y,
        si no se puede, por privado al dueño del bot. Con `public=False`, solo por privado.
        No lanza nunca."""
        if not self.enabled:
            return
        text = _redact(text, (self.token,))
        if attachment is not None:
            attachment = _redact(attachment, (self.token,))
            send_outside(f"{text.splitlines()[0][:120]} ({self.version})", text + "\n\n" + attachment)
        targets: list[str] = []
        if public:
            targets = [self._channel] if self._channel else self._game_channels()[:3]
        for channel in targets:
            try:
                self._post(channel, text, attachment, name)
                self._channel = channel  # este funciona: a partir de ahora, aquí
                return
            except Exception as exc:
                print(f"[bootreport] no se pudo mandar al canal {channel}: {exc!r}", file=sys.stderr)
        try:
            dm = self._owner_dm()
            if dm:
                self._post(dm, text, attachment, name)
        except Exception as exc:  # sin red, token malo…: que no tumbe nada
            print(f"[bootreport] no se pudo mandar el informe: {exc!r}", file=sys.stderr)

    def _header(self) -> str:
        return (f"Versión: {self.version}\nPython {platform.python_version()} · {platform.system()} {platform.release()}"
                f" · {os.cpu_count()} núcleos · PID {os.getpid()}\n"
                f"Lleva {time.monotonic() - self.started:.0f} s en marcha")

    def _context(self) -> str:
        return self._header() + "\n\n=== Últimas líneas del registro ===\n" + "\n".join(self.ring.lines)

    def _seen_recently(self, key: str) -> bool:
        """La misma traza ya se mandó hace menos de 15 min (el servidor reinicia en bucle)."""
        try:
            state = json.loads(STATE_FILE.read_text("utf-8")) if STATE_FILE.exists() else {}
        except Exception:
            state = {}
        now = time.time()
        if now - state.get(key, 0) < 900:
            return True
        state = {k: v for k, v in state.items() if now - v < 3600}
        state[key] = now
        try:
            STATE_FILE.write_text(json.dumps(state), "utf-8")
        except Exception:
            pass
        return False

    # -- enganches ----------------------------------------------------------------

    def install(self) -> None:
        root = logging.getLogger()
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)
        root.addHandler(self.ring)
        previous = sys.excepthook

        def _hook(kind, value, tb) -> None:
            self.crash("Error sin capturar", "".join(traceback.format_exception(kind, value, tb)))
            previous(kind, value, tb)

        sys.excepthook = _hook
        threading.excepthook = lambda args: self.queue_error(
            f"Error en el hilo {args.thread.name if args.thread else '?'}:\n"
            + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
        threading.Thread(target=self._watchdog, name="bootreport", daemon=True).start()

    def crash(self, title: str, trace: str) -> None:
        if self._seen_recently("crash:" + trace[-400:]):
            return
        last = trace.strip().splitlines()[-1] if trace.strip() else "?"
        self.send(f"❌ **Noah no ha podido arrancar** · {title}\n```\n{last[:600]}\n```\n-# Traza completa en el adjunto.",
                  trace + "\n\n" + self._context())

    def mark_ready(self) -> None:
        if self.ready.is_set():
            return
        self.ready.set()
        took = time.monotonic() - self.started
        self.send(f"✅ **Noah arrancado** en {took:.0f} s\n-# {self.version} · Python {platform.python_version()}", public=False)

    def queue_error(self, text: str) -> None:
        with self._errors_lock:
            if len(self._errors) < 20:
                self._errors.append(text)

    async def heartbeat(self) -> None:
        """Corre dentro del bucle del bot: si deja de latir, el bucle está bloqueado."""
        import asyncio

        self.loop_alive = True
        while True:
            self.loop_beat = time.monotonic()
            await asyncio.sleep(5)

    def _watchdog(self) -> None:
        if not self.ready.wait(READY_TIMEOUT):
            if not self._seen_recently("noready"):
                self.send(f"⏳ **Noah lleva {READY_TIMEOUT // 60} min sin conectarse a Discord.**\n-# Lo que hace cada hilo, en el adjunto.",
                          self._context() + "\n\n=== Hilos ===\n" + _all_stacks(), "noah-cuelgue.txt")
            self.ready.wait()
        while True:
            time.sleep(10)
            if self.loop_alive and time.monotonic() - self.loop_beat > LOOP_STALL:
                if not self._stall_reported:
                    self._stall_reported = True
                    self.send(f"🧊 **Noah se ha quedado colgado** (el bot lleva más de {LOOP_STALL} s sin responder).\n-# Lo que hace cada hilo, en el adjunto.",
                              self._context() + "\n\n=== Hilos ===\n" + _all_stacks(), "noah-cuelgue.txt")
            else:
                self._stall_reported = False
            with self._errors_lock:
                errors, due = self._errors, time.monotonic() - self._last_error_sent >= ERROR_EVERY
                if errors and due:
                    self._errors = []
            if errors and due:
                self._last_error_sent = time.monotonic()
                first = errors[0].strip().splitlines()[-1][:300]
                self.send(f"⚠️ **{len(errors)} error(es) en Noah**\n```\n{first}\n```\n-# Detalle en el adjunto.",
                          "\n\n".join(errors) + "\n\n" + self._context(), "noah-errores.txt")
