"""Tests de sip_clientes.py sin Asterisk ni docker: python3 voz/test_sip_clientes.py"""

import contextlib
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sip_clientes


def leer(ruta):
    with open(ruta, encoding="utf-8") as fichero:
        return fichero.read()


def digest(usuario, clave):
    return hashlib.md5(f"{usuario}:biglobster-voz:{clave}".encode(), usedforsecurity=False).hexdigest()


class Base(unittest.TestCase):
    """DIR temporal y un Asterisk de mentira que, por defecto, carga todo."""

    def setUp(self):
        self.carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(self.carpeta.cleanup)
        self.parchear("DIR", self.carpeta.name)
        self.recargas = 0
        self.parchear("recargar_asterisk", self.recargar)
        self.parchear("endpoint_cargado", lambda usuario: True)
        self.parchear("transporte_tls_cargado", lambda: True)

    def parchear(self, nombre, valor):
        original = getattr(sip_clientes, nombre)
        setattr(sip_clientes, nombre, valor)
        self.addCleanup(setattr, sip_clientes, nombre, original)

    def recargar(self):
        self.recargas += 1
        return True

    def ruta(self, cliente):
        return os.path.join(sip_clientes.DIR, f"{cliente}.conf")

    def apartados(self, cliente, motivo):
        return sorted(
            nombre for nombre in os.listdir(sip_clientes.DIR) if nombre.startswith(f"{cliente}.conf.{motivo}-")
        )

    def ejecutar(self, *argv, entrada=""):
        salida = io.StringIO()
        original, sys.stdin = sys.stdin, io.StringIO(entrada)
        self.addCleanup(setattr, sys, "stdin", original)
        with contextlib.redirect_stdout(salida):
            codigo = sip_clientes.main(list(argv))
        return codigo, json.loads(salida.getvalue())


class AltaTwilioTest(Base):
    def test_creates_a_twilio_user_with_a_digest_password(self):
        codigo, documento = self.ejecutar("alta", "shoroban")
        self.assertEqual(codigo, 0)
        usuario, clave = documento["usuario"], documento["password"]
        self.assertRegex(usuario, r"^ali[a-z0-9]{12}$")
        self.assertEqual(len(clave), 32)
        self.assertEqual(stat.S_IMODE(os.stat(self.ruta("shoroban")).st_mode), 0o640)
        texto = leer(self.ruta("shoroban"))
        self.assertIn(f"password_digest=MD5:{digest(usuario, clave)}", texto)
        self.assertNotIn(clave, texto)
        self.assertIn(f"match_request_uri=/^sips?:{usuario}@/", texto)
        self.assertEqual(documento["sip_uri"], f"sip:{usuario}@{sip_clientes.SIP_HOST};transport=udp")
        self.assertEqual(documento["dograh_direccion"], usuario)
        self.assertIn(usuario, documento["twiml"])
        self.assertIn(clave, documento["twiml"])
        self.assertIn("edge=frankfurt", documento["twiml"])
        self.assertEqual(self.recargas, 1)


class AltaZadarmaTest(Base):
    def test_creates_a_zadarma_user_without_password(self):
        codigo, documento = self.ejecutar("alta", "shoroban", "--proveedor", "zadarma")
        self.assertEqual(codigo, 0)
        self.assertRegex(documento["usuario"], r"^ali[a-z0-9]{24}$")
        self.assertNotIn("password", documento)
        self.assertNotIn("twiml", documento)
        texto = leer(self.ruta("shoroban"))
        self.assertNotIn("type=auth", texto)
        self.assertNotIn("auth=", texto)
        self.assertIn(f"match_request_uri=/^sips?:{documento['usuario']}@/", texto)


class AltaRepetidaTest(Base):
    def test_the_second_alta_fails_and_leaves_the_file(self):
        self.ejecutar("alta", "shoroban")
        antes = leer(self.ruta("shoroban"))
        codigo, documento = self.ejecutar("alta", "shoroban")
        self.assertEqual(codigo, 3)
        self.assertEqual(documento["error"], "existe")
        self.assertEqual(leer(self.ruta("shoroban")), antes)
        self.assertEqual(self.recargas, 1)


