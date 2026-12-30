"""Servidor MCP de Playlist Lab: centro de consulta y creación.

La app no recomienda: da datos (qué escuchas, qué conoces, señales de
ListenBrainz, búsqueda en Spotify) y ejecuta (resuelve y crea playlists). La
curación la hace la IA que conversa contigo (Claude o ChatGPT), combinando
tu perfil con su conocimiento de escenas, discografías y crítica.

    python mcp_server.py            # stdio (Claude Desktop)
    python mcp_server.py --http     # streamable HTTP en http://127.0.0.1:8877/mcp (ChatGPT vía túnel)
"""
import logging
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from fastmcp import FastMCP

load_dotenv(Path(__file__).resolve().parent / ".env")

from app import (atlas as atlas_mod, balance, cache, conexiones, discovery, homonimos, dossier, editar as editar_mod, semillas as semillas_mod, setlists as setlists_mod, explore, genealogy, historial, huella as huella_mod, jobs,  # noqa: E402
                 library, notes, novedades_mes, radar as radar_mod, recetas, seguimiento,
                 taste, vet)
from app.clients.calendarios import CalendariosClient  # noqa: E402
from app.clients.deezer import DeezerClient          # noqa: E402
from app.clients.metabrainz import MetabrainzGrafo, grafo_desde_entorno          # noqa: E402
from app.clients.musicbrainz import MusicbrainzClient  # noqa: E402
from app.clients.kexp import KexpClient              # noqa: E402
from app.clients.listenbrainz import ListenbrainzClient  # noqa: E402
from app.clients import press as press_mod          # noqa: E402
from app.clients.press import FEEDS, PressClient     # noqa: E402
from app.clients.spotify import SpotifyClient, SpotifyRateLimited  # noqa: E402
from app.clients.statsfm import StatsfmClient        # noqa: E402
from app.clients.wikidata import WikidataClient      # noqa: E402
from app.clients.setlistfm import SetlistfmClient    # noqa: E402
from app.clients.wikipedia import WikipediaClient    # noqa: E402
from app.text import des_escapar, norm                            # noqa: E402

WEB_PORT = os.getenv("WEB_PORT", "8888")  # la web local de login (no confundir con PORT del servidor)
from app import remoto  # noqa: E402

mcp = FastMCP("playlist-lab", **remoto.opciones_de_seguridad())
remoto.rutas_de_servicio(mcp)
press = PressClient()
mb = MusicbrainzClient()
wiki = WikipediaClient()
kexp = KexpClient()
wd = WikidataClient()
lb = ListenbrainzClient()
sfm = SetlistfmClient()
deezer = DeezerClient()
calendarios_cli = CalendariosClient()

log = logging.getLogger("playlist_lab.mcp")
_cache: dict = {}
CACHE_TTL = 1800  # 30 min: los tops no cambian en una conversación


def _clients() -> tuple[SpotifyClient, MetabrainzGrafo | None, StatsfmClient | None]:
    sp = SpotifyClient(os.getenv("SPOTIFY_CLIENT_ID", ""),
                       f"http://127.0.0.1:{WEB_PORT}/callback")
    lf = grafo_desde_entorno()
    sf = (StatsfmClient(os.getenv("STATSFM_USERNAME", ""))
          if os.getenv("STATSFM_USERNAME") else None)
    return sp, lf, sf


def dt_hoy() -> str:
    import datetime as _dt
    return _dt.date.today().isoformat()


def _require_lb_user(lf: MetabrainzGrafo) -> MetabrainzGrafo:
    """La huella necesita TUS escuchas: sin usuario de ListenBrainz no hay."""
    if not lf.username:
        raise RuntimeError("Falta LISTENBRAINZ_USER en el entorno: sin él no "
                           "se pueden leer tus escuchas.")
    return lf


def _require_lastfm(lf: MetabrainzGrafo | None) -> MetabrainzGrafo:
    if not lf:
        raise RuntimeError("MusicBrainz/ListenBrainz no disponible: "
                           "sin ellos no hay mapa de géneros ni escenas.")
    return lf


BIBLIOTECA_TTL = 7 * 24 * 3600   # cambia despacio y cuesta ~18 peticiones
CONOCIDOS_TTL = 12 * 3600
PERFIL_TTL = 6 * 3600


def _biblioteca(sp) -> dict:
    """La biblioteca guardada, cacheada en disco: es lo único que pedimos a
    Spotify para el perfil, y es lo que nadie más tiene.

    Si Spotify nos tiene frenados NO se cachea el fallo: guardar un vacío
    durante siete días convertiría un problema de una hora en una semana de
    perfil incompleto.
    """
    hay, valor = cache.obtener("biblioteca", BIBLIOTECA_TTL)
    if hay:
        return valor or {}
    try:
        valor = taste.library(sp)
    except SpotifyRateLimited as e:
        log.warning("Biblioteca no disponible ahora: %s", e)
        return {}
    cache.guardar("biblioteca", valor)
    return valor


def _known(sp, lf, sf) -> dict:
    """Lo que ya conoce, más lo que ha dicho que no quiere volver a ver.

    Los vetados entran aquí a propósito: para el filtrado son equivalentes a
    'ya lo conoce', así que ninguna herramienta de descubrimiento los
    propondrá por su cuenta.
    """
    # Sin cuota de Spotify: stats.fm + ListenBrainz + la biblioteca ya cacheada
    hay, guardado = cache.obtener("known", CONOCIDOS_TTL)
    if hay:
        conocidos = dict(guardado)
    else:
        biblio = _biblioteca(sp)
        conocidos = taste.known_artists(sf, lf, biblio)
        if biblio:  # sin biblioteca el mapa está cojo: no lo fijamos 12 h
            cache.guardar("known", conocidos)
        conocidos = dict(conocidos)
    artistas = notes.cargar()["artistas"]
    for clave, veredicto in notes.vetados().items():
        conocidos.setdefault(clave, {"artist": artistas[clave]["artista"]})
        conocidos[clave]["descartado_por_ti"] = veredicto
    return conocidos


def _require_auth(sp: SpotifyClient):
    if not sp.authenticated:
        raise RuntimeError(
            "Sin sesión de Spotify. " + remoto.como_entrar_en_spotify())


CACHE_MAX = 100  # entradas: cada una puede ser un mapa de género entero


def _cached(key: str, fn):
    ahora = time.time()
    hit = _cache.get(key)
    if hit and ahora - hit[0] < CACHE_TTL:
        return hit[1]
    val = fn()
    # Nada se borraba nunca: lo caducado seguía ocupando RAM hasta reiniciar.
    for k in [k for k, (t, _v) in _cache.items() if ahora - t >= CACHE_TTL]:
        del _cache[k]
    _cache.pop(key, None)
    _cache[key] = (ahora, val)
    while len(_cache) > CACHE_MAX:
        del _cache[next(iter(_cache))]  # el más antiguo
    return val


# ---------- consulta ----------

@mcp.tool()
def status(detalle: bool = False) -> dict:
    """Estado: fuentes configuradas, sesión de Spotify y avisos.

    `detalle=True` lista cada entrada de la caché (respuesta muy larga).
    """
    sp, lf, sf = _clients()
    user = None
    if sp.authenticated:
        try:
            me = sp.me()
            user = me.get("display_name") or me.get("id")
        except Exception as e:  # noqa: BLE001
            # si la sesión acaba de morir, el aviso de abajo da el enlace
            user = f"error: {e}" if sp.authenticated else None
    avisos = sf.privacy_warnings() if sf else []
    dias = sp.dias_de_permiso()
    if not sp.authenticated:
        avisos.append("Sin sesión de Spotify. " + remoto.como_entrar_en_spotify())
    elif dias is not None and dias <= 14:
        avisos.append(f"El permiso de Spotify caduca en {max(dias, 0)} días. "
                      "Conviene renovarlo ya. " + remoto.como_entrar_en_spotify())
    if not lf.username:
        avisos.append(
            "Falta LISTENBRAINZ_USER en el entorno: footprint, seeds y what_works "
            "no pueden leer sus escuchas. Dile que añada la variable (su usuario "
            "de ListenBrainz) en Railway y que despliegue el cambio.")
    faltan = sp.missing_scopes() if sp.authenticated else []
    if faltan:
        avisos.append(
            "Al token de Spotify le faltan permisos (" + ", ".join(faltan) +
            "). " + remoto.como_entrar_en_spotify() + " Mientras tanto, no uses "
            "now_playing ni cuentes con los artistas que sigue.")
    bloqueo = SpotifyClient.segundos_bloqueado()
    if bloqueo:
        avisos.append(
            f"Spotify tiene limitada la app {bloqueo // 60} min más (cuota del "
            "modo desarrollo). Evita consultas grandes hasta entonces; lo "
            "cacheado sigue funcionando.")
    return {
        "spotify_configured": bool(os.getenv("SPOTIFY_CLIENT_ID")),
        "spotify_session": user,
        "listenbrainz": lf.username, "statsfm": bool(sf),
        "dias_hasta_nuevo_login": dias,   # None: token anterior a este dato
        "permisos_que_faltan": faltan,
        "spotify_bloqueado_segundos": bloqueo,
        "peticiones_a_spotify_en_esta_sesion": SpotifyClient.peticiones,
        "veces_limitado": SpotifyClient.limitaciones,
        # qué código corre: en Railway, el commit desplegado (None en local)
        "commit_desplegado": (os.getenv("RAILWAY_GIT_COMMIT_SHA") or "")[:7] or None,
        "presupuesto_spotify": SpotifyClient.presupuesto.estado(),
        "cache_en_disco": cache.estado(detalle),
        "warnings": avisos,
    }


@mcp.tool()
def taste_profile() -> dict:
    """Perfil de gustos del usuario: EMPIEZA SIEMPRE POR AQUÍ antes de proponer.

    Devuelve, por periodo (últimas semanas / últimos meses / siempre), sus
    artistas y canciones más escuchados con géneros y número de escuchas; su
    biblioteca guardada (otra señal: guardar es decidir, repetir no);
    `fase_actual` (quién suena ahora y no venía de largo, la pista más útil)
    y `generos_principales`.

    Sale de stats.fm, que recoge todo su historial de Spotify, así que NO
    gasta cuota de Spotify. Se cachea en disco 6 h.

    Para saber si conoce a un artista concreto usa check_known, no esto: el
    perfil son solo sus tops, y escucha mucho más de lo que aparece aquí.
    """
    sp, lf, sf = _clients()
    if not sf:
        raise RuntimeError("stats.fm no está configurado y es la fuente del "
                           "perfil (STATSFM_USERNAME en .env).")
    return cache.recordar(
        "profile", PERFIL_TTL,
        lambda: taste.taste_profile(sf, _biblioteca(sp)))


