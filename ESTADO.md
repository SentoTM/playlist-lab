# Estado del proyecto

Notas para retomar sin releer todo el historial. Actualizar al cerrar cada sesión.

_Última actualización: 30 de diciembre de 2026._

## Dónde estamos

Playlist Lab ya no recomienda por reglas: es la capa de datos y ejecución para
que una IA (Claude, vía MCP) cure la música. 55 herramientas y 3 prompts,
desplegado en Railway como conector remoto con login de GitHub. La web solo
sirve para el login de Spotify y para ver el perfil.

## 30 dic. 2026: la sesión de Spotify se cuida sola

- El 29 dic. el servidor se quedó sin `token.json` con dos chats a la vez.
  Causa probable (sin logs que lo confirmen): refresco simultáneo; el refresh
  token de PKCE vale una vez y `_refresh()` borraba el fichero ante cualquier
  error. Ahora hay candado, se relee el disco, la escritura es atómica y solo
  `invalid_grant` cierra la sesión.
- Login en el servidor (`app/login_spotify.py`): `status` y los errores de
  sesión dan un enlace que vale desde el móvil. Requiere registrar en Spotify
  la Redirect URI `<URL de Railway>/spotify/callback`.
- Spotify caduca el permiso a los seis meses: `status` avisa 14 días antes
  (`dias_hasta_nuevo_login`).
- `subir_datos` ya no sube `token.json` (PC y servidor se lo pisarían).

## 17 dic. 2026: la huella vuelve a leer las escuchas

- Del 22 nov. al 17 dic. `footprint` y `seeds` fallaron en todas las tareas
  semanales porque `LISTENBRAINZ_USER` no estaba desplegada en Railway. Ya lo
  está. `status` ahora avisa si falta y dice qué usuario lee (campo
  `listenbrainz`, en lugar de `lastfm`, que siempre salía `true`).
