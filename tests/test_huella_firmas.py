"""La huella con discos firmados por varios y el aviso de usuario que falta."""
import datetime as dt
import unittest
from unittest import mock

from app import huella

HOY = dt.date(2026, 12, 17)


def escuchas(artista, album, pistas):
    uts = int(dt.datetime(2026, 12, 13, 19).timestamp())
    return [{"uts": uts + i * 200, "artist": artista, "album": album, "track": t}
            for i, t in enumerate(pistas)]


def fila(scrobbles, artista, album, n):
    listas = {"L": {"fecha": "2026-12-13", "elementos": [
        {"tipo": "album", "artista": artista, "album": album, "pistas": n}]}}
    return huella.calcular(scrobbles, [], listas, HOY)["L"]["elementos"][0]


class TestFirmas(unittest.TestCase):
    def test_disco_a_duo(self):
        s = escuchas("Isobel Campbell, Mark Lanegan", "Ballad of the Broken Seas",
                     ["Deus Ibi Est", "Black Mountain"])
        f = fila(s, "Isobel Campbell", "Ballad of the Broken Seas", 2)
        self.assertEqual((f["escuchas"], f["estado"]), (2, "entero"))

    def test_vale_cualquier_firmante(self):
        s = escuchas("Isobel Campbell, Mark Lanegan", "Ballad of the Broken Seas", ["Revolver"])
        self.assertEqual(fila(s, "Mark Lanegan", "Bubblegum", 15)["otras_cosas_del_artista"], 1)

    def test_grupo_con_coma_propia(self):
        s = escuchas("Black Country, New Road", "Ants From Up There", ["Concorde"])
        f = fila(s, "Black Country, New Road", "Ants From Up There", 10)
        self.assertEqual(f["escuchas"], 1)      # y no contada dos veces

    def test_no_casa_por_parecido(self):
        s = escuchas("Campbell, Otro", "Ballad of the Broken Seas", ["Revolver"])
        self.assertEqual(fila(s, "Isobel Campbell", "Ballad of the Broken Seas", 12)["escuchas"], 0)

    def test_sin_artista(self):
        self.assertEqual(huella._claves_artista(""), set())
        self.assertEqual(huella._claves_artista(None), set())


class TestStatus(unittest.TestCase):
    def estado(self, usuario):
        import mcp_server
        sp = mock.Mock(authenticated=False)
        with mock.patch.object(mcp_server, "_clients",
                               return_value=(sp, mock.Mock(username=usuario), None)):
            f = mcp_server.status
            return getattr(f, "fn", f)()

    def test_avisa_si_falta_el_usuario(self):
        res = self.estado(None)
        self.assertIsNone(res["listenbrainz"])
        self.assertTrue(any("LISTENBRAINZ_USER" in a for a in res["warnings"]))

    def test_callado_si_esta(self):
        res = self.estado("SentoTM")
        self.assertEqual(res["listenbrainz"], "SentoTM")
        self.assertFalse([w for w in res["warnings"] if "LISTENBRAINZ" in w])


if __name__ == "__main__":
    unittest.main()
