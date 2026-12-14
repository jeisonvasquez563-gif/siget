"""Vistas de autenticación.

Son `non_atomic_requests` a propósito: los contadores de intentos y los eventos de seguridad deben guardarse aunque la respuesta
sea un 401. Cada operación que necesita atomicidad abre la suya. Los mensajes de error son genéricos: nunca revelan si un
usuario existe.

Controles que se aplican aquí:
- CONTROL: LÍMITES DE TASA: cada ruta declara su `throttle_scope` (10 intentos de login por minuto por IP, altas,
  restablecimientos, refresco y cambio de contraseña).
- CONTROL: SESIONES Y TOKENS: refresco en una cookie HttpOnly con cabecera anti-CSRF; el acceso viaja en el cuerpo.
- CONTROL: SEGUNDO FACTOR: rutas de enrolamiento y verificación con los scopes de token que corresponden.
- CONTROL: AUTORIZACIÓN (PDP): el cambio de contraseña consulta al PDP.
- CONTROL: VALIDACIÓN DE ENTRADAS: solo se leen campos de texto esperados y se acotan los largos antes de hashear."""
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

# CONTROL: SESIONES Y TOKENS: cabecera propia que el cliente debe mandar al refrescar; un formulario de otro sitio no puede
# añadirla (ver `Refresh`).
ENCABEZADO_CSRF = "HTTP_X_SIGET_CSRF"
# CONTROL: SESIONES Y TOKENS: la cookie de refresco solo viaja a las rutas de autenticación, no a toda la API.
COOKIE_PATH = "/auth/"
# CONTROL DE INTENTOS FALLIDOS: el mismo mensaje para contraseña incorrecta, código incorrecto y cuenta bloqueada (no le dice a un atacante cuál fue)
MENSAJE_GENERICO = "Credenciales inválidas o cuenta bloqueada temporalmente."


def _ip(request):
    # nginx fija X-Real-IP con la dirección real e ignora la que mande el cliente
    return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR")


def _campo(request, nombre):
    """Lee un campo de texto del cuerpo JSON; devuelve None si falta o no es una cadena."""
    datos = request.data if isinstance(request.data, dict) else {}
    valor = datos.get(nombre)
    # CONTROL: VALIDACIÓN DE ENTRADAS: solo se aceptan cadenas; un número, lista u objeto se trata como ausente y nunca llega al
    # hash ni a la base.
    return valor if isinstance(valor, str) else None


# CONTROL: SESIONES Y TOKENS: la cookie del refresco es HttpOnly (JavaScript no la lee, así un XSS no la roba), Secure (solo por
# HTTPS), SameSite=Strict (no sale en peticiones de otros sitios) y limitada a /auth/.
def _poner_cookie(respuesta, refresh):
    """Entrega el refresco al navegador como cookie; nunca va en el cuerpo de la respuesta."""
    respuesta.set_cookie(settings.SIGET_COOKIE_REFRESH, refresh, max_age=settings.SIGET_REFRESH_TTL_SEGUNDOS,
                         httponly=True, secure=True, samesite="Strict", path=COOKIE_PATH)


def _quitar_cookie(respuesta):
    """Borra la cookie de refresco con los mismos atributos con que se creó, para que el navegador la reconozca."""
    respuesta.delete_cookie(settings.SIGET_COOKIE_REFRESH, path=COOKIE_PATH, samesite="Strict")


def _tokens_en_respuesta(resultado, codigo_http=status.HTTP_200_OK):
    cuerpo = {"access_token": resultado.access, "tipo": "Bearer", "expira_en": resultado.expira_en, "scope": resultado.scope}
    if resultado.scope == tokens.SCOPE_ENROLAR_MFA:
        cuerpo["mfa_enrolamiento_requerido"] = True
    respuesta = Response(cuerpo, status=codigo_http)
    # El acceso va en el cuerpo y el refresco solo en la cookie HttpOnly. Si no hay refresco (p. ej. confirmar el TOTP en la
    # misma sesión), no se toca la cookie.
    if resultado.refresh:
        _poner_cookie(respuesta, resultado.refresh)
    return respuesta


def _denegado(codigo, detalle=MENSAJE_GENERICO, http=status.HTTP_401_UNAUTHORIZED):
    """401 con cuerpo uniforme (`codigo` y `detalle`) y por defecto el mensaje genérico que no distingue la causa."""
    return Response({"codigo": codigo, "detalle": detalle}, status=http)


