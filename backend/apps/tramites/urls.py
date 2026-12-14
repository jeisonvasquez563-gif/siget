"""Rutas de la API de trámites. Todas las vistas exigen acceso completo y comparten el mismo cauce de seguridad (ver `vistas.py`):
autenticación, contexto de seguridad por filas, decisión del PDP y validación de la base.
"""
from django.urls import path

from . import vistas, vistas_mis_documentos

urlpatterns = [
    path("", vistas.TramitesColeccion.as_view(), name="tramites"),
    path("mis-documentos/", vistas_mis_documentos.MisDocumentos.as_view(), name="mis-documentos"),
    # CONTROL: VALIDACIÓN DE ENTRADAS: `<int:pk>` solo casa con dígitos: un id con letras, signos o rutas relativas da 404 sin llegar a la vista
    # (las vistas vuelven a acotarlo al rango de un bigint).
    path("<int:pk>/", vistas.TramiteDetalle.as_view(), name="tramite"),
    path("<int:pk>/estado/", vistas.TramiteEstado.as_view(), name="tramite-estado"),
    path("<int:pk>/subsanacion/", vistas.TramiteSubsanacion.as_view(), name="tramite-subsanacion"),
    path("<int:pk>/desistir/", vistas.TramiteDesistir.as_view(), name="tramite-desistir"),
    path("<int:pk>/constancia/", vistas.TramiteConstancia.as_view(), name="tramite-constancia"),
    path("<int:pk>/reasignar/", vistas.TramiteReasignar.as_view(), name="tramite-reasignar"),
    path("<int:pk>/historial/", vistas.TramiteHistorial.as_view(), name="tramite-historial"),
    path("<int:pk>/documentos/", vistas.TramiteDocumentos.as_view(), name="tramite-documentos"),
    path("<int:pk>/documentos/<int:documento_id>/", vistas.DocumentoDescarga.as_view(), name="tramite-documento"),
]
