"""Configuración de SIGET.

Zero Trust desde el arranque: nada de secretos en el código (se leen de variables de entorno o de
archivos montados por `podman secret`), todo se deniega por defecto y la conexión a la base de datos
va por TLS verificando el certificado del servidor.

Controles que se configuran aquí (cada uno está marcado con su etiqueta `CONTROL:` en el punto donde se aplica):
SECRETOS (claves fuera del código y fallo si faltan), CABECERAS Y TLS (HSTS, redirección a HTTPS, hosts permitidos, TLS hacia la base),
SEGURIDAD POR FILAS (RLS) (una transacción por petición y conexiones separadas con roles de mínimo privilegio), AUDITORÍA INALTERABLE
(conexiones de decisiones y auditor), AUTORIZACIÓN (PDP) (denegar por defecto), LÍMITES DE TASA, SESIONES Y TOKENS y VALIDACIÓN DE ENTRADAS.
"""
import base64
import binascii
import os
import tempfile
from datetime import date
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _leer(nombre, defecto=None, obligatorio=False):
    """Lee `NOMBRE`, o el contenido del archivo indicado en `NOMBRE_FILE` (podman secret).

    CONTROL: SECRETOS: los secretos no viven en el código ni en el repositorio: llegan por el entorno o por un archivo montado solo
    en el contenedor que lo necesita. Con `obligatorio=True` la aplicación se niega a arrancar si falta, en lugar de usar un valor
    por defecto débil (fallo cerrado)."""
    ruta = os.environ.get(f"{nombre}_FILE")
    if ruta:
        return Path(ruta).read_text(encoding="utf-8").strip()
    valor = os.environ.get(nombre, defecto)
    if obligatorio and not valor:
        raise ImproperlyConfigured(f"Falta la configuración obligatoria {nombre} (o {nombre}_FILE).")
    return valor


def _bool(nombre, defecto=False):
    return os.environ.get(nombre, str(defecto)).strip().lower() in {"1", "true", "si", "sí", "yes"}


# CONTROL: CABECERAS Y TLS: DEBUG apagado por defecto (encendido filtraría trazas y configuración en los errores)
DEBUG = _bool("SIGET_DEBUG", False)
# CONTROL: SECRETOS: clave de Django obligatoria y fuera del código
SECRET_KEY = _leer("SIGET_SECRET_KEY", obligatorio=True)
# CONTROL: CABECERAS Y TLS: lista cerrada de hosts válidos; vacía por defecto, de modo que Django rechaza cualquier Host no declarado
# (evita ataques de cabecera Host, como enlaces de restablecimiento envenenados)
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("SIGET_ALLOWED_HOSTS", "").split(",") if h.strip()]

# --- Autenticación ---
# CONTROL: SECRETOS y SESIONES Y TOKENS: la clave que firma los JWT es obligatoria y exige longitud mínima (una clave corta se adivina por fuerza bruta)
SIGET_JWT_KEY = _leer("SIGET_JWT_KEY", obligatorio=True)
if len(SIGET_JWT_KEY) < 32:
    raise ImproperlyConfigured("SIGET_JWT_KEY debe tener al menos 32 caracteres.")
# CONTROL: SECRETOS: sin esta clave no hay forma de leer los secretos TOTP, que en la base están cifrados
SIGET_MFA_KEY = _leer("SIGET_MFA_KEY", obligatorio=True)  # clave Fernet (urlsafe base64 de 32 bytes) que cifra los secretos TOTP
SIGET_EMISOR = "siget"
# CONTROL: SESIONES Y TOKENS: acceso de vida corta (10 min) y refresco de 8 h: un token robado deja de servir pronto
SIGET_ACCESS_TTL_SEGUNDOS = int(os.environ.get("SIGET_ACCESS_TTL_SEGUNDOS", "600"))  # 10 minutos
SIGET_REFRESH_TTL_SEGUNDOS = int(os.environ.get("SIGET_REFRESH_TTL_SEGUNDOS", "28800"))  # 8 horas
SIGET_COOKIE_REFRESH = "siget_refresh"
# Inactividad: la interfaz cierra la sesión a los N minutos sin actividad (avisando antes) y el servidor rechaza renovar un
# refresco más viejo que SIGET_REFRESH_MAX_EDAD (por defecto 15 min: el acceso dura 10 y se renueva solo si la persona actúa).
SIGET_CERT_NGINX_VENCE = date.fromisoformat(os.environ.get("SIGET_CERT_NGINX_VENCE", "2027-10-20"))  # solo para el recordatorio de la consola de secretos
SIGET_INACTIVIDAD_MINUTOS = int(os.environ.get("SIGET_INACTIVIDAD_MINUTOS", "10"))
SIGET_REFRESH_MAX_EDAD_SEGUNDOS = int(os.environ.get("SIGET_REFRESH_MAX_EDAD_SEGUNDOS", "900"))
# CONTROL: SESIONES Y TOKENS: coherencia de la política de inactividad; una configuración incoherente impide arrancar
if SIGET_REFRESH_MAX_EDAD_SEGUNDOS <= SIGET_ACCESS_TTL_SEGUNDOS:
    raise ImproperlyConfigured("SIGET_REFRESH_MAX_EDAD_SEGUNDOS debe ser mayor que la vida del token de acceso, o nadie podría renovar.")