- ListenBrainz firma los discos compartidos con todos los nombres ("Isobel
  Campbell, Mark Lanegan") y la huella los daba por "sin tocar". Ahora busca
  por el nombre entero y por cada firmante (`_claves_artista`).
- Sin explicar: la primera `footprint` tras el despliegue salió sin las
  escuchas nuevas (81 en vez de 3.802) y quedó 30 min en caché. La siguiente
  ya las traía. Vigilar si se repite.

## 27 nov. 2026: RAM contenida (Railway cobra la memoria por minuto)

El consumo de Railway era casi todo RAM (~0,5 GB de media y subiendo hasta
reiniciar; CPU casi nula). Nada en memoria se borraba nunca:

- `app/cache.py`: purga al cargar (y cada 6 h) lo más viejo que la mayor
  caducidad con la que se lee (31 días; `mbid` 91, `biblioteca` 400).
  Escrituras agrupadas: se vuelca 5 s después del último cambio, no un JSON
  entero por cada `guardar()`. `volcar()` al salir y antes de `/admin/copia`;
  `recargar()` tras subir un `cache.json`.
- `_cached` de `mcp_server.py`: suelta lo caducado y tope de 100 entradas.
- `app/jobs.py`: los trabajos terminados hace más de 30 min se sueltan (y un
  error ya no se queda pegado hasta reiniciar).
- Deezer: al cargar descarta lo de más de 60 días.
- Presupuesto de Spotify y bloqueo por 429 en disco (`spotify_cuota.json`,
  junto al token): un reinicio ya no pone el contador a cero.

Siguiente paso posible: activar Serverless en Railway (duerme tras 10 min sin
tráfico de salida). La primera petición tras dormir puede dar 502: las
tareas programadas deben empezar con `status` y reintentar si falla.

## 22 nov. 2026: fuera Last.fm, entran MusicBrainz + ListenBrainz

Desde el 1 dic. 2026 las API keys de Last.fm exigen Pro. Se quitó el
cliente y `app/clients/metabrainz.py` (`MetabrainzGrafo`) ocupa su lugar con
la misma interfaz, así que las herramientas no cambian:

- Etiquetas, géneros, escenas por país: MusicBrainz (búsqueda por `tag:` /
  `area:`), ordenadas por audiencia de ListenBrainz.
- Audiencia: `POST /1/popularity/artist` (usuarios y escuchas de
  ListenBrainz). Escala ~15 veces menor que los oyentes de Last.fm, y la
  escena española aún más baja: umbrales nuevos en `app/audiencia.py`.
- Similares: co-escucha del laboratorio de ListenBrainz (`match` 0-1).
- Lo del usuario (tops, playcount, huella): usuario de ListenBrainz
  (`LISTENBRAINZ_USER=SentoTM`, `LISTENBRAINZ_TOKEN` opcional). Vicente
  conectó Spotify a ListenBrainz e importa su historial ampliado de Spotify
  y su Last.fm. Las estadísticas de usuario tardan en calcularse (hasta
  entonces 204 → vacío y se tira de stats.fm).
- `listening_history` acepta `source="listenbrainz"` ("lastfm" sigue como alias).
- El límite de 1 req/s de MusicBrainz ahora es compartido entre instancias.

Pendiente de esta migración:
- Recalibrar `app/audiencia.py` con uso real (sobre todo emergentes y culto).
- MusicBrainz tiene menos etiquetas que Last.fm, y casi ninguna de ánimo:
  vigilar explore_genre, discover_emerging y las recetas que usan ánimos.
- Ya no hay bio en `artist_info` (la pone Wikipedia) ni "top por país" por
  escuchas reales (ahora es MusicBrainz por área + popularidad).
- La huella guarda en disco los scrobbles viejos de Last.fm y suma los de
  ListenBrainz: en el solape (horas de Spotify = fin de canción) puede
  contar alguna escucha doble.

## Octubre y noviembre de 2026: lo que NO está en el código

Casi todo lo de estos dos meses vive en los prompts de las tareas
programadas de claude.ai, no aquí (se hizo en sesiones de código/Cowork):

- **Semana musical · a fuego lento** (domingos 15:30): una lista por semana
  "A fuego lento · AAAA-MM-DD · título" con 3 discos (ancla, contexto,
  salida), 5-8 lazos y una semilla; ciclo de 4 semanas (descubrir,
  profundizar, péndulo, cierre) con el estado en la descripción de la última
  lista; el reloj se para si la anterior está sin tocar. Carta de 450-700
  palabras desde su Gmail a sí mismo y una push corta. Las ejecuciones
  manuales que piden "degustación" crean "Degustación · …" fuera del ciclo.
- **Novedades del mes** (día 1, 10:17): lista "Novedades · <Mes> <AAAA>" con
  los discos del mes anterior, solo del mes natural. Hasta ahora tiraba de
  artist_releases: ver abajo.
- **Revisión setlist Muse** (día 15) para el concierto de Valencia
  (23 ene. 2027).

## monthly_releases (3 nov.): novedades del mes sin tocar Spotify

El 3 de noviembre, unas 45 llamadas seguidas a `artist_releases` desde la
tarea de novedades bastaron para que Spotify bloqueara la app 24 h (pidió
esperar ~86.000 s). Y `new_releases`, que no gasta cuota, solo mira ~24
artistas en MusicBrainz: para sep.-oct. solo encontró a Fontaines D.C. y se
dejó a Lori Meyers, La 126, Viva Belgrado, La Milagrosa, Niños, Arde Bogotá…

`monthly_releases(mes, limite, min_escuchas)` (app/novedades_mes.py):

1. **Candidatos** sin Spotify: todo el historial de stats.fm paginado
   (≥ 10 escuchas o ≥ 3 en seis meses), Last.fm 12month/overall, la
   biblioteca solo si está en caché, y los vecinos de Last.fm (match ≥ 0,35)
   de los 50 que más suenan en seis meses ("órbita"). Vetados fuera.
2. **Lanzamientos en Deezer** (app/clients/deezer.py): gratis, sin clave,
   buen catálogo español. Ojo: su error de cuota es un 200 con
   `{"error": {"code": 4}}`, no un 429. Ritmo de 45 cada 5 s, reintentos y
   caché propia en `datos/deezer.json` (id para siempre, discos 7 días pero
   refrescados si se guardaron antes del fin del mes pedido, fichas 30).
   Homónimos: se miran todos los que se llaman igual y gana el de género
   compatible ("Niños" el grupo frente a "Niños" infantil).
3. **MusicBrainz de respaldo** solo para los tuyos que Deezer no tiene
   (tope de 120 peticiones por ejecución: va a 1/s).
4. **Filtro**: álbumes y EPs de 4+ canciones del mes natural. Singles se
   cuentan; directos, remezclas, deluxes/japonesas, reediciones (mismo
   título base que un disco anterior, sin contar el single adelanto),
   recopilatorios y bandas sonoras van a `descartados` con su motivo.
5. **Fuentes del mes**: radar, prensa archivada (solo avala si cita artista
   Y título), KEXP del disco y calendarios (app/clients/calendarios.py: Dod
   Magazine, Binaural, Bandcamp Daily, y páginas a mano en
   `datos/calendarios.json`). Es scraping: cada uno falla por separado con
   aviso. Lo que solo sale de ahí pasa por vet_candidates y tus géneros.
6. **Puntos**: escuchas (3× las de seis meses + las de siempre), afinidad de
   géneros, avales independientes y álbum > EP; los dudosos restan. Cada
   disco trae su frase de porqué.

Va en segundo plano (`vuelve_a_llamar`). `estadisticas.peticiones_a_spotify`
debe salir 0 (cuenta el contador global: si a la vez otra herramienta usa
Spotify, saldrá lo de esa).

Tests sin red: `python -m unittest discover -s tests`. Las fixtures de
Deezer/MusicBrainz se hicieron con el formato real de esas APIs (desde la
sesión de desarrollo no había red hacia ellas). `python
scripts/grabar_fixtures.py` graba respuestas reales en
`tests/fixtures/deezer_real.json` y activa `TestAceptacionReal`.

**Sin probar todavía contra las APIs reales.** Lo primero tras desplegar:
`monthly_releases("2026-10")` y `("2026-09")` y mirar `descartados`,
`avisos` (sobre todo los calendarios: si dicen "0 discos leídos", su HTML no
es como se supuso) y si stats.fm respeta `offset` (si `de_los_tuyos` sale
por debajo de ~300, no lo hace).

## Otros cambios del 3 nov.

- `resolve` devuelve la `uri` de cada elemento, y `resolve`/`create_playlist`
  aceptan "Artista – Título | spotify:album:…", la URI sola o un enlace de
  open.spotify.com: una canción con URI no cuesta ninguna petición y un
  disco una. La tarea de novedades debe crear la lista con URIs.
- `status` y `/salud` dicen qué commit corre en Railway (variable
  `RAILWAY_GIT_COMMIT_SHA`). El commit 12b6dc0 (resoluciones "res2") está en
  main desde el 24 sep. y fue superado por 5e36bcc ("res3"): si en `status`
  salen claves `res3:` en la caché, producción ya lleva ambos.
- Arreglado: `_biblioteca` llamaba a `log.warning` sin que existiera `log`
  en mcp_server, así que con Spotify frenado fallaba con NameError.

## Qué funciona y conexiones (9 nov.)

- `create_playlist(etiquetas=…)` guarda papel y origen de cada pieza, y
  `what_works` los cruza con la huella. Solo cuentan las listas abiertas. La
  huella añade `pistas_repetidas` y `pistas_sin_escuchar` en los discos nuevos.
- `connect_artists`: caminos de personas (MusicBrainz), influencias y
  productores (Wikidata) y mismo sello, con la fuente de cada dato. Discogs
  queda fuera: pide clave.

## Protecciones de Spotify y homónimos (9 nov.)

- Presupuesto en el servidor: 120 peticiones cada 30 min (`SPOTIFY_PRESUPUESTO`),
  60 más para buscar y leer discos, y sin freno para escribir. Es una estimación
  para no repetir el bloqueo del 3 nov.: ajustar si frena ejecuciones normales.
- `resolve` admite "Artista (ciudad o género) – Título" y avisa de homónimos.
- `status` resume la caché; `status(detalle=True)` la lista entera.
- La tarea "Novedades del mes" ya usa `monthly_releases`.

## Pendiente (3 nov.)

3. Railway: reconectar el repo (Settings → Source) para que cada push se
   despliegue solo; hoy hay que lanzar "Deploy latest commit".
4. Falsos "no está en Spotify" con signos (Godspeed You! Black Emperor).
5. Huella: que ignore las listas borradas.
7. Sellos como fuente de candidatos de monthly_releases (segunda fase).
8. Bandcamp Daily: desde el 8 nov. responde con un desafío antibots (200, ~3 KB)
   a estas peticiones, así que da "0 discos leídos". Cuando sí sirve la página,
   lo publicado a nombre de un sello se descarta porque no dice el artista.

Probado contra las APIs reales y funcionando: `status`, `taste_profile`,
`my_library`, `my_playlists`, `check_known`, `explore_genre`, `explore_era`,
`find_underrated`, `artist_context`, `verify`, `music_press` (los 8 feeds
responden), `search`, `album_info`.

## La primera semana real (23 sep.)

Desde un chat de Claude Desktop se creó "jueves 25?" y una semana entera de
lunes a viernes (25 discos con un hilo narrativo). Funcionó, y el propio chat
hizo autocrítica útil:

- **No usó ninguna fuente externa** (KEXP, ListenBrainz, prensa): los 25 discos
  salieron de su conocimiento. Para clásicos está bien; para emergentes no,
  porque no sabe qué suena ahora. Causa: comprobar cada artista costaba varias
  llamadas y nada le obligaba. Arreglo: `vet_candidates` valida la lista entera
  en una llamada, y `curation_guide` devuelve un MÉTODO que dice cuándo las
  fuentes son obligatorias (novedades y emergentes) y cuándo no (clásicos).
- `resolve` cogía deluxes y antologías (Cut de 130 min, Super Ape de 133).
  Ahora prefiere la edición original y avisa por encima de 70 min.
- Una búsqueda con apóstrofe tipográfico no encontraba a Sinéad O'Brien.
- `check_known` marcaba conocido con cualquier escucha: ahora hay niveles
  (nuevo / rozado / conocido / muy escuchado) y lo rozado sí se propone.
- `create_playlist` ponía las canciones antes que los discos: ahora `items`
  respeta el orden, y los discos quedan como "pendiente" en las notas.
- `listening_history` con límite 100 se colgó 4 minutos.

Pendiente: que Vicente cuente qué le parecieron los discos al acabar la semana.

## "Carne Fresca" (23 sep., última prueba del día)

Lista de novedades emergentes pedida desde el chat. Esta vez sí usó fuentes
externas (KEXP de tres semanas y prensa en castellano), avisó de lo de las
carpetas antes de empezar y aprovechó las notas (Fat Dog "rozado", Sweeping
Promises pendiente desde ChatGPT). El servidor aún corría código viejo, sin
radar. Arreglado después:

- **Coincidencia difusa**: buscando "Las Petunias" devolvía la discografía de
  Mala Gestión, y "Melenas" la de Hinds; se cogía el primer resultado a
  ciegas. `library.find_artist` exige que el nombre case y, si no, dice qué
  devolvió Spotify en su lugar. Se usa en todos los sitios.
- **Novedad ≠ emergente**: coló a Ceremony (en activo desde 2005) como
  emergente; lo detectó el chat, no la herramienta. `vet_candidates` da ahora
  la etapa (emergente / consolidado / veterano) desde MusicBrainz.
- **Castellano corto**: el radar solo miraba géneros del historial, casi todos
  en inglés. Ahora recorre también etiquetas seguidas, con cinco en castellano
  por defecto (`datos/seguimiento.json`, o `follow("etiqueta", ...)`).
- `new_releases` seguía tardando: ahora remite a `radar` y los trabajos en
  segundo plano responden a los 25 s en vez de a los 40.

## Primera pasada real del radar (24 sep.) y arreglos

Salieron 51 candidatos, pero 50 venían de KEXP: el radar era "lo que pincha
KEXP y no conoces", y KEXP es muy ecléctico (jazz, hip-hop, un grupo coreano
de 569 oyentes). Tres de los cuatro "pescadores" volvían vacíos:

