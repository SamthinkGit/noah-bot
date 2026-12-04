"""Túnel público para Noah Shell: una URL https que funciona desde cualquier sitio.

No hace falta saber la IP del servidor ni abrir puertos. Se prueba, en orden:

1. `cloudflared` (Cloudflare Quick Tunnel, `https://xxxx.trycloudflare.com`).
   Si no está instalado se descarga una vez a `~/.cache/noah-bot/`.
2. `ssh` contra localhost.run (`https://xxxx.lhr.life`), sin cuenta ni claves.
3. Directo: `http://<ip pública>:<puerto>` (necesita el puerto abierto).

`NOAH_SHELL_TUNNEL` fuerza uno (`cloudflared`, `localhost.run`, `none`) y
`NOAH_SHELL_PUBLIC_URL` usa una URL propia (proxy inverso, dominio...).
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import os
import platform
import re
import shutil
import stat
import tarfile
from dataclasses import dataclass
from pathlib import Path

import requests

log = logging.getLogger(__name__)

CACHE_DIR = Path(os.getenv("NOAH_SHELL_CACHE", Path.home() / ".cache" / "noah-bot"))
CLOUDFLARED_BASE = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
CLOUDFLARE_URL = re.compile(r"https://[-a-z0-9]+\.trycloudflare\.com")
LHR_URL = re.compile(r"https://[-a-z0-9.]+\.(?:lhr\.life|localhost\.run)")
START_TIMEOUT = 40.0


class TunnelError(RuntimeError):
    pass


@dataclass(slots=True)
class TunnelInfo:
    url: str
    provider: str
    bind_host: str


def _cloudflared_asset() -> tuple[str, bool] | None:
    """(nombre del fichero de la release, viene en .tgz)."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if machine.startswith("armv7") or machine == "armv6l":
        arch = "arm"
    if arch is None:
        return None
    if system == "linux":
        return f"cloudflared-linux-{arch}", False
    if system == "darwin" and arch in ("amd64", "arm64"):
        return f"cloudflared-darwin-{arch}.tgz", True
    if system == "windows" and arch == "amd64":
        return "cloudflared-windows-amd64.exe", False
    return None


def _download_cloudflared() -> Path | None:
    asset = _cloudflared_asset()
    if asset is None:
        return None
    name, packed = asset
    target = CACHE_DIR / ("cloudflared.exe" if name.endswith(".exe") else "cloudflared")
    if target.exists():
        return target
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    response = requests.get(CLOUDFLARED_BASE + name, timeout=90)
    response.raise_for_status()
    data = response.content
    if packed:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            member = next((m for m in archive.getmembers() if m.name.endswith("cloudflared")), None)
            if member is None:
                return None
            extracted = archive.extractfile(member)
            if extracted is None:
                return None
            data = extracted.read()
    tmp = target.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    tmp.replace(target)
    return target


def _public_ip() -> str | None:
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        with contextlib.suppress(requests.RequestException):
            response = requests.get(url, timeout=6)
            if response.ok and response.text.strip():
                return response.text.strip()
    return None


class Tunnel:
    def __init__(self) -> None:
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self.info: TunnelInfo | None = None

    @staticmethod
    def bind_host() -> str:
        mode = os.getenv("NOAH_SHELL_TUNNEL", "").strip().lower()
        return "0.0.0.0" if mode == "none" else "127.0.0.1"

    async def start(self, port: int) -> TunnelInfo:
        custom = os.getenv("NOAH_SHELL_PUBLIC_URL", "").strip()
        if custom:
            self.info = TunnelInfo(custom.rstrip("/"), "url propia", "127.0.0.1")
            return self.info

        mode = os.getenv("NOAH_SHELL_TUNNEL", "").strip().lower()
        errors: list[str] = []
        if mode in ("", "cloudflared"):
            try:
                return await self._start_cloudflared(port)
            except Exception as error:  # noqa: BLE001
                errors.append(f"cloudflared: {error}")
                await self.stop()
        if mode in ("", "localhost.run", "ssh"):
            try:
                return await self._start_lhr(port)
            except Exception as error:  # noqa: BLE001
                errors.append(f"localhost.run: {error}")
                await self.stop()
        if mode in ("", "none"):
            ip = await asyncio.to_thread(_public_ip)
            if ip:
                self.info = TunnelInfo(f"http://{ip}:{port}", "directo (abre el puerto)", "0.0.0.0")
                return self.info
            errors.append("directo: no se pudo averiguar la IP pública")
        raise TunnelError("; ".join(errors) or "ningún túnel disponible")

    async def _spawn(self, *args: str, pattern: re.Pattern[str], provider: str) -> TunnelInfo:
        self._process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        found: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        tail: list[str] = []

        async def _read() -> None:
            assert self._process is not None and self._process.stdout is not None
            async for raw in self._process.stdout:
                line = raw.decode("utf-8", "replace").strip()
                tail.append(line)
                del tail[:-6]
                match = pattern.search(line)
                if match and not found.done():
                    found.set_result(match.group(0))
            if not found.done():
                found.set_exception(TunnelError(" / ".join(tail[-3:]) or "el proceso terminó"))

        self._reader = asyncio.create_task(_read())
        try:
            url = await asyncio.wait_for(found, START_TIMEOUT)
        except asyncio.TimeoutError as error:
            raise TunnelError("no respondió a tiempo") from error
        self.info = TunnelInfo(url, provider, "127.0.0.1")
        return self.info

    async def _start_cloudflared(self, port: int) -> TunnelInfo:
        binary = shutil.which("cloudflared")
        if binary is None:
            path = await asyncio.to_thread(_download_cloudflared)
            if path is None:
                raise TunnelError("no hay binario para esta plataforma")
            binary = str(path)
        return await self._spawn(
            binary,
            "tunnel",
            "--no-autoupdate",
            "--url",
            f"http://127.0.0.1:{port}",
            pattern=CLOUDFLARE_URL,
            provider="Cloudflare",
        )

    async def _start_lhr(self, port: int) -> TunnelInfo:
        binary = shutil.which("ssh")
        if binary is None:
            raise TunnelError("ssh no está instalado")
        return await self._spawn(
            binary,
            "-T",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ServerAliveInterval=30",
            "-o",
            "ExitOnForwardFailure=yes",
            "-R",
            f"80:127.0.0.1:{port}",
            "nokey@localhost.run",
            pattern=LHR_URL,
            provider="localhost.run",
        )

    @property
    def alive(self) -> bool:
        if self.info is None:
            return False
        return self._process is None or self._process.returncode is None

    async def stop(self) -> None:
        process, self._process = self._process, None
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
        if self._reader is not None:
            self._reader.cancel()
            self._reader = None
        self.info = None