INSTALLED_APPS = [
    "rest_framework",
    "apps.nucleo",
    "apps.catalogo",
    "apps.identidad",
    "apps.tramites",
    "apps.notificaciones",
    "apps.auditoria",
    "apps.autorizacion",
    "apps.autenticacion",
    "apps.plataforma",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "apps.nucleo.middleware.SinCacheSalvoQueSeIndique",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Base de datos: PostgreSQL con TLS verificado y esquema `siget` ---
# CONTROL: SEGURIDAD POR FILAS (RLS): la aplicación se conecta como `app_role`, un rol sin privilegio de superusuario ni de saltarse las políticas
# de filas; por eso el filtro por persona e institución lo aplica la base (y se fija con `nucleo.contexto.fijar_contexto`).
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("SIGET_DB_NAME", "tramites_demo"),
        "USER": os.environ.get("SIGET_DB_USER", "app_role"),
        # CONTROL: SECRETOS: contraseña de la base desde secreto, nunca en el código
        "PASSWORD": _leer("SIGET_DB_PASSWORD", ""),
        "HOST": os.environ.get("SIGET_DB_HOST", "192.168.100.20"),
        "PORT": os.environ.get("SIGET_DB_PORT", "5433"),
        "CONN_MAX_AGE": 0,
        # Cada petición es una transacción: el contexto RLS (set_config local) muere con ella.
        # CONTROL: SEGURIDAD POR FILAS (RLS): sin esto el contexto de una petición podría quedar en la conexión y heredarlo la siguiente
        "ATOMIC_REQUESTS": True,
        "OPTIONS": {
            # CONTROL: CABECERAS Y TLS: `verify-full` cifra el tráfico hacia la base y comprueba certificado y nombre del servidor (frena la
            # intercepción o la suplantación de la base en la red)
            "sslmode": "verify-full",
            "sslrootcert": os.environ.get("SIGET_DB_SSLROOTCERT", "/etc/pki/siget/ca.crt"),
            "options": "-c search_path=siget,public",
        },
    }
}

# Conexión aparte, en autocommit y sin transacción por petición: las decisiones de acceso (sobre todo las
# NEGADAS) deben quedar registradas aunque la petición se revierta (DRF revierte la transacción al denegar).
# CONTROL: AUDITORÍA INALTERABLE: el registro de decisiones del PDP no se pierde aunque se revierta la petición que lo originó.
# CONTROL: AUTORIZACIÓN (PDP): registro de decisiones (lo usa `autorizacion.permisos._registrar_decision`).
DATABASES["decisiones"] = {**DATABASES["default"], "ATOMIC_REQUESTS": False}

# La consola de auditoría lee con SU PROPIO rol de base de datos (auditor_role: solo SELECT). Aunque el backend se
# viera comprometido por otra vía, esta conexión no puede escribir ni alterar nada (migración 007).
# CONTROL: AUDITORÍA INALTERABLE: conexión del auditor con rol de solo lectura. CONTROL: SECRETOS: su contraseña, como la de las otras conexiones, sale de un secreto
DATABASES["auditoria"] = {**DATABASES["default"], "ATOMIC_REQUESTS": False,
                          "USER": os.environ.get("SIGET_DB_AUDITOR_USER", "auditor_role"),
                          "PASSWORD": _leer("SIGET_DB_AUDITOR_PASSWORD", "")}

# El escalamiento automático de trámites vencidos corre con SU PROPIO rol (escalador_role, migración 013): solo puede
# EXECUTE sobre siget.escalar_vencidos(); no lee ni escribe ninguna tabla directamente. Lo usa un temporizador de systemd.
# CONTROL: SEGURIDAD POR FILAS (RLS): conexión separada de mínimo privilegio; el proceso automático no tiene acceso directo a las tablas
DATABASES["escalador"] = {**DATABASES["default"], "ATOMIC_REQUESTS": False,
                          "USER": os.environ.get("SIGET_DB_ESCALADOR_USER", "escalador_role"),
                          "PASSWORD": _leer("SIGET_DB_ESCALADOR_PASSWORD", "")}

