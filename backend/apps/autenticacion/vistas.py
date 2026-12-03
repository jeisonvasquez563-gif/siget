"""Vistas de autenticación.

Son `non_atomic_requests` a propósito: los contadores de intentos y los eventos de seguridad deben
guardarse aunque la respuesta sea un 401. Cada operación que necesita atomicidad abre la suya.
Los mensajes de error son genéricos: nunca revelan si un usuario existe.
"""
from django.conf import settings
from django.db import transaction
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from apps.autorizacion.modulos import modulos_para
from apps.autorizacion.pdp import Accion, Recurso
from apps.autorizacion.permisos import autorizar
from apps.autenticacion.models import EventoSeguridad
from apps.catalogo.models import Institucion
from apps.identidad.models import Membresia

from . import canales, contrasenas, servicio, tokens
from .autenticacion import exige_scope

ENCABEZADO_CSRF = "HTTP_X_SIGET_CSRF"
COOKIE_PATH = "/auth/"
# CONTROL DE INTENTOS FALLIDOS: el mismo mensaje para contraseña incorrecta, código incorrecto y cuenta bloqueada (no le dice a un atacante cuál fue)
MENSAJE_GENERICO = "Credenciales inválidas o cuenta bloqueada temporalmente."


def _ip(request):
    # nginx fija X-Real-IP con la dirección real e ignora la que mande el cliente
    return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR")


def _campo(request, nombre):
    datos = request.data if isinstance(request.data, dict) else {}
    valor = datos.get(nombre)
    return valor if isinstance(valor, str) else None


def _poner_cookie(respuesta, refresh):
    respuesta.set_cookie(settings.SIGET_COOKIE_REFRESH, refresh, max_age=settings.SIGET_REFRESH_TTL_SEGUNDOS,
                         httponly=True, secure=True, samesite="Strict", path=COOKIE_PATH)


def _quitar_cookie(respuesta):
    respuesta.delete_cookie(settings.SIGET_COOKIE_REFRESH, path=COOKIE_PATH, samesite="Strict")


def _tokens_en_respuesta(resultado, codigo_http=status.HTTP_200_OK):
    cuerpo = {"access_token": resultado.access, "tipo": "Bearer", "expira_en": resultado.expira_en, "scope": resultado.scope}
    if resultado.scope == tokens.SCOPE_ENROLAR_MFA:
        cuerpo["mfa_enrolamiento_requerido"] = True
    respuesta = Response(cuerpo, status=codigo_http)
    if resultado.refresh:
        _poner_cookie(respuesta, resultado.refresh)
    return respuesta


def _denegado(codigo, detalle=MENSAJE_GENERICO, http=status.HTTP_401_UNAUTHORIZED):
    return Response({"codigo": codigo, "detalle": detalle}, status=http)


class InstitucionesPublicas(APIView):
    """Las instituciones que aparecen en la puerta del personal. Es información pública (el catálogo de SIGET), no datos de nadie."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "anon"

    def get(self, request):
        return Response([{"id": i.pk, "nombre": i.nombre} for i in Institucion.objects.filter(activa=True).order_by("nombre")])


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class Configuracion(APIView):
    """Lo que la interfaz necesita saber antes de iniciar sesión: cómo se crean cuentas y si mostrar el aviso de demostración.
    No revela nada sensible: es la misma información que ve cualquiera al abrir la página."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "anon"

    def get(self, request):
        return Response({"registro": settings.SIGET_REGISTRO, "aviso_demostracion": settings.SIGET_AVISO_DEMOSTRACION})


class _Publica(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class Registro(_Publica):
    throttle_scope = "registro"

    def post(self, request):
        datos = request.data if isinstance(request.data, dict) else {}
        personales = {k: datos.get(k) for k in ("nombre", "apellidos", "cedula", "fecha_nacimiento", "provincia", "ciudad", "correo")}
        r = servicio.registrar_usuario(_campo(request, "username"), _campo(request, "password"), _ip(request), personales,
                                       invitacion=_campo(request, "invitacion"), acepta_aviso=datos.get("acepta_aviso"))
        if r.ok:
            return Response({"detalle": "Cuenta creada. Inicia sesión y activa el segundo factor."}, status=status.HTTP_201_CREATED)
        if r.codigo == "datos_invalidos":
            return Response({"codigo": r.codigo, "errores": r.detalle["errores"]}, status=status.HTTP_400_BAD_REQUEST)
        if r.codigo == "registro_cerrado":
            return Response({"codigo": r.codigo, "detalle": "La creación de cuentas está cerrada en este momento."}, status=status.HTTP_403_FORBIDDEN)
        if r.codigo == "invitacion_invalida":
            return Response({"codigo": r.codigo, "detalle": "La invitación no es válida, ya se usó o venció."}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"codigo": r.codigo, "detalle": "No se pudo crear la cuenta con esos datos."}, status=status.HTTP_409_CONFLICT)