class ClienteInvalidoTest(Base):
    def test_a_bad_cliente_is_rejected_before_any_file(self):
        for cliente in ("Shoroban", "a", "../x", "x" * 50):
            codigo, documento = self.ejecutar("alta", cliente)
            self.assertEqual(codigo, 2, cliente)
            self.assertEqual(documento["error"], "datos", cliente)
        self.assertEqual(os.listdir(sip_clientes.DIR), [])

    def test_a_bad_proveedor_is_rejected(self):
        codigo, documento = self.ejecutar("alta", "shoroban", "--proveedor", "otro")
        self.assertEqual(codigo, 2)
        self.assertEqual(documento["error"], "datos")
        self.assertEqual(os.listdir(sip_clientes.DIR), [])


class AltaFallidaTest(Base):
    def test_a_failed_load_keeps_the_file_as_fallo(self):
        self.parchear("endpoint_cargado", lambda usuario: False)
        codigo, documento = self.ejecutar("alta", "shoroban")
        self.assertEqual(codigo, 4)
        self.assertEqual(documento["error"], "asterisk")
        self.assertFalse(os.path.exists(self.ruta("shoroban")))
        self.assertEqual(len(self.apartados("shoroban", "fallo")), 1)
        self.assertEqual(self.recargas, 2)

    def test_a_failed_reload_also_aparta_the_file(self):
        self.parchear("recargar_asterisk", lambda: False)
        codigo, documento = self.ejecutar("alta", "shoroban")
        self.assertEqual(codigo, 4)
        self.assertEqual(documento["error"], "asterisk")
        self.assertFalse(os.path.exists(self.ruta("shoroban")))
        self.assertEqual(len(self.apartados("shoroban", "fallo")), 1)


class ClaveNuevaTest(Base):
    def test_rotates_the_key_of_the_same_user(self):
        _, alta = self.ejecutar("alta", "shoroban")
        codigo, documento = self.ejecutar("clave-nueva", "shoroban")
        self.assertEqual(codigo, 0)
        self.assertEqual(documento["usuario"], alta["usuario"])
        self.assertEqual(len(documento["password"]), 32)
        self.assertNotEqual(documento["password"], alta["password"])
        texto = leer(self.ruta("shoroban"))
        self.assertIn(f"password_digest=MD5:{digest(documento['usuario'], documento['password'])}", texto)
        self.assertNotIn(alta["password"], texto)
        self.assertIn("edge=frankfurt", documento["twiml"])

    def test_a_zadarma_customer_has_no_key(self):
        self.ejecutar("alta", "shoroban", "--proveedor", "zadarma")
        codigo, documento = self.ejecutar("clave-nueva", "shoroban")
        self.assertEqual(codigo, 2)
        self.assertEqual(documento["error"], "datos")

    def test_a_missing_customer_is_no_existe(self):
        codigo, documento = self.ejecutar("clave-nueva", "shoroban")
        self.assertEqual(codigo, 3)
        self.assertEqual(documento["error"], "no_existe")

    def test_a_failed_reload_restores_the_previous_file(self):
        self.ejecutar("alta", "shoroban")
        antes = leer(self.ruta("shoroban"))
        self.parchear("endpoint_cargado", lambda usuario: False)
        codigo, documento = self.ejecutar("clave-nueva", "shoroban")
        self.assertEqual(codigo, 4)
        self.assertEqual(documento["error"], "asterisk")
        self.assertEqual(leer(self.ruta("shoroban")), antes)