class InstitucionesPublicas(APIView):
    """Las instituciones que aparecen en la puerta del personal. Es información pública (el catálogo de SIGET), no datos de nadie."""

    authentication_classes = []
    permission_classes = [AllowAny]
    # CONTROL: LÍMITES DE TASA: ruta pública: sin credencial, el tope es por IP (ámbito `anon`).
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
    """Base de las rutas sin sesión: sin autenticación ni permisos, pero siempre con un tope de peticiones por IP."""
    authentication_classes = []
    permission_classes = [AllowAny]
    # CONTROL: LÍMITES DE TASA: toda ruta pública hereda un tope por IP; cada subclase fija su ámbito (`registro`, `login`,
    # `restablecer`, `refresh`).
    throttle_classes = [ScopedRateThrottle]


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class Registro(_Publica):
    """Alta de ciudadanía. Según el modo de registro de la plataforma puede estar abierta, cerrada o exigir una invitación."""
    # CONTROL: LÍMITES DE TASA: frena la creación masiva de cuentas desde una misma IP.
    throttle_scope = "registro"

    def post(self, request):
        datos = request.data if isinstance(request.data, dict) else {}
        # CONTROL: VALIDACIÓN DE ENTRADAS: solo se toman los campos esperados (lista cerrada); lo demás que mande el cliente se
        # ignora. Cada uno se valida después en `perfil.validar`.
        personales = {k: datos.get(k) for k in ("nombre", "apellidos", "cedula", "fecha_nacimiento", "provincia", "ciudad", "correo")}
        # CONTROL: PRIVACIDAD: `acepta_aviso` viaja al servicio, que exige el booleano `true` y guarda versión y hora del aviso
        # leído (Ley 81).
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
        # CONTROL: PRIVACIDAD: usuario, cédula o correo ya registrados responden con este mismo 409 genérico: no se revela quién
        # ya tiene cuenta.
        return Response({"codigo": r.codigo, "detalle": "No se pudo crear la cuenta con esos datos."}, status=status.HTTP_409_CONFLICT)


class RestablecerContrasena(_Publica):
    """Fija una contraseña nueva con un código de un solo uso que emitió el operador de identidades."""

    # CONTROL: LÍMITES DE TASA: acota los intentos de adivinar un código de restablecimiento.
    throttle_scope = "restablecer"

    def post(self, request):
        r = servicio.restablecer_contrasena(_campo(request, "username"), _campo(request, "codigo"), _campo(request, "password"), _ip(request))
        if r.ok:
            return Response({"detalle": "Contraseña restablecida. Inicia sesión con tu nueva contraseña y tu segundo factor."})
        if r.codigo == "datos_invalidos":
            return Response({"codigo": r.codigo, "errores": r.detalle["errores"]}, status=status.HTTP_400_BAD_REQUEST)
        # CONTROL: AUTENTICACIÓN: código inexistente, ajeno, usado o vencido responden lo mismo: quien adivina no sabe qué
        # falló.
        return Response({"codigo": "codigo_invalido", "detalle": "El código no es válido, ya se usó o venció."}, status=status.HTTP_400_BAD_REQUEST)


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class Login(_Publica):
    """Inicio de sesión: usuario y contraseña, y el código TOTP si la cuenta lo tiene. Devuelve el access token en el cuerpo y
    el refresco en una cookie HttpOnly."""
    throttle_scope = "login"  # CONTROL DE INTENTOS FALLIDOS: como mucho 10 intentos de login por minuto por IP (config/settings.py)

    def post(self, request):
        datos = request.data if isinstance(request.data, dict) else {}
        # CONTROL: VALIDACIÓN DE ENTRADAS: `canal` es opcional y de lista cerrada; si trae algo desconocido se trata como
        # cualquier otro fallo de credenciales.
        canal = datos.get("canal")
        if canal is not None and canal not in canales.CANALES:
            return _denegado("credenciales_invalidas")  # una puerta que no existe: se trata como cualquier fallo
        r = servicio.iniciar_sesion(_campo(request, "username"), _campo(request, "password"), _campo(request, "codigo"), _ip(request),
                                    canal=canal, institucion_id=datos.get("institucion_id"))
        if r.ok:
            return _tokens_en_respuesta(r)
        # CONTROL: SEGUNDO FACTOR: esta respuesta solo existe tras una contraseña correcta; pide el código y no cuenta como
        # intento fallido.
        if r.codigo == "mfa_requerido":
            return _denegado("mfa_requerido", "Falta el código del segundo factor.")
        # Aquí sí se da un mensaje distinto: la persona ya probó contraseña y segundo factor, así que se la orienta hacia la
        # puerta que le corresponde (canales.py).
        if r.codigo == "canal_incorrecto":
            return Response({"codigo": "canal_incorrecto", "detalle": "Tu cuenta no corresponde a este acceso.", **r.detalle}, status=status.HTTP_401_UNAUTHORIZED)
        # CONTROL: AUTENTICACIÓN: usuario inexistente, contraseña incorrecta, código malo, cuenta bloqueada o suspendida: un
        # único 401 genérico, que no delata cuál fue.
        return _denegado("credenciales_invalidas")


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class Refresh(_Publica):
    """Rota el refresco (un solo uso) y devuelve un access token nuevo. Lee el refresco únicamente de la cookie HttpOnly."""
    # CONTROL: LÍMITES DE TASA: ámbito `refresh`; también lo usan logout, yo y actividad.
    throttle_scope = "refresh"

    def post(self, request):
        # CONTROL: SESIONES Y TOKENS: protección CSRF del refresco.
        # La cookie de refresco viaja sola: se exige una cabecera propia (no simple) además de SameSite=Strict
        if request.META.get(ENCABEZADO_CSRF) != "1":
            return Response({"codigo": "csrf", "detalle": "Falta la cabecera de verificación."}, status=status.HTTP_403_FORBIDDEN)
        # El refresco se toma solo de la cookie: nunca del cuerpo ni de la URL, donde quedaría en registros e historiales.
        r = servicio.refrescar(request.COOKIES.get(settings.SIGET_COOKIE_REFRESH), _ip(request))
        if not r.ok:
            # Ante cualquier fallo se borra la cookie: un token muerto (reusado, revocado o vencido) no se sigue enviando. El
            # motivo exacto no se informa.
            respuesta = _denegado("sesion_invalida", "La sesión no es válida. Inicia sesión de nuevo.")
            _quitar_cookie(respuesta)
            return respuesta
        return _tokens_en_respuesta(r)