@mcp.tool()
def my_library() -> dict:
    """Lo que el usuario ha GUARDADO en Spotify: canciones y álbumes.

    Señal distinta de los tops: guardar es una decisión deliberada, repetir
    no. Aquí salen discos que aprecia aunque no suenen a diario y artistas
    que ningún top muestra. Mira también qué ha guardado últimamente: dice
    hacia dónde va ahora mismo. Se cachea 30 min.
    """
    sp, _, _ = _clients()
    _require_auth(sp)
    return _biblioteca(sp)


@mcp.tool()
def my_playlists(mine_only: bool = True) -> list:
    """Las playlists del usuario: cómo organiza él la música.

    Los nombres y tamaños dicen para qué usa cada cosa (trabajar, correr, un
    género, un viaje). Útil antes de crear una nueva: para no duplicar, para
    seguir su forma de nombrarlas, o para proponer ampliar una existente.
    Con playlist_contents puedes ver qué hay dentro de una.
    """
    sp, _, _ = _clients()
    _require_auth(sp)
    return _cached(f"playlists:{mine_only}", lambda: taste.playlists(sp, mine_only))


@mcp.tool()
def playlist_contents(playlist_id: str, limit: int = 100) -> dict:
    """Qué hay dentro de una playlist suya (id de my_playlists).

    Sirve para entender un contexto concreto ("mi playlist de currar") antes
    de ampliarla o de hacer una hermana.
    """
    sp, _, _ = _clients()
    _require_auth(sp)
    tracks = sp.playlist_tracks(playlist_id, limit)
    return {"n": len(tracks), "tracks": [
        {"artist": (t.get("artists") or [{}])[0].get("name"),
         "title": t.get("name"),
         "album": (t.get("album") or {}).get("name")} for t in tracks]}


@mcp.tool()
def now_playing() -> dict:
    """Qué está sonando ahora mismo, si hay algo.

    Para encargos del tipo "pon algo que siga a esto". Requiere haber hecho
    login después de añadir el permiso user-read-currently-playing.
    """
    sp, _, _ = _clients()
    _require_auth(sp)
    t = sp.currently_playing()
    if not t:
        return {"sonando": None,
                "nota": ("Nada sonando, o falta el permiso: `status` lo "
                         "dice y da el enlace para concederlo.")}
    return {"sonando": {"artist": (t.get("artists") or [{}])[0].get("name"),
                        "title": t.get("name"),
                        "album": (t.get("album") or {}).get("name"),
                        "uri": t.get("uri")}}


@mcp.tool()
def listening_history(source: str = "statsfm", kind: str = "artists",
                      range: str = "lifetime", limit: int = 50, offset: int = 0) -> list:
    """Historial en bruto cuando el perfil no basta. Máximo 200 por fuente;
    pagina con `offset` de 50 en 50. Se cachea 6 h.

    source: "statsfm" (historial completo; range: weeks|months|lifetime),
    "listenbrainz" (tu historial de ListenBrainz, que incluye lo importado de
    Last.fm; range: 7day|1month|3month|6month|12month|overall) o
    "spotify" (range: short_term|medium_term|long_term). kind: artists|tracks.
    `offset` permite paginar (p. ej. artistas del 50 al 100).
    """
    sp, lf, sf = _clients()
    if source == "statsfm":
        if not sf:
            raise RuntimeError("stats.fm no configurado")
        # Pedir 100+ de golpe llegó a colgarse 4 minutos: se trae como mucho
        # 200, se cachea en disco y se sirve por tramos desde ahí.
        tope = min(limit + offset, 200)
        clave = f"statsfm:{kind}:{range}:{tope}"
        traer = ((lambda: sf.top_artists(range, tope)) if kind == "artists"
                 else (lambda: sf.top_tracks(range, tope)))
        res = jobs.run_or_wait(clave, lambda: {"items": cache.recordar(clave, 6 * 3600, traer)},
                               wait_seconds=35)
        if "items" not in res:
            return [res]  # "en curso": que vuelva a llamar
        return res["items"][offset:offset + limit]
    if source in ("listenbrainz", "lastfm"):   # "lastfm": nombre antiguo
        if not lf.username:
            raise RuntimeError("Falta LISTENBRAINZ_USER en el entorno")
        items = (lf.user_top_artists(range, limit + offset) if kind == "artists"
                 else lf.user_top_tracks(range, limit + offset))
        return items[offset:]
    _require_auth(sp)
    if kind == "artists":
        return [{"name": a["name"], "genres": a.get("genres", [])}
                for a in sp.top_artists(range, min(limit + offset, 50))][offset:]
    return [{"name": t.get("name"),
             "artist": (t.get("artists") or [{}])[0].get("name"),
             "album": (t.get("album") or {}).get("name")}
            for t in sp.top_tracks(range, min(limit + offset, 50))][offset:]


@mcp.tool()
def check_known(artists: list[str], deep: bool = True) -> dict:
    """¿Conoce ya el usuario a estos artistas? Solo para una duda suelta.
    Para validar una PROPUESTA usa vet_candidates: además de esto trae
    audiencia, radio, prensa, etapa y el control de diversidad.

    Devuelve `nivel`: nuevo < rozado (hasta 15 escuchas) < conocido < muy
    escuchado. `known` solo es True desde "conocido": lo rozado SÍ se puede
    proponer, porque él valora las segundas escuchas.

    Devuelve por artista: known (bool) y evidencia (puesto en sus tops de
    Spotify, canciones o álbumes guardados, si lo sigue, scrobbles en
    ListenBrainz, streams en stats.fm). Con deep=True
    consulta además en ListenBrainz los que no aparecen en ningún top (detecta
    artistas escuchados poco pero escuchados).
    """
    sp, lf, sf = _clients()
    _require_auth(sp)
    known = _known(sp, lf, sf)
    opiniones = notes.para(artists)
    out = {}
    for name in artists:
        e = known.get(norm(name))
        if e:
            evidencia = {k: v for k, v in e.items() if k != "artist"}
            nivel = vet.nivel_de_conocimiento(evidencia)
        elif deep and lf and lf.username:
            plays = lf.user_artist_playcount(name)
            evidencia = {"lastfm_plays": plays}
            nivel = vet.nivel_de_conocimiento(None, plays)
        else:
            evidencia, nivel = {}, "nuevo"
        out[name] = {"nivel": nivel,
                     "known": nivel in ("conocido", "muy escuchado"),
                     **evidencia}
        if name in opiniones:
            op = opiniones[name]
            out[name]["tu_opinion"] = {k: v for k, v in op.items()
                                       if k != "artista"}
        listas = historial.listas_de(name)
        if listas:
            out[name]["ya_propuesto_en"] = listas[:3]
    return out


@mcp.tool()
def similar_artists(artist: str, limit: int = 15, only_unknown: bool = True) -> list:
    """Artistas similares según ListenBrainz (señal colaborativa, no crítica).

    Con only_unknown=True se descartan los que el usuario ya conoce.
    Contrasta el resultado con tu propio criterio: es co-escucha real (quien
    escucha a uno escucha al otro), no crítica. `match` va de 0 a 1 respecto
    al más parecido.
    """
    sp, lf, sf = _clients()
    sims = lf.similar_artists(artist, limit * 2 if only_unknown else limit)
    if only_unknown:
        _require_auth(sp)
        known = _known(sp, lf, sf)
        sims = [s for s in sims if norm(s["name"]) not in known]
    return sims[:limit]


@mcp.tool()
def search(query: str, kind: str = "album", limit: int = 5) -> list:
    """Busca en Spotify. kind: album | track | artist.

    Filtros útiles: 'album:Nombre artist:Grupo', 'year:2020-2024'. OJO:
    'genre:' ya no filtra y los campos popularity/genres vienen vacíos para
    apps nuevas (deprecación de Spotify). Para explorar por género usa
    explore_genre o discover_emerging."""
    sp, _, _ = _clients()
    _require_auth(sp)
    if kind == "album":
        return [{"album": a.get("name"),
                 "artist": (a.get("artists") or [{}])[0].get("name"),
                 "year": (a.get("release_date") or "")[:4],
                 "type": a.get("album_type"), "n_tracks": a.get("total_tracks"),
                 "id": a.get("id")} for a in sp.search_album(query, limit)]
    if kind == "artist":
        return [{"artist": a.get("name"), "genres": a.get("genres", []),
                 "popularity": a.get("popularity"), "id": a.get("id")}
                for a in sp.search_artist(query, limit)]
    return [library._track_summary(t) for t in sp.search_track(query, limit)]


@mcp.tool()
def album_info(artist: str, album: str) -> dict:
    """Detalle de un álbum (año, duración, pistas) para decidir si encaja
    (p. ej. máx. ~70 min para una playlist de álbumes)."""
    sp, _, _ = _clients()
    _require_auth(sp)
    a = library.find_album(sp, artist, album)
    if not a:
        return {"error": f"No encuentro '{album}' de {artist} en Spotify"}
    return library.album_details(sp, a["id"])