class RestablecerContrasena(_Publica):
    """Fija una contraseña nueva con un código de un solo uso que emitió el operador de identidades."""

    throttle_scope = "restablecer"

    def post(self, request):
        r = servicio.restablecer_contrasena(_campo(request, "username"), _campo(request, "codigo"), _campo(request, "password"), _ip(request))
        if r.ok:
            return Response({"detalle": "Contraseña restablecida. Inicia sesión con tu nueva contraseña y tu segundo factor."})
        if r.codigo == "datos_invalidos":
            return Response({"codigo": r.codigo, "errores": r.detalle["errores"]}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"codigo": "codigo_invalido", "detalle": "El código no es válido, ya se usó o venció."}, status=status.HTTP_400_BAD_REQUEST)


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class Login(_Publica):
    throttle_scope = "login"  # CONTROL DE INTENTOS FALLIDOS: como mucho 10 intentos de login por minuto por IP (config/settings.py)

    def post(self, request):
        datos = request.data if isinstance(request.data, dict) else {}
        canal = datos.get("canal")
        if canal is not None and canal not in canales.CANALES:
            return _denegado("credenciales_invalidas")  # una puerta que no existe: se trata como cualquier fallo
        r = servicio.iniciar_sesion(_campo(request, "username"), _campo(request, "password"), _campo(request, "codigo"), _ip(request),
                                    canal=canal, institucion_id=datos.get("institucion_id"))
        if r.ok:
            return _tokens_en_respuesta(r)
        if r.codigo == "mfa_requerido":
            return _denegado("mfa_requerido", "Falta el código del segundo factor.")
        if r.codigo == "canal_incorrecto":
            return Response({"codigo": "canal_incorrecto", "detalle": "Tu cuenta no corresponde a este acceso.", **r.detalle}, status=status.HTTP_401_UNAUTHORIZED)
        return _denegado("credenciales_invalidas")


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class Refresh(_Publica):
    throttle_scope = "refresh"

    def post(self, request):
        # La cookie de refresco viaja sola: se exige una cabecera propia (no simple) además de SameSite=Strict
        if request.META.get(ENCABEZADO_CSRF) != "1":
            return Response({"codigo": "csrf", "detalle": "Falta la cabecera de verificación."}, status=status.HTTP_403_FORBIDDEN)
        r = servicio.refrescar(request.COOKIES.get(settings.SIGET_COOKIE_REFRESH), _ip(request))
        if not r.ok:
            respuesta = _denegado("sesion_invalida", "La sesión no es válida. Inicia sesión de nuevo.")
            _quitar_cookie(respuesta)
            return respuesta
        return _tokens_en_respuesta(r)


class _Autenticada(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "mfa"


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class Logout(_Autenticada):
    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO, tokens.SCOPE_ENROLAR_MFA)]
    throttle_scope = "refresh"

    def post(self, request):
        p = request.user
        servicio.cerrar_sesion(p.pk, p.claims.sesion_id, _ip(request))
        respuesta = Response({"detalle": "Sesión cerrada."})
        _quitar_cookie(respuesta)
        return respuesta


class Yo(_Autenticada):
    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO, tokens.SCOPE_ENROLAR_MFA)]
    throttle_scope = "refresh"

    def get(self, request):
        u = request.user.usuario
        roles = list(Membresia.objects.filter(usuario=u).values("institucion_id", "institucion__nombre", "rol"))
        completo = request.user.claims.scope == tokens.SCOPE_COMPLETO
        return Response({
            "id": u.pk, "usuario": u.username, "scope": request.user.claims.scope,
            "rol_plataforma": u.rol_plataforma,
            "membresias": [{"institucion_id": r["institucion_id"], "institucion": r["institucion__nombre"], "rol": r["rol"]} for r in roles],
            # Solo ayuda para el menú: cada petición se vuelve a autorizar. Sin segundo factor activo no hay módulos.
            "modulos": modulos_para(u.rol_plataforma, [r["rol"] for r in roles]) if completo else [],
            "mfa_activo": u.mfa_activo, "mfa_ventana_minutos": settings.SIGET_MFA_RECIENTE_MINUTOS, "inactividad_minutos": settings.SIGET_INACTIVIDAD_MINUTOS, "mfa_obligatorio": servicio.mfa_obligatorio(u, [r["rol"] for r in roles]),
            "mfa_verificado_en": u.mfa_verificado_en, "nivel_aseguramiento": u.nivel_aseguramiento,
        })