- **Sellos grandes**: el catálogo de MusicBrainz no viene por fecha y en Rough
  Trade o Sub Pop las primeras 400 referencias son fondo antiguo. Ahora se
  pregunta por fecha (`novedades_sello`: `laid` + rango de `date`).
- **Prensa**: el archivo solo crecía si alguien pedía la prensa en el chat, y
  además solo servía para confirmar. Ahora el radar la refresca y saca
  nombres de los titulares ("X – Disco", "X Announce…"), validando cada uno
  contra Last.fm para que no cuelen frases como "Update Factory Settings".
- **Sin filtro de gusto**: dos listas, `encaja_contigo` y `fuera_de_tu_zona`.
  Las etiquetas deciden el gusto; las fuentes, cuánto vale la apuesta (un
  sello que sigues avala calidad, no gusto: Partisan también saca jazz). Lo
  de fuera con aval de varias fuentes queda marcado como sorpresa.
- Veteranos penalizados, colaboraciones medidas por su artista principal,
  mínimo de oyentes y etiquetas seguidas "crank wave", "post-brexit new wave"
  y "egg punk".

Para verlo: `radar.bat` ejecuta el código nuevo directamente, sin reiniciar
Claude Desktop.

## Despliegue: opciones estudiadas (sin decidir)

- No hace falta APK: las apps de Claude y ChatGPT usan conectores remotos en
  el móvil una vez añadidos en la web.
