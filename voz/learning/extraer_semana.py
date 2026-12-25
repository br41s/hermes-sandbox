#!/usr/bin/env python3
"""Extrae una semana de llamadas reales de Dograh y escribe UN JSON enmascarado.

Corre una vez por semana en el servidor de voz (timer systemd) y deja el
fichero en la carpeta de entrada del analizador de aprendizaje de Ali. Lee
Postgres en modo de solo lectura, enmascara teléfonos, nombres y correos, y no
imprime nunca texto de las transcripciones: ni el fichero ni el stdout llevan
datos personales.

Se puede ejecutar a mano para comprobar el resultado sin escribir fichero:

    python3 extraer_semana.py --stdout-json --hasta 2026-12-14T00:00:00+00:00

Diseño:
  * ``run_sql()`` es el único punto que llama a docker/psql; ``main()`` lo
    recibe inyectado para que los tests no toquen la base de datos.
  * ``build_sql()`` compone el SQL a partir de tipos ya validados (int y
    datetimes con zona): no entra ninguna cadena de usuario.
  * El fichero se escribe con tmpfile + ``os.replace``: un corte deja el
    anterior intacto y dos ejecuciones a la vez no producen un JSON a medias.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

DEFAULT_COMPOSE_DIR = "/opt/voz"
DEFAULT_SALIDA = "/data/hermes/opt-data/voz-learning/entrada"
DEFAULT_DIAS = 7
# BigLobster's line: the week is read from whichever flow answers it, not from a fixed id.
NUMERO_BIGLOBSTER = "15755735553"
DEFAULT_RETENER_SEMANAS = 8
DEFAULT_OWNER = "10000:10000"
PSQL_TIMEOUT_S = 120

_WEEK_FILE_RE = re.compile(r"^(\d{4})-W(\d{2})\.json$")
_SEMANA_RE = re.compile(r"^(\d{4})-W(\d{2})$")
_EMAIL_RE = re.compile(r"\S+@\S+\.\w+")
_SPOKEN_EMAIL_RE = re.compile(
    r"\b\w+\s+(?:arroba|at)\s+\w+(?:\s+(?:punto|dot)\s+\w+)+",
    re.IGNORECASE,
)
# Separators a transcript may put inside a dictated number, incl. commas, slashes and
# non-breaking spaces. Over-masking a long price ("1.299,99") is accepted.
_PHONE_RE = re.compile(r"(?<![\w])\+?\(?\d(?:[\s.,/_\-()  ]{0,2}\d)*")
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
_NAME_TRIGGER_RE = re.compile(
    r"\b(?:mi nombre es|me llamo|de parte de|my name is|this is|soy|i am|i'm)\b",
    re.IGNORECASE,
)

# Palabras que cuentan como número dictado. Se comparan ya sin acentos y en
# minúsculas; cualquier palabra que empiece por "veinti" también cuenta.
_NUMEROS_ES = set(
    """cero uno una dos tres cuatro cinco seis siete ocho nueve diez once doce
    trece catorce quince dieciseis diecisiete dieciocho diecinueve veinte
    treinta cuarenta cincuenta sesenta setenta ochenta noventa cien ciento
    doscientos doscientas trescientos trescientas cuatrocientos cuatrocientas
    quinientos quinientas seiscientos seiscientas setecientos setecientas
    ochocientos ochocientas novecientos novecientas""".split()
)
_NUMEROS_EN = set(
    """zero oh one two three four five six seven eight nine ten eleven twelve
    thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty
    thirty forty fifty sixty seventy eighty ninety hundred double""".split()
)
_UNEN_DICTADO = {"y", "and"}
# Partículas que no identifican a nadie: nunca se enmascaran por sí solas.
_NOMBRE_STOP = {"de", "del", "la", "las", "los", "el", "y", "the", "and", "of"}
_NUNCA_ENMASCARAR = {"ali", "biglobster"}
# Dograh guarda en final_extraction también metadatos que no son datos de la llamada.
_METADATOS_EXTRACCION = {"version", "trace_parent", "disposition"}


def _norm(texto: str) -> str:
    descompuesto = unicodedata.normalize("NFKD", texto)
    return "".join(ch for ch in descompuesto if not unicodedata.combining(ch)).lower()


def _dict(valor) -> dict:
    return valor if isinstance(valor, dict) else {}


def _lista(valor) -> list:
    return valor if isinstance(valor, list) else []


def _digitos(valor) -> str:
    return re.sub(r"\D", "", valor) if isinstance(valor, str) else ""


def _numero(valor):
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    return valor


def _entero_o_none(valor):
    return valor if isinstance(valor, int) and not isinstance(valor, bool) else None


def _es_numero_dictado(palabra: str) -> bool:
    return palabra in _NUMEROS_ES or palabra in _NUMEROS_EN or palabra.startswith("veinti")


def _mask_emails(texto: str, counts: Counter) -> str:
    def reemplazo(match: re.Match) -> str:
        if "biglobster" in match.group(0).lower():
            return match.group(0)
        counts["email"] += 1
        return "[EMAIL]"

    texto = _EMAIL_RE.sub(reemplazo, texto)
    return _SPOKEN_EMAIL_RE.sub(reemplazo, texto)


def _mask_digits(texto: str, caller_digits: str, counts: Counter) -> str:
    ultimos6 = _digitos(caller_digits)[-6:]
    if len(ultimos6) < 6:
        ultimos6 = ""

    def reemplazo(match: re.Match) -> str:
        digitos = _digitos(match.group(0))
        if len(digitos) >= 6 or (ultimos6 and digitos.endswith(ultimos6)):
            counts["tel"] += 1
            return "[TEL]"
        return match.group(0)

    return _PHONE_RE.sub(reemplazo, texto)


def _mask_spelled_numbers(texto: str, counts: Counter) -> str:
    salida: list[str] = []
    ultimo = 0
    inicio = None
    ultimo_numero = None
    seguidos = 0

    def cerrar(hasta: int) -> None:
        nonlocal ultimo, inicio, ultimo_numero, seguidos
        if inicio is not None and seguidos >= 4:
            salida.append(texto[ultimo:inicio])
            salida.append("[TEL]")
            ultimo = hasta
            counts["tel"] += 1
        inicio = None
        ultimo_numero = None
        seguidos = 0

    for token in _WORD_RE.finditer(texto):
        palabra = _norm(token.group(0))
        if _es_numero_dictado(palabra):
            if inicio is None:
                inicio = token.start()
            ultimo_numero = token.end()
            seguidos += 1
        elif palabra in _UNEN_DICTADO and inicio is not None:
            continue
        else:
            cerrar(ultimo_numero or token.start())
    cerrar(ultimo_numero or len(texto))

    salida.append(texto[ultimo:])
    return "".join(salida)


def _palabras_de_nombres(names: set[str]) -> set[str]:
    palabras = set()
    for nombre in names:
        if not isinstance(nombre, str):
            continue
        for palabra in _WORD_RE.findall(nombre):
            normal = _norm(palabra)
            if len(palabra) >= 3 and normal not in _NOMBRE_STOP and normal not in _NUNCA_ENMASCARAR:
                palabras.add(normal)
    return palabras


def _mask_known_names(texto: str, names: set[str], counts: Counter) -> str:
    palabras = _palabras_de_nombres(names)
    if not palabras:
        return texto

    def reemplazo(match: re.Match) -> str:
        if _norm(match.group(0)) in palabras:
            counts["nombre"] += 1
            return "[NOMBRE]"
        return match.group(0)

    return _WORD_RE.sub(reemplazo, texto)


def _mask_introduced_names(texto: str, counts: Counter) -> str:
    salida: list[str] = []
    ultimo = 0
    pos = 0
    while True:
        match = _NAME_TRIGGER_RE.search(texto, pos)
        if match is None:
            break
        if match.start() < ultimo:
            pos = match.end()
            continue
        primera = _WORD_RE.search(texto, match.end())
        if primera is None or texto[match.end():primera.start()].strip():
            pos = match.end()
            continue
        if not primera.group(0)[:1].isupper() or _norm(primera.group(0)) in _NUNCA_ENMASCARAR:
            # Palabra en minúsculas ("soy peluquera"): no se toca nada.
            pos = primera.end()
            continue
        fin = primera.end()
        segunda = _WORD_RE.search(texto, fin)
        if (
            segunda is not None
            and not texto[fin:segunda.start()].strip()
            and segunda.group(0)[:1].isupper()
            and _norm(segunda.group(0)) not in _NUNCA_ENMASCARAR
        ):
            fin = segunda.end()
        salida.append(texto[ultimo:match.end()])
        salida.append(texto[match.end():primera.start()])
        salida.append("[NOMBRE]")
        counts["nombre"] += 1
        ultimo = fin
        pos = fin
    salida.append(texto[ultimo:])
    return "".join(salida)


def mask_text(text: str, names: set[str], caller_digits: str, is_user: bool) -> tuple[str, Counter]:
    """Enmascara un texto y devuelve el texto y cuántas marcas de cada tipo puso.

    El orden importa: los correos, los dígitos y los números dictados van antes
    que los nombres, y los nombres conocidos antes que los presentados en el
    propio turno del usuario.
    """
    counts: Counter = Counter()
    if not isinstance(text, str):
        return "", counts
    texto = _mask_emails(text, counts)
    texto = _mask_digits(texto, caller_digits, counts)
    texto = _mask_spelled_numbers(texto, counts)
    texto = _mask_known_names(texto, names, counts)
    if is_user:
        texto = _mask_introduced_names(texto, counts)
    return texto, counts


def collect_names(final_extraction, qa_note_raw) -> set[str]:
    """Nombres citados en la extracción final y en la nota QA, sin fallar nunca."""
    encontrados: set[str] = set()
    _recoger_nombres(final_extraction, encontrados, None)
    if isinstance(qa_note_raw, str):
        try:
            parsed = json.loads(qa_note_raw)
        except (ValueError, TypeError):
            parsed = None
        if parsed is not None:
            _recoger_nombres(parsed, encontrados, None)
    return encontrados


def _recoger_nombres(obj, encontrados: set[str], clave) -> None:
    if isinstance(obj, dict):
        for key, valor in obj.items():
            _recoger_nombres(valor, encontrados, str(key))
    elif isinstance(obj, list):
        for valor in obj:
            _recoger_nombres(valor, encontrados, clave)
    elif isinstance(obj, str):
        if clave and ("nombre" in clave.lower() or "name" in clave.lower()):
            valor = obj.strip()
            if valor:
                encontrados.add(valor)


def _qa_raw(annotations: dict):
    # Dograh guarda node_results como objeto con clave "1" (la plantilla del webhook
    # dice node_results.1); se acepta también una lista por si cambia.
    resultados = _dict(annotations.get("qa_3")).get("node_results")
    if isinstance(resultados, dict):
        nodo = resultados.get("1")
    else:
        lista = _lista(resultados)
        nodo = lista[1] if len(lista) > 1 else None
    raw = _dict(nodo).get("raw_response")
    return raw if isinstance(raw, str) else None


def _nombre_de_tool_call(tool_call) -> str | None:
    llamada = _dict(tool_call)
    funcion = _dict(llamada.get("function"))
    nombre = funcion.get("name") or llamada.get("name")
    return nombre if isinstance(nombre, str) and nombre else None


def _nombre_de_evento(payload: dict) -> str | None:
    for clave in ("name", "function_name"):
        valor = payload.get(clave)
        if isinstance(valor, str) and valor:
            return valor
    funcion = payload.get("function")
    if isinstance(funcion, str):
        return funcion or None
    return _nombre_de_tool_call({"function": funcion})


def _parse_turnos(conversation: list, names: set[str], caller_digits: str,
                  pii: Counter) -> tuple[list[dict], list[str]]:
    turnos: list[dict] = []
    herramientas: list[str] = []
    for mensaje in conversation:
        mensaje = _dict(mensaje)
        rol = mensaje.get("role")
        contenido = mensaje.get("content") if isinstance(mensaje.get("content"), str) else ""
        llamadas = _lista(mensaje.get("tool_calls"))
        if rol == "assistant":
            for llamada in llamadas:
                nombre = _nombre_de_tool_call(llamada)
                if nombre:
                    herramientas.append(nombre)
        if rol == "tool":
            turnos.append({"rol": "tool", "texto": "[resultado de herramienta]"})
        elif rol == "assistant":
            if not contenido.strip() and llamadas:
                nombres = [n for n in (_nombre_de_tool_call(l) for l in llamadas) if n]
                texto = "[llama a " + ", ".join(nombres) + "]" if nombres else "[llama a herramienta]"
                turnos.append({"rol": "assistant", "texto": texto})
            else:
                texto, counts = mask_text(contenido, names, caller_digits, False)
                pii.update(counts)
                turnos.append({"rol": "assistant", "texto": texto})
        elif rol == "user":
            texto, counts = mask_text(contenido, names, caller_digits, True)
            pii.update(counts)
            turnos.append({"rol": "user", "texto": texto})
    return turnos, herramientas


def _parse_eventos(events: list, names: set[str], caller_digits: str,
                   pii: Counter) -> tuple[list[dict], list[float], list[dict], list[dict], list[str]]:
    bot_textos: list[dict] = []
    latencias: list[float] = []
    ttfb: list[dict] = []
    errores: list[dict] = []
    herramientas: list[str] = []
    for evento in events:
        evento = _dict(evento)
        tipo = evento.get("type")
        payload = _dict(evento.get("payload"))
        if tipo == "rtf-latency-measured":
            valor = _numero(payload.get("latency_seconds"))
            if valor is not None:
                latencias.append(float(valor))
        elif tipo == "rtf-ttfb-metric":
            pieza = payload.get("kind")
            valor = _numero(payload.get("ttfb_seconds"))
            if pieza in ("stt", "llm", "tts") and valor is not None:
                ttfb.append({"pieza": pieza, "s": float(valor)})
        elif tipo == "rtf-bot-text":
            if isinstance(payload.get("text"), str):
                texto, counts = mask_text(payload["text"], names, caller_digits, False)
                pii.update(counts)
                interrumpida = payload.get("interrupted")
                interrumpida = interrumpida if isinstance(interrumpida, bool) else None
                sonados = _numero(payload.get("played_ms"))
                bot_textos.append({
                    "texto": texto,
                    "interrumpida": interrumpida,
                    "ms_sonados": int(sonados) if sonados is not None else None,
                })
        elif tipo == "rtf-pipeline-error":
            # El resto del payload (error, message, details) puede traer datos:
            # solo se copia el procesador y si fue fatal.
            errores.append({
                "procesador": str(payload.get("processor", "")),
                "fatal": bool(payload.get("fatal")),
            })
        elif isinstance(tipo, str) and tipo.startswith("rtf-function"):
            nombre = _nombre_de_evento(payload)
            if nombre:
                herramientas.append(nombre)
    return bot_textos, latencias, ttfb, errores, herramientas


def _tiene_valor(valor) -> bool:
    if isinstance(valor, str):
        return bool(valor.strip())
    if isinstance(valor, bool):
        return False
    return isinstance(valor, (int, float))


def _claves_de_extraccion(obj, clave, salida: set[str]) -> None:
    if isinstance(obj, dict):
        for key, valor in obj.items():
            _claves_de_extraccion(valor, str(key), salida)
    elif isinstance(obj, list):
        for valor in obj:
            _claves_de_extraccion(valor, clave, salida)
    elif clave and _tiene_valor(obj):
        salida.add(clave)


def build_run(raw: dict, end_node_names: set[str]) -> dict:
    """Una llamada en el formato del fichero, sin ningún valor personal."""
    raw = _dict(raw)
    pii: Counter = Counter()
    logs = _dict(raw.get("logs"))
    final_extraction = _dict(logs.get("final_extraction"))
    annotations = _dict(raw.get("annotations"))
    gathered = _dict(raw.get("gathered_context"))
    initial = _dict(raw.get("initial_context"))
    usage = _dict(raw.get("usage_info"))

    names = collect_names(final_extraction, _qa_raw(annotations))
    caller_digits = _digitos(initial.get("caller_number"))

    turnos, herramientas = _parse_turnos(
        _lista(logs.get("conversation")), names, caller_digits, pii)
    bot_textos, latencias, ttfb, errores, herramientas_rtf = _parse_eventos(
        _lista(logs.get("realtime_feedback_events")), names, caller_digits, pii)
    herramientas.extend(herramientas_rtf)

    campos: set[str] = set()
    datos = {k: v for k, v in final_extraction.items() if k not in _METADATOS_EXTRACCION}
    _claves_de_extraccion(datos, None, campos)
    # Claves de la nota QA con valor (quiere_que_le_llamen, pedido…): nunca los valores.
    try:
        nota = json.loads(_qa_raw(annotations) or "{}")
    except (ValueError, TypeError):
        nota = {}
    nota_campos = sorted(k for k, v in _dict(nota).items() if v not in (None, "", False, 0, [], {}))

    nodos = [n for n in _lista(gathered.get("nodes_visited")) if isinstance(n, str)]
    duracion = _numero(usage.get("call_duration_seconds"))

    return {
        "run_id": _entero_o_none(raw.get("id")) or 0,
        "creado": raw.get("created_at") if isinstance(raw.get("created_at"), str) else None,
        "definition_id": _entero_o_none(raw.get("definition_id")),
        "version_number": _entero_o_none(raw.get("version_number")),
        "duracion_s": float(duracion) if duracion is not None else None,
        "disposition": gathered.get("call_disposition") if isinstance(gathered.get("call_disposition"), str) else None,
        "nodos": nodos,
        "end_call": any(n in end_node_names for n in nodos),
        "extraccion_campos": sorted(campos),
        "nota_qa_campos": nota_campos,
        "herramientas": herramientas,
        "turnos": turnos,
        "bot_textos": bot_textos,
        "latencias_s": latencias,
        "ttfb": ttfb,
        "errores": errores,
        "pii": {
            "tel": pii.get("tel", 0),
            "nombre": pii.get("nombre", 0),
            "email": pii.get("email", 0),
        },
    }


def _nodos_del_workflow(workflow_json):
    if isinstance(workflow_json, str):
        try:
            workflow_json = json.loads(workflow_json)
        except ValueError:
            return []
    return _lista(_dict(workflow_json).get("nodes"))


def _semana_de(momento: datetime) -> str:
    iso = momento.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def build_output(data: dict, desde: datetime, hasta: datetime) -> dict:
    """El documento completo: versión publicada y una entrada por llamada."""
    data = _dict(data)
    definicion = _dict(data.get("def"))
    prompt = ""
    saludo = ""
    end_node_names: set[str] = set()
    for nodo in _nodos_del_workflow(definicion.get("workflow_json")):
        nodo = _dict(nodo)
        tipo = nodo.get("type")
        datos = _dict(nodo.get("data"))
        if tipo == "startCall":
            if isinstance(datos.get("prompt"), str):
                prompt = datos["prompt"]
            if isinstance(datos.get("greeting"), str):
                saludo = datos["greeting"]
        elif tipo == "endCall":
            nombre = datos.get("name")
            if isinstance(nombre, str) and nombre:
                end_node_names.add(nombre)

    return {
        "schema": 1,
        "semana": _semana_de(hasta - timedelta(seconds=1)),
        "desde": desde.isoformat(),
        "hasta": hasta.isoformat(),
        "generado": datetime.now(UTC).isoformat(),
        "workflow_id": _entero_o_none(definicion.get("workflow_id")),
        "version_publicada": {
            "definition_id": _entero_o_none(definicion.get("definition_id")),
            "version_number": _entero_o_none(definicion.get("version_number")),
            "prompt": prompt,
            "prompt_sha256": hashlib.sha256(prompt.strip().encode("utf-8")).hexdigest(),
            "saludo": saludo,
        },
        "runs": [build_run(run, end_node_names) for run in _lista(data.get("runs")) if isinstance(run, dict)],
    }


def build_sql(workflow_id: int | None, desde: datetime, hasta: datetime) -> str:
    """SELECT de solo lectura de la semana; solo entran tipos ya validados.

    Sin ``workflow_id``, el flujo es el que atiende hoy el número de BigLobster."""
    if workflow_id is not None and type(workflow_id) is not int:
        raise ValueError("workflow_id debe ser un entero")
    for nombre, valor in (("desde", desde), ("hasta", hasta)):
        if not isinstance(valor, datetime) or valor.tzinfo is None or valor.utcoffset() is None:
            raise ValueError(f"{nombre} debe ser un datetime con zona horaria")

    wf = str(workflow_id) if workflow_id is not None else (
        "(SELECT inbound_workflow_id FROM telephony_phone_numbers\n"
        f"      WHERE ltrim(address, '+') = '{NUMERO_BIGLOBSTER}' AND is_active AND inbound_workflow_id IS NOT NULL\n"
        "      ORDER BY id LIMIT 1)"
    )
    inicio = desde.isoformat()
    fin = hasta.isoformat()
    return (
        "BEGIN TRANSACTION READ ONLY;\n"
        "SELECT json_build_object(\n"
        "  'def', (\n"
        "    SELECT json_build_object(\n"
        "      'workflow_id', w.id,\n"
        "      'definition_id', w.released_definition_id,\n"
        "      'version_number', d.version_number,\n"
        "      'workflow_json', d.workflow_json\n"
        "    )\n"
        "    FROM workflows w\n"
        "    LEFT JOIN workflow_definitions d ON d.id = w.released_definition_id\n"
        f"    WHERE w.id = {wf}\n"
        "  ),\n"
        "  'runs', coalesce((\n"
        "    SELECT json_agg(json_build_object(\n"
        "      'id', r.id,\n"
        "      'created_at', r.created_at,\n"
        "      'definition_id', r.definition_id,\n"
        "      'version_number', wd.version_number,\n"
        "      'logs', r.logs,\n"
        "      'gathered_context', r.gathered_context,\n"
        "      'initial_context', r.initial_context,\n"
        "      'usage_info', r.usage_info,\n"
        "      'annotations', r.annotations\n"
        "    ) ORDER BY r.id)\n"
        "    FROM workflow_runs r\n"
        "    LEFT JOIN workflow_definitions wd ON wd.id = r.definition_id\n"
        f"    WHERE r.mode = 'ari' AND r.workflow_id = {wf}\n"
        f"      AND r.created_at >= '{inicio}' AND r.created_at < '{fin}'\n"
        "  ), '[]'::json)\n"
        ");\n"
        "COMMIT;\n"
    )


def run_sql(sql: str, compose_dir: str) -> str:
    """El único sitio que habla con Docker/psql. El SQL va por stdin."""
    comando = [
        "docker", "compose", "exec", "-T", "postgres", "sh", "-c",
        'psql -q -X -At -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "${POSTGRES_DB:-$POSTGRES_USER}"',
    ]
    proceso = subprocess.run(
        comando,
        cwd=compose_dir,
        input=sql,
        capture_output=True,
        text=True,
        timeout=PSQL_TIMEOUT_S,
        check=True,
    )
    return proceso.stdout


def _parse_sql_stdout(raw: str) -> dict:
    lineas = [linea for linea in (raw or "").splitlines() if linea.strip()]
    if not lineas:
        raise ValueError("sin salida")
    return json.loads(lineas[-1])


def _parse_hasta(valor: str | None) -> datetime:
    if valor is None:
        return datetime.now(UTC)
    texto = valor.strip()
    if texto.endswith(("Z", "z")):
        texto = texto[:-1] + "+00:00"
    return datetime.fromisoformat(texto)


def _chown(path: Path, owner: str) -> None:
    if getattr(os, "geteuid", lambda: -1)() != 0:
        return
    try:
        uid_txt, gid_txt = owner.split(":", 1)
        uid, gid = int(uid_txt), int(gid_txt)
    except (ValueError, AttributeError) as exc:
        raise ValueError("owner debe ser uid:gid") from exc
    os.chown(path, uid, gid)


def _write_output(output: dict, salida: Path, owner: str) -> Path:
    """Escritura atómica: tmpfile en la misma carpeta, chmod 0640, os.replace."""
    # Las carpetas que crea root aquí son del analizador (corre como hermes): se le dan,
    # pero solo la de salida y su padre (voz-learning/), nunca otras superiores.
    creadas = [p for p in (salida, salida.parent) if not p.exists()]
    salida.mkdir(parents=True, exist_ok=True)
    for carpeta in creadas:
        _chown(carpeta, owner)
    try:
        os.chmod(salida, 0o750)
    except OSError:
        pass
    final = salida / f"{output['semana']}.json"
    fd, tmp_nombre = tempfile.mkstemp(dir=str(salida), prefix=f".{output['semana']}.", suffix=".tmp")
    tmp = Path(tmp_nombre)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(output, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o640)
        _chown(tmp, owner)
        os.replace(tmp, final)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return final


def _lunes_de(label: str):
    match = _SEMANA_RE.match(label)
    if match is None:
        return None
    try:
        return date.fromisocalendar(int(match.group(1)), int(match.group(2)), 1)
    except ValueError:
        return None


def _retener(salida: Path, semana: str, retener_semanas: int) -> None:
    """Borra solo JSON de semanas ya fuera de la retención; nada más se toca."""
    actual = _lunes_de(semana)
    if actual is None:
        return
    for entrada in salida.iterdir():
        if not entrada.is_file() or _WEEK_FILE_RE.match(entrada.name) is None:
            continue
        lunes = _lunes_de(entrada.name[:-len(".json")])
        if lunes is None:
            continue
        if (actual - lunes).days > retener_semanas * 7:
            try:
                entrada.unlink()
            except OSError:
                pass


def _ultima_linea(stderr) -> str:
    if not stderr:
        return ""
    lineas = [linea for linea in str(stderr).splitlines() if linea.strip()]
    return lineas[-1].strip() if lineas else ""


def main(argv=None, *, runner=run_sql) -> int:
    parser = argparse.ArgumentParser(
        description="Extrae y enmascara las llamadas de la semana para el aprendizaje de Ali.")
    parser.add_argument("--compose-dir", default=DEFAULT_COMPOSE_DIR,
                        help="carpeta con el docker compose de Dograh")
    parser.add_argument("--salida", default=DEFAULT_SALIDA,
                        help="carpeta donde se deja el JSON enmascarado")
    parser.add_argument("--dias", type=int, default=DEFAULT_DIAS,
                        help="días hacia atrás desde --hasta")
    parser.add_argument("--hasta", default=None,
                        help="fin de la ventana en ISO-8601 (por defecto, ahora en UTC)")
    parser.add_argument("--workflow", type=int, default=None,
                        help="id del workflow de Dograh (por defecto, el que atiende el número de BigLobster)")
    parser.add_argument("--retener-semanas", type=int, default=DEFAULT_RETENER_SEMANAS,
                        help="semanas de ficheros que se conservan")
    parser.add_argument("--owner", default=DEFAULT_OWNER,
                        help="uid:gid del fichero de salida")
    parser.add_argument("--stdout-json", action="store_true",
                        help="imprime el JSON enmascarado en stdout y no escribe fichero")
    args = parser.parse_args(argv)

    try:
        hasta = _parse_hasta(args.hasta)
        desde = hasta - timedelta(days=args.dias)
        sql = build_sql(args.workflow, desde, hasta)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    try:
        raw = runner(sql, args.compose_dir)
    except subprocess.CalledProcessError as exc:
        ultima = _ultima_linea(exc.stderr)
        detalle = f": {ultima[:200]}" if ultima else ""
        print(f"ERROR: psql falló (código {exc.returncode}){detalle}", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"ERROR: no se pudo ejecutar psql ({type(exc).__name__})", file=sys.stderr)
        return 1

    try:
        data = _parse_sql_stdout(raw)
        if not _dict(data).get("def"):
            print("ERROR: ningún flujo de Dograh atiende el número (o no existe ese --workflow)", file=sys.stderr)
            return 1
        output = build_output(data, desde, hasta)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"ERROR: salida de psql ilegible ({type(exc).__name__})", file=sys.stderr)
        return 1

    if args.stdout_json:
        print(json.dumps(output, ensure_ascii=False))
        return 0

    try:
        destino = _write_output(output, Path(args.salida), args.owner)
    except (OSError, ValueError) as exc:
        print(f"ERROR: no se pudo escribir la salida ({type(exc).__name__})", file=sys.stderr)
        return 1

    try:
        _retener(Path(args.salida), output["semana"], args.retener_semanas)
    except OSError:
        pass

    tel = sum(run["pii"]["tel"] for run in output["runs"])
    nombre = sum(run["pii"]["nombre"] for run in output["runs"])
    email = sum(run["pii"]["email"] for run in output["runs"])
    print(f"voz-learning: {len(output['runs'])} llamadas, {destino}, "
          f"enmascarado tel={tel} nombre={nombre} email={email}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
