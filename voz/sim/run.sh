#!/usr/bin/env bash
set -euo pipefail

# Ejecuta el simulador de llamadas en el contenedor api de Dograh y trae el informe.
# Uso: voz/sim/run.sh [--prompt FILE] [--only ID ...] [--runs N] [--ali gemini|cascade]
# Sin --prompt, el prompt se construye con voz/agents/build_prompt.py biglobster.

REPO_ROOT=$(git rev-parse --show-toplevel)
SIM_DIR="$REPO_ROOT/voz/sim"
PROMPT=""
PASSED=()

usage() {
  echo "uso: voz/sim/run.sh [--prompt FILE] [--only ID ...] [--runs N] [--ali gemini|cascade] [--caller-model MODELO]" >&2
  echo "  --prompt FILE: un fichero ya construido, p. ej. la salida de voz/agents/build_prompt.py" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prompt) PROMPT="${2:?falta el fichero del prompt}"; shift 2 ;;
    --only) PASSED+=(--only "${2:?falta el id del escenario}"); shift 2 ;;
    --runs) PASSED+=(--runs "${2:?falta el número de pasadas}"); shift 2 ;;
    --ali) PASSED+=(--ali "${2:?falta el backend de Ali}"); shift 2 ;;
    --caller-model) PASSED+=(--caller-model "${2:?falta el modelo de quien llama}"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "argumento desconocido: $1" >&2; usage; exit 2 ;;
  esac
done

# Sin --prompt se construye el fichero que se publica en Dograh: prompt.md lleva la línea
# {{NEGOCIO}} y build_prompt.py la sustituye por las reglas del negocio.
if [[ -z "$PROMPT" ]]; then
  PROMPT="$(mktemp)"
  trap 'rm -f "$PROMPT"' EXIT
  if ! python3 "$REPO_ROOT/voz/agents/build_prompt.py" biglobster --full > "$PROMPT"; then
    echo "no se pudo construir el prompt: voz/agents/build_prompt.py biglobster falló" >&2
    exit 2
  fi
else
  [[ "$PROMPT" = /* ]] || PROMPT="$REPO_ROOT/$PROMPT"
fi

ARGS=""
if [[ ${#PASSED[@]} -gt 0 ]]; then
  for arg in "${PASSED[@]}"; do
    ARGS+=" $(printf '%q' "$arg")"
  done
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
scp -q "$SIM_DIR/simulate.py" "$SIM_DIR/ali_gemini.py" "$SIM_DIR/checks.py" "$SIM_DIR/scenarios.json" "netcup-nue:$RDIR/"
scp -q "$PROMPT" "netcup-nue:$RDIR/prompt.md"

# The redaction runs here; PIPESTATUS keeps ssh's (the simulator's) exit code.
set +e
# Keepalives: the simulator prints nothing until it ends, and an idle connection dropped on the
# way left ssh waiting forever (a 22-call run finished on the server, the local side hung for hours).
ssh -o ServerAliveInterval=30 -o ServerAliveCountMax=6 netcup-nue "bash -lc 'set -o pipefail; cd /opt/voz && API=\$(docker compose ps -q api) && IMG=\$(docker inspect -f \"{{.Config.Image}}\" \$API) && docker run --rm --user \$(id -u):\$(id -g) --network container:\$API --env-file <(docker inspect -f \"{{range .Config.Env}}{{println .}}{{end}}\" \$API) -v $RDIR:/sim --entrypoint sh \$IMG -c \"PYTHONPATH=/app python3 /sim/simulate.py --prompt /sim/prompt.md --out /sim/out${ARGS}\"'" 2>&1 | redact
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