- **Vercel**: posible pero encaja mal. Funciones cortas (el radar tarda ~2
  min) y sin disco para notas y caché: habría que rehacer el almacenamiento.
- **Contenedor con disco permanente** (Railway, Render, Fly.io) o servidor
  propio (Hetzner): lo que mejor encaja, casi sin cambios de código,
  0-7 €/mes. Railway/Render despliegan solos en cada push.
- **Seguridad**: OAuth en el servidor MCP, entrando con su cuenta de GitHub y
  aceptando solo su usuario. Claude y ChatGPT soportan ese flujo en los
  conectores. Una URL secreta es más simple pero, si se filtra, cualquiera
  toca su Spotify: descartado.
- Cambios necesarios: redirect URI de Spotify a la URL pública, token y
  `datos/` en el disco persistente, radar con cron del propio servidor.

## Para arrancar la próxima sesión

1. Reiniciar Claude Desktop: nada de lo del 23 sep. está cargado todavía.
2. `radar.bat` para la primera pasada del radar (y programarlo semanal).
3. Apuntar como pendientes los discos de la primera semana y de Carne Fresca
   (leyendo las listas con `playlist_contents`, que ya funciona), para que
   `/semana` los tenga listos.
4. Recoger su feedback de la semana y ver qué dimensiones funcionaron.

