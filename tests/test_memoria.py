"""Que la RAM no crezca sin límite: purga de caché, volcado agrupado,
tope de la caché en memoria y presupuesto de Spotify que sobrevive reinicios."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app import cache, jobs
from app.clients.spotify import _Presupuesto


class ConCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archivo = Path(tmp.name) / "c.json"
        for p in (mock.patch.object(cache, "ARCHIVO", self.archivo),
                  mock.patch.object(cache, "_memoria", None),
                  mock.patch.object(cache, "ESPERA_VOLCADO", 60)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(cache.recargar)


class TestPurga(ConCache):
    def test_al_cargar_se_tira_lo_que_nadie_va_a_leer(self):
        ahora = time.time()
        self.archivo.write_text(json.dumps({
            "lbpop:viejo": {"t": ahora - 40 * 86400, "v": 1},
            "lbpop:nuevo": {"t": ahora - 3 * 86400, "v": 2},
            "mbid:x": {"t": ahora - 60 * 86400, "v": 3},
            "biblioteca": {"t": ahora - 200 * 86400, "v": 4},
        }))
        self.assertEqual(set(cache.estado(True)), {"lbpop:nuevo", "mbid:x", "biblioteca"})


class TestVolcado(ConCache):
    def test_agrupa_escrituras_y_volcar_las_fuerza(self):
        for i in range(50):
            cache.guardar(f"res3:{i}", i)
        self.assertFalse(self.archivo.exists())  # nada escrito todavía
        cache.volcar()
        self.assertEqual(len(json.loads(self.archivo.read_text())), 50)

    def test_recargar_descarta_lo_pendiente(self):
        cache.guardar("res3:a", 1)
        cache.recargar()
        cache.volcar()
        self.assertFalse(self.archivo.exists())


class TestJobs(unittest.TestCase):
    def test_los_terminados_viejos_se_sueltan(self):
        with mock.patch.dict(jobs._jobs, clear=True):
            jobs._jobs["viejo"] = {"estado": "listo", "terminado": time.time() - jobs.TTL - 1,
                                   "iniciado": 0, "resultado": {"x": 1}, "error": None}
            jobs.run_or_wait("nuevo", lambda: {"ok": True}, wait_seconds=2)
            self.assertNotIn("viejo", jobs._jobs)


class TestPresupuestoEnDisco(unittest.TestCase):
    def test_sobrevive_a_un_reinicio(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "cuota.json"
            p = _Presupuesto(limite=2, reserva=0, archivo=f)
            p.gastar("GET", "/me")
            p.gastar("GET", "/me")
            p.anotar_bloqueo(123.0)
            otro = _Presupuesto(limite=2, reserva=0, archivo=f)
            self.assertEqual(otro.estado()["usadas"], 2)
            self.assertEqual(otro.bloqueo_guardado, 123.0)


if __name__ == "__main__":
    unittest.main()