class BajaTest(Base):
    def test_renames_the_file_and_verifies_the_endpoint_is_gone(self):
        self.ejecutar("alta", "shoroban")
        self.parchear("endpoint_cargado", lambda usuario: False)
        codigo, documento = self.ejecutar("baja", "shoroban")
        self.assertEqual(codigo, 0)
        self.assertEqual(documento, {"cliente": "shoroban", "baja": True})
        self.assertFalse(os.path.exists(self.ruta("shoroban")))
        self.assertEqual(len(self.apartados("shoroban", "baja")), 1)

    def test_a_still_loaded_endpoint_is_an_error(self):
        self.ejecutar("alta", "shoroban")
        codigo, documento = self.ejecutar("baja", "shoroban")
        self.assertEqual(codigo, 4)
        self.assertEqual(documento["error"], "asterisk")
        self.assertFalse(os.path.exists(self.ruta("shoroban")))
        self.assertEqual(len(self.apartados("shoroban", "baja")), 1)

    def test_a_missing_customer_is_no_existe(self):
        codigo, documento = self.ejecutar("baja", "shoroban")
        self.assertEqual(codigo, 3)
        self.assertEqual(documento["error"], "no_existe")


class WhatsappTest(Base):
    NUMERO, CLAVE = "+34981123456", "Meta/clave+1=="

    def alta(self, cliente="shoroban", numero=NUMERO, clave=CLAVE):
        return self.ejecutar("alta-whatsapp", cliente, "--numero", numero, entrada=clave + "\n")

    def ruta_wa(self, cliente="shoroban"):
        return self.ruta(f"{cliente}.wa")

    def test_creates_the_line_and_never_shows_the_password(self):
        codigo, documento = self.alta()
        self.assertEqual(codigo, 0)
        usuario = documento["usuario"]
        self.assertRegex(usuario, r"^ali[a-z0-9]{12}$")
        self.assertEqual(
            documento,
            {"cliente": "shoroban", "proveedor": "whatsapp", "usuario": usuario, "dograh_direccion": usuario},
        )
        texto = leer(self.ruta_wa())
        self.assertNotIn(self.CLAVE, texto)
        self.assertIn(f"password_digest=MD5:{digest('34981123456', self.CLAVE)}", texto)
        self.assertIn("username=34981123456\n", texto)
        self.assertIn("match_request_uri=/^sips?:[+]?34981123456@/", texto)
        self.assertIn("context=from-whatsapp", texto)
        self.assertEqual(stat.S_IMODE(os.stat(self.ruta_wa()).st_mode), 0o640)

    def test_a_second_run_keeps_the_user_and_takes_the_new_password_and_number(self):
        _, primera = self.alta()
        codigo, segunda = self.alta(numero="+34986000111", clave="otra-clave")
        self.assertEqual((codigo, segunda["usuario"]), (0, primera["usuario"]))
        texto = leer(self.ruta_wa())
        self.assertIn(digest("34986000111", "otra-clave"), texto)
        self.assertNotIn("34981123456", texto)

    def test_a_refused_second_run_restores_the_line(self):
        self.alta()
        antes = leer(self.ruta_wa())
        self.parchear("endpoint_cargado", lambda usuario: False)
        codigo, documento = self.alta(clave="otra-clave")
        self.assertEqual((codigo, documento["error"]), (4, "asterisk"))
        self.assertEqual(leer(self.ruta_wa()), antes)

    def test_a_refused_first_run_leaves_no_line(self):
        self.parchear("endpoint_cargado", lambda usuario: False)
        self.assertEqual(self.alta()[0], 4)
        self.assertEqual(sip_clientes.rutas_conf(), [])
        self.assertEqual(len(self.apartados("shoroban.wa", "fallo")), 1)

    def test_a_number_of_another_customer_is_refused(self):
        self.alta()
        codigo, documento = self.alta(cliente="otra")
        self.assertEqual((codigo, documento["error"]), (3, "existe"))
        self.assertFalse(os.path.exists(self.ruta_wa("otra")))

    def test_without_the_tls_transport_nothing_is_written(self):
        self.parchear("transporte_tls_cargado", lambda: False)
        self.assertEqual(self.alta()[0], 4)
        self.assertEqual((sip_clientes.rutas_conf(), self.recargas), ([], 0))

    def test_bad_input_is_rejected(self):
        for numero, clave in (("981123456", self.CLAVE), ("+34 981", self.CLAVE), (self.NUMERO, ""), (self.NUMERO, "con espacios")):
            codigo, documento = self.alta(numero=numero, clave=clave)
            self.assertEqual((codigo, documento["error"]), (2, "datos"))
        self.assertEqual(sip_clientes.rutas_conf(), [])

    def test_the_phone_line_is_a_separate_file(self):
        self.alta()
        codigo, telefono = self.ejecutar("alta", "shoroban")
        self.assertEqual(codigo, 0)
        antes = leer(self.ruta_wa())
        self.assertEqual(self.ejecutar("clave-nueva", "shoroban")[1]["usuario"], telefono["usuario"])
        self.assertEqual(leer(self.ruta_wa()), antes)
        self.assertEqual([linea["proveedor"] for linea in self.ejecutar("lista")[1]], ["twilio", "whatsapp"])

    def test_baja_takes_both_lines_or_the_only_one(self):
        self.alta()
        self.ejecutar("alta", "shoroban")
        self.alta(cliente="otra", numero="+34986000111")
        self.parchear("endpoint_cargado", lambda usuario: False)
        for cliente in ("shoroban", "otra"):
            self.assertEqual(self.ejecutar("baja", cliente), (0, {"cliente": cliente, "baja": True}))
            self.assertEqual(len(self.apartados(f"{cliente}.wa", "baja")), 1)
        self.assertEqual(len(self.apartados("shoroban", "baja")), 1)
        self.assertEqual(sip_clientes.rutas_conf(), [])