## Hacia dónde va (hoja de ruta acordada el 23 sep.)

El norte: **un cerebro musical que trabaja solo entre conversaciones**. Vigila
lo que sale, recuerda lo que opinas y te prepara la semana; tú hablas con él
cuando te apetece, desde donde estés. Por orden:

1. **Radar + feedback rápido** — hecho (23 sep.). Falta: primera pasada real
   del radar y apuntar como pendientes los 30 discos de la primera semana.
2. **Semana automática** — tarea programada el domingo que monta las cinco
   listas con el radar y las notas, y manda un resumen.
3. **Despliegue** — servidor en internet, solo para él, como conector de
   Claude: usable desde el móvil y sin depender del PC.
4. **Directo** — registro de conciertos y avisos de gira de lo que le funciona.

Ideas para más adelante: diario de listas y resultados para detectar qué
dimensiones funcionan con él; que la guía personal se actualice a partir de
esos patrones (con su visto bueno); señales españolas (programas de Radio 3,
carteles de festivales).

## La trampa que nos costó dos días

`new_releases` devolvía listas vacías y fuimos encontrando cuatro causas
reales encadenadas (límite de `limit`, orden no garantizado, respuestas que no
eran JSON, lentitud). La quinta y definitiva: **habíamos agotado la cuota de
Spotify del modo desarrollo** a fuerza de probar, y la API respondía 429
pidiendo esperar 77 minutos.

