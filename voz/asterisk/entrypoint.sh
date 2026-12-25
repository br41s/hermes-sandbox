#!/bin/sh
set -eu

# Render the Asterisk configuration from templates at container start.
#
# Only the variables named in VOZ_SUBST_VARS are expanded. Passing that list to
# envsubst as its SHELL-FORMAT argument is what keeps Asterisk's own dialplan
# variables (${EXTEN}, ${CALLERID(num)}, ${STASISSTATUS}) literal.

VOZ_SUBST_VARS='${ZADARMA_SIP_LOGIN} ${ZADARMA_SIP_PASSWORD} ${ZADARMA_SIP_SERVER} ${TWILIO_SIP_SIGNALING_CIDRS} ${VOZ_PUBLIC_IP} ${VOZ_TLS_HOST} ${ARI_PASSWORD} ${DOGRAH_STASIS_APP} ${VOZ_FALLBACK_NUMBER}'

TEMPLATE_DIR=/etc/asterisk/templates
CONF_DIR=/etc/asterisk
TLS_PEM="$CONF_DIR/tls/voz.pem"

missing=0
for name in VOZ_PUBLIC_IP ARI_PASSWORD; do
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

# Two independent inbound lines, each one optional: Zadarma (we register out
# to it) and Twilio (it dials us, identified by IP). A half-configured Zadarma
# line is a mistake, not a choice, so it aborts instead of being ignored.
zadarma_set=0
zadarma_missing=
for name in ZADARMA_SIP_LOGIN ZADARMA_SIP_PASSWORD ZADARMA_SIP_SERVER; do
    value=$(printenv "$name" || true)
    if [ -z "$value" ]; then
        zadarma_missing="$zadarma_missing $name"
    else
        zadarma_set=$((zadarma_set + 1))
    fi
done

zadarma_enabled=0
if [ "$zadarma_set" -eq 3 ]; then
    zadarma_enabled=1
elif [ "$zadarma_set" -gt 0 ]; then
    echo "voz-asterisk: Zadarma line incomplete; missing:$zadarma_missing" >&2
    exit 1
else
    echo "voz-asterisk: Zadarma line disabled (no credentials)" >&2
fi

twilio_cidrs=$(printenv TWILIO_SIP_SIGNALING_CIDRS || true)
twilio_enabled=0
if [ -n "$twilio_cidrs" ]; then
    twilio_enabled=1
else
    echo "voz-asterisk: Twilio line disabled (TWILIO_SIP_SIGNALING_CIDRS empty)" >&2
fi

# WhatsApp calls: a public name and its certificate. A certificate that is not
# there yet only leaves this line off; the phone lines must keep starting.
whatsapp_enabled=0
if [ -z "$(printenv VOZ_TLS_HOST || true)" ]; then
    echo "voz-asterisk: WhatsApp line disabled (VOZ_TLS_HOST empty)" >&2
elif [ ! -r "$TLS_PEM" ]; then
    echo "voz-asterisk: WhatsApp line disabled ($TLS_PEM missing or unreadable)" >&2
else
    whatsapp_enabled=1
fi

if [ "$zadarma_enabled" -eq 0 ] && [ "$twilio_enabled" -eq 0 ] && [ "$whatsapp_enabled" -eq 0 ]; then
    echo "voz-asterisk: no phone line configured" >&2
    exit 1
fi

# envsubst expands unset variables to nothing and warns, so every optional
# variable is exported with an explicit empty value instead.
export ZADARMA_SIP_LOGIN="${ZADARMA_SIP_LOGIN:-}"
export ZADARMA_SIP_PASSWORD="${ZADARMA_SIP_PASSWORD:-}"
export ZADARMA_SIP_SERVER="${ZADARMA_SIP_SERVER:-}"
export TWILIO_SIP_SIGNALING_CIDRS="${TWILIO_SIP_SIGNALING_CIDRS:-}"
export VOZ_TLS_HOST="${VOZ_TLS_HOST:-}"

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

# A disabled line still needs its file to exist, because pjsip.conf includes it
# unconditionally: overwrite the rendered file with a single comment.
if [ "$zadarma_enabled" -eq 0 ]; then
    echo '; Zadarma disabled: no configuration' > "$CONF_DIR/pjsip_zadarma.conf"
fi
if [ "$twilio_enabled" -eq 0 ]; then
    echo '; Twilio disabled: no configuration' > "$CONF_DIR/pjsip_twilio.conf"
fi
if [ "$whatsapp_enabled" -eq 0 ]; then
    echo '; WhatsApp disabled: no configuration' > "$CONF_DIR/pjsip_whatsapp.conf"
fi

# Credentials live in these four files.
chmod 600 "$CONF_DIR/pjsip.conf" "$CONF_DIR/pjsip_zadarma.conf" \
          "$CONF_DIR/pjsip_twilio.conf" "$CONF_DIR/ari.conf"

exec "$@"
