"""La sesión de Spotify: refresco concurrente, fallos y login en el servidor."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

import httpx

from app import login_spotify, remoto
from app.clients import spotify
from app.clients.spotify import SpotifyAuthError, SpotifyClient, SpotifyTemporal

BASE = "https://lab.example"


class ConToken(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archivo = Path(tmp.name) / "token.json"
        for p in (mock.patch.object(spotify, "TOKEN_FILE", self.archivo),
                  mock.patch.dict(os.environ, {"SPOTIFY_CLIENT_ID": "cid", "PUBLIC_URL": BASE})):
            p.start()
            self.addCleanup(p.stop)

    def guardar(self, **extra):
        self.archivo.write_text(json.dumps({"access_token": "a0", "refresh_token": "r0",
                                            "scope": "x", "expires_at": 0, **extra}))

    def cliente(self, responder):
        sp = SpotifyClient("cid", "http://x/callback")
        sp._http = httpx.Client(transport=httpx.MockTransport(responder))
        return sp


class TestRefresco(ConToken):
    def test_varios_a_la_vez_refrescan_una_sola_vez(self):
        self.guardar(autorizado=123.0)
        usados = []

        def spotify_de_un_solo_uso(req):
            r = parse_qs(req.content.decode())["refresh_token"][0]
            time.sleep(0.02)
            if r in usados:
                return httpx.Response(400, json={"error": "invalid_grant"})
            usados.append(r)
            return httpx.Response(200, json={"access_token": "a1", "refresh_token": "r1",
                                             "expires_in": 3600})
        clientes = [self.cliente(spotify_de_un_solo_uso) for _ in range(8)]
        errores = []

        def ir(c):
            try:
                c._refresh()
            except Exception as e:  # noqa: BLE001
                errores.append(e)
        hilos = [threading.Thread(target=ir, args=(c,)) for c in clientes]
        [h.start() for h in hilos]
        [h.join() for h in hilos]
        self.assertEqual((errores, usados), ([], ["r0"]))
        self.assertEqual({c._token["access_token"] for c in clientes}, {"a1"})
        disco = json.loads(self.archivo.read_text())
        self.assertEqual((disco["refresh_token"], disco["autorizado"], disco["scope"]),
                         ("r1", 123.0, "x"))

    def test_un_fallo_pasajero_no_borra_la_sesion(self):
        self.guardar()
        for codigo in (429, 500, 503):
            sp = self.cliente(lambda r: httpx.Response(codigo, text="ups"))
            with self.assertRaises(SpotifyTemporal):
                sp._refresh()
            self.assertTrue(sp.authenticated and self.archivo.exists())

    def test_invalid_grant_cierra_la_sesion(self):
        self.guardar()
        sp = self.cliente(lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
        with self.assertRaises(SpotifyAuthError):
            sp._refresh()
        self.assertFalse(sp.authenticated or self.archivo.exists())

    def test_invalid_grant_pero_otro_proceso_ya_renovo(self):
        self.guardar()

        def otro(req):
            self.guardar(access_token="a9", expires_at=time.time() + 999)
            return httpx.Response(400, json={"error": "invalid_grant"})
        sp = self.cliente(otro)
        sp._refresh()
        self.assertEqual(sp._token["access_token"], "a9")

    def test_dias_de_permiso(self):
        self.guardar(autorizado=time.time() - 170 * 86400)
        self.assertEqual(self.cliente(None).dias_de_permiso(), 9)
        self.guardar()
        self.assertIsNone(self.cliente(None).dias_de_permiso())


class TestLoginServidor(ConToken):
    def setUp(self):
        super().setUp()
        from fastmcp import FastMCP
        from starlette.testclient import TestClient
        mcp = FastMCP("t")
        remoto.rutas_de_servicio(mcp)
        self.web = TestClient(mcp.http_app(), base_url=BASE, follow_redirects=False)

    def test_recorrido_completo(self):
        enlace = login_spotify.enlace(BASE)
        self.assertEqual(enlace, login_spotify.enlace(BASE))
        r = self.web.get(enlace)
        q = parse_qs(urlparse(r.headers["location"]).query)
        self.assertEqual(q["redirect_uri"], [BASE + "/spotify/callback"])
        canje = httpx.Response(200, json={"access_token": "a", "refresh_token": "r"},
                               request=httpx.Request("POST", "https://x"))
        with mock.patch.object(httpx.Client, "post", return_value=canje):
            malo = self.web.get("/spotify/callback?code=c&state=otro")
            self.assertEqual((malo.status_code, self.archivo.exists()), (403, False))
            vuelta = "/spotify/callback?code=c&state=" + q["state"][0]
            self.assertEqual(self.web.get(vuelta).status_code, 200)
            self.assertEqual(self.web.get(vuelta).status_code, 403)   # un solo uso
        sp = SpotifyClient("cid", "")
        self.assertTrue(sp.authenticated)
        self.assertGreaterEqual(sp.dias_de_permiso(), 179)

    def test_sin_clave_no_se_entra(self):
        for ruta in ("/spotify/entrar", "/spotify/entrar?clave=ñ",
                     "/spotify/callback?code=c&state="):
            self.assertEqual(self.web.get(ruta).status_code, 403)
        login_spotify.enlace(BASE)
        for ruta in ("/spotify/entrar", "/spotify/entrar?clave=ñ",
                     "/spotify/callback?code=c&state="):
            self.assertEqual(self.web.get(ruta).status_code, 403)


if __name__ == "__main__":
    unittest.main()