Lo grave no fue el 429, sino que no se veía: el `except Exception` que se
puso para que el fallo de un artista no tumbara la tanda convertía "Spotify me
está frenando" en "este artista no tiene novedades", y el resultado era una
lista vacía con aspecto de respuesta legítima. **Un error tragado en silencio
es peor que un error ruidoso**: nos hizo perseguir cuatro bugs que sí existían
pero que no eran el problema del momento.

Correcciones: los fallos se cuentan por motivo y salen en `warnings` diciendo
que la lista está incompleta; mientras dura un 429 largo no se lanza ni una
petición más (insistir solo alarga el castigo); y `known_artists`, que cuesta
unas 30 peticiones, se cachea en disco 12 h para que reiniciar el servidor no
vuelva a pagarlas.

## Pendiente de comprobar (tras el próximo reinicio)

1. `new_releases` — cuarta causa del mismo síntoma. Ya no falla y tarda 13 s,
   pero seguía devolviendo listas vacías con 51 peticiones hechas: el endpoint
   de discografía devuelve 10 por página y **no garantiza orden por fecha**,
   así que una sola página traía discos antiguos y parecía que nadie había
   publicado nada. Ahora se pagina y se ordena en local. Falta confirmarlo.
2. `discover_emerging` — nunca ha llegado a devolver resultados; comparte la
   misma corrección.
3. `explore_scene` — es la única herramienta que no se ha ejecutado nunca.
4. La memoria de opiniones (`remember` / `my_notes` / `forget_note`) está
   probada en local pero no a través del MCP.

## Lo siguiente, por orden

1. **Despliegue.** Hoy es local y depende de tener Claude Desktop abierto.
   Servidor con Tailscale o Cloudflare Access, token fuera del disco local y
   MCP por HTTP con autenticación; eso da móvil y ChatGPT sin túneles. ~1 día.
2. **Chat propio con la API** (opcional, solo si al usarlo se echa de menos
   hablar con la app en vez de con Claude Desktop).
3. Con la memoria de opiniones ya en marcha, revisar al cabo de unas semanas
   si hace falta más estructura (por ejemplo, notas por género o por
   contexto de escucha) o si con artista/álbum/general basta.

## Cómo se trabaja aquí

- Cambiar código → **cerrar Claude Desktop del todo y abrirlo**: el servidor
  MCP se arranca una vez y no recarga solo. Es el cuello de botella del ciclo
  de prueba, y conviene agrupar varios cambios antes de reiniciar.
- La web (`setup.bat`) solo hace falta para el login en local; en Railway el
  login es el enlace que da `status`.
- Si se añaden permisos de Spotify, hay que salir y volver a entrar en la web.
  `status` avisa cuando al token le faltan permisos.
- `diag.bat` prueba endpoint por endpoint y deja `diag_spotify.txt`.
  `scripts/diag_statsfm.py` hace lo propio con stats.fm.
- Commits pequeños, en español, y `git push` a mano (las credenciales de
  GitHub no están disponibles desde la sesión de Cowork).

## Lo que hemos aprendido de las APIs

