"""Configuración de la app de autorización (el PDP y los permisos de DRF)."""
from django.apps import AppConfig


class AutorizacionConfig(AppConfig):
    name = "apps.autorizacion"
    label = "autorizacion"
