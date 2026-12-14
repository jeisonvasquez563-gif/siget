"""Punto de entrada WSGI de producción (gunicorn). Usa `config.settings`, cuyo arranque falla si falta algún secreto obligatorio."""
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()