@mcp.tool()
def new_releases(months: int = 3, include_known_artists: bool = True) -> dict:
    """Discos publicados hace poco DENTRO de su órbita musical. Para
    emergentes y novedades en general, usa ANTES `radar`, que es instantáneo
    y ya viene validado; esto es lento y cubre solo su órbita cercana.

    Cruza los últimos lanzamientos de sus artistas, de los vecinos de estos
    (ListenBrainz) y de las novedades de Spotify, y los separa en `de_los_tuyos`
    (artistas que ya escucha) y `alrededor` (artistas que aún no conoce, que
    es donde suele estar lo interesante). Tarda ~20-40 s; se cachea 30 min.

    Esto es lo que una búsqueda web no te da: novedades filtradas por ÉL.
    Para contexto y crítica de esas novedades, combínalo con music_press.

    NO gasta cuota de Spotify: pregunta a MusicBrainz, que da la fecha de
    primera edición y solo limita a una petición por segundo. A cambio tarda
    (~30 s) y algún lanzamiento de los últimos días puede no estar catalogado
    todavía. Se calcula en segundo plano: si la respuesta dice
    `vuelve_a_llamar`, llama otra vez con los MISMOS parámetros.
    """
    sp, lf, sf = _clients()
    _require_auth(sp)
    key = f"new:{months}:{include_known_artists}"

    def calcular(paso):
        paso("leyendo lo que ya conoces (stats.fm, ListenBrainz y tu biblioteca)")
        known = _known(sp, lf, sf)
        return discovery.new_releases(sp, lf, sf, known, months,
                                      include_known_artists, paso=paso, mb=mb)

    return jobs.run_or_wait(key, calcular)


def _fuentes_sin_spotify() -> tuple[MetabrainzGrafo | None, StatsfmClient | None]:
    """ListenBrainz y stats.fm sin crear siquiera el cliente de Spotify."""
    lf = grafo_desde_entorno()
    sf = (StatsfmClient(os.getenv("STATSFM_USERNAME", ""))
          if os.getenv("STATSFM_USERNAME") else None)
    return lf, sf


@mcp.tool()
def monthly_releases(mes: str, limite: int = 30, min_escuchas: int = 10) -> dict:
    """LOS DISCOS QUE HAN SALIDO EN UN MES y probablemente le interesan, por
    afinidad y con el porqué de cada uno. Es la fuente de la lista mensual de
    novedades: úsala ANTES que artist_releases, que gasta cuota de Spotify.

    NO GASTA CUOTA DE SPOTIFY: ni una petición (lo dice
    `estadisticas.peticiones_a_spotify`, que debe salir 0). Spotify solo se
    usa después, una vez, para crear la lista con create_playlist.

    `mes` en formato "AAAA-MM" (p. ej. "2026-10"); solo cuenta lo publicado
    dentro de ese mes natural. Rastrea cientos de artistas: todo su
    historial de stats.fm con al menos `min_escuchas` escuchas (no solo los
    tops), sus artistas de ListenBrainz, los que sigue o guarda (si ya están en
    caché), los vecinos de sus artistas de los últimos seis meses (`órbita`)
    y lo que citan el radar, la prensa y los calendarios de lanzamientos
    (Dod Magazine, Binaural, Bandcamp Daily) aunque no lo escuche
    (`internacional`, validado con vet_candidates y sus géneros). Los
    lanzamientos salen de Deezer, con MusicBrainz de respaldo.

    Solo discos: álbumes y EPs de 4 o más canciones. Singles, directos,
    remezclas, reediciones, deluxes y ediciones japonesas, recopilatorios y
    bandas sonoras van a `descartados` con su motivo. `dudoso` marca posibles
    homónimos (géneros que no cuadran, muy pocos fans): no los metas sin
    mirarlos.

    Cada disco trae artista, título, fecha, tipo, canciones, minutos, sello,
    relacion (de_los_tuyos / órbita / internacional), sus escuchas del
    artista, puntos, porque (una frase), fuentes, dudoso y los ids de Deezer
    y MusicBrainz.

    La primera vez en el mes tarda varios minutos y va en segundo plano: si
    la respuesta dice `vuelve_a_llamar`, llama otra vez con los MISMOS
    parámetros. Después todo está en caché y es casi instantánea.
    """
    lf, sf = _fuentes_sin_spotify()
    try:
        novedades_mes.rango_mes(mes)
    except ValueError as e:
        return {"error": str(e)}

    def calcular(paso):
        hay, biblio = cache.obtener("biblioteca", 365 * 24 * 3600)  # solo caché
        hay_k, conocidos = cache.obtener("known", 7 * 24 * 3600)
        if not hay_k:
            conocidos = taste.known_artists(sf, lf, biblio if hay else None)

        def vet_fn(nombres):
            if not lf:
                return {}
            return vet.validar(nombres, lf, kexp, conocidos, notes.para(list(nombres)),
                               mb=None)

        return novedades_mes.calcular(
            mes, sf, lf, deezer, mb, kexp, calendarios_cli,
            biblio if hay else None, notes.vetados(), vet_fn,
            min_escuchas=min_escuchas, paso=paso,
            contar_spotify=lambda: SpotifyClient.peticiones)

    res = jobs.run_or_wait(f"monthly:{mes}:{min_escuchas}", calcular)
    if "discos" in res:
        res = dict(res)
        res["fuera_por_limite"] = max(0, len(res["discos"]) - limite)
        res["discos"] = res["discos"][:limite]
    return res


@mcp.tool()
def music_press(sources: list[str] = [], since_days: int = 21,
                limit_per_source: int = 8) -> dict:
    """Artículos y reseñas recientes de la prensa musical (RSS).

    Tu conocimiento tiene fecha de corte: usa esto para saber qué se ha
    publicado y reseñado últimamente antes de hablar de novedades.
    sources (vacío = todas): """ + ", ".join(FEEDS) + """.
    Devuelve titular, fecha, resumen y enlace. Se cachea 30 min.
    """
    key = f"press:{','.join(sorted(sources))}:{since_days}:{limit_per_source}"
    return _cached(key, lambda: press.fetch(sources or None, limit_per_source,
                                            since_days))


@mcp.tool()
def verify(artist: str, album: str = "", discography: bool = False) -> dict:
    """Comprueba datos en MusicBrainz antes de afirmarlos.

    Con `artist` solo: país, años de actividad, si sigue en activo y
    etiquetas. Con `album`: fecha de la PRIMERA publicación (no la
    reedición), tipo y sello. Con discography=True: sus álbumes de estudio
    ordenados por fecha.

    Úsalo siempre que vayas a dar un año, un sello o una discografía: es
    justo lo que un modelo tiende a inventarse.
    """
    out: dict = {"artist_info": mb.find_artist(artist)}
    if album:
        out["release"] = mb.find_release(artist, album)
        if out["release"] is None:
            out["nota"] = (f"MusicBrainz no encuentra '{album}' de {artist}: "
                           "revisa el título o el nombre antes de afirmarlo.")
    if discography:
        out["discografia"] = mb.discography(artist)
    return out


# ---------- cómo quiere que le propongan ----------

METODO = """\
IDIOMA: habla SIEMPRE en castellano, también en los mensajes intermedios
mientras usas herramientas ("Voy a comprobar…", no "Let me check…").

CÓMO USAR LAS HERRAMIENTAS AL PROPONER (aprendido de la primera semana real)

Tu propio conocimiento es la mejor fuente para los CLÁSICOS y la HISTORIA: ahí
no hace falta aval externo. Las herramientas se ganan el sueldo en tres sitios,
y en esos no son opcionales:

1. Saber qué conoce ya. Pasa SIEMPRE la lista de candidatos por
   vet_candidates (una sola llamada para todos). Niveles: nuevo < rozado <
   conocido < muy escuchado. Si pide DESCUBRIR, fuera conocidos y muy
   escuchados; "rozado" SÍ vale (él quiere segundas escuchas), dilo: "ya lo
   rozaste". Si la petición es un momento o una sensación, algo conocido
   puede entrar de ancla si encaja de diez: poco y avisando.

2. Lo NUEVO y lo EMERGENTE. Tu conocimiento tiene fecha de corte: no sabes
   qué suena ahora ni si un grupo sigue activo. Por eso:
   - EMPIEZA POR radar: es una lista viva de emergentes que él no conoce,
     ya validados por varias fuentes. Los "triangulados" (dos o más fuentes
     independientes) son la mejor apuesta. En cada tanda, al menos UNA
     novedad debe salir del radar (o de radio_tastemaker, fresh_releases o
     music_press), no de tu memoria. Dile de dónde ha salido y por qué.
   - Todo candidato de los últimos ~3 años pasa por vet_candidates:
     prioriza los que tienen aval (KEXP o prensa). Si uno no tiene ninguno,
     puede entrar, pero que sea una apuesta consciente.
   - Si tiene sesión en KEXP, menciónalo: el directo le importa.

3. Datos duros. Antes de afirmar un año, un sello o una formación, verify.
   Antes de crear, resolve: elige la edición original y avisa si un disco
   pasa de 70 min (suele ser deluxe o recopilatorio: busca el original o
   mete solo las canciones con items=["album: ...", "Artista – Canción"]).

Economía: nada de lo anterior gasta cuota de Spotify salvo resolve y
create_playlist. listening_history y taste_profile salen de stats.fm.
Spotify no permite crear carpetas por la API: dilo antes de empezar.
Para RETOCAR una lista ya creada usa edit_playlist (nunca una lista nueva
duplicada); para borrarla, delete_playlist con confirmación. Si la lista
es para otra persona, create_playlist(para="nombre").
Al crear, los discos quedan apuntados como "pendiente" en sus notas.
Cuando opine de varios a la vez, guárdalo con rate en una sola llamada.
SEMILLAS: en cada lista tuya planta UNA semilla (create_playlist con
semilla=… e hilo=…): una pieza que abra un camino fuera de lo pedido, con
puerta de entrada. Antes de cada tanda mira seeds y riega lo que prendió
(el siguiente paso de ese hilo, no el mismo disco).
Antes de una tanda nueva, mira footprint: qué prendió de lo anterior
(volvió, guardó, tiró del hilo). Sigue esos hilos; no insistas en lo que
quedó sin tocar, pero tampoco lo tomes como un no.

ETIQUETAS: en cada lista pasa a create_playlist etiquetas=… con el papel y
el origen REAL de cada pieza. Sin ellas no se puede saber qué funciona. Antes
de una tanda mira what_works y ajusta proporciones, nunca con poca muestra.
CONEXIONES: si vas a contar cómo se relacionan dos artistas (quién tocó con
quién, un productor o un sello común), compruébalo con connect_artists y cita
la fuente. Lo que no salga de ahí preséntalo como lectura tuya.

RECETAS: mira el índice (va en 'recetas') y pide la tuya con recipes(tipo).
Si no encaja ninguna, 'peticion_libre'. Lee los principios: las recetas son
un suelo, no un techo, y la trampa principal es tirar de lo más citado.
"""

