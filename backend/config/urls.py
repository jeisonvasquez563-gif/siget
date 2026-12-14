"""Rutas raíz de la API: cada prefijo pertenece a una app. Aquí no hay lógica de acceso: cada vista lleva su permiso y su decisión del PDP.

CONTROL: AUTORIZACIÓN (PDP): ninguna ruta queda abierta por defecto (`DenegarPorDefecto`); solo `salud/` es pública, y solo informa el estado."""
from django.urls import include, path

from apps.nucleo.views import salud

urlpatterns = [
    path("salud/", salud, name="salud"),
    path("auth/", include("apps.autenticacion.urls")),
    path("tramites/", include("apps.tramites.urls")),
    path("notificaciones/", include("apps.notificaciones.urls")),
    path("catalogo/", include("apps.catalogo.urls")),
    path("equipo/", include("apps.identidad.urls")),
    path("auditoria/", include("apps.auditoria.urls")),
    path("plataforma/", include("apps.plataforma.urls")),
]
