# Ali aprende de sus llamadas — diseño (12/12/2026)

**Estado: aprobado por Brais el 12/12/2026 (decisiones 1, 2, 4 y 5 como se recomiendan; 3: revisión en Telegram y en Claude Code). Construido: `voz/learning/`; uso en `voz/README.md`.**

Objetivo: cada semana, un informe con lecciones propuestas para el prompt de Ali, sacadas de sus
llamadas reales, sin que nadie tenga que leer cada transcripción. El job **solo informa**: no abre
ramas ni PRs (revisión del 12/12, a petición de Brais). Las lecciones que Brais apruebe las
aplica una sesión de Claude Code en un PR, y publicar sigue siendo el paso manual con
comprobación sha256 de `voz/README.md`.

Fuera de alcance: memoria por cliente (`tasks/pedidos-por-voz-plan.md`), cambios en Dograh y
cambios en el diccionario o el modelo (se proponen en el informe, aparte de las lecciones).

## 1. De dónde salen las llamadas

**Del Postgres de Dograh, no de las notas de llamada.** Comprobado hoy en el servidor (solo
estructura y recuentos, sin leer contenido):

- `workflow_runs` tiene 25 runs (11–12/12): 14 llamadas reales (`mode = 'ari'`) y 11 del Test Chat
  (`mode = 'textchat'`). El bucle solo mira `ari`; el Test Chat son pruebas.
- `logs.conversation`: los turnos `user` / `assistant` / `tool`, solo lo que se llegó a decir (la
  voz corta tras la primera pregunta y lo cortado no entra en el historial).
- `logs.realtime_feedback_events`: `rtf-user-transcription` (texto que oyó Azure),
  `rtf-bot-text` (lo dicho, con `interrupted` y `played_ms` en los runs nuevos),
  `rtf-latency-measured` (`latency_seconds` por turno), `rtf-ttfb-metric` (TTFB por STT, LLM y
  TTS), `rtf-pipeline-error`, `rtf-function-call-*`, `rtf-node-transition`.
- `gathered_context`: `call_disposition`, `nodes_visited`, `tool_results`; `annotations.qa_3`: la
  nota QA; `logs.final_extraction`: lo extraído en End Call.
- `definition_id` de cada run + `workflows.released_definition_id` y
  `workflow_definitions.version_number`: cada llamada se atribuye a su versión del prompt.

