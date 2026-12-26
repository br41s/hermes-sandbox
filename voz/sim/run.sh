#!/usr/bin/env bash
set -euo pipefail

# Ejecuta el simulador de llamadas en el contenedor api de Dograh y trae el informe.
# Uso: voz/sim/run.sh [--prompt FILE] [--agent NAME] [--company NAME] [--tools LISTA]
#                      [--scenarios FILE] [--hechos FILE] [--feed FILE] [--only ID ...]
#                      [--runs N] [--ali gemini|cascade]
# Sin --prompt, el prompt se construye con voz/agents/build_prompt.py "$AGENT" (biglobster por
# defecto). --company y --tools se pasan tal cual a simulate.py.
# Sin --hechos, los datos de la web ({{initial_context.hechos}}) se construyen con
# scripts/whatsapp-lead-bot/src/facts-cli.js a partir de --feed.

REPO_ROOT=$(git rev-parse --show-toplevel)
SIM_DIR="$REPO_ROOT/voz/sim"
PROMPT=""
AGENT="biglobster"
COMPANY=""
TOOLS=""
SCENARIOS=""
HECHOS=""
FEED=""
PROMPT_TMP=""
SCENARIOS_TMP=""
HECHOS_TMP=""
PASSED=()

# Los ficheros temporales que crea este script se borran al salir (los demas, no).
trap 'rm -f "$PROMPT_TMP" "$HECHOS_TMP" "$SCENARIOS_TMP"' EXIT

