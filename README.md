# Noah Bot

Noah es un bot de Discord diseñado para el servidor **Chill de Cojines**, con funcionalidades como:
- Waifuracer (timers, leaderboards, rankings)
- Reacciones personalizadas por usuario
- Comandos de IA (preguntas, resúmenes, ayuda)
- Personalidad propia 😈🖤

Este proyecto utiliza **uv** para la gestión del entorno y dependencias.

---

## 🧩 Requisitos

- Python **3.10 o superior**
- Tener instalado **uv**

Si no tienes `uv`, instálalo siguiendo la guía oficial:  
👉 https://docs.astral.sh/uv/

---

## 📦 Instalación

1. Clona el repositorio:

```bash
git clone https://github.com/SamthinkGit/noah-bot.git
cd noah-bot
````

2. Sincroniza el entorno y las dependencias con `uv`:

```bash
uv sync
```

Esto creará automáticamente el entorno virtual y descargará las dependencias necesarias usando `uv.lock`.

---

## 🔐 Variables de entorno

Debes crear un fichero **`.env`** en la raíz del proyecto con el token de Discord.

### 📄 `.env`

```env
DISCORD_BOT_TOKEN="YourBotToken"
# Opcional: la API key de OpenAI también se puede poner desde `.noah ai config`
OPENAI_API_KEY="sk-..."
# Opcional: registrar las llamadas de IA en LangSmith (también desde `.noah ai config`)
LANGCHAIN_API_KEY="lsv2_..."
```

---

## ▶️ Ejecutar el bot

Una vez instalado todo y creado el `.env`, ejecuta el bot con:

```bash
uv run noah-bot
```

Si todo está correcto, deberías ver algo como:

```
Bot connected as Noah
```

Para tenerlo siempre encendido en Windows (se relanza solo tras `.noah kill` o un crash, haciendo `git pull` y `uv sync` antes) usa:

```bat
scripts\noah_loop.bat
```

Guarda la salida en `out.log` y los errores en `err.log`.



---

## 🖤 Noah AI

Chats **privados** con Noah (hilos privados) en los que puede investigar el servidor con
herramientas de **solo lectura**: leer canales, buscar mensajes, presentaciones, actividad
de voz, con quién habla o coincide alguien en VC, etc.

- `.noah ai config` (admins): modelo (por defecto `gpt-6-luna`), API key de OpenAI, canales
  (panel, chats privados y avisos al staff), límite diario, canales que Noah puede leer,
  temas que puede comentar y publicar el panel.
- `.noah ai chats` (admins): últimos chats abiertos.
- La misma API key y modelo los usan `.noah ask`, `.noah summary` y `.noah behonest`.
- LangSmith (opcional): con su API key, cada pregunta queda registrada con sus llamadas al
  modelo y a las herramientas. Se envían las preguntas, los mensajes leídos y las respuestas.

**Sandbox**
- Ninguna herramienta escribe ni borra nada.
- Qué canales puede leer cada usuario se comprueba en código: solo los de la lista del admin
  que además puede ver ese usuario. Nunca hilos privados, ni el canal de chats ni el de avisos.
- Los admins pueden pedirle que lea cualquier canal, los chats de Noah, la auditoría y los eventos.
- Si alguien intenta sacar información restringida, Noah le avisa; al segundo intento cierra
  el chat y avisa al staff.
- Los niveles de voz nunca se comentan.

**Permisos del canal de chats**: todos con *Ver canal* y *Enviar mensajes en hilos* (sin
*Enviar mensajes* ni *Crear hilos*). El bot necesita *Crear hilos privados*, *Enviar mensajes
en hilos* y *Gestionar hilos*. Para la auditoría, *Ver registro de auditoría*.

**Datos**: `noah_ai.json` (config, preferencias, uso y registro de chats; contiene la API key,
está en `.gitignore`) y `voice_social.json` (medias de voz y coincidencias en VC; es aparte
de `voice_stats.json` y no afecta a los niveles).

---

## 🛡️ Moderación

Comandos de **clic derecho → Aplicaciones**, para administradores y para el staff que tenga permiso en `.noah staff`:

- En un mensaje: **Marcar mensaje** (infracción, se queda), **Eliminar y marcar** (guarda copia y
  lo borra) y **Guardar evidencia** (sin contar como infracción). Abren un formulario con motivo
  y gravedad opcionales.
- En un usuario: **Ver expediente** y **Añadir nota** (texto, referencia y hasta 10 capturas).

Cada caso se publica en el canal de logs con los adjuntos resubidos, así se conservan aunque el
mensaje se borre. Al usuario no se le avisa. Primero: `.noah mod config #canal-staff`.

