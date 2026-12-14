"""Configuración de la app de auditoría (bitácoras inalterables y su consola de lectura)."""
from django.apps import AppConfig


class AuditoriaConfig(AppConfig):
    name = "apps.auditoria"
    label = "auditoria"
