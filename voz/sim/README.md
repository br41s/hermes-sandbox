# Simulador de llamadas de Ali

Prueba el prompt de Ali sin llamar por teléfono: un LLM hace de quien llama con un guion, Ali
contesta con su prompt y su modelo reales de Dograh, y los checks deterministas más un juez
puntúan cada conversación. Sirve para probar un cambio del prompt antes de publicarlo.

## Uso

```bash
voz/sim/run.sh
voz/sim/run.sh --only calabazas_sin_web_es
voz/sim/run.sh --prompt voz/agents/biglobster/prompt-borrador.md --runs 3
```

`run.sh` copia los ficheros al servidor, ejecuta el simulador en un contenedor de un solo uso con
la conexión de LLM que ya tiene Dograh (no se manejan claves) y trae el informe.

## Informe

`voz/sim/out/<fecha-hora>/report.md` y `summary.json`; `out/` está en `.gitignore`. Sale con
código 1 si hay algún fallo o la nota del juez baja de 7.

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