class _Autenticada(APIView):
    """Base de las rutas con sesión: el tope de peticiones es por persona y el ámbito por defecto es `mfa`."""
    # CONTROL: LÍMITES DE TASA: con sesión abierta el tope se cuenta por persona. El ámbito `mfa` limita los intentos de código
    # TOTP.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "mfa"


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class Logout(_Autenticada):
    """Cierra la sesión actual y borra la cookie de refresco."""
    # También con el token restringido: quien aún no activó el TOTP puede cerrar su sesión.
    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO, tokens.SCOPE_ENROLAR_MFA)]
    throttle_scope = "refresh"

    def post(self, request):
        p = request.user
        # CONTROL: SESIONES Y TOKENS: la sesión se revoca en el servidor, por lo que el access token que aún no venció deja de
        # servir en la próxima petición.
        servicio.cerrar_sesion(p.pk, p.claims.sesion_id, _ip(request))
        respuesta = Response({"detalle": "Sesión cerrada."})
        _quitar_cookie(respuesta)
        return respuesta


class Yo(_Autenticada):
    """Datos de la propia sesión para que la interfaz arme su menú. Los módulos son solo orientación: cada petición se vuelve a
    autorizar en el PDP."""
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
        # CONTROL: PRIVACIDAD: se filtra por la cuenta de la sesión (la ruta no recibe ningún usuario), solo salen evento, fecha
        # e IP, sin el `detalle`, y como mucho 25 filas.
        filas = EventoSeguridad.objects.filter(actor_id=u.pk).order_by("-id").values("id", "evento", "creado_en", "ip")[:25]
        return Response({"eventos": list(filas)})


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MfaEnrolar(_Autenticada):
    """Inicia el enrolamiento del TOTP: genera el secreto y lo devuelve una sola vez con la URI del código QR. Responde 409 si
    el segundo factor ya está activo."""
    # CONTROL: SEGUNDO FACTOR: una de las pocas rutas que acepta el token restringido `enrolar_mfa`; sirve para activar el TOTP
    # y para nada más.
    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO, tokens.SCOPE_ENROLAR_MFA)]

    def post(self, request):
        r = servicio.enrolar_mfa(request.user.usuario, _ip(request))
        if not r.ok:
            return Response({"codigo": r.codigo, "detalle": "El segundo factor ya está activo."}, status=status.HTTP_409_CONFLICT)
        # CONTROL: SEGUNDO FACTOR: el secreto sale en claro solo aquí.
        # El secreto se muestra UNA sola vez; después solo existe cifrado en la base
        return Response({"secreto": r.detalle["secreto"], "uri": r.detalle["uri"]}, status=status.HTTP_201_CREATED)


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MfaConfirmar(_Autenticada):
    """Activa el TOTP con el primer código válido y cambia el token restringido por uno completo de la misma sesión."""
    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO, tokens.SCOPE_ENROLAR_MFA)]

    def post(self, request):
        p = request.user
        # CONTROL: SEGUNDO FACTOR: el primer código demuestra que el autenticador quedó bien configurado.
        r = servicio.confirmar_mfa(p.usuario, _campo(request, "codigo"), p.claims.sesion_id, _ip(request))
        if not r.ok:
            return _denegado(r.codigo, "Código inválido o ya usado.", status.HTTP_400_BAD_REQUEST if r.codigo != "mfa_ya_activo" else status.HTTP_409_CONFLICT)
        return _tokens_en_respuesta(r)


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MfaVerificar(_Autenticada):
    """Reautenticación escalonada: renueva la vigencia del segundo factor para las acciones sensibles."""

    permission_classes = [exige_scope(tokens.SCOPE_COMPLETO)]

    def post(self, request):
        # CONTROL: SEGUNDO FACTOR: renueva `mfa_verificado_en`, que el PDP exige reciente para las acciones sensibles. Solo con
        # token completo: no tiene sentido sin el TOTP ya activo.
        r = servicio.verificar_mfa(request.user.usuario, _campo(request, "codigo"), _ip(request))
        if not r.ok:
            return _denegado(r.codigo, "Código inválido o ya usado.", status.HTTP_400_BAD_REQUEST)
        return Response({"detalle": "Segundo factor verificado."})