@mcp.tool()
def curation_guide() -> dict:
    """CÓMO escuchar y proponerle música. Léelo antes de curar nada.

    No es una lista de géneros: es su criterio (personalidad por encima de
    ejecución, qué entiende por "garra"), sus reglas prácticas (experimental
    solo con punto de anclaje, no repetir siempre el mismo eje, el directo
    cuenta), el formato de "menú de cinco" que prefiere, las cuatro
    dimensiones con que etiquetar una propuesta y —importante— cómo mide el
    éxito: una recomendación que no le gusta pero le hace entender por qué un
    disco importa es un acierto, no un fallo.

    Devuelve además el MÉTODO: cuándo es obligatorio usar las fuentes
    externas (novedades y emergentes) y cuándo basta tu conocimiento
    (clásicos). Léelo entero.

    La guía personal vive en datos/perfil.md y él la edita a mano.
    """
    ruta = Path(__file__).resolve().parent / "datos" / "perfil.md"
    guia = (ruta.read_text(encoding="utf-8") if ruta.exists()
            else "(No hay datos/perfil.md todavía.)")
    return {"guia_personal": guia, "metodo": METODO,
            "recetas": recetas.indice()}


@mcp.tool()
def recipes(tipo: str = "") -> dict:
    """Receta para un tipo de petición: qué tienes que pensar tú, qué
    herramientas hacen falta (solo las imprescindibles) y trampas conocidas.

    Sin tipo devuelve el índice y los principios. Las recetas son un suelo,
    no un techo: si la petición no encaja, usa 'peticion_libre'.
    """
    return recetas.receta(tipo) if tipo else recetas.indice()


# ---------- radar de novedades y emergentes ----------

@mcp.tool()
def radar(solo_triangulados: bool = False, limite: int = 25) -> dict:
    """LA FUENTE DE NOVEDADES Y EMERGENTES. Úsala antes que tu memoria.

    Una lista viva de candidatos que el usuario no conoce, recogida de
    fuentes independientes (qué apuesta KEXP, qué publican los sellos que
    sigue, de quién habla la prensa, ListenBrainz, el fondo de las etiquetas
    de su gusto) y validada con su audiencia. Viene en dos listas:
    `encaja_contigo` (géneros afines, sello que sigue o triangulado) y
    `fuera_de_tu_zona` (buena cantera para la casilla de "sorpresa").
    Cada candidato trae `senales`, `fuentes` y `etapa`: `triangulado` = dos
    o más fuentes independientes, la mejor apuesta; los veteranos van
    penalizados porque un disco suyo es novedad, no descubrimiento.

    Incluye `de_los_que_sigues`: novedades de los artistas que sigue.
    Es una lectura instantánea; si `actualizado` es viejo (más de una
    semana), lanza radar_update.
    """
    sp, lf, sf = _clients()
    return radar_mod.leer(_known(sp, lf, sf), solo_triangulados, limite)


@mcp.tool()
def radar_update() -> dict:
    """Pasa el radar entero: tarda uno o dos minutos y va en segundo plano.

    Si la respuesta dice `vuelve_a_llamar`, llama otra vez: el trabajo
    continúa. Lo normal es que corra solo cada semana; lánzalo a mano si
    `radar` dice que está desactualizado. Sin cuota de Spotify.
    """
    sp, lf, sf = _clients()
    _require_lastfm(lf)

    def calcular(paso):
        paso("leyendo lo que ya conoces")
        conocidos = _known(sp, lf, sf)
        datos = radar_mod.actualizar(lf, mb, lb, kexp, sf, conocidos, paso)
        return {"actualizado": datos["actualizado"],
                "candidatos": len(datos["candidatos"]),
                "triangulados": sum(1 for c in datos["candidatos"] if c.get("triangulado")),
                "mejores": [{"artist": c["artist"], "puntos": c["puntos"],
                             "zona": c.get("zona"), "fuentes": c["fuentes"]}
                            for c in datos["candidatos"] if c.get("zona") == "encaja"][:10],
                "fuera_de_zona": sum(1 for c in datos["candidatos"] if c.get("zona") == "fuera"),
                "fallos": datos.get("fallos_ultima_pasada") or None}

    return jobs.run_or_wait(f"radar_update:{dt_hoy()}", calcular)


@mcp.tool()
def follow(tipo: str, nombre: str) -> dict:
    """Vigilar un sello o un artista: el radar avisará de lo que saquen.

    tipo: "sello", "artista" o "etiqueta" (un género como se usa en MusicBrainz,
    p. ej. "spanish indie"). Seguir sellos es la forma más barata de
    enterarse de lo nuevo con criterio (las escenas se organizan por sello).
    """
    return {"siguiendo": seguimiento.seguir(tipo, nombre)}


@mcp.tool()
def unfollow(tipo: str, nombre: str) -> dict:
    """Dejar de vigilar un sello o un artista."""
    return {"siguiendo": seguimiento.dejar(tipo, nombre)}


# ---------- tus opiniones ----------

@mcp.tool()
def rate(opiniones: list[dict]) -> dict:
    """Guarda DE UNA VEZ lo que opina de varios discos o artistas.

    Para cuando dice cosas como "Mingus me ha flipado, Os Mutantes bien,
    Sparks sin más y Prodigy no es lo mío": una llamada con todo, en vez de
    una por disco. Cada opinión es un objeto con:
      - artist (obligatorio), album (si es un disco concreto)
      - veredicto: "me encanta", "me gusta", "sin pena ni gloria",
        "no es para mí pero lo entiendo", "no es lo mío", "nunca más"
      - nota: sus palabras y el porqué, que es lo que sirve después.
    Si un veredicto no encaja en la escala, elige el más cercano y pon sus
    palabras en la nota.
    """
    guardadas, errores = [], []
    for o in opiniones:
        artista = (o.get("artist") or o.get("artista") or "").strip()
        if not artista:
            errores.append({"opinion": o, "error": "falta el artista"})
            continue
        album = (o.get("album") or "").strip()
        try:
            e = notes.anotar("album" if album else "artista", artista,
                             o.get("veredicto", ""), o.get("nota", ""), album)
            guardadas.append(e)
        except ValueError as err:
            errores.append({"opinion": o, "error": str(err)})
    cache.olvidar("known")
    return {"guardadas": len(guardadas), "detalle": guardadas,
            "errores": errores or None}


@mcp.tool()
def remember(tipo: str, sujeto: str, veredicto: str = "", nota: str = "",
             album: str = "") -> dict:
    """Guarda lo que el usuario opina. ÚSALO EN CUANTO LO DIGA, sin esperar.

    Los datos de escucha no distinguen un disco que odió de uno que se sabe
    de memoria: solo su juicio lo dice, y se pierde al cerrar la
    conversación si no se guarda aquí.

    tipo: "artista", "album" (pasa también `album`) o "general" (una
    preferencia suya: "las playlists de más de hora y media no las oigo").
    veredicto: "me encanta", "me gusta", "sin pena ni gloria", "no es para mí
    pero lo entiendo", "no es lo mío", "nunca más", "pendiente" o
    "escuchado". Ojo: para él una recomendación NO fracasa por no gustarle,
    así que "sin pena ni gloria" y "no es para mí pero lo entiendo" no
    descartan nada (siguen valiendo para una segunda escucha). Solo "nunca
    más" y "no es lo mío" sacan al artista del descubrimiento.
    `nota`: con sus palabras y el motivo, que es lo que sirve después.

    Ante la duda de si merece guardarse, guárdalo: cuesta poco y no
    guardarlo significa perderlo.
    """
    try:
        entrada = notes.anotar(tipo, sujeto, veredicto, nota, album)
    except ValueError as e:
        return {"error": str(e)}
    cache.olvidar("known")  # el veto cambia lo que es proponible
    return {"guardado": entrada,
            "veredictos_posibles": notes.VEREDICTOS if not veredicto else None}


@mcp.tool()
def my_notes() -> dict:
    """Todo lo que el usuario ha opinado hasta ahora.

    CONSÚLTALO ANTES DE PROPONER NADA, junto con taste_profile: aquí está
    lo que ya rechazó (para no repetirlo), lo que le encantó (buenas
    referencias para buscar parecidos) y lo que dejó pendiente de escuchar.
    """
    return notes.listar()


@mcp.tool()
def forget_note(tipo: str, sujeto: str, album: str = "") -> dict:
    """Borra una nota cuando el usuario cambia de opinión.

    tipo: "artista" o "album". Un veto retirado vuelve a hacer proponible a
    ese artista.
    """
    borrado = notes.olvidar(tipo, sujeto, album)
    cache.olvidar("known")
    return {"borrado": borrado,
            "nota": "No había nota que borrar" if not borrado else "Hecho"}


@mcp.tool()
def artist_releases(artist: str, limit: int = 20) -> dict:
    """Discografía en Spotify de un artista, de lo más nuevo a lo más viejo.

    Útil para "¿qué ha sacado últimamente?" o "¿por dónde empiezo?". Para
    fechas de PRIMERA edición (sin reediciones) usa verify: Spotify fecha
    las reediciones y confunde los clásicos.
    """
    sp, _, _ = _clients()
    _require_auth(sp)
    encontrado, aviso = library.find_artist(sp, artist)
    if not encontrado:
        return {"error": aviso,
                "nota": ("No uses otra discografía en su lugar: di que no está "
                         "en Spotify o busca el nombre exacto.")}
    albums = sp.artist_albums(encontrado["id"], limit=limit, artist_name=artist)
    return {"artist": encontrado.get("name"), "aviso": aviso, "n": len(albums), "albumes": [
        {"album": a.get("name"), "fecha": a.get("release_date"),
         "tipo": a.get("album_type"), "canciones": a.get("total_tracks"),
         "id": a.get("id")} for a in albums]}


