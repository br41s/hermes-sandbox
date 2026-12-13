#!/usr/bin/env bash
# Corre olvidar.py dentro de la imagen del api de Dograh, con su base de datos y su MinIO.
# Uso en el servidor: /opt/voz/olvido/olvidar.sh [--aplicar]   (sin --aplicar solo cuenta)
set -euo pipefail
cd /opt/voz
API=$(docker compose ps -q api)
IMG=$(docker inspect -f '{{.Config.Image}}' "$API")
REGISTRO_DIR=/var/lib/voz-olvido
install -d -m 700 "$REGISTRO_DIR"
exec docker run --rm --network "container:$API" \
  --env-file <(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$API") \
  -v /opt/voz/olvido/olvidar.py:/olvido/olvidar.py:ro -v "$REGISTRO_DIR:/registro" \
  --entrypoint sh "$IMG" -c "PYTHONPATH=/app python3 /olvido/olvidar.py --registro /registro/olvido.jsonl $*"