# La detección de patrones sospechosos corre con SU PROPIO rol (detector_role, migración 019): solo puede EXECUTE sobre
# siget.detectar_anomalias(); no lee ni escribe ninguna tabla directamente. Lo usa un temporizador de systemd.
# CONTROL: SEGURIDAD POR FILAS (RLS): conexión separada de mínimo privilegio, igual que la del escalador
DATABASES["detector"] = {**DATABASES["default"], "ATOMIC_REQUESTS": False,
                         "USER": os.environ.get("SIGET_DB_DETECTOR_USER", "detector_role"),
                         "PASSWORD": _leer("SIGET_DB_DETECTOR_PASSWORD", "")}
# --- Documentos adjuntos (PT-8) ---
# Clave AES-256 (32 bytes en base64) que cifra cada archivo; llega como podman secret. Sin ella, la carga de documentos
# responde 503 en lugar de guardar archivos en claro. Los archivos viven en un volumen propio, nunca en la imagen.
# CONTROL: SECRETOS: la clave de cifrado de documentos llega como secreto
_clave_documentos = _leer("SIGET_DOCS_KEY", "")
try:
    SIGET_DOCS_KEY = base64.b64decode(_clave_documentos, validate=True) if _clave_documentos else b""
except binascii.Error as error:
    raise ImproperlyConfigured("SIGET_DOCS_KEY debe estar en base64.") from error
if SIGET_DOCS_KEY and len(SIGET_DOCS_KEY) != 32:
    raise ImproperlyConfigured("SIGET_DOCS_KEY debe tener 32 bytes (AES-256).")
SIGET_DOCS_DIR = os.environ.get("SIGET_DOCS_DIR", "/datos/documentos")
SIGET_DOCS_POR_TRAMITE = 20
# CONTROL: VALIDACIÓN DE ENTRADAS: tope de tamaño del cuerpo de la petición (frena el agotamiento de memoria con subidas enormes)
# Un archivo de hasta 5 MB se procesa en memoria: nunca toca el disco en claro (ni siquiera como temporal)
FILE_UPLOAD_MAX_MEMORY_SIZE = 6 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 6 * 1024 * 1024

# --- Contraseñas: Argon2 primero ---
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]

# --- API: se deniega todo salvo lo que una política permita explícitamente ---
# Los límites de tasa (throttling) se cuentan aquí. Con la memoria local cada proceso de gunicorn llevaba su propia cuenta
# (límite real = N veces el nominal); una caché en archivos la comparten los procesos del contenedor (/tmp es tmpfs).

def _directorio_privado(ruta: Path) -> str:
    """CONTROL: LÍMITES DE TASA: protege la caché donde se guardan los contadores de tasa: si otro usuario del sistema pudiera escribir ahí
    podría reiniciar o falsear los contadores y saltarse los límites. Crea (o valida) el directorio de la caché solo para este usuario: evita que otro usuario lo cree antes o lo
    reemplace por un enlace en un /tmp compartido (CWE-377, hallazgo B108 de Bandit)."""
    ruta.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ruta.is_symlink():
        raise ImproperlyConfigured(f"El directorio de caché {ruta} no puede ser un enlace simbólico")
    if hasattr(os, "getuid"):
        if ruta.stat().st_uid != os.getuid():
            raise ImproperlyConfigured(f"El directorio de caché {ruta} debe pertenecer al usuario que corre SIGET")
        ruta.chmod(0o700)
    return str(ruta)


# Nombre propio por usuario (uid en Linux) en lugar de una ruta fija y predecible como /tmp/siget-cache
_CACHE_POR_DEFECTO = Path(tempfile.gettempdir()) / f"siget-cache-{os.getuid() if hasattr(os, 'getuid') else 'local'}"
CACHES = {"default": {"BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
                      "LOCATION": _directorio_privado(Path(os.environ.get("SIGET_CACHE_DIR") or _CACHE_POR_DEFECTO)),
                      "OPTIONS": {"MAX_ENTRIES": 10000}}}  # tope de entradas (los contadores de tasa son una por cuenta/IP): un barrido no llena el disco

