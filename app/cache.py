"""Caché en disco: no volver a pagar por lo que ya sabemos.

Spotify en modo desarrollo tiene cuota por desarrollador, y reconstruir el
perfil de lo que el usuario conoce cuesta unas 30 peticiones. Guardarlo solo
en memoria significa pagarlas otra vez en cada reinicio del servidor MCP —y
el servidor se reinicia cada vez que se toca el código—. Esto lo persiste en
datos/cache.json con caducidad por entrada.

Memoria (nov. 2026): Railway cobra la RAM por minuto. Antes nada se borraba
nunca y cada guardar() reescribía el JSON entero (en un bucle de cientos de
artistas, cientos de copias completas). Ahora:
- lo que ya no puede servir a nadie (más viejo que la mayor caducidad con la
  que se lee) se purga al cargar y de vez en cuando al volcar;
- las escrituras se agrupan: se vuelca a disco unos segundos después del
  último cambio, no en cada uno. `volcar()` fuerza la escritura (copias de
  seguridad, salida del proceso).
"""
import atexit
import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("playlist_lab.cache")
ARCHIVO = Path(__file__).resolve().parents[1] / "datos" / "cache.json"
_lock = threading.Lock()
_memoria: dict | None = None
_sucio = False
_temporizador: threading.Timer | None = None
_ultima_purga = 0.0

ESPERA_VOLCADO = 5.0          # s tras el último cambio antes de escribir
CADA_CUANTO_PURGAR = 6 * 3600
DIA = 86400
# La mayor caducidad con la que se lee cada tipo de entrada. Lo más viejo que
# esto no lo va a devolver nunca obtener(), así que solo ocupa RAM y disco.
EDAD_MAXIMA = {
    "biblioteca": 400 * DIA,  # se lee "solo caché" hasta un año si Spotify frena
    "mbid": 91 * DIA,
}
EDAD_POR_DEFECTO = 31 * DIA


def _edad_maxima(clave: str) -> float:
    return EDAD_MAXIMA.get(clave.split(":", 1)[0], EDAD_POR_DEFECTO)


def _purgar(datos: dict, ahora: float) -> int:
    viejas = [k for k, e in datos.items()
              if ahora - (e.get("t", 0) if isinstance(e, dict) else 0) > _edad_maxima(k)]
    for k in viejas:
        del datos[k]
    return len(viejas)


def _leer() -> dict:
    global _memoria, _ultima_purga, _sucio
    if _memoria is None:
        try:
            _memoria = json.loads(ARCHIVO.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            _memoria = {}
        _ultima_purga = time.time()
        if _purgar(_memoria, _ultima_purga):
            _sucio = True
            _programar()
    return _memoria


def _escribir(datos: dict) -> None:
    ARCHIVO.parent.mkdir(parents=True, exist_ok=True)
    temporal = ARCHIVO.with_suffix(".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    os.replace(temporal, ARCHIVO)


def _programar() -> None:
    """Vuelca dentro de ESPERA_VOLCADO s (se llama con _lock tomado)."""
    global _temporizador
    if _temporizador is not None:
        _temporizador.cancel()
    _temporizador = threading.Timer(ESPERA_VOLCADO, volcar)
    _temporizador.daemon = True
    _temporizador.start()


def _marcar_cambio() -> None:
    global _sucio
    _sucio = True
    _programar()


def volcar() -> None:
    """Escribe a disco lo pendiente (y purga si hace tiempo que no)."""
    global _sucio, _ultima_purga, _temporizador
    with _lock:
        _temporizador = None
        if _memoria is None or not _sucio:
            return
        ahora = time.time()
        if ahora - _ultima_purga > CADA_CUANTO_PURGAR:
            _purgar(_memoria, ahora)
            _ultima_purga = ahora
        try:
            _escribir(_memoria)
            _sucio = False
        except OSError as e:
            log.warning("No se pudo guardar la caché: %s", e)


def recargar() -> None:
    """Olvida lo que hay en memoria (p. ej. tras subir un cache.json nuevo)."""
    global _memoria, _sucio, _temporizador
    with _lock:
        if _temporizador is not None:
            _temporizador.cancel()
            _temporizador = None
        _memoria, _sucio = None, False


atexit.register(volcar)


def obtener(clave: str, ttl: float) -> tuple[bool, object]:
    """(hay_valor, valor). No devuelve nada si caducó."""
    with _lock:
        entrada = _leer().get(clave)
    if not entrada or time.time() - entrada.get("t", 0) > ttl:
        return False, None
    return True, entrada.get("v")


def guardar(clave: str, valor) -> None:
    with _lock:
        datos = _leer()
        datos[clave] = {"t": time.time(), "v": valor}
        _marcar_cambio()


def recordar(clave: str, ttl: float, fn):
    """Devuelve lo cacheado o calcula, guarda y devuelve."""
    hay, valor = obtener(clave, ttl)
    if hay:
        return valor
    valor = fn()
    guardar(clave, valor)
    return valor


def olvidar(clave: str) -> None:
    with _lock:
        datos = _leer()
        if datos.pop(clave, None) is not None:
            _marcar_cambio()


def estado(detalle: bool = False) -> dict:
    """Resumen de la caché; con `detalle`, la antigüedad de cada entrada."""
    with _lock:
        datos = dict(_leer())
    ahora = time.time()
    if detalle:
        return {clave: f"hace {round((ahora - e.get('t', 0)) / 60)} min"
                for clave, e in datos.items()}
    por_tipo: dict[str, int] = {}
    for clave in datos:
        tipo = clave.split(":", 1)[0]
        por_tipo[tipo] = por_tipo.get(tipo, 0) + 1
    return {"entradas": len(datos),
            "por_tipo": dict(sorted(por_tipo.items(), key=lambda x: -x[1])[:10])}
