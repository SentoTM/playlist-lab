"""Login de Spotify en el propio servidor: se renueva desde el móvil.

La sesión se pierde de vez en cuando sin remedio (Spotify caduca el permiso
a los seis meses). Antes eso obligaba a abrir el PC, entrar en la web local y
subir el token. Ahora `status`, y cualquier herramienta que necesite Spotify,
dan un enlace: se toca, se acepta en Spotify y listo.

El enlace lleva una clave aleatoria que solo conoce quien puede llamar a las
herramientas (login de GitHub): sin ella, un desconocido podría conectar SU
Spotify a este servidor. Vale 24 h y se gasta al completar el login.
"""
import hmac
import html
import json
import logging
import os
import secrets
import threading
import time

import httpx

from .clients import spotify
from .clients.spotify import SpotifyAuthError, SpotifyClient

log = logging.getLogger("playlist_lab.login")
VALIDEZ = 24 * 3600
_lock = threading.Lock()


def _archivo():
    return spotify.TOKEN_FILE.with_name("spotify_login.json")


def _leer() -> dict | None:
    """El login a medias, si sigue vigente. En disco: el servidor puede
    dormirse o redesplegarse entre que se da el enlace y se toca."""
    try:
        p = json.loads(_archivo().read_text(encoding="utf-8"))
        return p if p["caduca"] > time.time() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def redirect_uri(base: str) -> str:
    return f"{base}/spotify/callback"


def enlace(base: str) -> str:
    with _lock:
        p = _leer()
        # Se reutiliza: pedir status dos veces no debe invalidar el enlace dado.
        if not p or p["caduca"] - time.time() < 3600:
            p = {"clave": secrets.token_hex(24), "state": secrets.token_urlsafe(24),
                 "verifier": secrets.token_urlsafe(64), "caduca": time.time() + VALIDEZ}
            spotify.escribir_privado(_archivo(), json.dumps(p))
        return f"{base}/spotify/entrar?clave={p['clave']}"


def _igual(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def url_de_spotify(base: str, clave: str) -> str | None:
    p = _leer()
    if not p or not _igual(clave, p["clave"]):
        return None
    sp = SpotifyClient(os.getenv("SPOTIFY_CLIENT_ID", ""), redirect_uri(base))
    return sp.auth_url(verifier=p["verifier"], state=p["state"])


def completar(base: str, code: str, state: str) -> bool:
    """Canjea el código. False si el enlace no es válido o ya se usó."""
    with _lock:
        p = _leer()
        if not p or not code or not _igual(state, p["state"]):
            return False
        sp = SpotifyClient(os.getenv("SPOTIFY_CLIENT_ID", ""), redirect_uri(base))
        sp.exchange_code(code, verifier=p["verifier"])
        _archivo().unlink(missing_ok=True)
        return True


def _pagina(titulo: str, texto: str, estado: int = 200):
    from starlette.responses import HTMLResponse
    return HTMLResponse(
        "<!doctype html><html lang=es><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(titulo)}</title>"
        "<body style='font:18px system-ui;max-width:32rem;margin:15vh auto;padding:0 1.5rem'>"
        f"<h1>{html.escape(titulo)}</h1><p>{html.escape(texto)}</p>",
        status_code=estado,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def rutas(mcp, base: str) -> None:
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import RedirectResponse

    caducado = ("Este enlace ya no vale",
                "Pide a Claude el estado de Playlist Lab y te dará uno nuevo.")

    @mcp.custom_route("/spotify/entrar", methods=["GET"])
    async def entrar(request):
        url = url_de_spotify(base, request.query_params.get("clave", ""))
        if not url:
            return _pagina(*caducado, 403)
        return RedirectResponse(url, headers={"Cache-Control": "no-store",
                                              "Referrer-Policy": "no-referrer"})

    @mcp.custom_route("/spotify/callback", methods=["GET"])
    async def callback(request):
        q = request.query_params
        if q.get("error"):
            return _pagina("Login cancelado",
                           "Spotify no ha dado permiso. Puedes volver a tocar el enlace.", 400)
        try:
            ok = await run_in_threadpool(completar, base, q.get("code", ""), q.get("state", ""))
        except (httpx.HTTPError, SpotifyAuthError, OSError, ValueError) as e:
            log.warning("Login de Spotify fallido: %s", type(e).__name__)
            return _pagina("No se ha podido conectar",
                           "Spotify no ha completado el login. Vuelve a tocar el enlace.", 502)
        if not ok:
            return _pagina(*caducado, 403)
        return _pagina("Spotify conectado", "Ya puedes cerrar esto y volver a Claude.")
