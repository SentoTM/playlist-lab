"""El mapa de la música con MusicBrainz + ListenBrainz (sustituye a Last.fm).

Desde el 1 de diciembre de 2026 las claves de la API de Last.fm exigen Pro,
así que esto ocupa su lugar con la MISMA interfaz que tenía `LastfmClient`
(mismos métodos y mismas claves en lo que devuelven), para que el resto del
código no note el cambio:

- Etiquetas, géneros y países: MusicBrainz (lo que etiqueta la comunidad).
- Audiencia: la API de popularidad de ListenBrainz. `listeners` son
  USUARIOS DE LISTENBRAINZ, no oyentes de Last.fm: la escala es unas 15 veces
  menor (Radiohead ~460.000, Vetusta Morla ~15.000, Biznaga ~300) y la
  música española sale aún más baja. Los umbrales viven en app/audiencia.py.
- Similares: co-escucha de ListenBrainz (laboratorio).
- Lo tuyo (tops, escuchas, scrobbles): tu usuario de ListenBrainz
  (LISTENBRAINZ_USER), al que llegan tu Spotify y lo importado de Last.fm.

Sin clave: todo es público. Con LISTENBRAINZ_TOKEN las peticiones van
identificadas (límites más holgados). Los métodos de consulta degradan a
vacío si algo falla; `recent_tracks` sí lanza, para que la huella no dé por
cubierto un hueco que no se pudo leer.
"""
import logging
import threading
import time
import unicodedata

import httpx

from .. import cache
from .listenbrainz import ListenbrainzClient
from .musicbrainz import MusicbrainzClient

log = logging.getLogger("playlist_lab.metabrainz")
API = "https://api.listenbrainz.org/1"
UA = "playlist-lab/0.3 (uso personal; https://github.com/SentoTM/playlist-lab)"

# Los periodos que entendía Last.fm → los de ListenBrainz
PERIODOS = {"7day": "week", "1month": "month", "3month": "quarter",
            "6month": "half_yearly", "12month": "year", "overall": "all_time"}

TTL_MBID = 90 * 86400       # el MBID de un artista no cambia
TTL_POPULARIDAD = 7 * 86400
TTL_TOPS = 6 * 3600


def _norm(nombre: str) -> str:
    s = unicodedata.normalize("NFKD", nombre or "").encode("ascii", "ignore").decode()
    return " ".join(s.lower().replace("&", "and").split())


