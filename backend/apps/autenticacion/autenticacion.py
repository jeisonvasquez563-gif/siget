"""Clase de autenticación de DRF: valida el JWT y comprueba la sesión y la cuenta en CADA petición.

No basta con que el token sea válido: la sesión no puede estar revocada ni vencida, y la cuenta debe seguir activa. Así un
cierre de sesión o un bloqueo del operador de seguridad surte efecto de inmediato y no cuando venza el token.

Controles que implementa:
- CONTROL: SESIONES Y TOKENS: el JWT se verifica con el algoritmo fijado y se contrasta con la fila de `Sesion` en cada petición
  (revocación inmediata).
- CONTROL: SEGUNDO FACTOR: el permiso `exige_scope` separa el token restringido de enrolamiento del token completo."""
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

from apps.identidad.models import Usuario

from .models import Sesion
from .tokens import Claims, TokenInvalido, decodificar_access


@dataclass
class Principal:
    """Identidad ya autenticada que DRF deja en `request.user`: la cuenta (`usuario`) y los claims del token (scope y sesión)."""
    usuario: Usuario
    claims: Claims

    is_authenticated = True

    @property
    def pk(self):
        return self.usuario.pk


class AutenticacionJWT(BaseAuthentication):
    """Autentica con `Authorization: Bearer <JWT>`. Sin cabecera devuelve None (anónimo: los permisos de cada vista deciden);
    con cabecera mal formada o credencial inválida lanza 401."""
    def authenticate(self, request):
        """Devuelve `(Principal, claims)` o None si la petición no trae credencial. Todos los fallos de credencial responden 401
        con un mensaje que no detalla la causa técnica."""
        cabecera = request.META.get("HTTP_AUTHORIZATION", "")
        if not cabecera:
            return None
        # CONTROL: VALIDACIÓN DE ENTRADAS: solo se acepta el esquema `Bearer` con exactamente un token; cualquier otra forma se
        # rechaza en lugar de interpretarse a medias.
        partes = cabecera.split()
        if len(partes) != 2 or partes[0].lower() != "bearer":
            raise AuthenticationFailed("Cabecera de autorización inválida.")
        ahora = timezone.now()
        # CONTROL: SESIONES Y TOKENS: primero firma, emisor y vigencia del JWT (algoritmo fijado en tokens.py) y luego la fila
        # de `Sesion`, que debe ser de ese usuario, no estar revocada y no haber vencido. Esa consulta en cada petición es lo
        # que hace que logout, reuso de refresco y cambio de contraseña corten el acceso al instante, sin esperar a que caduque
        # el access token.
        try:
            claims = decodificar_access(settings.SIGET_JWT_KEY, partes[1], ahora, settings.SIGET_EMISOR)
            sesion_ok = Sesion.objects.filter(pk=claims.sesion_id, usuario_id=claims.usuario_id, revocada=False, expira_en__gt=ahora).exists()
        except (TokenInvalido, ValidationError, ValueError):
            # Un único mensaje para firma incorrecta, token vencido o identificadores mal formados: no se le dice al atacante
            # qué parte falló. `from None` evita arrastrar la causa interna a los registros de error.
            raise AuthenticationFailed("Token inválido o vencido.") from None
        # Token con firma buena pero sesión revocada o vencida (logout, reuso de refresco detectado, cambio de contraseña).
        if not sesion_ok:
            raise AuthenticationFailed("Sesión cerrada o vencida.")
        # CONTROL: SESIONES Y TOKENS: la cuenta se relee en cada petición: una suspensión surte efecto aunque el token siga
        # vigente.
        usuario = Usuario.objects.filter(pk=claims.usuario_id).first()
        if usuario is None or usuario.estado_cuenta != "activa":
            raise AuthenticationFailed("Cuenta no activa.")
        return Principal(usuario=usuario, claims=claims), claims

    def authenticate_header(self, request):
        # Con este encabezado DRF responde 401 (y no 403) cuando falta o falla la credencial, como exige HTTP para un esquema
        # Bearer.
        return 'Bearer realm="siget"'


def exige_scope(*scopes):
    """Permiso de DRF: la petición debe traer un token con alguno de estos scopes."""

    # Se fabrica una clase por llamada para poder declarar los scopes permitidos en cada vista: `permission_classes =
    # [exige_scope(...)]`.
    class _ExigeScope(BasePermission):
        message = "Este token no sirve para esta operación."

        def has_permission(self, request, view):
            principal = request.user
            # CONTROL: SEGUNDO FACTOR: un token con scope `enrolar_mfa` (contraseña ya validada, segundo factor pendiente) solo
            # sirve en las rutas que lo listan expresamente; el resto de la API exige scope `completo`. Sin claims o sin scope
            # en la lista, se deniega.
            return principal is not None and getattr(principal, "claims", None) is not None and principal.claims.scope in scopes

    return _ExigeScope
