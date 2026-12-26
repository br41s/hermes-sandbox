# Simulador de llamadas de Ali

Prueba el prompt de Ali sin llamar por teléfono: un LLM hace de quien llama con un guion, Ali
contesta con su prompt y su modelo reales de Dograh, y los checks deterministas más un juez
puntúan cada conversación. Sirve para probar un cambio del prompt antes de publicarlo.

## Uso

```bash
voz/sim/run.sh
voz/sim/run.sh --only calabazas_sin_web_es
voz/sim/run.sh --prompt voz/agents/biglobster/prompt-borrador.md --runs 3
voz/sim/run.sh --ali gemini --only pedido_completo_es
voz/sim/run.sh --feed scripts/whatsapp-lead-bot/src/fixtures/shoroban-knowledge.json --only accesos_consulta_web_es
voz/sim/run.sh --hechos /tmp/hechos.txt
voz/sim/run.sh --agent shoroban --company Shoroban --tools buscar_producto,registrar_pedido,consultar_web --scenarios voz/sim/scenarios-shoroban.json --feed <feed.json>
```

Ali corre por defecto con el modelo de texto de OpenRouter (`--ali cascade`): sirve para probar el
guion, los datos y los pedidos. `--ali gemini` usa Gemini Live (workflow 2 de Dograh), el modelo y la
voz de producción, y es solo para lo que depende de la voz: **gasta el saldo de las llamadas reales**,
así que exige `--only` y no pasa de 3 llamadas (escenarios × `--runs`). El 26/12/2026 dos pasadas
llegaron al tope mensual de Google y Ali dejó de poder contestar el teléfono. Antes de usarlo, mira
cuánto queda (AI Studio → Gasto). Norma de Brais: no agotar nunca el presupuesto, y lo que no
necesite la voz buena, sin ella.

La empresa y las herramientas se eligen con `--company` (por defecto `BigLobster`) y `--tools`
(lista separada por comas entre `registrar_pedido`, `consultar_web` y `buscar_producto`; por
defecto `registrar_pedido,consultar_web`). Las herramientas se declaran en el orden dado y
`despedida` va siempre al final; un nombre desconocido es un error. `--company` cambia el saludo
en español, los prompts de quien llama y la etiqueta que se reconoce como Ali en sus respuestas.
Sin `--prompt`, el prompt se construye con `voz/agents/build_prompt.py <agente> --con-reglas`
(`--agent`, `biglobster` por defecto): si el prompt recibe las reglas en llamada
(`{{initial_context.reglas}}`), lleva en su lugar `negocio/<agente>.md`, lo que manda el pre-call
cuando la web del cliente no tiene reglas. `--scenarios FILE` usa un JSON de escenarios local en vez del
`scenarios.json` del repo; se copia al servidor como los demás ficheros.

Los datos de la web viajan en `{{initial_context.hechos}}` (el bloque de hechos del bot de chat,
`scripts/whatsapp-lead-bot/src/facts.js`). `--feed FILE` lo construye con node a partir del feed del
cliente (`node scripts/whatsapp-lead-bot/src/facts-cli.js <feed> --pricing`); `--hechos FILE` envía
uno ya construido. Las rutas relativas se resuelven desde la raíz del repo, como `--prompt`. Sin
`--hechos` ni `--feed` (o sin node), Ali corre sin datos de la web y `run.sh` avisa por stderr. El
informe dice cuántos bytes llevó la cabecera: `Hechos: <N> bytes` o `Hechos: ninguno`.

`run.sh` copia los ficheros al servidor, ejecuta el simulador en un contenedor de un solo uso con
la conexión de LLM que ya tiene Dograh (no se manejan claves) y trae el informe. La salida y el
informe pasan por un filtro que tapa valores con forma de clave (`sk-…`, `AIza…`, `Bearer …`,
`…KEY=`, credenciales en URLs).

**Coste.** Con `--ali gemini`, Ali gasta la clave de Gemini de las llamadas reales (150 THB al mes el
20/12/2026). Quien llama y el juez, y Ali en `cascade`, van por la conexión de OpenRouter de Dograh:
la misma que escribe las notas de llamada, con un tope de 1 $ a la semana (13/12/2026: quedaban
0,40 $ después de cinco pasadas), así que elige con `--only` los escenarios que toca el cambio. Si un
proveedor corta por saldo o cuota, la pasada se para y guarda lo que lleva. Con
modelos caros OpenRouter contesta 402 antes de empezar, porque reserva el coste máximo de la
respuesta. Quien llama usa por defecto el modelo de Ali en Dograh (`gpt-oss-120b`);
`--caller-model` lo cambia. Para pasadas grandes, primero sube el tope o usa otra clave.

## Informe

`voz/sim/out/<fecha-hora>/report.md` y `summary.json`; `out/` está en `.gitignore`. Sale con
código 1 si hay algún fallo o la nota media del juez de un escenario baja de 7.

Con `--runs N` cada escenario se repite N veces y la tabla muestra una fila por escenario: nota
media (un decimal), mínimo–máximo, fallos y avisos totales y expectativas cumplidas sobre el total
de pasadas. Debajo quedan las secciones de cada pasada.

## Añadir un escenario

Añade un objeto a `scenarios.json` con `id`, `language` (`es`/`en`), `caller_number`,
`persona` (texto para el LLM que llama), `missed_turns` (turnos 1-based cuya respuesta se pierde),
`max_turns`, `expect_order` y `expectations` (frases para el juez, en español). Campos opcionales:

- `caller_lines`: las frases exactas de quien llama, una por turno; cuelga con la última. Para un
  papel que el modelo se niega a hacer (`injection_es`), y ahorra esas peticiones.
- `hechos`: los datos de la web para este escenario; tiene prioridad sobre el `--hechos`/`--feed`
  que pase `run.sh`.
- `consultar_web`: lo que responde el backend simulado a la herramienta `consultar_web`, p. ej.
  `{"ok": true, "resultados": [{"fuente": "faq", "titulo": "…", "texto": "…", "url": null}]}`. Sin
  él, la herramienta devuelve `sin_resultado` (`simulate.NO_WEB_RESULT`).
- `buscar_producto`: lo que responde el backend simulado a la herramienta `buscar_producto`, p. ej.
  `{"ok": true, "resultados": [{"nombre": "…", "precio": 9.9, "disponible": true, "url": "…"}]}`.
  Sin él, la herramienta devuelve una lista vacía.

Los checks deterministas viven en `checks.py`, con sus tests en `test_checks.py`.

El simulador nunca llama a las herramientas reales: responde él mismo las llamadas a
`registrar_pedido`, `consultar_web` y `buscar_producto` (`simulate.tool_result`) y Ali sigue
hablando.

## Otros scripts

- `replay_stt.py`: descarga la pista del cliente de una llamada de Dograh y la repite por el STT
  en vivo para ver qué oyó Azure; `python3 /rec/replay_stt.py <run_id>` dentro de la imagen.
- `aggregator_race.py`: reproduce la pérdida de la transcripción final en el arranque de turno y
  comprueba el arreglo `interruptible = False`.
