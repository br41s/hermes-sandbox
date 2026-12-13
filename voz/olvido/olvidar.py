#!/usr/bin/env python3
"""«Olvida mis datos»: vacía las llamadas de quien pidió que borremos sus datos.

Ali confirma la petición en la llamada y el nodo «Notas de llamada» de Dograh lo
apunta como ``"olvidar_datos": true`` en su JSON. Este script corre en el
servidor de voz (timer systemd, cada 15 min) dentro de la imagen del api de
Dograh, que trae la base de datos y el cliente de MinIO, y para cada llamada
marcada vacía TODAS las llamadas de ese número a la misma línea (la petición
hecha a BigLobster no toca las llamadas a la línea de otro cliente):

  * borra la grabación y la transcripción de MinIO;
  * vacía en ``workflow_runs`` las transcripciones (``logs``), las notas
    (``annotations``), los datos recogidos y el contexto, y quita el número del
    contexto y del nombre de la llamada;
  * vacía el cuerpo de sus envíos de webhook (llevan la nota y el número).

Las filas no se borran: se vacían. Así no se rompen las claves ajenas de Dograh
y siguen contando la duración y el coste. Una llamada sin número utilizable
(llamadas de prueba desde el navegador, número oculto) solo se vacía a sí misma:
nunca «todas las llamadas sin número».

No hace nada mientras el correo de la llamada marcada siga pendiente de envío:
lo vuelve a mirar en la siguiente pasada. No escribe nunca el número ni texto
de una llamada: el registro (``--registro``) guarda fecha, ids y cuántas.

Sin ``--aplicar`` solo dice cuántas llamadas vaciaría.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import Path

DIAS_ATRAS = 30
MIN_DIGITOS = 6
OLVIDADO = "olvidado"
# Lo único que se queda del contexto: nada de esto identifica a quien llama.
CONTEXTO_QUE_QUEDA = ("telephony_configuration_id", "workflow_run_id", "direction", "provider")

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def digitos(numero) -> str:
    return re.sub(r"\D", "", str(numero or ""))


def numero_utilizable(numero) -> bool:
    return len(digitos(numero)) >= MIN_DIGITOS


def leer_nota(annotations) -> dict | None:
    """El JSON del nodo de notas, o None si no lo hay o no se puede leer."""
    if isinstance(annotations, str):
        try:
            annotations = json.loads(annotations)
        except ValueError:
            return None
    if not isinstance(annotations, dict):
        return None
    for clave, valor in annotations.items():
        if not clave.startswith("qa_") or not isinstance(valor, dict):
            continue
        for resultado in (valor.get("node_results") or {}).values():
            crudo = (resultado or {}).get("raw_response") if isinstance(resultado, dict) else None
            if not isinstance(crudo, str):
                continue
            try:
                nota = json.loads(_FENCE.sub("", crudo.strip()))
            except ValueError:
                continue
            if isinstance(nota, dict):
                return nota
    return None


def pide_olvido(nota: dict | None) -> bool:
    # Strict JSON true: the notes model's output is the only trigger, so nothing looser counts.
    return (nota or {}).get("olvidar_datos") is True


def contexto_vaciado(contexto) -> dict:
    contexto = contexto if isinstance(contexto, dict) else {}
    limpio = {clave: contexto[clave] for clave in CONTEXTO_QUE_QUEDA if clave in contexto}
    limpio["caller_number"] = OLVIDADO
    return limpio


def nombre_vaciado(nombre: str, numero) -> str:
    """El nombre de la llamada («ARI Inbound <número>») sin el número."""
    nombre = str(nombre or "")
    if numero_utilizable(numero):
        # The same digits with any spacing, dots or dashes, and a leading «+» if there is one.
        patron = r"\+?" + r"[\s.\-()]*".join(digitos(numero))
        nombre = re.sub(patron, OLVIDADO, nombre)
    return nombre


def objetos_de(fila: dict) -> list[str]:
    return [clave for clave in (fila.get("recording_url"), fila.get("transcript_url")) if clave]


# --- Base de datos y MinIO: solo dentro de la imagen del api de Dograh ---------------------------

SQL_MARCADAS = """
SELECT r.id, r.initial_context, r.annotations
FROM workflow_runs r
WHERE r.created_at > now() - make_interval(days => :dias)
  AND r.is_completed
  AND r.annotations::text LIKE '%olvidar_datos%'
  AND NOT EXISTS (
    SELECT 1 FROM webhook_deliveries d WHERE d.workflow_run_id = r.id AND d.status = 'pending'
  )
ORDER BY r.id
"""

SQL_DEL_NUMERO = """
SELECT id, name, initial_context, recording_url, transcript_url,
       -- Fails closed: an unknown state (NULL) counts as still open, so the request waits.
       (is_completed IS NOT TRUE
        AND (created_at IS NULL OR created_at > now() - interval '2 hours')) AS en_curso
FROM workflow_runs
WHERE regexp_replace(coalesce(initial_context->>'caller_number', ''), '\\D', '', 'g') = :digitos
  AND initial_context->>'telephony_configuration_id' = :linea