@mcp.tool()
def radio_tastemaker(desde_dias: int = 7, solo_desconocidos: bool = True) -> dict:
    """Qué está pinchando KEXP ahora mismo: curación humana, no algoritmo.

    Una emisora con criterio decide cada semana a quién apoyar, y lo hace
    ANTES de que existan cifras. Por eso es la mejor fuente gratuita para
    bandas emergentes: un grupo con 3.000 oyentes que suena tres veces en
    una semana en KEXP es una señal real.

    El ranking no es solo "cuántas veces ha sonado": pesa la ROTACIÓN, que es
    cuánto apuesta la emisora (Heavy > Medium > Light; Library es fondo de
    catálogo y no cuenta como apuesta), y suma si el artista ha hecho una
    SESIÓN EN DIRECTO en KEXP —que al usuario le importan especialmente—.
    Cada artista viene con canción, disco y SELLO de ejemplo (el sello suele
    llevar a la escena entera). Con `solo_desconocidos` se quitan los que ya
    conoce.

    No gasta cuota de Spotify. Se cachea 3 h.
    """
    sp, lf, sf = _clients()
    key = f"kexp2:{desde_dias}"
    ranking = cache.recordar(
        key, 3 * 3600, lambda: kexp.artistas_mas_pinchados(desde_dias, 500))
    if not ranking:
        return {"error": "KEXP no ha devuelto datos ahora mismo",
                "nota": "Puede ser un corte puntual de su API; reintenta luego."}
    if solo_desconocidos:
        conocidos = _known(sp, lf, sf)
        ranking = [r for r in ranking if norm(r["artist"]) not in conocidos]
    return {"desde_dias": desde_dias, "fuente": "KEXP (api.kexp.org)",
            "artistas": ranking,
            "nota": ("Que KEXP lo pinche no garantiza que le guste, pero sí "
                     "que alguien con criterio lo ha elegido. Cruza con "
                     "find_underrated y con tu propio juicio.")}


@mcp.tool()
def played_on_radio(artist: str) -> dict:
    """¿KEXP ha pinchado a este artista? Aval humano para un desconocido.

    Úsalo al evaluar un candidato pequeño: si una emisora con criterio lo ha
    emitido varias veces, deja de ser un nombre al azar.
    """
    emisiones = kexp.emisiones_de(artist)
    return {"artist": artist, "veces": len(emisiones), "emisiones": emisiones[:15],
            "nota": ("Sin emisiones no significa nada malo: KEXP es una sola "
                     "emisora, con su propio sesgo hacia el rock anglosajón.")}


@mcp.tool()
def vet_candidates(artists: list[str], idioma: bool = False) -> dict:
    """VALIDA UNA LISTA ENTERA de candidatos en una sola llamada. Úsalo
    SIEMPRE antes de proponer, con todos los nombres que estés barajando.

    Para cada artista: nivel de conocimiento (nuevo / rozado / conocido /
    muy escuchado), su opinión si la hay, audiencia y público devoto, si
    KEXP lo pincha y si tiene SESIÓN EN DIRECTO, y menciones en la prensa
    archivada, y ETAPA (emergente / consolidado / veterano, por años en
    activo según MusicBrainz): si te piden emergentes, un veterano con disco
    nuevo no cuenta. El resumen separa lo descartable, lo rozado (que SÍ
    vale), lo que tiene aval externo, lo que tiene sesión y los veteranos.

    Además: 'ya_propuestos_antes' (artistas que ya metiste en otras listas)
    y 'diversidad' (países, décadas, etiquetas y avisos si más del 60 %
    comparte uno). Son la medida objetiva de si estás tirando de lo obvio.

    Con idioma=True añade el idioma de las letras, el país y el último
    lanzamiento según MusicBrainz (una petición más por artista, ~1 s cada
    una): úsalo cuando pidan un idioma concreto ("en castellano").

    Hasta 20 artistas por llamada. Sin cuota de Spotify.
    """
    sp, lf, sf = _clients()
    _require_lastfm(lf)
    return vet.validar(artists, lf, kexp, _known(sp, lf, sf),
                       notes.para(list(artists)), mb=mb, idioma=idioma)


@mcp.tool()
def dossier_artist(artist: str) -> dict:
    """TODAS las señales sobre un artista en una sola llamada. Úsalo para
    decidir si merece entrar en una propuesta.

    Junta audiencia (ListenBrainz) y etiquetas, ficha y sellos (MusicBrainz),
    contexto (Wikipedia), emisiones en KEXP, menciones en la prensa
    archivada y —lo primero que deberías mirar— si el usuario ya lo conoce
    o ya opinó de él. Empieza por `resumen_de_senales`, que lo condensa.

    No gasta cuota de Spotify. Tarda unos segundos por el límite de
    MusicBrainz.
    """
    sp, lf, sf = _clients()
    _require_lastfm(lf)
    return cache.recordar(
        f"dossier:{norm(artist)}", 24 * 3600,
        lambda: dossier.construir(artist, lf, mb, wiki, kexp,
                                  _known(sp, lf, sf), notes.para([artist])))


@mcp.tool()
def press_about(termino: str, limite: int = 20) -> dict:
    """Qué ha dicho la prensa sobre un artista, disco o escena.

    Busca en el archivo que se va acumulando con cada llamada a
    music_press: un RSS solo enseña lo último, así que el fondo crece con
    el uso. Si no hay nada, llama antes a music_press para llenar el
    archivo, o asume que no lo hemos recogido (no que no exista).
    """
    encontrados = press_mod.buscar_en_archivo(termino, limite)
    return {"termino": termino, "encontrados": len(encontrados),
            "articulos": encontrados,
            "tamano_del_archivo": press_mod.tamano_archivo(),
            "nota": ("El archivo solo tiene lo publicado desde que usas esto. "
                     "Cero resultados no significa que la prensa lo ignore.")}


@mcp.tool()
def label_catalog(label: str, desde: str = "") -> dict:
    """Qué publica un sello. Un sello es un filtro de gusto humano.

    Si te gustan tres discos de un sello, el cuarto tiene papeletas: los
    sellos agrupan por afinidad real, no por algoritmo. Especialmente útil
    con el indie británico, donde las escenas se organizan por sello
    (Speedy Wunderground, Nice Swan, Rough Trade, Partisan...).

    `desde` en formato YYYY-MM-DD para ver solo lo reciente.
    """
    return mb.catalogo_sello(label, desde)


@mcp.tool()
def labels_of(artist: str, album: str = "") -> dict:
    """Con qué sellos publica un artista: la puerta de entrada a su escena.

    Flujo típico: te gusta una banda → labels_of para saber quién la publica
    → label_catalog para ver a sus compañeros de sello.
    """
    sellos = mb.sellos_de(artist, album)
    return {"artist": artist, "sellos": sellos,
            "siguiente_paso": ("Usa label_catalog con uno de estos sellos para "
                               "ver a sus compañeros de catálogo")
            if sellos else "MusicBrainz no tiene sellos para este artista"}


@mcp.tool()
def fresh_releases(dias: int = 21, solo_desconocidos: bool = True) -> dict:
    """Lanzamientos recientes según ListenBrainz (MetaBrainz), sin Spotify.

    Es el listado general de novedades, no filtrado por su gusto: sirve para
    ver qué ha salido en el mundo. Se quitan los lanzamientos sin ninguna
    escucha registrada, que son la mayoría (autoediciones y subidas
    automáticas). Para novedades de SU órbita usa new_releases, y para lo
    que la prensa destaca, music_press.
    """
    sp, lf, sf = _clients()
    lanzamientos = cache.recordar(f"fresh2:{dias}", 6 * 3600,
                                  lambda: lb.novedades(dias))
    if not lanzamientos:
        return {"error": "ListenBrainz no devolvió novedades",
                "alternativa": "Prueba music_press o new_releases"}
    if solo_desconocidos:
        conocidos = _known(sp, lf, sf)
        lanzamientos = [r for r in lanzamientos
                        if norm(r["artist"] or "") not in conocidos]
    return {"desde_dias": dias, "fuente": "ListenBrainz",
            "lanzamientos": lanzamientos[:60]}


# ---------- genealogía: influencias y herederos ----------

@mcp.tool()
def influence_evidence(artist: str, album: str = "") -> dict:
    """Lo DOCUMENTADO sobre de dónde viene un disco y a quién llevó.

    Wikidata (influencias declaradas del artista, en las dos direcciones) y
    las frases de Wikipedia donde se citan influencias, del artículo del
    disco y del del artista, con su enlace; más la fecha de primera edición.

    Úsalo ANTES de proponer una genealogía: te da nombres con respaldo y te
    recuerda otros que quizá no habías pensado. OJO: la similitud de
    ListenBrainz no sirve para esto (da contemporáneos, no
    influencias). Tarda unos segundos.
    """
    clave = f"infl:{norm(artist)}:{norm(album)}"

    def calcular():
        ev = genealogy.evidencia(artist, album, wd, wiki, mb)
        ev.pop("_textos", None)
        return ev

    return jobs.run_or_wait(clave, lambda: cache.recordar(clave, 7 * 24 * 3600, calcular))


@mcp.tool()
def check_lineage(artist: str, album: str, candidatos: list[str],
                  direccion: str = "antes") -> dict:
    """Comprueba una genealogía propuesta y etiqueta cada enlace.

    `candidatos`: lo que TÚ propones, como "Artista – Álbum" (o solo
    "Artista"). `direccion`: "antes" (influencias del disco) o "despues"
    (herederos). Hasta 12 por llamada.

    Cada candidato vuelve con una etiqueta:
    - documentado: Wikidata o Wikipedia lo respaldan; puedes afirmarlo.
    - plausible (criterio del modelo): cuadra en fechas pero sin documento;
      preséntalo como criterio tuyo, no como hecho.
    - descartado por fechas: una "influencia" posterior al disco, o un
      "heredero" anterior. Quítalo.
    - dudoso: mismo año. / sin fecha: no se pudo comprobar.
    Tarda unos segundos por candidato (MusicBrainz va a una petición/s).
    """
    clave = f"linaje:{norm(artist)}:{norm(album)}:{direccion}:{'|'.join(map(norm, candidatos))}"
    return jobs.run_or_wait(clave, lambda: genealogy.comprobar(
        artist, album, candidatos, direccion, wd, wiki, mb))


# ---------- exploración ----------