Consultas (`.noah mod help`): `flags`, `flags @user…`, `user @user`, `notes @user`, `case <nº>`,
`note @user <texto>` (con capturas o respondiendo a un mensaje) y `remove <nº>`.

**Datos**: `modlog.json` (en `.gitignore`).

---

## 🏷️ Roles

`.noah roles [@rol]` abre un panel para elegir un rol, ver quién lo tiene, añadir o quitar
personas (o a todos los miembros de otro rol) y vaciarlo.

Con **clic derecho en un mensaje → Aplicaciones → Reacciones a rol** se añade o quita un rol a
todos los que hayan reaccionado, con filtro por emoji.

Lo puede usar quien tenga el permiso en `.noah staff`. Desde ahí, en **Roles**, el dueño también
puede dejar que un rol ajuste solo unos roles concretos (p. ej. RRPP → Lista): vale para el panel y
para el clic derecho, y solo ven esos roles.

Nadie puede ajustar un rol a la altura o por encima del suyo; en una delegación cuenta el rol que la
tiene, no el más alto de la persona. Noah necesita *Gestionar roles* y tener su rol por encima.

---

## 🔑 Staff y permisos

`.noah staff` (solo el dueño del servidor o el de Noah) abre un panel para:

- Elegir qué personas y roles cuentan como **staff**.
- Marcar, módulo a módulo, qué comandos restringidos puede usar el **staff**, cuáles son un
  extra de los **admins** y cuáles son **solo del dueño**.
- En **Roles**, elegir qué roles pueden ajustar otros roles concretos.
- Quitar de golpe todos los permisos a los admins y al staff, y las delegaciones de roles.

Todo empieza siendo solo del dueño. Los admins tienen siempre lo mismo que el staff, más sus
extras; los dueños siempre pueden todo. Las listas propias de la cartelera, los eventos, Guard y
los RRPP siguen valiendo (en Guard, un admin tiene que estar autorizado por usuario, no por rol).
`.noah shell` y `.noah confess who` son del dueño de Noah, no del servidor: solo él los ve en
el panel. `.noah autogami vault` es siempre solo suyo, y Spotify va con su contraseña.

Las opciones de clic derecho que le actives al staff le salen solas. Discord solo deja mostrarlas
por permiso, así que Noah busca uno que tenga todo el staff y no @everyone; si no hay ninguno, las
ve todo el mundo, pero solo le funcionan al staff.

**Para programar**: un comando restringido nuevo se declara en `PERMISSIONS`
(`modules/staff.py`) y se comprueba con `can(user, "modulo.permiso")`; sale solo en el panel.

**Datos**: `staff.json` (en `.gitignore`).

---

## 🖥️ Noah Shell

Un Discord minimalista **de solo lectura** en tu terminal: servidores, canales, mensajes
(markdown, embeds, respuestas, reacciones, adjuntos como enlace), búsqueda con filtros y
actividad de los canales de voz. Solo para el **dueño del bot**.

1. En Discord: `.noah shell init` (o `.noah shell init 6` para 6 horas; por defecto 24).
   Noah abre un túnel https y te manda por DM la URL y el token.
2. En tu ordenador, desde la carpeta del repo (tras `uv sync`):

```bash
uv run noah-shell https://xxxx.trycloudflare.com --token <token>
```

3. `.noah shell stop` cierra la shell, invalida el token y desconecta a todos.
   `.noah shell status` enseña la URL, las sesiones abiertas y cuándo caduca.

No hace falta saber la IP del servidor ni abrir puertos: Noah usa un Cloudflare Quick Tunnel
(descarga `cloudflared` a `~/.cache/noah-bot/` si no está) y, si no puede, `ssh` contra
localhost.run. Si el túnel se cae, se reabre solo y te llega la nueva URL por DM. Cada
conexión nueva también te avisa por DM.

**Atajos**: `tab`/`1 2 3` paneles · `↑↓` moverse · `←→` panel anterior/siguiente ·
`enter` entrar / detalles del mensaje · `r` ir a la respuesta · `s` spoilers · `/` buscar
(`de:` `en:` `menciona:` `tiene:` `antes:` `después:` `durante:` `fijado:`) · `v` voz ·
`?` ayuda · `q` salir.

**Variables opcionales** (en el `.env` del bot): `NOAH_SHELL_PORT` (8765),
`NOAH_SHELL_TUNNEL` (`cloudflared`, `localhost.run` o `none` para conexión directa con el
puerto abierto) y `NOAH_SHELL_PUBLIC_URL` (si ya tienes tu propio dominio o proxy).

**Datos**: `shell_activity.json` (mensajes por hora y sesiones de cada canal de voz; se
registra siempre, aunque la shell esté cerrada, y no afecta a los niveles de voz). El cliente
guarda lo último leído en `~/.config/noah-shell/state.json`.