ORDER BY id
"""

SQL_UNA = """
SELECT id, name, initial_context, recording_url, transcript_url, false AS en_curso
FROM workflow_runs WHERE id = :id
"""

SQL_VACIAR = """
UPDATE workflow_runs
SET logs = '{}', annotations = '{}', gathered_context = '{}', extra = '{}',
    initial_context = CAST(:contexto AS json), name = :nombre,
    recording_url = NULL, transcript_url = NULL, public_access_token = NULL
WHERE id = :id
"""

SQL_VACIAR_ENVIOS = """
UPDATE webhook_deliveries SET payload = '{}', last_error = NULL WHERE workflow_run_id = :id
"""


async def _filas(conexion, sql, **parametros):
    from sqlalchemy import text

    resultado = await conexion.execute(text(sql), parametros)
    return [dict(fila._mapping) for fila in resultado]


def linea_de(contexto) -> str:
    """The phone line the call came in on: a request only covers calls to that same line."""
    linea = (contexto or {}).get("telephony_configuration_id") if isinstance(contexto, dict) else None
    return str(linea) if linea not in (None, "") else ""


async def llamadas_a_vaciar(conexion, marcada: dict) -> list[dict]:
    contexto = marcada.get("initial_context") or {}
    numero, linea = contexto.get("caller_number"), linea_de(contexto)
    if numero_utilizable(numero) and linea:
        return await _filas(conexion, SQL_DEL_NUMERO, digitos=digitos(numero), linea=linea)
    return await _filas(conexion, SQL_UNA, id=marcada["id"])


def borrar_objetos(claves: list[str]) -> int:
    from api.services.storage import get_storage_for_backend

    almacen = get_storage_for_backend("minio")
    borrados = 0
    for clave in claves:
        almacen.client.remove_object(almacen.bucket_name, clave)  # no falla si ya no existe
        borrados += 1
    return borrados


async def pasada(aplicar: bool, dias: int) -> list[dict]:
    from sqlalchemy import text

    from api.db import db_client

    hechas = []
    marcadas = []
    async with db_client.engine.connect() as conexion:
        for fila in await _filas(conexion, SQL_MARCADAS, dias=dias):
            nota = leer_nota(fila["annotations"])
            if pide_olvido(nota):
                marcadas.append(fila)
            elif (nota or {}).get("olvidar_datos") not in (None, False):
                # Present but not a JSON true: never acted on, but visible in the journal.
                print(f"aviso: la llamada {fila['id']} trae olvidar_datos no booleano; no se vacía")
    for marcada in marcadas:
        async with db_client.engine.begin() as conexion:  # una transacción por petición
            filas = await llamadas_a_vaciar(conexion, marcada)
            if any(fila["en_curso"] is not False for fila in filas):
                # Another call from that number is still open: Dograh would write its data after
                # us. Keep the marker and finish the whole request on a later pass.
                print(f"petición en la llamada {marcada['id']}: espera, hay otra llamada en curso")
                continue
            claves = [clave for fila in filas for clave in objetos_de(fila)]
            if aplicar:
                # MinIO antes que la base de datos: si falla, la transacción no se confirma y la
                # siguiente pasada lo reintenta con las claves todavía guardadas.
                await asyncio.to_thread(borrar_objetos, claves)
                numero = (marcada.get("initial_context") or {}).get("caller_number")
                for fila in filas:
                    await conexion.execute(
                        text(SQL_VACIAR),
                        {
                            "id": fila["id"],
                            "contexto": json.dumps(contexto_vaciado(fila["initial_context"])),
                            "nombre": nombre_vaciado(fila["name"], numero),
                        },
                    )
                    await conexion.execute(text(SQL_VACIAR_ENVIOS), {"id": fila["id"]})
        hechas.append(
            {"marcada": marcada["id"], "llamadas": [fila["id"] for fila in filas], "objetos": len(claves)}
        )
    return hechas


def apuntar(registro: Path, hechas: list[dict]) -> None:
    fecha = datetime.now(UTC).isoformat(timespec="seconds")
    with registro.open("a", encoding="utf-8") as fichero:
        for hecha in hechas:
            fichero.write(json.dumps({"fecha": fecha, **hecha}) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--aplicar", action="store_true", help="vacía de verdad (sin esto, solo cuenta)")
    parser.add_argument("--dias", type=int, default=DIAS_ATRAS, help="busca marcas en estos días atrás")
    parser.add_argument("--registro", type=Path, help="fichero JSONL donde apuntar lo vaciado")
    args = parser.parse_args()
    hechas = asyncio.run(pasada(args.aplicar, args.dias))
    modo = "vaciadas" if args.aplicar else "se vaciarían"
    for hecha in hechas:
        print(f"petición en la llamada {hecha['marcada']}: {len(hecha['llamadas'])} llamadas {modo}, "
              f"{hecha['objetos']} ficheros")
    if not hechas:
        print("ninguna petición pendiente")
    if args.aplicar and hechas and args.registro:
        apuntar(args.registro, hechas)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