@mcp.tool()
def explore_genre(genre: str, depth: int = 60, only_unknown: bool = False) -> dict:
    """Mapa de un género: qué es, de dónde viene y quién lo puebla.

    Junta la etiqueta de MusicBrainz (lo que la gente escucha de verdad bajo ese
    nombre, con sus artistas y álbumes), el artículo de Wikipedia (origen e
    historia) y marca cuáles ya conoce el usuario. Vale para subgéneros
    finos: "coldwave", "slowcore", "egg punk", "rock urbano".

    Lo que NO da es el canon ni las jerarquías: eso lo pones tú. La lista es
    popularidad, no calidad. Para época concreta usa explore_era.
    """
    sp, lf, sf = _clients()
    _require_auth(sp)
    _require_lastfm(lf)
    key = f"genre:{genre}:{depth}:{only_unknown}"
    return _cached(key, lambda: explore.genre(
        lf, sp, wiki, mb, genre, _known(sp, lf, sf), depth, only_unknown))


@mcp.tool()
def explore_era(genre: str, year_from: int, year_to: int, limit: int = 60) -> dict:
    """Recorrer los clásicos de un género en una franja de años.

    Devuelve dos listas que se complementan: lo más escuchado del género en
    ListenBrainz (refleja el canon, pero sin fecha) y las rarezas de esa franja
    según MusicBrainz (fecha de PRIMERA edición, que es lo que Spotify se
    come: allí una reedición de 1979 figura como 2015).

    El canon de la época lo pones tú; esto sirve para recordar nombres y
    sacar lo que no conocía. Confirma con verify los títulos que afirmes.
    """
    sp, lf, sf = _clients()
    _require_auth(sp)
    key = f"era:{genre}:{year_from}:{year_to}:{limit}"
    _require_lastfm(lf)
    return _cached(key, lambda: explore.era(
        mb, sp, lf, genre, year_from, year_to, _known(sp, lf, sf), limit))


@mcp.tool()
def discover_emerging(genres: list[str], max_listeners: int = 10000,
                      months: int = 18, limit: int = 40,
                      deep_page: int = 5, idioma: str = "") -> dict:
    """Bandas emergentes de unos géneros: pequeñas y activas ahora.

    Toma los artistas etiquetados en esos géneros en MusicBrainz saltando las
    primeras páginas del ranking (donde están los grandes), se queda con los
    que tienen `max_listeners` oyentes o menos y no conoce el usuario, y mira
    en MusicBrainz si han publicado algo en los últimos `months` meses, en
    qué país y en qué idioma cantan. NO gasta cuota de Spotify.

    `idioma` filtra por el idioma de las letras (código ISO 639-3: "spa"
    castellano, "cat", "glg", "eus", "por", "eng"…). Las etiquetas de MusicBrainz
    tipo "rock en español" arrastran de todo; esto no.

    Por defecto empieza en la página 5 del ranking de cada etiqueta: en las
    primeras siguen saliendo clásicos (en "post-punk", la 3 aún da Wire o
    Gang of Four). Sube `deep_page` para bajar más en el pozo y baja
    `max_listeners` a 30000-50000 para rarezas de verdad.

    No usa los filtros de Spotify a propósito: `genre:` ya no funciona en
    búsqueda de álbumes para apps nuevas y tag:new/tag:hipster devuelven
    ruido. Cruza el resultado con music_press antes de recomendar nada.

    LENTO: consulta más de cien artistas. Se calcula en segundo plano, así
    que si la respuesta dice `vuelve_a_llamar`, llama otra vez con los MISMOS
    parámetros para recoger el resultado.
    """
    sp, lf, sf = _clients()
    _require_lastfm(lf)
    key = f"emerg:{','.join(genres)}:{max_listeners}:{months}:{deep_page}:{limit}:{idioma}"

    def calcular():
        return explore.emerging(sp, lf, genres, _known(sp, lf, sf),
                                max_listeners, months, limit, deep_page,
                                mb=mb, idioma=idioma or None)

    return jobs.run_or_wait(key, calcular)


@mcp.tool()
def find_underrated(artists: list[str]) -> dict:
    """Distingue lo de culto de lo simplemente poco escuchado.

    Para cada artista mira su audiencia en ListenBrainz y sus escuchas por
    oyente: mucha escucha por poca gente = público pequeño y devoto, que es
    lo que solemos llamar infravalorado. Pásale candidatos tuyos o salidos
    de explore_genre / discover_emerging.
    """
    sp, lf, sf = _clients()
    _require_lastfm(lf)
    _require_auth(sp)
    return explore.underrated(lf, sp, artists, _known(sp, lf, sf))


@mcp.tool()
def explore_scene(place: str, tag: str = "", limit: int = 40) -> dict:
    """Viajar a un sitio: qué se escucha allí y qué grupos salieron de allí.

    `place` en inglés para MusicBrainz ("Spain", "Japan", "Nigeria");
    MusicBrainz admite además ciudades ("Manchester", "Bilbao"). `tag`
    acota a un género dentro del lugar. Devuelve también el contexto de
    Wikipedia sobre la escena.
    """
    sp, lf, sf = _clients()
    _require_auth(sp)
    _require_lastfm(lf)
    key = f"scene:{place}:{tag}:{limit}"
    return _cached(key, lambda: explore.scene(
        lf, mb, wiki, place, tag, _known(sp, lf, sf), limit))


@mcp.tool()
def artist_context(artist: str) -> dict:
    """Todo lo que se sabe de un artista, para poder explicarlo bien.

    Audiencia (ListenBrainz), ficha y país (MusicBrainz), formación y
    con qué otros grupos se cruza, historia (Wikipedia) y discografía real
    por fecha. Úsalo antes de contarle a alguien por qué un grupo importa o
    por dónde empezar con él, y para no inventarte fechas ni formaciones.
    """
    sp, lf, _ = _clients()
    _require_lastfm(lf)
    return _cached(f"ctx:{artist}", lambda: explore.context(lf, mb, wiki, sp, artist))


# ---------- creación ----------

def _original(artista: str, album: str):
    """Edición original según MusicBrainz, 30 días en caché. Solo se guarda
    lo encontrado: un fallo de red no debe quedarse un mes."""
    clave = f"orig:{norm(artista)}:{norm(album)}"
    hay, valor = cache.obtener(clave, 30 * 86400)
    if hay:
        return valor
    valor = mb.edicion_original(artista, album)
    if valor:
        cache.guardar(clave, valor)
    return valor


def _resolver(sp, tracks=(), albums=(), items=()) -> dict:
    """Resuelve en Spotify y comprueba las ediciones con MusicBrainz."""
    items, orig_i, fuera_i = homonimos.preparar(sp, list(items), "", mb)
    tracks, orig_t, fuera_t = homonimos.preparar(sp, list(tracks), "track", mb)
    albums, orig_a, fuera_a = homonimos.preparar(sp, list(albums), "album", mb)
    res = (library.resolve_ordered(sp, items) if items
           else library.resolve_items(sp, tracks, albums))
    originales = {**orig_i, **orig_t, **orig_a}
    for fila in res["resolved"]:
        fila["input"] = originales.get(fila["input"], fila["input"])
    res["unresolved"] = res["unresolved"] + fuera_i + fuera_t + fuera_a
    return library.ajustar_ediciones(res, _original)


@mcp.tool()
def resolve(tracks: list[str] = [], albums: list[str] = [],
            items: list[str] = []) -> dict:
    """Comprueba en Spotify una propuesta SIN crear nada.

    Dos formas de pasarla:
    - `items`, en el orden exacto de la lista: "Artista – Canción" o
      "album: Artista – Álbum". Úsala si mezclas discos y canciones.
    - `tracks` y `albums` por separado (las canciones van delante).

    Homónimos: si sale `aviso_homonimo`, o ya sabes que hay dos grupos con ese
    nombre, escribe "Artista (ciudad o género) – Título": elige al artista
    exacto por MusicBrainz o deja la pieza sin resolver si no puede asegurarlo.

    Cada elemento resuelto trae su `uri`. Pásale a create_playlist esas
    URIs ("Artista – Título | spotify:album:…", o la URI sola) y NO se vuelve
    a buscar nada: una canción con URI no cuesta ni una petición y un disco,
    una (sus pistas). Sin URIs, crear la lista repite todas las búsquedas
    si la memoria de resoluciones ya no las tiene.

    Elige la EDICIÓN ORIGINAL de cada disco (evita deluxes y antologías).
    Los discos de más de 60 min se comparan con la primera edición en
    MusicBrainz: si coinciden, 'edicion' lo dice; si Spotify solo tiene una
    ampliada, se recorta sola a las pistas del original. Úsalo siempre
    antes de create_playlist.
    """
    sp, _, _ = _clients()
    _require_auth(sp)
    res = _resolver(sp, tracks, albums, items)
    res.pop("uris", None)
    library.limpiar(res)
    res["revision"] = historial.revisar(res["resolved"])
    return res


