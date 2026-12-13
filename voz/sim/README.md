# Simulador de llamadas de Ali

Prueba el prompt de Ali sin llamar por teléfono: un LLM hace de quien llama con un guion, Ali
contesta con su prompt y su modelo reales de Dograh, y los checks deterministas más un juez
puntúan cada conversación. Sirve para probar un cambio del prompt antes de publicarlo.

## Uso

```bash
voz/sim/run.sh
voz/sim/run.sh --only calabazas_sin_web_es
voz/sim/run.sh --prompt voz/agents/biglobster/prompt-borrador.md --runs 3
voz/sim/run.sh --ali cascade
```

Ali corre por defecto sobre Gemini Live (`--ali gemini`, workflow 2 de Dograh): el mismo modelo y la
misma voz que en producción. `--ali cascade` la pasa al modelo de texto de OpenRouter, como antes.

`run.sh` copia los ficheros al servidor, ejecuta el simulador en un contenedor de un solo uso con
la conexión de LLM que ya tiene Dograh (no se manejan claves) y trae el informe. La salida y el
informe pasan por un filtro que tapa valores con forma de clave (`sk-…`, `AIza…`, `Bearer …`,
`…KEY=`, credenciales en URLs).

**Coste.** Con `--ali gemini`, Ali gasta la clave de Gemini (plan gratuito mientras dure), pero
quien llama y el juez van por la conexión de OpenRouter de Dograh: la misma que escribe las notas de
llamada, con un tope de 1 $ a la semana (13/12/2026: quedaban 0,40 $ después de cinco pasadas). Con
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
`max_turns`, `expect_order` y `expectations` (frases para el juez, en español). Los checks
deterministas viven en `checks.py`, con sus tests en `test_checks.py`.

El simulador nunca llama a la herramienta real de pedidos: responde él mismo la llamada a
`registrar_pedido` y Ali sigue hablando.

## Otros scripts

- `replay_stt.py`: descarga la pista del cliente de una llamada de Dograh y la repite por el STT
  en vivo para ver qué oyó Azure; `python3 /rec/replay_stt.py <run_id>` dentro de la imagen.
- `aggregator_race.py`: reproduce la pérdida de la transcripción final en el arranque de turno y
  comprueba el arreglo `interruptible = False`.
