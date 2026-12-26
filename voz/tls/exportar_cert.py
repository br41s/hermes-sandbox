#!/usr/bin/env python3
"""Hands Traefik's certificate for the voice server's name to Asterisk.

Meta only sends WhatsApp calls to a SIP server whose TLS certificate is valid
for its name. Coolify's Traefik already gets and renews that certificate
(``voz-cert.yaml``), so root's cron runs this every day: it reads the
certificate from Traefik's ``acme.json``, checks it, writes key and chain to
``/opt/voz/tls/voz.pem`` and reloads pjsip, all only when it changed.

One file for both, so a reload never meets a new key with an old certificate.
It is ``root:999`` 0640 (999 is the container's ``asterisk`` group). Nothing here
prints the key.

Prints one line. Exit codes: 0 up to date or renewed, 1 anything else, with the
file in use left as it was.
"""

import base64
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile

# health: allow HX005 -- host script run by root, never imported by Hermes
ACME = os.environ.get("VOZ_ACME_JSON", "/data/coolify/proxy/acme.json")
# health: allow HX005 -- host script run by root, never imported by Hermes
DIR = os.environ.get("VOZ_TLS_DIR", "/opt/voz/tls")
# health: allow HX005 -- host script run by root, never imported by Hermes
ENV = os.environ.get("VOZ_ENV_FILE", "/opt/voz/.env")
RESOLVER = "letsencrypt"
CONTAINER = "voz-asterisk-1"
ASTERISK_GID = 999  # the asterisk user inside voz-asterisk:22.12.0
HOST_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
PEM_RE = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.DOTALL)
UN_DIA = 86400


class Fallo(Exception):
    """Su texto se imprime: nunca lleva la clave."""


def leer_host(ruta: str) -> str:
    """``VOZ_TLS_HOST`` del ``.env`` del stack, el mismo valor que lee Asterisk."""
    try:
        with open(ruta, encoding="utf-8") as fichero:
            valores = [linea.split("=", 1)[1].strip().strip("\"'") for linea in fichero if linea.startswith("VOZ_TLS_HOST=")]
    except OSError as exc:
        raise Fallo(f"no se puede leer {ruta} ({type(exc).__name__})") from None
    host = valores[-1] if valores else ""
    if not HOST_RE.match(host):
        raise Fallo(f"{ruta} no tiene un VOZ_TLS_HOST válido")
    return host


def buscar_pem(acme: str, host: str) -> bytes:
    """La clave y la cadena de ``host``, en un solo PEM, tal como las guarda Traefik."""
    try:
        with open(acme, encoding="utf-8") as fichero:
            certificados = json.load(fichero)[RESOLVER]["Certificates"] or []
        for entrada in certificados:
            dominio = entrada.get("domain") or {}
            if host in [dominio.get("main"), *(dominio.get("sans") or [])]:
                clave, cadena = (base64.b64decode(entrada[campo], validate=True) for campo in ("key", "certificate"))
                return clave.strip() + b"\n" + cadena.strip() + b"\n"
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Fallo(f"no se puede leer {acme} ({type(exc).__name__})") from None
    raise Fallo(f"Traefik todavía no tiene certificado de {host}: revisa voz-cert.yaml y el DNS")


def comprobar(ruta: str, host: str) -> None:
    """Clave y certificado se corresponden, es de ``host`` y le queda más de un día."""
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(ruta, password=lambda: "")
    except (OSError, ValueError) as exc:
        raise Fallo(f"la clave y el certificado no cargan juntos ({type(exc).__name__})") from None
    with open(ruta, encoding="ascii") as fichero:
        hoja = PEM_RE.search(fichero.read())
    for prueba, problema in ((["-checkhost", host], f"el certificado no es de {host}"),
                             (["-checkend", str(UN_DIA)], "el certificado está caducado o a punto")):
        try:
            hecho = subprocess.run(["openssl", "x509", "-noout", *prueba], input=hoja.group(0) if hoja else "",
                                   capture_output=True, text=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Fallo(f"openssl no se pudo ejecutar ({type(exc).__name__})") from None
        # -checkhost exits 0 on a mismatch too in older OpenSSL versions: its text decides.
        if hecho.returncode != 0 or "does NOT match" in hecho.stdout:
            raise Fallo(problema)


def _asterisk(orden: str) -> str | None:
    try:
        hecho = subprocess.run(["docker", "exec", CONTAINER, "asterisk", "-rx", orden],
                               capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return hecho.stdout if hecho.returncode == 0 else None


def recargar() -> str:
    """Recarga pjsip; lo que falta por hacer, o «»."""
    if _asterisk("module reload res_pjsip.so") is None:
        return "Asterisk no recargó: repite «module reload res_pjsip.so»"
    if "transport-tls" not in (_asterisk("pjsip show transports") or ""):
        # The entrypoint left the line off because there was no certificate yet.
        return "Asterisk arrancó sin la línea de WhatsApp: reinicia su contenedor"
    return ""


def exportar(acme: str, carpeta: str, host: str) -> str:
    """Escribe ``voz.pem`` si cambió y recarga; la línea que se imprime."""
    destino, nuevo = os.path.join(carpeta, "voz.pem"), buscar_pem(acme, host)
    sin_cargar = os.path.join(carpeta, ".sin-cargar")  # written, not yet seen by Asterisk: retried next run
    try:
        with open(destino, "rb") as fichero:
            if fichero.read() == nuevo and not os.path.exists(sin_cargar):
                comprobar(destino, host)  # the same file, about to expire: Traefik is not renewing it
                return f"sin cambios: {host}"
    except FileNotFoundError:
        pass
    descriptor, temporal = tempfile.mkstemp(prefix=".voz-", dir=carpeta)  # 0600
    try:
        with os.fdopen(descriptor, "wb") as fichero:
            fichero.write(nuevo)
        comprobar(temporal, host)
        if os.geteuid() == 0:
            os.chown(temporal, 0, ASTERISK_GID)
        os.chmod(temporal, 0o640)
        with open(sin_cargar, "w", encoding="ascii"):
            pass
        os.replace(temporal, destino)
    finally:
        if os.path.exists(temporal):
            os.unlink(temporal)
    pendiente = recargar()
    if pendiente:
        raise Fallo(f"certificado de {host} escrito, pero {pendiente}")
    os.unlink(sin_cargar)
    return f"certificado de {host} renovado y cargado"


def main() -> int:
    try:
        print(exportar(ACME, DIR, leer_host(ENV)))
    except (Fallo, OSError) as exc:
        print(f"exportar_cert: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