class MetabrainzGrafo:
    peticiones = 0   # contador compartido, como el que tenía Last.fm

    def __init__(self, username: str | None = None, token: str | None = None,
                 mb: MusicbrainzClient | None = None,
                 lb: ListenbrainzClient | None = None):
        self.username = username or None
        headers = {"User-Agent": UA, "Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Token {token}"
        self._http = httpx.Client(timeout=25, headers=headers, follow_redirects=True)
        self.mb = mb or MusicbrainzClient()
        self.lb = lb or ListenbrainzClient()
        self._lock = threading.Lock()
        self._mbids: dict[str, dict] = {}     # norm(nombre) → {mbid, name, tags}
        self._pop: dict[str, dict] = {}       # mbid → {listeners, playcount}

    # ---------- HTTP ----------

    def _pedir(self, metodo: str, ruta: str, **kw):
        """Petición a ListenBrainz con un reintento si pide esperar (429).
        Devuelve (status, json|None)."""
        for intento in range(2):
            type(self).peticiones += 1
            resp = self._http.request(metodo, f"{API}{ruta}", **kw)
            if resp.status_code == 429 and intento == 0:
                espera = float(resp.headers.get("X-RateLimit-Reset-In") or 2)
                time.sleep(min(max(espera, 1), 10))
                continue
            if resp.status_code != 200:
                return resp.status_code, None
            try:
                return 200, resp.json()
            except ValueError:
                return resp.status_code, None
        return 429, None

    def _get(self, ruta: str, **params):
        try:
            return self._pedir("GET", ruta, params=params)[1]
        except httpx.HTTPError as e:
            log.warning("ListenBrainz falló en %s: %s", ruta, e)
            return None

    # ---------- nombres ↔ MBID ----------

    def _recordar_artista(self, a: dict) -> None:
        """Guarda nombre→MBID de un artista que ya vino en una búsqueda."""
        if a.get("id") and a.get("name"):
            ficha = {"mbid": a["id"], "name": a["name"],
                     "tags": [t["name"] for t in sorted(a.get("tags") or [],
                                                         key=lambda t: -t.get("count", 0))][:8]}
            with self._lock:
                self._mbids.setdefault(_norm(a["name"]), ficha)

    def _ficha(self, nombre: str) -> dict | None:
        """{mbid, name, tags} del artista; MusicBrainz solo si no lo sabemos."""
        clave = _norm(nombre)
        with self._lock:
            if clave in self._mbids:
                return self._mbids[clave]
        hay, ficha = cache.obtener(f"mbid:{clave}", TTL_MBID)
        if not hay:
            a = self.mb.find_artist(nombre)
            ficha = ({"mbid": a["mbid"], "name": a["artist"], "tags": a.get("tags") or []}
                     if a and a.get("mbid") else None)
            cache.guardar(f"mbid:{clave}", ficha)
        if ficha:
            with self._lock:
                self._mbids[clave] = ficha
        return ficha

    # ---------- popularidad ----------

    def popularidad(self, mbids: list[str]) -> dict[str, dict]:
        """mbid → {listeners, playcount} (usuarios y escuchas en ListenBrainz),
        en lotes; lo ya consultado no se vuelve a pedir."""
        faltan = []
        for m in dict.fromkeys(x for x in mbids if x):
            if m in self._pop:
                continue
            hay, v = cache.obtener(f"lbpop:{m}", TTL_POPULARIDAD)
            if hay:
                self._pop[m] = v
            else:
                faltan.append(m)
        for i in range(0, len(faltan), 100):
            lote = faltan[i:i + 100]
            try:
                _, datos = self._pedir("POST", "/popularity/artist",
                                       json={"artist_mbids": lote})
            except httpx.HTTPError as e:
                log.warning("Popularidad de ListenBrainz falló: %s", e)
                datos = None
            for fila in datos or []:
                v = {"listeners": int(fila.get("total_user_count") or 0),
                     "playcount": int(fila.get("total_listen_count") or 0)}
                self._pop[fila.get("artist_mbid")] = v
                cache.guardar(f"lbpop:{fila.get('artist_mbid')}", v)
        return {m: self._pop.get(m, {"listeners": 0, "playcount": 0}) for m in mbids if m}

    def _ordenar_por_audiencia(self, artistas: list[dict]) -> list[dict]:
        pop = self.popularidad([a["id"] for a in artistas])
        for a in artistas:
            a["_oyentes"] = pop.get(a["id"], {}).get("listeners", 0)
        return sorted(artistas, key=lambda a: -a["_oyentes"])

    def _buscar_artistas(self, consulta: str, cuantos: int) -> list[dict]:
        """Búsqueda de artistas en MusicBrainz, de 100 en 100, cacheada."""
        clave = f"mbbusca:{consulta}:{cuantos}"
        hay, res = cache.obtener(clave, 7 * 86400)
        if not hay:
            res = []
            for offset in range(0, cuantos, 100):
                data = self.mb._get("/artist", query=consulta, limit=100, offset=offset)
                bloque = data.get("artists") or []
                res += [{"id": a.get("id"), "name": a.get("name"), "tags": a.get("tags")}
                        for a in bloque if a.get("id")]
                if len(bloque) < 100:
                    break
            cache.guardar(clave, res)
        for a in res:
            self._recordar_artista(a)
        return res

    # ---------- la interfaz de MetabrainzGrafo ----------

    def similar_tracks(self, artist: str, track: str, limit: int = 20) -> list[dict]:
        return []   # nadie lo usaba; ListenBrainz no lo ofrece de forma estable

    def similar_artists(self, artist: str, limit: int = 15) -> list[dict]:
        """[{'name', 'match'}], `match` de 0 a 1 respecto al más parecido."""
        ficha = self._ficha(artist)
        if not ficha:
            return []
        sims = self.lb.similares(ficha["mbid"], limit)
        tope = max((s.get("afinidad") or 0 for s in sims), default=0) or 1
        for s in sims:
            if s.get("mbid"):
                with self._lock:
                    self._mbids.setdefault(_norm(s["artist"]),
                                           {"mbid": s["mbid"], "name": s["artist"], "tags": []})
        return [{"name": s["artist"], "match": round((s.get("afinidad") or 0) / tope, 2)}
                for s in sims]

    def tag_info(self, tag: str) -> dict:
        """MusicBrainz no describe etiquetas: solo cuántos artistas la llevan
        (la descripción la pone Wikipedia en explore_genre)."""
        data = self.mb._get("/artist", query=f'tag:"{tag}"', limit=1)
        return {"tag": tag, "reach": None, "total": data.get("count"), "resumen": ""}

    def tag_top_artists(self, tag: str, limit: int = 50, page: int = 1) -> list[dict]:
        """Artistas con esa etiqueta en MusicBrainz, de más a menos escuchados
        en ListenBrainz. `page` baja hacia los menos conocidos."""
        cuantos = min(max((page + 1) * limit, 100), 500)
        artistas = self._ordenar_por_audiencia(
            self._buscar_artistas(f'tag:"{tag}"', cuantos))
        tramo = artistas[(page - 1) * limit: page * limit]
        return [{"name": a["name"]} for a in tramo]

    def geo_top_artists(self, country: str, limit: int = 50, page: int = 1) -> list[dict]:
        artistas = self._ordenar_por_audiencia(
            self._buscar_artistas(f'area:"{country}"', min(max((page + 1) * limit, 100), 500)))
        tramo = artistas[(page - 1) * limit: page * limit]
        return [{"name": a["name"], "listeners": a["_oyentes"]} for a in tramo]

    def tag_top_albums(self, tag: str, limit: int = 50, page: int = 1) -> list[dict]:
        """Álbumes con esa etiqueta, ordenados por escuchas en ListenBrainz."""
        clave = f"mbrg:{tag}"
        hay, grupos = cache.obtener(clave, 7 * 86400)
        if not hay:
            data = self.mb._get("/release-group",
                                query=f'tag:"{tag}" AND primarytype:album', limit=100)
            grupos = [{"id": rg.get("id"), "name": rg.get("title"),
                       "artist": ", ".join(c["name"] for c in (rg.get("artist-credit") or [])
                                           if isinstance(c, dict) and c.get("name"))}
                      for rg in data.get("release-groups") or []
                      if rg.get("id") and not rg.get("secondary-types")]
            cache.guardar(clave, grupos)
        pop = {}
        try:
            _, datos = self._pedir("POST", "/popularity/release-group",
                                   json={"release_group_mbids": [g["id"] for g in grupos]})
            pop = {f.get("release_group_mbid"): f.get("total_listen_count") or 0
                   for f in datos or []}
        except httpx.HTTPError as e:
            log.warning("Popularidad de discos falló: %s", e)
        grupos = sorted(grupos, key=lambda g: -pop.get(g["id"], 0))
        tramo = grupos[(page - 1) * limit: page * limit]
        return [{"name": g["name"], "artist": g["artist"]} for g in tramo]

    def artist_top_albums(self, artist: str, limit: int = 10) -> list[dict]:
        ficha = self._ficha(artist)
        if not ficha:
            return []
        datos = self._get(f"/popularity/top-release-groups-for-artist/{ficha['mbid']}")
        out = []
        for f in datos or []:
            rg = f.get("release_group") or {}
            if (rg.get("type") or "Album") != "Album":
                continue
            out.append({"name": rg.get("name") or (f.get("release") or {}).get("name"),
                        "artist": (f.get("artist") or {}).get("name") or ficha["name"]})
        return [a for a in out if a["name"]][:limit]

    def artist_info(self, artist: str) -> dict:
        """Audiencia (usuarios de ListenBrainz), etiquetas y similares.
        `escuchas_por_oyente` alto = público pequeño pero devoto."""
        ficha = self._ficha(artist)
        if not ficha:
            return {}
        pop = self.popularidad([ficha["mbid"]]).get(ficha["mbid"], {})
        oyentes, escuchas = pop.get("listeners", 0), pop.get("playcount", 0)
        tags = ficha.get("tags")
        if not tags:   # vino de una búsqueda sin etiquetas: ficha completa
            a = self.mb.find_artist(ficha["name"])
            tags = (a or {}).get("tags") or []
        return {
            "artist": ficha["name"],
            "mbid": ficha["mbid"],
            "listeners": oyentes,
            "playcount": escuchas,
            "escuchas_por_oyente": round(escuchas / oyentes, 1) if oyentes else 0,
            "tags": tags[:8],
            "similares": [s["name"] for s in self.similar_artists(ficha["name"], 8)],
            "bio": "",   # la biografía la da Wikipedia
            "fuente_audiencia": "usuarios de ListenBrainz",
        }

    # ---------- lo del usuario ----------

    def _top(self, tipo: str, periodo: str, limit: int) -> list[dict]:
        if not self.username:
            return []
        rango = PERIODOS.get(periodo, periodo)
        clave = f"lbtop:{self.username}:{tipo}:{rango}:{limit}"

        def traer():
            filas, offset = [], 0
            while len(filas) < limit:
                cuantos = min(limit - len(filas), 1000)
                datos = self._get(f"/stats/user/{self.username}/{tipo}",
                                  range=rango, count=cuantos, offset=offset)
                bloque = ((datos or {}).get("payload") or {}).get(tipo) or []
                filas += bloque
                if len(bloque) < cuantos:
                    break
                offset += cuantos
            return filas
        hay, filas = cache.obtener(clave, TTL_TOPS)
        if not hay:
            filas = traer()
            if filas:   # sin estadísticas aún (204) no se cachea: llegarán pronto
                cache.guardar(clave, filas)
        return filas or []

    def user_top_artists(self, period: str = "overall", limit: int = 30) -> list[dict]:
        return [{"name": a.get("artist_name", ""), "playcount": int(a.get("listen_count") or 0)}
                for a in self._top("artists", period, limit) if a.get("artist_name")]

    def user_top_tracks(self, period: str = "overall", limit: int = 50) -> list[dict]:
        return [{"name": t.get("track_name", ""), "artist": t.get("artist_name", ""),
                 "playcount": int(t.get("listen_count") or 0)}
                for t in self._top("recordings", period, limit) if t.get("track_name")]

    def user_artist_playcount(self, artist: str) -> int:
        """Escuchas del usuario a un artista según su top de siempre (hasta
        1000 artistas); 0 si no está."""
        clave = _norm(artist)
        for a in self.user_top_artists("overall", 1000):
            if _norm(a["name"]) == clave:
                return a["playcount"]
        return 0

    def recent_tracks(self, desde: int, max_paginas: int = 20) -> list[dict]:
        """Escuchas desde un instante (unix), de la más reciente a la más antigua.
        Lanza RuntimeError si ListenBrainz no responde."""
        if not self.username:
            return []
        # La API siempre ordena de más reciente a más antigua: se empieza por
        # lo último y se pagina hacia atrás hasta pasar de `desde`.
        out, cursor = [], None
        for _ in range(max_paginas):
            params = {"count": 1000}
            if cursor is not None:
                params["max_ts"] = cursor
            try:
                status, datos = self._pedir("GET", f"/user/{self.username}/listens",
                                            params=params)
            except httpx.HTTPError as e:
                raise RuntimeError(f"ListenBrainz no respondió: {e}") from e
            if status != 200:
                raise RuntimeError(f"ListenBrainz devolvió {status} al leer escuchas")
            escuchas = ((datos or {}).get("payload") or {}).get("listens") or []
            for l in escuchas:
                uts = int(l.get("listened_at") or 0)
                if uts < desde:
                    continue
                tm = l.get("track_metadata") or {}
                out.append({"artist": tm.get("artist_name", ""),
                            "album": tm.get("release_name", "") or "",
                            "track": tm.get("track_name", ""), "uts": uts})
            if len(escuchas) < 1000:
                break
            cursor = int(escuchas[-1].get("listened_at") or 0)
            if cursor <= desde:
                break
        return out


_grafo: MetabrainzGrafo | None = None


def grafo_desde_entorno() -> MetabrainzGrafo:
    """El grafo compartido (sus cachés en memoria duran lo que el proceso).
    Usuario y token de ListenBrainz salen de LISTENBRAINZ_USER y
    LISTENBRAINZ_TOKEN; sin usuario funciona todo menos lo tuyo."""
    global _grafo
    if _grafo is None:
        import os
        _grafo = MetabrainzGrafo(os.getenv("LISTENBRAINZ_USER") or None,
                                 os.getenv("LISTENBRAINZ_TOKEN") or None)
    return _grafo
