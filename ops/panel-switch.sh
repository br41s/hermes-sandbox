#!/usr/bin/env bash
# Moves hermes.biglobster.top from the old dashboard (hermes:9119, deprecated upstream) to the gateway
# that already serves app.biglobster.top (hermes:9120), and back. It runs on the server, from the Mac:
#
#     ssh netcup-nue bash -s check < ops/panel-switch.sh    # changes nothing
#     ssh netcup-nue bash -s on    < ops/panel-switch.sh
#     ssh netcup-nue bash -s off   < ops/panel-switch.sh    # the way back, in seconds
#
# No deploy and no restart: one Traefik file, whose routers win over the ones Coolify puts on the
# container, and one marker on the volume, so the order sweep asks the same process that answers the
# customers (scripts/bl_order_sweep.py; the locks between the two are per process). `on` checks the
# address through Traefik and undoes itself if anything answers differently. Runbook: ops/README.md.
set -euo pipefail

TRAEFIK_FILE="${TRAEFIK_DIR:-/data/coolify/proxy/dynamic}/hermes-panel.yaml"
MARKER="${HERMES_DATA_DIR:-/data/hermes/opt-data}/panel-on-gateway"
PROXY="${PROXY_ADDRESS:-127.0.0.1:443}"
PANEL=hermes.biglobster.top
APP=app.biglobster.top

# What customers and other servers call keeps this address: orders, e-mails, WordPress and Google point
# at it. The owner's pages go to the app's address, because sign-in there only works on its own host.
# A new public route outside these paths needs a line here (tests/ops/test_panel_switch_fork.py).
routes() {
    cat <<'YAML'
# Written by ops/panel-switch.sh (br41s/hermes-sandbox). Delete this file to go back to the dashboard.
http:
  routers:
    hermes-panel-public:
      rule: "Host(`hermes.biglobster.top`) && (Path(`/conectar`) || PathPrefix(`/conectar/`) || PathPrefix(`/api/bl/`) || Path(`/api/status`))"
      priority: 100200
      entryPoints: [https]
      service: hermes-panel-gateway
      tls:
        certResolver: letsencrypt
    hermes-panel-owner:
      rule: "Host(`hermes.biglobster.top`)"
      priority: 100100
      entryPoints: [https]
      middlewares: [hermes-panel-kanban, hermes-panel-to-app]
      service: noop@internal
      tls:
        certResolver: letsencrypt
  middlewares:
    hermes-panel-kanban:
      redirectRegex:
        regex: "^https?://[^/]+/kanban/?([?].*)?$"
        replacement: "https://app.biglobster.top/?abrir=kanban"
    hermes-panel-to-app:
      redirectRegex:
        regex: "^https?://[^/]+/(.*)$"
        replacement: "https://app.biglobster.top/${1}"
  services:
    hermes-panel-gateway:
      loadBalancer:
        servers:
          - url: "http://hermes:9120"
YAML
}

# "<status> <Location>" of a path on a host, asked to this server's Traefik rather than to Cloudflare.
ask() { # host path
    curl -sk -o /dev/null -m 10 -w '%{http_code} %{redirect_url}' \
        --connect-to "$1:443:$PROXY" "https://$1$2" || true
}

expect() { # what path wanted
    local got
    got="$(ask "$PANEL" "$2")"
    if [ "${got% }" = "$3" ]; then echo "  ok   $1"; else echo "  FAIL $1: $2 answered '${got% }', wanted '$3'"; return 1; fi
}

moved() {
    local bad=0
    expect "customers' page (without a link it says expired)" /conectar 403 || bad=1
    expect "machine calls reach Hermes (an unsigned one is refused)" /api/bl/chat/registry 401 || bad=1
    expect "status probe" /api/status 200 || bad=1
    expect "Control goes to the app" /control "302 https://$APP/control" || bad=1
    expect "Kanban goes to the app" /kanban "302 https://$APP/?abrir=kanban" || bad=1
    return $bad
}

undo() { rm -f "$TRAEFIK_FILE" "$MARKER"; }

case "${1:-}" in
    check)
        if [ -e "$TRAEFIK_FILE" ]; then echo "$PANEL: on the gateway"; moved; else echo "$PANEL: on the old dashboard"; fi
        ;;
    on)
        app="$(ask "$APP" /api/status)"
        if [ "${app% }" != 200 ]; then
            echo "$APP answered '${app% }', not 200: the gateway is not serving. Nothing changed." >&2
            exit 1
        fi
        routes > "$TRAEFIK_FILE.tmp"
        mv "$TRAEFIK_FILE.tmp" "$TRAEFIK_FILE"
        touch "$MARKER"
        for _ in 1 2 3 4 5 6 7 8 9 10; do  # Traefik reads the file within a second or two
            sleep "${WAIT_SECONDS:-2}"
            if result="$(moved)"; then echo "$result"; echo "$PANEL is on the gateway."; exit 0; fi
        done
        undo
        echo "$result"
        echo "Undone: $PANEL is back on the old dashboard." >&2
        exit 1
        ;;
    off)
        undo
        echo "$PANEL is back on the old dashboard."
        ;;
    *)
        echo "usage: panel-switch.sh check|on|off" >&2
        exit 2
        ;;
esac