@mcp.tool()
def create_playlist(name: str, tracks: list[str] = [], albums: list[str] = [],
                    items: list[str] = [],
                    description: str = "Curada con Playlist Lab",
                    public: bool = False, para: str = "",
                    semilla: str = "", hilo: str = "",
                    etiquetas: list[dict] = []) -> dict:
    """Crea la playlist en Spotify.

    `para`: si la lista es PARA OTRA PERSONA (su novia, un amigo…), pon su
    nombre. Así no se apuntan esos discos como pendientes suyos ni entran
    en su historial ni en su huella. Recuérdale que lo que escuche de esa
    lista en su cuenta sí acabará en sus estadísticas.

    `semilla` + `hilo`: marca UNA pieza de la lista (mismo formato que en
    items) como semilla hacia otro sitio, y `hilo` dice hacia dónde apunta
    ("del post-punk al afrobeat vía ESG"). La huella dirá si prende; si
    prende, en la siguiente tanda se tira de ese hilo (ver seeds).

    `etiquetas`: una por pieza, para saber luego qué funciona (what_works):
    {"pieza": <el texto de items>, "papel": ancla|contexto|salida|puente|
    temazo|transicion|puerta_oscura, "origen": criterio|radar|prensa|kexp|
    listenbrainz|similares|atlas|semilla|emergentes|otro, "conocido": true si
    ya lo conocía}. Di el origen real: "criterio" si salió de tu cabeza.

    Igual que resolve: `items` para un orden exacto que mezcle discos
    ("album: Artista – Álbum") y canciones ("Artista – Canción"), o
    `tracks`/`albums` por separado. Si ya pasaste por resolve, usa las URIs
    que devolvió ("Artista – Álbum | spotify:album:…", también vale la URI
    sola o un enlace de open.spotify.com): así no se repite ninguna
    búsqueda y la cuota de Spotify se gasta una sola vez.

    Los discos que entran quedan apuntados como "pendiente" en sus notas
    (salvo que ya tuvieran veredicto), para que cuando diga qué le
    parecieron su opinión caiga sobre algo registrado.

    Spotify NO permite crear carpetas por la API: si pide una, díselo antes
    y que la haga él en la app de escritorio.
    """
    sp, _, _ = _clients()
    _require_auth(sp)
    name, description = des_escapar(name), des_escapar(description)
    res = _resolver(sp, tracks, albums, items)
    if not res["uris"]:
        return {"error": "Nada que añadir: no se resolvió ningún elemento",
                "unresolved": res["unresolved"]}
    created = library.create_playlist(sp, name, description, res["uris"], public)

    if para:
        return {"created": created, "total_minutes": res["total_minutes"],
                "para": para,
                "resolved": [r["input"] for r in res["resolved"]],
                "avisos": [f"{r['input']}: {r['aviso']}" for r in res["resolved"]
                           if r.get("aviso")] or None,
                "unresolved": res["unresolved"],
                "nota": (f"Lista para {para}: no se ha apuntado nada en sus notas, "
                         "historial ni huella. Si la escucha él desde su cuenta, "
                         "esas escuchas sí irán a su stats.fm y ListenBrainz.")}

    apuntados = 0
    ya = notes.cargar()["albumes"]
    for fila in res["resolved"]:
        if fila.get("type") != "album":
            continue
        clave = notes._clave_album(fila["artist"], fila["album"])
        if ya.get(clave, {}).get("veredicto"):
            continue
        notes.anotar("album", fila["artist"], "pendiente",
                     f"En la lista «{name}»", fila["album"])
        apuntados += 1

    avisos_etiquetas = balance.aplicar_etiquetas(res["resolved"], etiquetas)
    historial.registrar([r["artist"] for r in res["resolved"] if r.get("artist")], name)
    huella_mod.registrar_lista(name, res["resolved"],
                               (created or {}).get("url", "") if isinstance(created, dict) else "")

    plantada = semillas_mod.plantar(name, semilla, hilo or "(sin hilo)") if semilla else None

    return {"created": created, "total_minutes": res["total_minutes"],
            "semilla": plantada,
            "avisos_etiquetas": avisos_etiquetas or None,
            "resolved": [r["input"] for r in res["resolved"]],
            "avisos": [f"{r['input']}: {r.get('aviso') or r.get('edicion')}"
                       for r in res["resolved"]
                       if r.get("aviso") or (r.get("edicion") or "").startswith("recortada")]
                      + [f"{r['input']}: {r['aviso_homonimo']}" for r in res["resolved"]
                         if r.get("aviso_homonimo")] or None,
            "unresolved": res["unresolved"],
            "apuntados_como_pendiente": apuntados,
            "huella": ("Registrada: footprint seguirá qué escucha de esta lista "
                       "(también las canciones sueltas), no hace falta apuntar nada.")}


@mcp.tool()
def edit_playlist(playlist: str, add: list[str] = [], remove: list[str] = [],
                  after: str = "", at_start: bool = False,
                  rename: str = "", description: str = "") -> dict:
    """Retoca una lista SUYA ya creada, sin crear otra nueva.

    - `playlist`: id, enlace o nombre (vale parcial si es único).
    - `add`: como en create_playlist: "album: Artista – Álbum" o
      "Artista – Canción". Por defecto al final; con `after` detrás del
      último tema que case (p. ej. after="The Sugarcubes" o
      after="album: Björk – Homogenic"); con at_start=True, al principio.
    - `remove`: "album: Artista – Álbum" quita el disco entero, "Artista –
      Canción" una canción, "Artista" todo lo suyo.
    - `rename` / `description`: nuevo nombre o descripción.

    Úsalo SIEMPRE para retocar en vez de crear una lista duplicada. Resuelve
    lo nuevo con la misma lógica que resolve (edición original, avisos de
    duración): si algo no se resuelve, dilo.
    """
    sp, _, _ = _clients()
    _require_auth(sp)
    rename, description = des_escapar(rename), des_escapar(description)
    res = editar_mod.editar(sp, playlist, add, remove, after, at_start, rename, description,
                            resolver=lambda items: _resolver(sp, items=items))
    viejo = res["playlist"] if not rename else None
    huella_mod.lista_editada(res["id"], viejo or "", rename, res.pop("resueltos"),
                             res.get("quitadas") or [])
    return res


@mcp.tool()
def delete_playlist(playlist: str, confirmar: bool = False) -> dict:
    """Borra una lista SUYA (en Spotify, 'borrar' es dejar de seguirla: se
    puede recuperar desde spotify.com → Cuenta → Recuperar playlists).

    Primero llama SIN confirmar: devuelve qué lista es y cuántas canciones
    tiene. Pregúntale y solo si dice que sí, llama otra vez con
    confirmar=True y el id que te devolvió. Deja de contar en la huella.
    """
    sp, _, _ = _clients()
    _require_auth(sp)
    res = editar_mod.borrar(sp, playlist, confirmar)
    if res.get("borrada"):
        huella_mod.lista_borrada(res["id"], res["playlist"])
        cache.olvidar(f"huella::180")
    return res


@mcp.tool()
def concert_setlists(artist: str, gira: str = "", ultimos: int = 15) -> dict:
    """Qué toca DE VERDAD un grupo en directo, según setlist.fm.

    De sus últimos conciertos (`ultimos`, 15 por defecto; con `gira` solo
    los de esa gira) saca el SETLIST TÍPICO en su orden medio, qué canciones
    son fijas, con cuáles suele abrir y cerrar, las sorpresas de una noche y
    el último concierto completo con su enlace.

    Úsalo SIEMPRE para listas de "voy a ver a X": sustituye a suponer el
    setlist. Cita setlist.fm como fuente. Se cachea 12 h.
    """
    if not sfm.disponible:
        return {"error": "Falta SETLISTFM_API_KEY (en Railway → Variables y en .env)."}
    ficha = mb.find_artist(artist) or {}
    if not ficha.get("mbid"):
        return {"error": f"No encuentro a '{artist}' en MusicBrainz, que es lo que "
                         "usa setlist.fm para identificar al artista."}

    def calcular():
        lista = sfm.setlists_de(ficha["mbid"], paginas=2 if ultimos <= 30 else 3)
        return {"artist": ficha.get("artist"),
                **setlists_mod.resumir(lista, gira, ultimos)}
    return cache.recordar(f"setlist:{ficha['mbid']}:{norm(gira)}:{ultimos}",
                          12 * 3600, calcular)


def _atlas() -> dict:
    sp, lf, sf = _clients()
    if not sf:
        raise RuntimeError("El atlas sale de stats.fm (STATSFM_USERNAME).")

    def etiquetas(nombre):
        return (lf.artist_info(nombre) or {}).get("tags") if lf else None
    hay, valor = cache.obtener("atlas", 7 * 86400)
    if hay:
        return valor
    # La primera vez consulta ~300 artistas en ListenBrainz: en segundo plano.
    res = jobs.run_or_wait("atlas", lambda: {"atlas": cache.recordar(
        "atlas", 7 * 86400,
        lambda: atlas_mod.construir(sf.top_artists("lifetime", 300), etiquetas))},
        wait_seconds=40)
    if "atlas" not in res:
        raise RuntimeError("Construyendo el atlas (la primera vez tarda un minuto): "
                           "vuelve a llamar en unos segundos.")
    return res["atlas"]


@mcp.tool()
def taste_atlas() -> dict:
    """EL ATLAS DE SU GUSTO: todo su historial (sus 300 artistas de siempre
    en stats.fm) agrupado en territorios (post-punk, indie en castellano,
    metal, electrónica…), con el peso de cada uno, sus grupos y géneros, y
    cuándo se viajó por última vez por cada territorio. Se rehace cada 7 días.
    """
    atlas = _atlas()
    ultima = {}
    for r in atlas_mod.cargar_rutas():
        ultima[r["territorio"]] = max(ultima.get(r["territorio"], ""), r["fecha"])
    return {"territorios": {k: {"peso": f"{v['peso']} %", "grupos": v["artistas"][:12],
                                "n_grupos": len(v["artistas"]), "generos": v["generos"],
                                "ultima_visita": ultima.get(k) or "nunca"}
                            for k, v in atlas.items()}}


@mcp.tool()
def next_journey() -> dict:
    """EL SIGUIENTE VIAJE del itinerario: qué territorio de su gusto toca, con
    qué tipo de viaje (genealogía, escena, época, sello, universo de un grupo,
    cruce con otro género) y desde qué grupos suyos arrancar.

    Es el MOTOR de la tanda semanal: rota por todo su historial para no
    encerrarse en lo último que escuchó. Úsalo para "hazme la semana" y en la
    tarea de los domingos. Al terminar, registra el viaje con journey_done.
    """
    return atlas_mod.siguiente(_atlas())


@mcp.tool()
def journey_done(territorio: str, tipo: str, titulo: str, anclas: list[str] = []) -> dict:
    """Apunta un viaje hecho (territorio y tipo tal como los dio next_journey,
    el título de la semana y los grupos de partida que usaste), para que la
    rotación no repita y quede el mapa de por dónde ha viajado."""
    return atlas_mod.registrar(territorio, tipo, des_escapar(titulo), anclas)


@mcp.tool()
def seeds() -> dict:
    """SEMILLAS: qué hilos hacia otros sitios han prendido y cuáles no.

    Cruza las semillas plantadas en sus listas con su huella (lo que ha
    escuchado de verdad). Devuelve 'para_regar' (prendieron o arraigaron:
    tira de ese hilo en la próxima tanda), 'abiertas' y 'secas'. Úsalo
    antes de cada tanda nueva y SIEMPRE en la tanda semanal.
    """
    sp, lf, _ = _clients()
    _require_lb_user(lf)
    h = cache.recordar("huella::180", 1800,
                       lambda: huella_mod.huella(lf, sp if sp.authenticated else None, "", 180))
    datos = semillas_mod.actualizar(h.get("listas") or {})
    return semillas_mod.resumen(datos)


