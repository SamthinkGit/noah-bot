# Archivo

Comandos retirados de Noah. No se importan ni se registran: el código se guarda
aquí por si algún día se quieren recuperar.

| Comando | Archivos | Datos (no versionados) |
| --- | --- | --- |
| `.noah gochi` | `commands/gochi.py`, `modules/noah_gochi.py`, `modules/noah_gochi_ai.py` | `noah_gochi.json` |
| `.noah relics` | `commands/relics.py`, `modules/relics_game.py` | `noah_relics.json` |
| `.noah rrpp claim` · `.nrc` · `summary` · `top` · `guide` (puntos RRPP) | `commands/rrpp_points.py`, `modules/rrpp_points_store.py` | `rrpp.json` (claves `claims`, `announced_levels`, `next_claim_id`, `levels/logs/spam_channel_id`) |
| `.noah rrpp quote` | `commands/rrpp_quote.py` | `rrpp.json` (clave `emoji`) |

Para reactivar uno: devuelve sus archivos a `src/noah_bot/commands` y
`src/noah_bot/modules`, vuelve a añadir su manager en `modules/bot_context.py` y su
`register_*_commands` en `commands/noah.py` (y la fila en `NOAH_HELP_ROWS`).

### RRPP

`.noah rrpp inspect` y `.noah rrpp config` siguen activos, y también el aviso a los RRPP
cuando alguien reacciona a una cita RRPP que ya existía. El store (`modules/rrpp.py`)
carga y guarda `rrpp.json` entero, así que los claims antiguos no se pierden.

- **Puntos**: mueve `commands/rrpp_points.py` a `src/noah_bot/commands`, devuelve el
  contenido de `modules/rrpp_points_store.py` a `RrppStore` (sus instrucciones están
  arriba del archivo), llama a `register_rrpp_points_commands(bot, rrpp_group)` en
  `commands/noah.py` y vuelve a poner en el panel de `config` los canales de niveles,
  logs y claims (`set_named_channel`). Los botones Rechazar/Restaurar de los logs
  antiguos vuelven a responder en cuanto se registra `RrppReviewButton`.
- **Quote**: mueve `commands/rrpp_quote.py` a `src/noah_bot/commands` y llama a
  `register_rrpp_quote_command(rrpp)` al final de `register_rrpp_commands`.
