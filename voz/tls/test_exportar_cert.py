"""Tests de exportar_cert.py con certificados de mentira: python3 voz/tls/test_exportar_cert.py"""

import base64
import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import exportar_cert

HOST = "voz.example.com"


def par(carpeta, host=HOST, dias=90):
    clave, cadena = os.path.join(carpeta, "k"), os.path.join(carpeta, "c")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-keyout", clave, "-out", cadena, "-days", str(dias), "-subj", f"/CN={host}",
                    "-addext", f"subjectAltName=DNS:{host}"], check=True, capture_output=True, timeout=30)
    with open(clave, "rb") as uno, open(cadena, "rb") as otro:
        return uno.read(), otro.read()


class ExportarTest(unittest.TestCase):
    def setUp(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.base, self.tls = carpeta.name, os.path.join(carpeta.name, "tls")
        os.mkdir(self.tls)
        self.pem, self.acme, env = (os.path.join(self.tls, "voz.pem"), os.path.join(self.base, "acme.json"),
                                    os.path.join(self.base, ".env"))
        with open(env, "w", encoding="utf-8") as fichero:
            fichero.write(f"OTRA=1\nVOZ_TLS_HOST={HOST}\n")
        self.ordenes, self.transportes = [], "Transport:  transport-tls  tls  0  0  0.0.0.0:5061\n"
        for nombre, valor in (("ACME", self.acme), ("DIR", self.tls), ("ENV", env), ("_asterisk", self.asterisk),
                              ("ASTERISK_GID", os.getgid())):
            self.addCleanup(setattr, exportar_cert, nombre, getattr(exportar_cert, nombre))
            setattr(exportar_cert, nombre, valor)

    def asterisk(self, orden):
        self.ordenes.append(orden)
        return self.transportes

    def traefik(self, clave, cadena, main=HOST, sans=None):
        entrada = {"domain": {"main": main, "sans": sans}, "key": base64.b64encode(clave).decode(),
                   "certificate": base64.b64encode(cadena).decode()}
        with open(self.acme, "w", encoding="utf-8") as fichero:
            json.dump({"letsencrypt": {"Certificates": [entrada]}}, fichero)

    def correr(self):
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(salida):
            codigo = exportar_cert.main()
        self.assertNotIn("PRIVATE", salida.getvalue())
        return codigo, salida.getvalue()

    def test_writes_once_and_reloads_only_when_it_changes(self):
        clave, cadena = par(self.base)
        self.traefik(clave, cadena, main="otro.example.com", sans=[HOST])
        self.assertEqual(self.correr()[0], 0)
        with open(self.pem, "rb") as fichero:
            self.assertEqual(fichero.read(), clave + cadena)
        self.assertEqual(stat.S_IMODE(os.stat(self.pem).st_mode), 0o640)
        self.assertEqual(os.listdir(self.tls), ["voz.pem"])
        self.assertEqual(self.ordenes[0], "module reload res_pjsip.so")
        self.ordenes.clear()
        self.assertEqual(self.correr()[0], 0)
        self.assertEqual(self.ordenes, [])
        self.traefik(*par(self.base))
        self.assertEqual(self.correr()[0], 0)
        self.assertEqual(self.ordenes[0], "module reload res_pjsip.so")

    def test_a_bad_certificate_never_replaces_the_good_one(self):
        self.traefik(*par(self.base))
        self.correr()
        with open(self.pem, "rb") as fichero:
            bueno = fichero.read()
        self.ordenes.clear()
        clave, _ = par(self.base)
        _, ajena = par(self.base)
        for malo in ((clave, ajena), par(self.base, host="otro.example.com"), par(self.base, dias=1), (b"x", b"y")):
            self.traefik(*malo)
            self.assertEqual(self.correr()[0], 1)
            with open(self.pem, "rb") as fichero:
                self.assertEqual(fichero.read(), bueno)
        self.assertEqual((self.ordenes, os.listdir(self.tls)), ([], ["voz.pem"]))

    def test_a_reload_that_did_not_take_is_retried(self):
        self.traefik(*par(self.base))
        self.transportes = "No objects found.\n"
        codigo, texto = self.correr()
        self.assertEqual(codigo, 1)
        self.assertIn("reinicia", texto)
        self.transportes = "Transport:  transport-tls\n"
        self.assertEqual(self.correr()[0], 0)
        self.assertIn("sin cambios", self.correr()[1])

    def test_no_certificate_yet_or_no_host_is_said(self):
        self.traefik(*par(self.base), main="otro.example.com")
        self.assertIn("todavía no tiene", self.correr()[1])
        with open(self.acme, "w", encoding="utf-8") as fichero:
            fichero.write("{")
        self.assertEqual(self.correr()[0], 1)
        with open(exportar_cert.ENV, "w", encoding="utf-8") as fichero:
            fichero.write("VOZ_TLS_HOST=\n")
        self.assertIn("VOZ_TLS_HOST", self.correr()[1])


if __name__ == "__main__":
    unittest.main()