usage() {
  echo "uso: voz/sim/run.sh [--prompt FILE] [--agent NAME] [--company NAME] [--tools LISTA] [--scenarios FILE] [--hechos FILE] [--feed FILE] [--only ID ...] [--runs N] [--ali gemini|cascade] [--caller-model MODELO]" >&2
  echo "  --prompt FILE: un fichero ya construido, p. ej. la salida de voz/agents/build_prompt.py" >&2
  echo "  --agent NAME: agente cuyo prompt se construye sin --prompt (por defecto biglobster)" >&2
  echo "  --company NAME: empresa a la que llama quien llama (por defecto BigLobster)" >&2
  echo "  --tools LISTA: herramientas de Ali separadas por comas (por defecto registrar_pedido,consultar_web)" >&2
  echo "  --scenarios FILE: escenarios JSON locales (por defecto scenarios.json del repo)" >&2
  echo "  --hechos FILE: los datos de la web ya construidos (la salida de src/facts-cli.js)" >&2
  echo "  --feed FILE: el feed JSON del cliente; sin --hechos, los datos se construyen con facts-cli.js" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prompt) PROMPT="${2:?falta el fichero del prompt}"; shift 2 ;;
    --agent) AGENT="${2:?falta el nombre del agente}"; shift 2 ;;
    --company) COMPANY="${2:?falta el nombre de la empresa}"; shift 2 ;;
    --tools) TOOLS="${2:?falta la lista de herramientas}"; shift 2 ;;
    --scenarios) SCENARIOS="${2:?falta el fichero de escenarios}"; shift 2 ;;
    --hechos) HECHOS="${2:?falta el fichero de los datos de la web}"; shift 2 ;;
    --feed) FEED="${2:?falta el fichero del feed}"; shift 2 ;;
    --only) PASSED+=(--only "${2:?falta el id del escenario}"); shift 2 ;;
    --runs) PASSED+=(--runs "${2:?falta el número de pasadas}"); shift 2 ;;
    --ali) PASSED+=(--ali "${2:?falta el backend de Ali}"); shift 2 ;;
    --caller-model) PASSED+=(--caller-model "${2:?falta el modelo de quien llama}"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "argumento desconocido: $1" >&2; usage; exit 2 ;;
  esac
done

# Sin --prompt se construye lo que ve la llamada: build_prompt.py pone las reglas del negocio en la
# línea {{NEGOCIO}}, o, si el prompt las recibe en llamada ({{initial_context.reglas}}), el mismo
# fichero de negocio/ que manda el pre-call cuando la web del cliente no tiene reglas.
if [[ -z "$PROMPT" ]]; then
  PROMPT="$(mktemp)"
  PROMPT_TMP="$PROMPT"
  if ! python3 "$REPO_ROOT/voz/agents/build_prompt.py" "$AGENT" --full --con-reglas > "$PROMPT"; then
    echo "no se pudo construir el prompt: voz/agents/build_prompt.py $AGENT falló" >&2
    exit 2
  fi
else
  [[ "$PROMPT" = /* ]] || PROMPT="$REPO_ROOT/$PROMPT"
fi

if [[ -n "$SCENARIOS" ]]; then
  [[ "$SCENARIOS" = /* ]] || SCENARIOS="$REPO_ROOT/$SCENARIOS"
fi

# Los datos de la web ({{initial_context.hechos}}): el fichero dado, o la salida de facts-cli.js
# sobre el feed del cliente. Sin ninguno de los dos, Ali corre sin datos de la web.
if [[ -z "$HECHOS" ]]; then
  if [[ -n "$FEED" ]]; then
    [[ "$FEED" = /* ]] || FEED="$REPO_ROOT/$FEED"
    if command -v node >/dev/null 2>&1; then
      HECHOS="$(mktemp)"
      HECHOS_TMP="$HECHOS"
      if ! node "$REPO_ROOT/scripts/whatsapp-lead-bot/src/facts-cli.js" "$FEED" --pricing > "$HECHOS"; then
        echo "no se pudieron construir los datos de la web: facts-cli.js falló con $FEED" >&2
        exit 2
      fi
    else
      echo "aviso: sin node no se pueden construir los datos de la web de $FEED; Ali no los tendrá" >&2
    fi
  else
    echo "aviso: sin --hechos ni --feed, Ali no tendrá los datos de la web" >&2
  fi
else
  [[ "$HECHOS" = /* ]] || HECHOS="$REPO_ROOT/$HECHOS"
fi

# The simulator's arguments go in a file, one per line, read by argparse (`@/sim/args.txt`): no
# quoting survives this script's three shells (ssh, bash -lc '…', sh -c "…") once a value has an
# accent, which printf %q turns into $'…' and the single quotes break («Ferretería Martínez»).
SIM_ARGS=()
if [[ ${#PASSED[@]} -gt 0 ]]; then
  SIM_ARGS+=("${PASSED[@]}")
fi
if [[ -n "$HECHOS" ]]; then
  SIM_ARGS+=(--hechos /sim/hechos.txt)
fi
if [[ -n "$COMPANY" ]]; then
  SIM_ARGS+=(--company "$COMPANY")
fi
if [[ -n "$TOOLS" ]]; then
  SIM_ARGS+=(--tools "$TOOLS")
fi
if [[ -n "$SCENARIOS" ]]; then
  SIM_ARGS+=(--scenarios /sim/escenarios.json)
fi
ARGS_FILE="$(mktemp)"
if [[ ${#SIM_ARGS[@]} -gt 0 ]]; then  # an empty array trips set -u on macOS's bash 3.2
  for arg in "${SIM_ARGS[@]}"; do
    if [[ "$arg" == *$'\n'* ]]; then
      echo "un argumento del simulador no puede tener saltos de línea" >&2
      exit 2
    fi
  done
  printf '%s\n' "${SIM_ARGS[@]}" > "$ARGS_FILE"
fi

# Redact secret-shaped values (not keywords) from the output and the downloaded report: the
# container gets the api's whole env, so a traceback could carry a value.
REDACT='s#(://[^/\s:@]+:)[^@\s]+@#$1***@#g; s/sk-[A-Za-z0-9_-]{10,}/sk-***/g; s/AIza[0-9A-Za-z_-]{20,}/AIza***/g; s/(Bearer\s+)[A-Za-z0-9._~+\/-]{10,}=*/$1***/gi; s/([A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|DSN)[A-Za-z0-9_]*\s*[=:]\s*["\x27]?)[^\s,"\x27&]+/$1***/gi'
redact() { perl -pe "$REDACT"; }

# A private folder per run (mktemp: 0700, owned by the ssh user). The container runs with the api's
# whole env, so the scripts it executes must not sit where anyone else on the server can write.
# The folder stays in /tmp (no rm from here); the server clears /tmp on reboot.
RDIR=$(ssh netcup-nue 'mktemp -d /tmp/voz-sim.XXXXXX')
ssh netcup-nue "mkdir -m 700 $RDIR/out"
scp -q "$SIM_DIR/simulate.py" "$SIM_DIR/ali_gemini.py" "$SIM_DIR/checks.py" "$SIM_DIR/scenarios.json" "$REPO_ROOT/voz/dograh/voz_region.py" "netcup-nue:$RDIR/"
scp -q "$PROMPT" "netcup-nue:$RDIR/prompt.md"
scp -q "$ARGS_FILE" "netcup-nue:$RDIR/args.txt"
if [[ -n "$HECHOS" ]]; then
  scp -q "$HECHOS" "netcup-nue:$RDIR/hechos.txt"
fi
if [[ -n "$SCENARIOS" ]]; then
  scp -q "$SCENARIOS" "netcup-nue:$RDIR/escenarios.json"
fi

# The redaction runs here; PIPESTATUS keeps ssh's (the simulator's) exit code.
set +e
# Keepalives: the simulator prints nothing until it ends, and an idle connection dropped on the
# way left ssh waiting forever (a 22-call run finished on the server, the local side hung for hours).
ssh -o ServerAliveInterval=30 -o ServerAliveCountMax=6 netcup-nue "bash -lc 'set -o pipefail; cd /opt/voz && API=\$(docker compose ps -q api) && IMG=\$(docker inspect -f \"{{.Config.Image}}\" \$API) && docker run --rm --user \$(id -u):\$(id -g) --network container:\$API --env-file <(docker inspect -f \"{{range .Config.Env}}{{println .}}{{end}}\" \$API) -v $RDIR:/sim --entrypoint sh \$IMG -c \"PYTHONPATH=/app python3 /sim/simulate.py --prompt /sim/prompt.md --out /sim/out @/sim/args.txt\"'" 2>&1 | redact
STATUS=${PIPESTATUS[0]}
set -e

STAMP=$(ssh netcup-nue "ls -1 $RDIR/out 2>/dev/null | sort | tail -n 1" || true)
if [[ -n "$STAMP" ]]; then
  mkdir -p "$SIM_DIR/out"
  scp -q -r "netcup-nue:$RDIR/out/$STAMP" "$SIM_DIR/out/"
  perl -pi -e "$REDACT" "$SIM_DIR/out/$STAMP"/*
  echo "$SIM_DIR/out/$STAMP/report.md"
else
  echo "no hay informe en $RDIR/out" >&2
fi

exit "$STATUS"
