"""Umbrales de audiencia, en USUARIOS DE LISTENBRAINZ.

Antes se medía con oyentes de ListenBrainz. ListenBrainz tiene muchos menos
usuarios y más fieles; comparando artistas en ambas (nov. 2026):

    Radiohead       ListenBrainz ~7 M   → ListenBrainz ~460.000 usuarios
    Vetusta Morla   ListenBrainz ~250 k → ListenBrainz ~15.000
    Viva Suecia                    → ListenBrainz ~570
    Biznaga                        → ListenBrainz ~300

O sea, unas 15 veces menos (y la escena española todavía menos, porque allí
casi nadie usa ListenBrainz). Las escuchas por usuario salen más altas
(Radiohead ~290 frente a ~170 en ListenBrainz): por eso el umbral de "devoto"
sube. Son cifras para recalibrar con el uso, no verdades.
"""

PEQUENO = 10_000         # antes 150.000 oyentes de ListenBrainz
GRANDE = 65_000          # antes 1.000.000
MASIVO = 65_000          # por encima no es un descubrimiento (radar)
CULTO_MAX = 20_000       # antes 300.000
EMERGENTE_MAX = 10_000   # tope por defecto de discover_emerging (antes 150.000)
EMERGENTE_MIN = 30       # por debajo suele ser ruido (antes 500)
DEVOTO = 15.0            # escuchas por usuario (antes 8 en ListenBrainz)
