"""Configuración de la app `nucleo`: piezas transversales (contexto RLS, errores, cabeceras y comandos de operación).

No define tablas propias; las vistas y los modelos de dominio viven en las demás apps.
"""
from django.apps import AppConfig


class NucleoConfig(AppConfig):
    name = "apps.nucleo"
    label = "nucleo"