Por qué no basta la nota QA del webhook (PR #607): es un resumen (nombre, motivo, tags), sin
turnos, sin latencias y sin interrupciones; además el lead bot no la guarda, solo la envía por
email. Se usa como dato más de cada llamada, no como fuente.

## 2. Dos piezas, con la frontera de los datos personales en medio

```
netcup-nue (host)                                  contenedor Hermes
┌───────────────────────────────┐                  ┌──────────────────────────────────────┐
│ timer semanal (domingo noche) │                  │ cron sin agente (lunes por la mañana)│
│ extraer_semana.py             │  JSON enmascarado │ analizar_semana.py                   │
│  Postgres Dograh (solo lect.) ├─────────────────►│  métricas deterministas              │
│  enmascara tel/nombres/emails │  en el volumen    │  juez LLM por llamada (sin tools)    │
│  nada en crudo sale del host  │  de Hermes        │  síntesis → ≤5 ediciones ancladas    │
└───────────────────────────────┘                  │  guardas → informe a Telegram        │
                                                   └──────────────────────────────────────┘
```

**A. Extractor, en el host** (`voz/learning/extraer_semana.py`, solo biblioteca estándar).
Lo lanza un timer de systemd en netcup-nue, instalado a mano como el resto de `/opt/voz`. Lee con
`docker compose exec postgres psql` dentro de una transacción `READ ONLY` (sin rol nuevo ni
cambios en la base), enmascara y escribe
`/data/hermes/opt-data/voz-learning/entrada/<año>-W<semana>.json` (0640, dueño hermes). Incluye
el sha256 del prompt publicado, para avisar si alguien cambió el prompt en la UI y
`prompt.md` se quedó atrás. Borra las entradas de más de 8 semanas.
Por qué en el host: Hermes no tiene ruta al Postgres de Dograh y no debe tener sus credenciales
ni ver un teléfono en crudo. Así el enmascarado ocurre antes de que nada salga del stack de voz.

**B. Analizador, en Hermes** (`voz/learning/analizar_semana.py`, cron `--no-agent` del store
`default`, como «Prospector — bandeja» o el «SEO técnico»). Un script, no un agente: lo que dice
quien llama es entrada hostil y nunca llega a un modelo que tenga herramientas. Pasos:

1. Métricas deterministas (tabla de la sección 3).
2. Juez por llamada: una llamada a OpenRouter por run, sin herramientas, con el prompt vigente
   como contexto y la transcripción enmascarada entre delimitadores como datos. Devuelve JSON con
   esquema fijo: hallazgos `{tipo, turno, gravedad, explicación}`.
3. Síntesis: una llamada que agrupa los hallazgos de la semana en **como mucho 5 lecciones**. Cada
   lección es una edición anclada a `prompt.md` (`texto_viejo` que aparece una sola vez →
   `texto_nuevo`), con los run ids que la justifican.
4. Guardas (código, no prompt), sección 5. Lo que no las pasa se descarta y sale en el informe.
5. Guarda las lecciones que pasan las guardas, con su evidencia, en
   `/opt/data/voz-learning/salida/<año>-W<semana>.json` dentro del pod. No toca git ni GitHub.
6. El informe va por stdout; Hermes lo entrega a Telegram. Una semana sin llamadas reales no
   imprime nada (silencio, como los otros scripts).

Presupuesto: un job semanal en el store `default` (pool sin límite, no hace cola detrás de
nadie). Con 15–50 llamadas a la semana son ~50 llamadas al modelo: céntimos. Techo de tiempo: el
`HERMES_CRON_MAX_RUNTIME` de siempre.

## 3. Qué busca

| Señal | Cómo | De dónde |
|---|---|---|
| Latencia | turnos > 2,5 s; mediana y p90 por llamada y por semana; qué pieza tarda (STT, LLM o TTS) | `rtf-latency-measured`, `rtf-ttfb-metric` |
| Respuestas largas | > 30 palabras o > 1 pregunta en una respuesta; interrumpida y cuánto sonó | `rtf-bot-text` |
| Preguntas repetidas | la misma pregunta de Ali dos veces en una llamada (solapamiento de palabras ≥ 0,7) | `conversation` |
| Cambio de idioma | idioma de la frase de quien llama ≠ idioma de la respuesta (reutiliza `voz_langdetect.py`) | `conversation` |
| Errores | cualquier `rtf-pipeline-error` | `realtime_feedback_events` |
| Sin siguiente paso | no pasa por End Call, sin extracción, sin pedido y sin «te llamamos»; el juez lo confirma | `nodes_visited`, `final_extraction`, `tool_results` |
| Mal oído | frases sin sentido en contexto, «¿puedes repetir?», respuesta a algo que no se dijo | juez LLM |
| Objeciones sin respuesta | quien llama pone una pega y Ali no la resuelve o deriva | juez LLM |
| Preguntas no cubiertas | lo que preguntan y el prompt no contesta | juez LLM, con el prompt como contexto |

Mal oído y latencia no se arreglan en el prompt: van al informe como propuestas para el
diccionario de Dograh o los modelos, para que Brais decida. Si una pregunta no cubierta necesita
un hecho nuevo (un precio, un plazo), el bucle no escribe el hecho: lo pide en el informe
(«falta en la web/prompt: …»). **Los hechos son del sitio, la prosa es del agente.**

**Qué versiones cuentan.** Las métricas cubren todas las llamadas de la semana; las ediciones
solo salen de llamadas hechas con la versión publicada. Si no, el bucle volvería a proponer lo que
las versiones 5–12 ya arreglaron.

## 4. Salida

**Informe en Telegram** (corto, en español):
- número de llamadas y versión del prompt;
- métricas de la semana frente a la anterior;
- los hallazgos principales, cada uno con su run id y como mucho un fragmento enmascarado de
  ≤ 15 palabras;
- **las lecciones propuestas, numeradas**: la sección donde iría y el fichero que la contiene
  (`voz/agents/biglobster/prompt.md`, la capa de voz, o
  `scripts/whatsapp-lead-bot/negocio/biglobster.md`, las reglas del negocio que comparte con el
  chat), el texto nuevo tal cual (≤ 60 palabras), el porqué y los run ids;
- lo descartado por las guardas, y lo que no es del prompt (diccionario, modelos, hechos que
  faltan);
- un aviso si el prompt publicado no coincide con el que construye
  `voz/agents/build_prompt.py biglobster`.

**Revisión y PR, por personas.** Brais lee el informe y dice qué lecciones se quedan («1 y 3», o
con cambios). Después, en una sesión de Claude Code:
1. se leen las lecciones aprobadas del `salida/<semana>.json` del pod;
2. se vuelve a comprobar cada ancla contra `main`, en el fichero que dice el informe (el de la
   imagen puede ir por detrás); una lección sobre las reglas del negocio cambia también lo que
   dice el chat;
3. se aplican y se abre el PR.

**El repo es público**, así que el PR no lleva ni un fragmento de transcripción, ni siquiera
enmascarado: solo las ediciones, una línea por lección con su porqué en abstracto y los run ids.
Fusionar no publica: publicar en Dograh sigue siendo el paso manual con sha256.

## 5. Seguridad

**Inyección.** No hay agente: el modelo no tiene herramientas y solo devuelve JSON que se valida
contra un esquema. Además, cada edición pasa estas guardas antes de entrar en el informe:
- `texto_viejo` aparece exactamente una vez en `prompt.md`;
- no toca el bloque «Saludo» ni la cabecera;
- añade como mucho 60 palabras;
- **no introduce cifras, €, %, URLs, correos ni teléfonos que no estuvieran en `texto_viejo`**: eso
  frena tanto los hechos inventados como un «di que hay un 90 % de descuento» dictado por
  teléfono;
- no contiene marcas de enmascarado (`[TEL]`, `[NOMBRE]`, `[EMAIL]`) ni ninguna entidad
  enmascarada de la semana;
- cita al menos un run id, y todos existen en la entrada de la semana.

El último filtro es Brais revisando cada diff.

**Datos personales.** Se enmascara en el host, antes de salir:
- el número de origen (caller id);
- secuencias de ≥ 6 dígitos, aunque vayan con espacios o guiones;
- números dictados en palabras: ≥ 4 palabras-número seguidas, en español o en inglés;
- correos;
- nombres: los de `final_extraction` y de la nota QA, sustituidos en todo el texto, más los
  patrones «me llamo / soy / de parte de / my name is / this is X».

Tests con frases sintéticas de cada caso. Riesgo residual: un nombre dicho sin ninguno de esos
patrones. Lo acotan el `data_collection: deny` explícito en cada petición a OpenRouter (con un
modelo que lo admita, comprobado antes con `tasks/openrouter_deny_probe.py`) y que ninguna
transcripción llegue al PR público. Los logs solo llevan recuentos y run ids, nunca texto.

**Credenciales.** No hacen falta nuevas: el job no toca GitHub, así que no hay token de
escritura que proteger. OpenRouter usa `VOZ_OPENROUTER_API_KEY` (la clave de BigLobster para chat y llamadas) y, si falta, la compartida `OPENROUTER_API_KEY` del store `default`. La clave se pone en Coolify y el arranque la copia a `/opt/data/.env` en cada boot (`boot_reconcile.py` §1a), así que un cambio en Coolify llega al fichero con el siguiente reinicio. Es un secreto de nivel 1 (`_ALWAYS_STRIP_KEYS`): ningún proceso hijo la hereda, y el script, que corre como hijo, la lee del fichero.

## 6. Cómo se construye (tras el OK)

1. Spec y código delegados a OpenCode según el `CLAUDE.md` del workspace: el extractor, el
   analizador con sus guardas y los tests (enmascarado, guardas, métricas con runs sintéticos).
   Yo reviso el diff y paso los tests.
2. Primera ejecución sin desplegar: el extractor se lanza a mano en el host; el analizador se
   copia al pod y se ejecuta una vez como `hermes`. Entrada: las 14 llamadas reales del
   11–12/12. Resultado: un informe de muestra para que Brais lo revise. Con las lecciones que
   apruebe, abro el PR desde Claude Code.
3. El job semanal y el timer se dan de alta después, en el siguiente deploy agrupado (el
   analizador viaja en la imagen y boot siembra `voz_learning.sh`, como `prospector_inbox.sh`).

## 7. Decisiones que necesito de Brais

1. **¿Adónde va el informe?** Recomiendo General (perfil `default`); la alternativa es el topic de
   Team (9014).
2. **¿Las ediciones solo de llamadas con la versión publicada?** Recomiendo que sí. Ojo: en la
   primera ejecución eso son 3 llamadas (23–25, v12); las otras 11 entran solo en las métricas.
3. **Dónde se revisan las lecciones — decidido (Brais, 12/12): en los dos sitios.** El informe
   de Telegram trae las lecciones enteras para leerlas y elegir. Una sesión de Claude Code aplica
   las elegidas y abre el PR. El job no abre PRs.
4. **¿Te vale la lectura con una transacción `READ ONLY` con el usuario actual de Postgres?** La
   alternativa es crear un rol de solo lectura en Dograh, que es un cambio en la base.
5. **¿Te vale un timer de systemd en netcup-nue?** Se instala a mano y es fuera de Coolify, como
   el resto de `/opt/voz`; lo instalo cuando lo confirmes.

## 8. Primera ejecución (12/12/2026)

Semana 2026-W50, 14 llamadas reales, `--version-minima 12` (aún no hay llamadas con la v13).
El enmascarado se auditó en el fichero real: ningún resto de 6+ dígitos, números dictados,
correos ni nombres presentados. **Corrió sin juez, por decisión de Brais**: la clave compartida
de OpenRouter de Hermes devolvía 403 «weekly limit». Solo salieron las métricas; las lecciones de
esa semana se revisan luego con `analizar_semana.py --forzar --version-minima 12` cuando la
clave tenga saldo.