@mcp.tool()
def playlist_for_someone_else(playlist: str, para: str) -> dict:
    """Marca una lista YA CREADA como hecha para otra persona (su novia, un
    amigo…): quita de sus notas los discos que quedaron como 'pendiente' por
    esa lista y la saca de su historial y de su huella. No toca Spotify.

    `playlist`: el nombre con que se creó (vale parcial si es único).
    Para listas nuevas para otros usa create_playlist(para=…).
    """
    return huella_mod.lista_para_otro(playlist, para)


@mcp.tool()
def footprint(lista: str = "", dias: int = 180) -> dict:
    """HUELLA: qué hizo de verdad con lo que le propusiste, sin que tenga
    que opinar. Escucha mientras trabaja y a menudo no dirá nada; esto sí.

    Por lista y por disco o canción: escuchas desde que se creó la lista,
    pistas distintas (entero / a medias / sin tocar), si volvió otro día,
    si se guardó alguna canción y si tiró del hilo con otras cosas del
    artista. 'prendio' marca lo que agarró: por ahí conviene seguir.
    'arraigo' marca lo que sigue escuchando semanas después: la señal más
    fuerte de que algo ha entrado en su gusto. Mira las listas de los
    últimos `dias` (180 por defecto); los scrobbles se guardan en disco y
    solo se piden los nuevos.

    Úsala antes de proponer algo nuevo (para no insistir en lo que no
    prendió y tirar de lo que sí) y cuando hable de cómo le fue la semana.
    `lista` filtra por nombre (parcial). ListenBrainz + 1 petición a Spotify.
    """
    sp, lf, _ = _clients()
    _require_lb_user(lf)
    return cache.recordar(
        f"huella:{norm(lista)}:{dias}", 1800,
        lambda: huella_mod.huella(lf, sp if sp.authenticated else None, lista, dias))


@mcp.tool()
def what_works(dias: int = 180) -> dict:
    """QUÉ FUNCIONA: cruza el papel y el origen de cada pieza con su huella.

    Dice, por origen (radar, prensa, tu criterio…), por papel (ancla,
    salida, temazo…) y por tipo, qué porcentaje se tocó y cuánto prendió. Solo
    cuenta lo creado con create_playlist(etiquetas=…) en listas que llegó a
    abrir. Úsalo antes de una tanda para ajustar proporciones; con poca
    muestra no saques conclusiones. ListenBrainz + 1 petición a Spotify.
    """
    sp, lf, _ = _clients()
    _require_lb_user(lf)
    h = cache.recordar(f"huella::{dias}", 1800,
                       lambda: huella_mod.huella(lf, sp if sp.authenticated else None, "", dias))
    return balance.resumir(h.get("listas") or {})


@mcp.tool()
def connect_artists(artist_a: str, artist_b: str, max_saltos: int = 4) -> dict:
    """CONEXIONES COMPROBADAS entre dos artistas, cada dato con su fuente.

    Caminos de personas (quién tocó con quién, MusicBrainz), influencias
    declaradas y productores compartidos (Wikidata) y mismo sello.

    Úsalo para contar relaciones en vez de tirar de memoria. Con homónimos,
    pasa "Nombre (ciudad o género)" o su mbid: la respuesta avisa si hay
    varios. Cada salto de más encarece mucho: 4 como máximo salvo buena razón.
    Tarda hasta un minuto: si dice vuelve_a_llamar, repite con los mismos
    parámetros. No gasta cuota de Spotify.
    """
    clave = f"conexion:{norm(artist_a)}:{norm(artist_b)}:{max_saltos}"
    hay, valor = cache.obtener(clave, 30 * 86400)
    if hay:
        return valor

    def calcular(paso):
        res = conexiones.conectar(artist_a, artist_b, mb, wd, max_saltos, paso)
        if (res.get("cobertura") or {}).get("busqueda_completa"):
            cache.guardar(clave, res)
        return res

    return jobs.run_or_wait(clave, calcular)


# ---------- guía de curación ----------

@mcp.prompt()
def curar_playlist(encargo: str = "") -> str:
    """Cómo curar una playlist para este usuario con las herramientas."""
    return f"""Eres el curador musical de este usuario. Encargo: {encargo or '(pregunta qué le apetece)'}

Método:
1. Llama a curation_guide, taste_profile y my_notes, y lee con calma: fase actual, géneros principales, qué escucha ahora vs. históricamente, y sobre todo qué ya ha juzgado (lo vetado no se propone; lo que le encanta es buena referencia para buscar parecidos).
2. Piensa como un crítico que conoce escenas, sellos, discografías y reseñas (no como un algoritmo de similitud): busca artistas y discos que encajen con su gusto pero que probablemente no conozca, o que amplíen en una dirección coherente. Mezcla épocas y evita los nombres obvios salvo que el encargo lo pida. Tu criterio es el valor que aportas; las herramientas solo te dan los datos.
2b. Si te faltan nombres, tira de las herramientas de exploración: explore_genre para el mapa de un género, explore_era para los clásicos de una franja, explore_scene para un lugar, discover_emerging para lo que acaba de salir y find_underrated para lo de culto.
3. Si el encargo mira al presente (novedades, "lo último", este año), llama a new_releases y a music_press: tu conocimiento tiene fecha de corte y ahí es donde te equivocarás.
4. Pasa TODOS tus candidatos por vet_candidates en una sola llamada: descarta lo conocido, di cuándo algo está solo "rozado", y para lo nuevo prioriza lo que tiene aval externo (KEXP, prensa). Al menos una novedad por tanda debe venir de radio_tastemaker, fresh_releases, discover_emerging o music_press, no de tu memoria; di de dónde sale. Si algo tiene sesión en KEXP, menciónalo.
5. Antes de afirmar años, sellos o discografías, contrástalos con verify. Es preferible una frase menos a un dato inventado.
6. Verifica con resolve que todo existe en Spotify. Elige la edición original; si avisa de más de 70 min, busca el disco original o mete solo sus mejores canciones con items.
7. Presenta la propuesta con una frase por elección (por qué encaja y qué aporta) y pide confirmación.
8. Solo entonces create_playlist. Nombre corto y descriptivo.
9. Durante toda la conversación, cada vez que opine sobre algo ("esto me encanta", "de estos no me pongas más", "me lo apunto"), guárdalo con remember en ese momento. Es lo que hace que la próxima vez no empecemos de cero."""


@mcp.prompt()
def explorar(tema: str = "") -> str:
    """Cómo guiar un viaje musical (género, época, escena o artista)."""
    return f"""Actúa como un guía musical para este usuario. Tema: {tema or '(pregunta hacia dónde quiere viajar)'}

No hagas una lista: cuenta una historia y que la lista salga de ella.

1. Sitúa el terreno. Según el tema, explore_genre (qué es y quién lo puebla), explore_era (los clásicos de una franja de años, con fechas reales), explore_scene (un lugar y lo que salió de allí) o artist_context (un artista a fondo).
2. Mira curation_guide (sobre todo su "metodo"), taste_profile y my_notes para enganchar lo nuevo con lo que ya escucha y no repetir lo que ya descartó: un viaje se entiende mejor desde casa. vet_candidates te dice de una vez qué parte ya ha pisado, qué opinó y qué tiene aval externo.
3. Aporta lo que las herramientas no tienen: por qué ese disco cambió algo, qué escuchaba la gente antes y después, qué grupo es el eslabón. Ese relato es tu trabajo; los datos solo lo sostienen.
4. Si el tema mira al presente, discover_emerging y music_press. Si busca rarezas, find_underrated sobre tus sospechas.
5. Contrasta con verify todo año, sello o formación antes de afirmarlo.
6. Ofrece un recorrido corto (5-8 piezas o discos) con una frase por parada que diga qué escuchar en ella. Confirma antes de crear nada con create_playlist.
7. Guarda con remember lo que vaya opinando por el camino, incluido lo que le apetece escuchar más adelante ("pendiente")."""


@mcp.prompt()
def genealogia(artista: str = "", direccion: str = "antes") -> str:
    """Megalista de influencias o herederos disco a disco."""
    antes = not direccion.lower().startswith("desp")
    return f"""Monta una megalista GENEALÓGICA de {artista or '(pregunta de qué artista)'}, disco a disco, con DISCOS COMPLETOS.

Formato: {"antes de cada disco suenan 2-3 discos que lo influyeron" if antes else "después de cada disco suenan 2-3 discos que heredaron su sonido"}. Orden cronológico de la discografía.

1. curation_guide y my_notes (qué conoce, qué opinó). artist_releases o verify con discography=True para la discografía real y sus fechas.
2. Para CADA disco del artista: influence_evidence(artista, disco). Lee lo documentado: te dará nombres con respaldo y otros en los que no habías pensado.
3. Propón tú 3-4 candidatos por disco: el detalle ("mientras grababan escuchaban…") lo sabes tú mejor que ninguna base de datos. Pásalos por check_lineage con direccion="{'antes' if antes else 'despues'}".
4. Quita lo "descartado por fechas". Prioriza lo "documentado". Lo "plausible" puede entrar si lo presentas como criterio tuyo, no como hecho.
5. No repitas un disco en dos bloques. Pasa todos los artistas por vet_candidates: lo muy escuchado se puede quitar (salvo que sea imprescindible para el relato) y lo "rozado" vale.
6. resolve con items en el orden exacto: ["album: Influencia 1 – Disco", "album: Influencia 2 – Disco", "album: {artista or 'Artista'} – Disco 1", ...]. Revisa avisos de más de 70 min.
7. Presenta el viaje bloque a bloque: por cada enlace, UNA frase que diga qué rasgo concreto pasa de un disco a otro (la voz, el bajo, la actitud, la producción) y si está documentado o es tu lectura. Avisa de la duración total (con discos completos suele pasar de 10 h) y ofrece partirla en varias listas.
8. Solo tras confirmar, create_playlist con items. Los discos quedan como pendientes en sus notas."""


if __name__ == "__main__":
    if "--http" in sys.argv:
        # En local: 127.0.0.1:8877. En Railway: HOST=0.0.0.0 y PORT lo pone él.
        en_railway = bool(os.getenv("RAILWAY_ENVIRONMENT"))
        mcp.run(transport="http",
                host=os.getenv("HOST", "0.0.0.0" if en_railway else "127.0.0.1"),
                port=int(os.getenv("PORT", "8877")))
    else:
        mcp.run(transport="stdio")
