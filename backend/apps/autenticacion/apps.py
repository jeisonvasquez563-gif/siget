"""Configuración de la app Django `autenticacion`: agrupa el inicio de sesión, las sesiones, el segundo factor TOTP y los derechos
de la persona sobre sus datos (Ley 81). No implementa controles por sí misma; ver los módulos `servicio`, `tokens`, `mfa` y
`derechos`."""
from django.apps import AppConfig


class AutenticacionConfig(AppConfig):
    name = "apps.autenticacion"
    label = "autenticacion"