class Actividad(_Autenticada):
    """Los últimos eventos de seguridad de la propia cuenta (inicios de sesión, segundo factor, bloqueos): que cada
    persona pueda ver qué se hizo con su cuenta y detectar algo extraño."""

    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO)]
    throttle_scope = "refresh"

    def get(self, request):
        u = request.user.usuario
        filas = EventoSeguridad.objects.filter(actor_id=u.pk).order_by("-id").values("id", "evento", "creado_en", "ip")[:25]
        return Response({"eventos": list(filas)})


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MfaEnrolar(_Autenticada):
    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO, tokens.SCOPE_ENROLAR_MFA)]

    def post(self, request):
        r = servicio.enrolar_mfa(request.user.usuario, _ip(request))
        if not r.ok:
            return Response({"codigo": r.codigo, "detalle": "El segundo factor ya está activo."}, status=status.HTTP_409_CONFLICT)
        # El secreto se muestra UNA sola vez; después solo existe cifrado en la base
        return Response({"secreto": r.detalle["secreto"], "uri": r.detalle["uri"]}, status=status.HTTP_201_CREATED)


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MfaConfirmar(_Autenticada):
    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO, tokens.SCOPE_ENROLAR_MFA)]

    def post(self, request):
        p = request.user
        r = servicio.confirmar_mfa(p.usuario, _campo(request, "codigo"), p.claims.sesion_id, _ip(request))
        if not r.ok:
            return _denegado(r.codigo, "Código inválido o ya usado.", status.HTTP_400_BAD_REQUEST if r.codigo != "mfa_ya_activo" else status.HTTP_409_CONFLICT)
        return _tokens_en_respuesta(r)


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MfaVerificar(_Autenticada):
    """Reautenticación escalonada: renueva la vigencia del segundo factor para las acciones sensibles."""

    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO)]

    def post(self, request):
        r = servicio.verificar_mfa(request.user.usuario, _campo(request, "codigo"), _ip(request))
        if not r.ok:
            return _denegado(r.codigo, "Código inválido o ya usado.", status.HTTP_400_BAD_REQUEST)
        return Response({"detalle": "Segundo factor verificado."})


class TasaDeCambioDeContrasena(UserRateThrottle):
    """Tope propio por persona: cada intento (también el fallido) cuenta, así no sirve para adivinar la contraseña actual."""

    scope = "contrasena"


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class CambiarContrasena(_Autenticada):
    """La propia persona cambia su contraseña. Exige segundo factor reciente (PDP) y la contraseña actual; cierra TODAS las sesiones
    (también esta) y abre una nueva: responde con el acceso nuevo en el cuerpo y el refresco nuevo en la cookie, igual que el login."""

    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO)]
    throttle_classes = [TasaDeCambioDeContrasena]

    def post(self, request):
        p = request.user
        autorizar(request, Accion.CAMBIAR_CONTRASENA, Recurso(tipo="cuenta", solicitante_id=p.usuario.pk))  # siempre la propia: el id no sale de la petición
        actual, nueva = _campo(request, "actual"), _campo(request, "nueva")
        # Topes ANTES de cualquier hash: Argon2 sobre un cuerpo de megabytes sería una forma barata de agotar el servidor
        if nueva is not None and len(nueva) > contrasenas.MAXIMO:
            return Response({"codigo": "datos_invalidos", "errores": [f"debe tener como máximo {contrasenas.MAXIMO} caracteres"]},
                            status=status.HTTP_400_BAD_REQUEST)
        if actual is not None and len(actual) > contrasenas.MAXIMO:
            actual = None  # una actual tan larga no puede ser la correcta: se trata como incorrecta (cuenta como intento) sin hashearla
        r = servicio.cambiar_contrasena(p.usuario.pk, p.claims.sesion_id, actual, nueva, _ip(request))
        if r.ok:
            respuesta = _tokens_en_respuesta(r)
            respuesta.data.update({"detalle": "Contraseña cambiada. Cerramos las demás sesiones de tu cuenta y renovamos esta.",
                                   "sesiones_cerradas": r.detalle["sesiones_cerradas"]})
            return respuesta
        if r.codigo == "datos_invalidos":
            return Response({"codigo": r.codigo, "errores": r.detalle["errores"]}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"codigo": "credenciales_invalidas", "detalle": "La contraseña actual no es correcta o la cuenta está bloqueada temporalmente."},
                        status=status.HTTP_400_BAD_REQUEST)