class ListaTest(Base):
    def test_lists_the_customers_and_ignores_other_files(self):
        _, biglobster = self.ejecutar("alta", "biglobster")
        _, shoroban = self.ejecutar("alta", "shoroban", "--proveedor", "zadarma")
        with open(os.path.join(sip_clientes.DIR, "biglobster.conf.baja-20260101000000"), "w", encoding="utf-8") as fichero:
            fichero.write("; voz-cliente cliente=biglobster proveedor=twilio usuario=aliviejo fecha=2026-01-01T00:00:00+00:00\n")
        with open(os.path.join(sip_clientes.DIR, "sin-cabecera.conf"), "w", encoding="utf-8") as fichero:
            fichero.write("[algo]\ntype=endpoint\n")
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            codigo = sip_clientes.main(["lista"])
        self.assertEqual(codigo, 0)
        crudo = salida.getvalue()
        self.assertNotIn("password", crudo)
        self.assertEqual(
            json.loads(crudo),
            [
                {"cliente": "biglobster", "proveedor": "twilio", "usuario": biglobster["usuario"]},
                {"cliente": "shoroban", "proveedor": "zadarma", "usuario": shoroban["usuario"]},
            ],
        )

    def test_a_missing_dir_is_an_empty_list(self):
        sip_clientes.DIR = os.path.join(self.carpeta.name, "no-existe")
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            codigo = sip_clientes.main(["lista"])
        self.assertEqual(codigo, 0)
        self.assertEqual(json.loads(salida.getvalue()), [])


class EndpointCargadoTest(unittest.TestCase):
    def parchear_run(self, falso):
        original = subprocess.run
        subprocess.run = falso
        self.addCleanup(setattr, subprocess, "run", original)

    def correr(self, salida, codigo=0):
        self.parchear_run(lambda *args, **kwargs: subprocess.CompletedProcess(args, codigo, salida, ""))
        return sip_clientes.endpoint_cargado("ali123")

    def test_the_listed_endpoint_is_loaded(self):
        self.assertTrue(self.correr(" Endpoint:  ali123/  Not in use  0 of inf\n"))

    def test_another_endpoint_is_not_loaded(self):
        self.assertFalse(self.correr(" Endpoint:  ali999/  Not in use  0 of inf\n"))

    def test_a_failed_command_is_not_loaded(self):
        self.assertFalse(self.correr(" Endpoint:  ali123/  Not in use  0 of inf\n", codigo=1))


if __name__ == "__main__":
    unittest.main()
