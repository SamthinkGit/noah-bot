@echo off
rem Mantiene a Noah encendido: si se apaga (.noah kill, crash...), actualiza y lo relanza.
rem Uso: doble clic o "scripts\noah_loop.bat" desde la carpeta del repo.
setlocal
cd /d "%~dp0.."

rem Logs en UTF-8 y sin buffer, para que se vean al momento.
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
set PYTHONUNBUFFERED=1

:loop
call :cleanup
echo [%date% %time%] Starting bot...
rem Redireccion de cmd, no de PowerShell: Out-File bloquea el log en exclusiva y, si queda
rem algo vivo de la ejecucion anterior, el siguiente arranque no puede abrirlo.
uv run noah-bot >> out.log 2>> err.log
echo [%date% %time%] Bot stopped (code %errorlevel%). Updating repo...
git pull
uv sync
echo Restarting...
timeout /t 3 /nobreak >nul
goto loop

:cleanup
rem Mata restos de ejecuciones anteriores del bot (y el PowerShell del lanzador antiguo)
rem que sigan agarrando out.log / err.log.
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.Name -match '^(python|pythonw|noah-bot|uv|powershell)\.exe$' -and $_.CommandLine -match 'noah[-_]bot' } | ForEach-Object { Write-Host ('Killing leftover ' + $_.Name + ' (' + $_.ProcessId + ')'); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
exit /b 0