REST_FRAMEWORK = {
    # CONTROL: SESIONES Y TOKENS: toda petición se autentica con el JWT propio (ver `apps/autenticacion`)
    "DEFAULT_AUTHENTICATION_CLASSES": ["apps.autenticacion.autenticacion.AutenticacionJWT"],
    # CONTROL: AUTORIZACIÓN (PDP): denegación por defecto de toda la API; cada vista debe declarar cómo se autoriza
    "DEFAULT_PERMISSION_CLASSES": ["apps.autorizacion.permisos.DenegarPorDefecto"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    # CONTROL: VALIDACIÓN DE ENTRADAS: solo JSON (sin formularios ni multipart por defecto): menos superficie de ataque en el análisis del cuerpo
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "EXCEPTION_HANDLER": "apps.nucleo.errores.manejador",
    # CONTROL: LÍMITES DE TASA: cuota general para anónimos y cuotas por ámbito (login, MFA, registro, exportar...) que cada vista elige
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.AnonRateThrottle"],
    # CONTROL DE INTENTOS FALLIDOS: «login» limita los intentos de inicio de sesión por IP; el bloqueo por cuenta está en apps/autenticacion/bloqueo.py
    "DEFAULT_THROTTLE_RATES": {"anon": "60/min", "registro": "10/hour", "restablecer": "10/hour", "login": "10/min", "refresh": "60/min", "mfa": "10/min", "api": "120/min", "exportar": "20/hour", "corregir": "10/hour", "contrasena": "5/hour",
                               "subir_documentos": "30/hour", "crear_tramite": "20/hour"},
    "DEFAULT_METADATA_CLASS": None,  # OPTIONS no describe las vistas (docstrings, parsers, campos): solo responde con los métodos permitidos
    "UNAUTHENTICATED_USER": None,
}

# CONTROL: AUTORIZACIÓN (PDP): estos dos valores alimentan el `Entorno` del PDP (ventana del segundo factor reciente y MFA obligatorio a la ciudadanía)
# --- Parámetros de la política de acceso (ver docs/superpowers/specs/2026-10-20-motor-abac-design.md) ---
SIGET_MFA_RECIENTE_MINUTOS = int(os.environ.get("SIGET_MFA_RECIENTE_MINUTOS", "15"))
SIGET_MFA_CIUDADANO_OBLIGATORIO = _bool("SIGET_MFA_CIUDADANO_OBLIGATORIO", True)

# Registro de cuentas: «abierto» (cualquiera crea su cuenta, como hasta ahora), «invitacion» (hace falta un código de un solo
# uso que emite el operador de identidades) o «cerrado» (nadie crea cuentas desde la web). Un valor inválido no deja arrancar.
# CONTROL: VALIDACIÓN DE ENTRADAS: el modo de registro solo admite valores conocidos
SIGET_REGISTRO = os.environ.get("SIGET_REGISTRO", "abierto").strip().lower()
if SIGET_REGISTRO not in {"abierto", "invitacion", "cerrado"}:
    raise ImproperlyConfigured("SIGET_REGISTRO debe ser abierto, invitacion o cerrado.")
SIGET_INVITACION_DIAS = int(os.environ.get("SIGET_INVITACION_DIAS", "7"))
if not 1 <= SIGET_INVITACION_DIAS <= 30:
    raise ImproperlyConfigured("SIGET_INVITACION_DIAS debe estar entre 1 y 30.")
# Aviso visible de «demostración académica» en la interfaz (recomendado si la plataforma se abre a internet)
SIGET_AVISO_DEMOSTRACION = _bool("SIGET_AVISO_DEMOSTRACION", False)

# --- Cabeceras y cookies seguras (en producción detrás de nginx con TLS) ---
# CONTROL: CABECERAS Y TLS: con DEBUG apagado se fuerza HTTPS, HSTS por un año (el navegador no vuelve a usar HTTP) y se confía en la cabecera
# del proxy para saber que la petición original fue HTTPS. No hay ajustes `SESSION_COOKIE_*` ni `CSRF_COOKIE_*` porque no se usan las
# sesiones ni los formularios de Django: la única cookie es la de refresco, que se emite con `Secure`, `HttpOnly` y `SameSite=Strict` en
# `apps/autenticacion/vistas.py`.
if not DEBUG:
    SECURE_SSL_REDIRECT = _bool("SIGET_SSL_REDIRECT", True)
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# CONTROL: CABECERAS Y TLS: el navegador no adivina el tipo de contenido (nosniff), no admite la página en un marco (anti-clickjacking) y
# no envía el origen a otros sitios
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"

LANGUAGE_CODE = "es"
TIME_ZONE = "America/Panama"
USE_TZ = True

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"simple": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"consola": {"class": "logging.StreamHandler", "formatter": "simple"}},
    "root": {"handlers": ["consola"], "level": os.environ.get("SIGET_LOG_LEVEL", "INFO")},
}