La tabla completa está en el README. Lo esencial: Spotify ha cerrado casi todo
lo interesante para apps nuevas (recomendaciones, artistas relacionados,
top-tracks, popularidad, novedades destacadas) y ha bajado el `limit` a 10 en
búsqueda y en discografías. La extensión de cuota solo se concede a
organizaciones con 250.000 usuarios mensuales, así que es permanente. De ahí
que el tamaño de un artista se mida con los oyentes de Last.fm y que el mapa
de géneros salga de sus etiquetas.

AOTY y RateYourMusic no tienen API pública y RYM prohíbe el scraping: el canon
lo pone el modelo, la actualidad `music_press` y los datos duros MusicBrainz.

Lección transversal: **ninguna de estas APIs es de fiar**. Devuelven HTML
cuando esperas JSON, cambian límites sin avisar y cierran endpoints. Todo
cliente nuevo debe capturar también `ValueError` y degradar en vez de tumbar
la operación entera — pero **degradar dejando rastro**: contar el fallo y
decirlo en la respuesta. Una lista vacía sin explicación es una mentira.

Y la cuota importa: cada tanda de pruebas gasta de un saldo compartido que
tarda más de una hora en reponerse. Antes de lanzar una consulta grande,
mirar `status`, que ahora dice si Spotify nos tiene frenados y qué hay en
caché.

## Hacia el "cerebro musical" (sep. 2026)

Idea acordada: nada de currículo. El gusto crece siguiendo sus ganas; el
sistema planta semillas y mira cuáles prenden.

1. Huella (hecho): `footprint` cruza cada lista creada (datos/listas.json)
   con los scrobbles de Last.fm y las canciones guardadas: entero / a medias
   / sin tocar, si volvió otro día, si tiró del hilo del artista.
2. Semillas (siguiente): una pieza por lista marcada como semilla; si prende
   según la huella, el modelo sigue ese hilo en la próxima petición.
3. Mapa: territorios pisados, que gustaron, semillas abiertas y vecinos sin
   explorar, construido solo a partir de historial + huella + opiniones.
4. Opinión rápida: veredicto + "sensación" libre en /semana; el modelo la
   traduce a vocabulario (glosario personal).

## Pendiente tras las primeras semanas de uso real (27 sep. 2026)

Por orden de prioridad:

1. **Editar y borrar listas.** Añadir o quitar canciones, reordenar,
   renombrar, y "eliminar" (dejar de seguir) pidiendo confirmación. Hoy
   cualquier retoque crea una lista duplicada (pasó con Mogwai en la de
   Laxness).
2. **Listas para otras personas** (amigo alemán, novia): un parámetro `para`
   en create_playlist, para que esas listas no apunten discos como
   pendientes suyos ni entren en el historial ni en la huella. Avisar de
   que sus escuchas acabarán en stats.fm y Last.fm.
3. **Aviso de duración más fino.** El umbral fijo de 70 min dio falsa
   alarma con ( ) de Sigur Rós, que dura 72 min en el original. Comparar con
   la duración o el número de pistas del original en MusicBrainz. Si solo
   existe una reedición inflada (The Nectarine No.9, 82 min), meter las
   pistas del original como canciones en vez de descartar el disco.
4. **Falsos "no está en Spotify".** Revisar con nombres que llevan signos
   (Godspeed You! Black Emperor, *Lift Your Skinny Fists…*), que puede ser
   un fallo del resolver.
5. **Genealogía y conciertos.** Distinguir herederos de contemporáneos
   (check_lineage con fechas) y pedir al menos una influencia documentada
   poco obvia (influence_evidence). Opción de intercalar raíces y herederos
   dentro del arco del setlist.
6. **Setlists reales**: herramienta con la API gratuita de setlist.fm.
7. **Castellano siempre**, también en los mensajes intermedios.
8. **Huella**: que ignore las listas que ha borrado.
9. **Railway**: reconectar el repo (Settings → Source) para que cada push
   se despliegue solo. Hoy hay que lanzar "Deploy latest commit" con Ctrl+K.
10. Del plan anterior: semillas, mapa, opinión rápida y lista automática de
    los domingos.
