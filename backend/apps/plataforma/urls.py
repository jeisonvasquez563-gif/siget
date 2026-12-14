"""Rutas de las consolas de plataforma (identidades, catálogo, seguridad, secretos e infraestructura).

Ninguna ruta decide por sí sola quién entra: cada vista llama al PDP con la acción de su función y exige segundo factor reciente.
"""
from django.urls import path

from . import vistas

urlpatterns = [
    path("personas/", vistas.Personas.as_view(), name="plataforma-personas"),
    path("personas/<int:pk>/restablecer-contrasena/", vistas.PersonaRestablecerContrasena.as_view(), name="plataforma-restablecer-contrasena"),
    path("personas/<int:pk>/restablecer-mfa/", vistas.PersonaRestablecerMfa.as_view(), name="plataforma-restablecer-mfa"),
    path("personas/<int:pk>/bloquear/", vistas.PersonaBloquear.as_view(), name="plataforma-bloquear"),
    path("personas/<int:pk>/desbloquear/", vistas.PersonaDesbloquear.as_view(), name="plataforma-desbloquear"),
    path("personas/<int:pk>/revocar-sesiones/", vistas.PersonaRevocarSesiones.as_view(), name="plataforma-revocar-sesiones"),
    path("solicitudes-datos/", vistas.SolicitudesDatos.as_view(), name="plataforma-solicitudes-datos"),
    path("solicitudes-datos/<int:pk>/responder/", vistas.SolicitudDatosResponder.as_view(), name="plataforma-solicitud-datos-responder"),
    path("eventos/", vistas.EventosSeguridad.as_view(), name="plataforma-eventos"),
    path("alertas/", vistas.Alertas.as_view(), name="plataforma-alertas"),
    path("alertas/<int:pk>/revisar/", vistas.AlertaRevisar.as_view(), name="plataforma-alerta-revisar"),
    path("invitaciones/", vistas.Invitaciones.as_view(), name="plataforma-invitaciones"),
    path("aprobaciones/", vistas.Aprobaciones.as_view(), name="plataforma-aprobaciones"),
    path("aprobaciones/<int:pk>/resolver/", vistas.AprobacionResolver.as_view(), name="plataforma-aprobacion-resolver"),
    path("secretos/", vistas.Secretos.as_view(), name="plataforma-secretos"),
    path("infraestructura/", vistas.Infraestructura.as_view(), name="plataforma-infraestructura"),
]
