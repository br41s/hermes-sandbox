#!/bin/sh
set -eu

# Render the Asterisk configuration from templates at container start.
#
# Only the variables named in VOZ_SUBST_VARS are expanded. Passing that list to
# envsubst as its SHELL-FORMAT argument is what keeps Asterisk's own dialplan
# variables (${EXTEN}, ${CALLERID(num)}, ${STASISSTATUS}) literal.

VOZ_SUBST_VARS='${ZADARMA_SIP_LOGIN} ${ZADARMA_SIP_PASSWORD} ${ZADARMA_SIP_SERVER} ${VOZ_PUBLIC_IP} ${ARI_PASSWORD} ${DOGRAH_STASIS_APP} ${VOZ_FALLBACK_NUMBER}'

TEMPLATE_DIR=/etc/asterisk/templates
CONF_DIR=/etc/asterisk

missing=0
for name in ZADARMA_SIP_LOGIN ZADARMA_SIP_PASSWORD ZADARMA_SIP_SERVER \
            VOZ_PUBLIC_IP ARI_PASSWORD; do
    # printenv keeps values with spaces or quotes intact (no eval).
    value=$(printenv "$name" || true)
    if [ -z "$value" ]; then
        echo "voz-asterisk: required environment variable $name is not set" >&2
        missing=1
    fi
done
if [ "$missing" -ne 0 ]; then
    exit 1
fi

# Optional at first boot: Dograh generates the Stasis app name only after its
# Asterisk config is saved, and it needs this Asterisk running to do so. Until
# then every call goes to [voz-fallback].
if [ -z "${DOGRAH_STASIS_APP:-}" ]; then
    echo "voz-asterisk: DOGRAH_STASIS_APP is empty; calls go to voz-fallback until it is set" >&2
    DOGRAH_STASIS_APP=voz_unconfigured
fi
export DOGRAH_STASIS_APP
export VOZ_FALLBACK_NUMBER="${VOZ_FALLBACK_NUMBER:-}"

for template in "$TEMPLATE_DIR"/*.template; do
    [ -e "$template" ] || continue
    name=$(basename "$template" .template)
    envsubst "$VOZ_SUBST_VARS" < "$template" > "$CONF_DIR/$name"
done

for file in "$TEMPLATE_DIR"/*; do
    [ -e "$file" ] || continue
    case "$file" in
        *.template) : ;;
        *) cp "$file" "$CONF_DIR/$(basename "$file")" ;;
    esac
done

# Credentials live in these two files.
chmod 600 "$CONF_DIR/pjsip.conf" "$CONF_DIR/ari.conf"

exec "$@"