# CONTROL: LÍMITES DE TASA: tope por persona, aparte del de IP, para el cambio de contraseña.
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
        # CONTROL: AUTORIZACIÓN (PDP): el PDP decide y registra la decisión; para esta acción exige segundo factor reciente.
        autorizar(request, Accion.CAMBIAR_CONTRASENA, Recurso(tipo="cuenta", solicitante_id=p.usuario.pk))  # siempre la propia: el id no sale de la petición
        actual, nueva = _campo(request, "actual"), _campo(request, "nueva")
        # CONTROL: VALIDACIÓN DE ENTRADAS: largo máximo de ambas contraseñas.
        # Topes ANTES de cualquier hash: Argon2 sobre un cuerpo de megabytes sería una forma barata de agotar el servidor
        if nueva is not None and len(nueva) > contrasenas.MAXIMO:
            return Response({"codigo": "datos_invalidos", "errores": [f"debe tener como máximo {contrasenas.MAXIMO} caracteres"]},
                            status=status.HTTP_400_BAD_REQUEST)
        if actual is not None and len(actual) > contrasenas.MAXIMO:
            actual = None  # una actual tan larga no puede ser la correcta: se trata como incorrecta (cuenta como intento) sin hashearla
        r = servicio.cambiar_contrasena(p.usuario.pk, p.claims.sesion_id, actual, nueva, _ip(request))
        if r.ok:
            # CONTROL: SESIONES Y TOKENS: las sesiones anteriores ya quedaron revocadas; se entrega la sesión nueva (acceso en
            # el cuerpo, refresco en la cookie).
            respuesta = _tokens_en_respuesta(r)
            respuesta.data.update({"detalle": "Contraseña cambiada. Cerramos las demás sesiones de tu cuenta y renovamos esta.",
                                   "sesiones_cerradas": r.detalle["sesiones_cerradas"]})
            return respuesta
        if r.codigo == "datos_invalidos":
            return Response({"codigo": r.codigo, "errores": r.detalle["errores"]}, status=status.HTTP_400_BAD_REQUEST)
        # CONTROL: AUTENTICACIÓN: un único mensaje para contraseña actual incorrecta y cuenta bloqueada, que no revela el estado
        # del bloqueo.
        return Response({"codigo": "credenciales_invalidas", "detalle": "La contraseña actual no es correcta o la cuenta está bloqueada temporalmente."},
                        status=status.HTTP_400_BAD_REQUEST)
