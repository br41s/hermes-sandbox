#!/usr/bin/env python3
"""One SIP user per customer for the voz Asterisk, run from the host.

Creates, rotates, removes and lists the per-customer files that pjsip.conf
includes (``#tryinclude clientes/*.conf``), so a customer's own Twilio or
Zadarma number can send calls to their AI receptionist. The provisioning
runner calls this as a subprocess and parses the single JSON document printed
on stdout.

Runs as root on the voz host: it writes ``/opt/voz/clientes-sip`` (mounted
read-only in the Asterisk container) and shells out to ``docker exec`` to
reload pjsip. The files hold the Twilio digest (HA1, which authenticates on
its own) and the Zadarma user (the line's only secret), so they are 0640 and
the directory is ``root:999`` 2750: setgid hands every new file the group of
the container's ``asterisk`` user (gid 999), and nobody else on the host reads
them. Run as root, the script enforces that mode on every call.

A customer's WhatsApp number is a second file, ``<customer>.wa.conf``
(``alta-whatsapp``): Meta dials the business number over TLS and answers our
challenge with a password Meta made, which arrives on stdin, never in argv.

Exit codes: 0 ok, 2 invalid input, 3 the file exists or does not exist,
4 Asterisk did not load or unload the endpoint.
"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import string
import subprocess
import sys
from datetime import UTC, datetime

# health: allow HX005 -- host script run by root, never imported by Hermes
DIR = os.environ.get("VOZ_SIP_CLIENTES_DIR", "/opt/voz/clientes-sip")
# health: allow HX005 -- host script run by root, never imported by Hermes
SIP_HOST = os.environ.get("VOZ_SIP_HOST", "62.83.91.62")
REALM = "biglobster-voz"
CONTAINER = "voz-asterisk-1"
ASTERISK_GID = 999  # the asterisk user inside voz-asterisk:22.12.0
CLIENTE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
PROVEEDORES = ("twilio", "zadarma")
TRANSPORTE_TLS = "transport-tls"  # asterisk/templates/pjsip_whatsapp.conf.template
NUMERO_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")
CLAVE_META_RE = re.compile(r"^[!-~]{8,256}$")

LARGO_USUARIO = {"twilio": 12, "zadarma": 24, "whatsapp": 12}
LARGO_CLAVE = 32
CABECERA_RE = re.compile(r"^; voz-cliente cliente=(\S+) proveedor=(\S+) usuario=(\S+) fecha=(\S+)$")
CABECERA_NUMERO_RE = re.compile(r"^; voz-numero (\+[0-9]+)$", re.MULTILINE)
CODIGOS = {"datos": 2, "existe": 3, "no_existe": 3, "asterisk": 4}


def validar_cliente(cliente: str) -> bool:
    return CLIENTE_RE.match(cliente) is not None


def nuevo_usuario(proveedor: str, existentes: set[str]) -> str:
    """«ali» y caracteres al azar: para Zadarma es el único secreto de la línea."""
    alfabeto = string.ascii_lowercase + string.digits
    while True:
        usuario = "ali" + "".join(secrets.choice(alfabeto) for _ in range(LARGO_USUARIO[proveedor]))
        if usuario not in existentes:
            return usuario


def nueva_clave() -> str:
    alfabeto = string.ascii_letters + string.digits
    return "".join(secrets.choice(alfabeto) for _ in range(LARGO_CLAVE))


def render_conf(cliente: str, proveedor: str, usuario: str, clave: str | None, fecha: str) -> str:
    lineas = [f"; voz-cliente cliente={cliente} proveedor={proveedor} usuario={usuario} fecha={fecha}", ""]
    if proveedor == "twilio":
        digest = hashlib.md5(f"{usuario}:{REALM}:{clave}".encode(), usedforsecurity=False).hexdigest()
        lineas += [
            f"[{usuario}-auth]",
            "type=auth",
            "auth_type=digest",
            f"username={usuario}",
            f"realm={REALM}",
            f"password_digest=MD5:{digest}",
            "",
        ]
    lineas += [
        f"[{usuario}]",
        "type=endpoint",
        "transport=transport-udp",
        "context=from-cliente",
        "disallow=all",
        "allow=ulaw,alaw",
    ]
    if proveedor == "twilio":
        lineas.append(f"auth={usuario}-auth")
    lineas += [
        "direct_media=no",
        "rtp_symmetric=yes",
        "force_rport=yes",
        "rewrite_contact=yes",
        "dtmf_mode=rfc4733",
        "",
        f"[{usuario}-id]",
        "type=identify",
        f"endpoint={usuario}",
        f"match_request_uri=/^sips?:{usuario}@/",
    ]
    return "\n".join(lineas) + "\n"


def render_conf_whatsapp(cliente: str, numero: str, usuario: str, clave: str, fecha: str) -> str:
    """El número de WhatsApp de un cliente. Meta se identifica con el número sin «+» y su clave."""
    digitos = numero.removeprefix("+")
    digest = hashlib.md5(f"{digitos}:{REALM}:{clave}".encode(), usedforsecurity=False).hexdigest()
    return "\n".join([
        f"; voz-cliente cliente={cliente} proveedor=whatsapp usuario={usuario} fecha={fecha}",
        f"; voz-numero {numero}",
        "",
        f"[{usuario}-auth]",
        "type=auth",
        "auth_type=digest",
        f"username={digitos}",
        f"realm={REALM}",
        f"password_digest=MD5:{digest}",
        "",
        f"[{usuario}]",
        "type=endpoint",
        f"transport={TRANSPORTE_TLS}",
        "context=from-whatsapp",
        "disallow=all",
        "allow=ulaw,alaw",
        f"auth={usuario}-auth",
        "media_encryption=sdes",
        "rtcp_mux=yes",
        "direct_media=no",
        "rtp_symmetric=yes",
        "force_rport=yes",
        "; no: Meta's Record-Route must come back untouched, or calls die at 32 s.",
        "rewrite_contact=no",
        "; no: Meta answers a session refresh (re-INVITE) with a 500.",
        "timers=no",
        "dtmf_mode=rfc4733",
        "",
        f"[{usuario}-id]",
        "type=identify",
        f"endpoint={usuario}",
        f"match_request_uri=/^sips?:[+]?{digitos}@/",
    ]) + "\n"


def ruta_conf(cliente: str) -> str:
    return os.path.join(DIR, f"{cliente}.conf")


def ruta_whatsapp(cliente: str) -> str:
    return os.path.join(DIR, f"{cliente}.wa.conf")


def leer_cabecera(ruta: str) -> dict | None:
    """La cabecera que escribe este CLI, o None si el fichero no es suyo."""
    try:
        with open(ruta, encoding="utf-8") as fichero:
            primera = fichero.readline().rstrip("\n")
    except OSError:
        return None
    encontrada = CABECERA_RE.match(primera)
    if encontrada is None:
        return None
    cliente, proveedor, usuario, fecha = encontrada.groups()
    return {"cliente": cliente, "proveedor": proveedor, "usuario": usuario, "fecha": fecha}


def rutas_conf() -> list[str]:
    try:
        nombres = os.listdir(DIR)
    except OSError:
        return []
    return sorted(os.path.join(DIR, nombre) for nombre in nombres if nombre.endswith(".conf"))


def usuarios_existentes() -> set[str]:
    usuarios = set()
    for ruta in rutas_conf():
        cabecera = leer_cabecera(ruta)
        if cabecera is not None:
            usuarios.add(cabecera["usuario"])
    return usuarios


def numero_en_uso(numero: str, ruta_propia: str) -> bool:
    """Si otro cliente ya recibe las llamadas de ese número de WhatsApp."""
    for ruta in rutas_conf():
        if ruta != ruta_propia and ruta.endswith(".wa.conf"):
            encontrado = CABECERA_NUMERO_RE.search(leer_texto(ruta))
            if encontrado is not None and encontrado.group(1) == numero:
                return True
    return False


def leer_texto(ruta: str) -> str:
    with open(ruta, encoding="utf-8") as fichero:
        return fichero.read()


def escribir_conf(ruta: str, texto: str) -> None:
    """Escribe y renombra: nunca queda un .conf a medio escribir."""
    temporal = os.path.join(DIR, f".{os.path.basename(ruta)}.tmp")
    descriptor = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(descriptor, 0o640)  # never readable beyond the group, not even for an instant
    with os.fdopen(descriptor, "w", encoding="utf-8") as fichero:
        fichero.write(texto)
    os.replace(temporal, ruta)


def apartar(ruta: str, motivo: str) -> str:
    """Aparta un fichero con marca de tiempo; nunca lo borra."""
    base = f"{ruta}.{motivo}-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}"
    destino, numero = base, 1
    while os.path.exists(destino):
        numero += 1
        destino = f"{base}-{numero}"
    os.replace(ruta, destino)
    return destino


@contextlib.contextmanager
def bloqueo():
    """Un flock por directorio: dos altas a la vez se serializan."""
    os.makedirs(DIR, mode=0o750, exist_ok=True)
    if os.geteuid() == 0:  # production: enforce root:999 2750 on every run, not just at creation
        os.chown(DIR, 0, ASTERISK_GID)
        os.chmod(DIR, 0o2750)
    with open(os.path.join(DIR, ".lock"), "a", encoding="utf-8") as cerrojo:
        fcntl.flock(cerrojo, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(cerrojo, fcntl.LOCK_UN)


def _asterisk(orden: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            ["docker", "exec", CONTAINER, "asterisk", "-rx", orden],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def recargar_asterisk() -> bool:
    resultado = _asterisk("module reload res_pjsip.so")
    return resultado is not None and resultado.returncode == 0


def endpoint_cargado(usuario: str) -> bool:
    resultado = _asterisk(f"pjsip show endpoint {usuario}")
    if resultado is None or resultado.returncode != 0:
        return False
    return re.search(rf"^\s*Endpoint:\s+{re.escape(usuario)}(\s|/|$)", resultado.stdout, re.MULTILINE) is not None


def transporte_tls_cargado() -> bool:
    """Sin certificado, Asterisk arranca sin el transporte TLS y Meta no puede llamar."""
    resultado = _asterisk(f"pjsip show transport {TRANSPORTE_TLS}")
    return resultado is not None and re.search(rf"^\s*Transport:\s+{TRANSPORTE_TLS}\s", resultado.stdout, re.MULTILINE) is not None


def ahora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def imprimir(documento) -> None:
    print(json.dumps(documento, ensure_ascii=False))


def fallo(codigo: str, detalle: str) -> int:
    imprimir({"error": codigo, "detalle": detalle})
    return CODIGOS[codigo]


def respuesta(cliente: str, proveedor: str, usuario: str, clave: str | None) -> dict:
    documento = {
        "cliente": cliente,
        "proveedor": proveedor,
        "usuario": usuario,
        "sip_uri": f"sip:{usuario}@{SIP_HOST};transport=udp",
        "dograh_direccion": usuario,
    }
    if clave is not None:
        documento["password"] = clave
        documento["twiml"] = (
            f'<Response><Dial answerOnBridge="true"><Sip username="{usuario}" password="{clave}">'
            f"sip:{usuario}@{SIP_HOST}:5060;transport=udp;edge=frankfurt</Sip></Dial></Response>"
        )
    return documento


def alta(cliente: str, proveedor: str) -> int:
    if not validar_cliente(cliente):
        return fallo("datos", "el cliente va en minúsculas, números y guiones (2 a 41 caracteres)")
    if proveedor not in PROVEEDORES:
        return fallo("datos", "el proveedor solo puede ser twilio o zadarma")
    with bloqueo():
        ruta = ruta_conf(cliente)
        if os.path.exists(ruta):
            return fallo("existe", f"el cliente {cliente} ya tiene línea SIP")
        usuario = nuevo_usuario(proveedor, usuarios_existentes())
        clave = nueva_clave() if proveedor == "twilio" else None
        escribir_conf(ruta, render_conf(cliente, proveedor, usuario, clave, ahora()))
        if not recargar_asterisk() or not endpoint_cargado(usuario):
            apartar(ruta, "fallo")
            recargar_asterisk()
            return fallo("asterisk", f"Asterisk no cargó {usuario}; el fichero queda apartado como .fallo")
        imprimir(respuesta(cliente, proveedor, usuario, clave))
        return 0


def alta_whatsapp(cliente: str, numero: str, clave: str) -> int:
    """Crea la línea de WhatsApp o, si ya la hay, le pone el número y la clave de ahora
    conservando el usuario: repetirla no obliga a cambiar nada en Dograh."""
    if not validar_cliente(cliente):
        return fallo("datos", "el cliente va en minúsculas, números y guiones (2 a 41 caracteres)")
    if NUMERO_RE.match(numero) is None:
        return fallo("datos", "el número va en formato internacional, +34...")
    if CLAVE_META_RE.match(clave) is None:
        return fallo("datos", "la clave SIP de Meta llega por la entrada estándar, de 8 a 256 caracteres sin espacios")
    with bloqueo():
        ruta = ruta_whatsapp(cliente)
        if numero_en_uso(numero, ruta):
            return fallo("existe", "otro cliente ya usa ese número de WhatsApp")
        anterior = None
        if os.path.exists(ruta):
            cabecera = leer_cabecera(ruta)
            if cabecera is None:
                return fallo("datos", f"el fichero de WhatsApp de {cliente} no lleva la cabecera de voz-cliente")
            usuario, anterior = cabecera["usuario"], leer_texto(ruta)
        else:
            usuario = nuevo_usuario("whatsapp", usuarios_existentes())
        if not transporte_tls_cargado():
            return fallo("asterisk", "Asterisk no tiene el transporte TLS: falta VOZ_TLS_HOST o su certificado")
        escribir_conf(ruta, render_conf_whatsapp(cliente, numero, usuario, clave, ahora()))
        if not recargar_asterisk() or not endpoint_cargado(usuario):
            if anterior is None:
                apartar(ruta, "fallo")
            else:
                escribir_conf(ruta, anterior)
            recargar_asterisk()
            return fallo("asterisk", f"Asterisk no cargó {usuario}; la línea de WhatsApp se queda como estaba")
        imprimir({"cliente": cliente, "proveedor": "whatsapp", "usuario": usuario, "dograh_direccion": usuario})
        return 0


def clave_nueva(cliente: str) -> int:
    if not validar_cliente(cliente):
        return fallo("datos", "el cliente va en minúsculas, números y guiones (2 a 41 caracteres)")
    with bloqueo():
        ruta = ruta_conf(cliente)
        if not os.path.exists(ruta):
            return fallo("no_existe", f"el cliente {cliente} no tiene línea SIP")
        cabecera = leer_cabecera(ruta)
        if cabecera is None or cabecera["proveedor"] != "twilio":
            return fallo("datos", f"la clave de {cliente} no se puede rotar: no es una línea de twilio")
        usuario = cabecera["usuario"]
        anterior = leer_texto(ruta)
        clave = nueva_clave()
        escribir_conf(ruta, render_conf(cliente, "twilio", usuario, clave, ahora()))
        if not recargar_asterisk() or not endpoint_cargado(usuario):
            escribir_conf(ruta, anterior)
            recargar_asterisk()
            return fallo("asterisk", f"Asterisk no recargó {usuario}; se queda la clave anterior")
        imprimir(respuesta(cliente, "twilio", usuario, clave))
        return 0


def baja(cliente: str) -> int:
    if not validar_cliente(cliente):
        return fallo("datos", "el cliente va en minúsculas, números y guiones (2 a 41 caracteres)")
    with bloqueo():
        rutas = [ruta for ruta in (ruta_conf(cliente), ruta_whatsapp(cliente)) if os.path.exists(ruta)]
        if not rutas:
            return fallo("no_existe", f"el cliente {cliente} no tiene línea SIP")
        cabeceras = [cabecera for cabecera in map(leer_cabecera, rutas) if cabecera is not None]
        if len(cabeceras) != len(rutas):
            return fallo("datos", f"el fichero de {cliente} no lleva la cabecera de voz-cliente")
        for ruta in rutas:
            apartar(ruta, "baja")
        recargado = recargar_asterisk()
        for cabecera in cabeceras:
            usuario = cabecera["usuario"]
            if not recargado or endpoint_cargado(usuario):
                return fallo("asterisk", f"Asterisk no descargó {usuario}; el fichero queda apartado como .baja")
        imprimir({"cliente": cliente, "baja": True})
        return 0


def lista() -> int:
    imprimir(
        [
            {"cliente": cabecera["cliente"], "proveedor": cabecera["proveedor"], "usuario": cabecera["usuario"]}
            for cabecera in map(leer_cabecera, rutas_conf())
            if cabecera is not None
        ]
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sip_clientes.py", description="Un usuario SIP por cliente en el Asterisk de voz.")
    ordenes = parser.add_subparsers(dest="orden", required=True, metavar="orden")
    alta_parser = ordenes.add_parser("alta", help="crea la línea SIP de un cliente")
    alta_parser.add_argument("cliente")
    alta_parser.add_argument("--proveedor", default="twilio", help="twilio (por defecto) o zadarma")
    whatsapp_parser = ordenes.add_parser(
        "alta-whatsapp", help="crea o actualiza la línea de WhatsApp de un cliente; la clave de Meta va por stdin"
    )
    whatsapp_parser.add_argument("cliente")
    whatsapp_parser.add_argument("--numero", required=True, help="número de WhatsApp, +34...")
    clave_parser = ordenes.add_parser("clave-nueva", help="rota la clave de un cliente de twilio")
    clave_parser.add_argument("cliente")
    baja_parser = ordenes.add_parser("baja", help="quita las líneas de un cliente, la de WhatsApp incluida")
    baja_parser.add_argument("cliente")
    ordenes.add_parser("lista", help="lista las líneas SIP")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    ordenes = {
        "alta": lambda: alta(args.cliente, args.proveedor),
        "alta-whatsapp": lambda: alta_whatsapp(args.cliente, args.numero, sys.stdin.readline().rstrip("\r\n")),
        "clave-nueva": lambda: clave_nueva(args.cliente),
        "baja": lambda: baja(args.cliente),
        "lista": lista,
    }
    return ordenes[args.orden]()


if __name__ == "__main__":
    sys.exit(main())
