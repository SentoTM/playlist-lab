"""Escuchas de ListenBrainz (la huella) y semillas que llegan con URI."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import semillas
from app.clients.metabrainz import MetabrainzGrafo

ID_DISCO = "7AHbaRIYnilUwe981nZpmi"


def escucha(uts, track="Merchandise", album="Repeater"):
    return {"listened_at": uts, "track_metadata": {
        "artist_name": "Fugazi", "release_name": album, "track_name": track}}


def recientes(paginas, desde=1):
    """`paginas`: lo que devuelve cada petición sucesiva."""
    c = MetabrainzGrafo("usuario")
    respuestas = iter([(200, {"payload": {"listens": p}}) for p in paginas])
    with mock.patch.object(c, "_pedir", side_effect=lambda *a, **k: next(respuestas)):
        return c.recent_tracks(desde)


class TestRecientes(unittest.TestCase):
    def test_una_pagina(self):
        res = recientes([[escucha(300), escucha(200, "Blueprint")]])
        self.assertEqual([t["track"] for t in res], ["Merchandise", "Blueprint"])
        self.assertEqual(res[0], {"artist": "Fugazi", "album": "Repeater",
                                  "track": "Merchandise", "uts": 300})

    def test_corta_en_desde(self):
        res = recientes([[escucha(300), escucha(50)]], desde=100)
        self.assertEqual([t["uts"] for t in res], [300])

    def test_pagina_hacia_atras(self):
        primera = [escucha(10_000 - i) for i in range(1000)]
        res = recientes([primera, [escucha(5000)]], desde=1)
        self.assertEqual(len(res), 1001)

    def test_vacio_y_sin_usuario(self):
        self.assertEqual(recientes([[]]), [])
        self.assertEqual(MetabrainzGrafo(None).recent_tracks(1), [])

    def test_error_no_se_traga(self):
        c = MetabrainzGrafo("usuario")
        with mock.patch.object(c, "_pedir", return_value=(503, None)):
            with self.assertRaises(RuntimeError):
                c.recent_tracks(1)


class TestPlantar(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(semillas, "RUTA", Path(tmp.name) / "s.json")
        p.start()
        self.addCleanup(p.stop)

    def test_con_prefijo_y_uri(self):
        s = semillas.plantar("L", f"album: Drive Like Jehu – Yank Crime | spotify:album:{ID_DISCO}", "h")
        self.assertEqual((s["artista"], s["obra"], s["tipo"]), ("Drive Like Jehu", "Yank Crime", "album"))

    def test_uri_de_disco_sin_prefijo(self):
        s = semillas.plantar("L", f"Drive Like Jehu – Yank Crime | spotify:album:{ID_DISCO}", "h")
        self.assertEqual((s["obra"], s["tipo"]), ("Yank Crime", "album"))

    def test_sin_uri_no_cambia(self):
        s = semillas.plantar("L", "Fugazi – Waiting Room", "h")
        self.assertEqual((s["artista"], s["obra"], s["tipo"]), ("Fugazi", "Waiting Room", "cancion"))


if __name__ == "__main__":
    unittest.main()
