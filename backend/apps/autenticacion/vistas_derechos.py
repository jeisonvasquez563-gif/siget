"""«Mis datos»: derechos de la persona sobre sus datos personales (PT-15, Ley 81 de 2019) y aviso de privacidad.

- Todo es sobre la propia cuenta: ninguna ruta recibe el identificador de otra persona.
- Cada método consulta al PDP (y deja la decisión registrada): solo quien tiene perfil de persona, sin rol de plataforma, y solo
  sobre el suyo.
- Ver y pedir una solicitud no piden segundo factor reciente; corregir y exportar sí (exportar entrega la cédula completa; al
  ver sale enmascarada).
- Los trámites que se cuentan o exportan son los que la persona ya puede ver por `/tramites/` (seguridad por filas, sin
  instituciones).

Controles que se aplican aquí:
- CONTROL: AUTORIZACIÓN (PDP): cada método llama a `autorizar` o `evaluar` con un recurso construido en el servidor.
- CONTROL: PRIVACIDAD: respuestas sin caché, cédula enmascarada al ver y aviso de privacidad público.
- CONTROL: LÍMITES DE TASA: topes propios para corregir y exportar.
- CONTROL: AUDITORÍA INALTERABLE: la exportación deja un evento."""
from datetime import date

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from apps.autenticacion.autenticacion import exige_scope
from apps.autenticacion.tokens import SCOPE_COMPLETO
from apps.autorizacion.pdp import Accion, Recurso
from apps.autorizacion.permisos import autorizar, evaluar
from apps.identidad.models import Perfil
from apps.nucleo.contexto import fijar_contexto

from . import derechos, perfil as lib_perfil, servicio_derechos as servicio
from .servicio import registrar_evento

# CONTROL: PRIVACIDAD: sin este mensaje genérico, el 409 por correo repetido diría que ese correo ya está registrado.
MENSAJE_EN_USO = "No se pudo guardar el cambio con esos datos."  # el mismo código y estado que el registro: no revela quién está registrado


def _ip(request):
    return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR")


def _datos(request):
    return request.data if isinstance(request.data, dict) else {}


# CONTROL: PRIVACIDAD: aviso de privacidad (Ley 81): se lee antes de registrarse, por eso la ruta es pública.
class AvisoPrivacidad(APIView):
    """El aviso que se lee antes de registrarse. Es público: no lleva datos de nadie."""

    authentication_classes = []
    permission_classes = [AllowAny]
    # CONTROL: LÍMITES DE TASA: ruta pública, con tope por IP (ámbito `anon`).
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "anon"

    def get(self, request):
        return Response(derechos.aviso_vigente())


# CONTROL: LÍMITES DE TASA: tope por persona para corregir datos.
class TasaDeCorreccion(UserRateThrottle):
    """Tope propio para corregir: el 409 por correo repetido sería un oráculo de «este correo ya está registrado» si se pudiera repetir sin límite."""

    scope = "corregir"


class _Propia(APIView):
    # CONTROL: SEGUNDO FACTOR: solo token completo: quien aún debe enrolar el TOTP no accede a datos personales.
    permission_classes = [exige_scope(SCOPE_COMPLETO)]
    # CONTROL: LÍMITES DE TASA: tope general de la API por persona (ámbito `api`); algunas rutas fijan uno más estricto.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "api"

    def _autorizar(self, request, accion):
        """El PDP decide sobre el PROPIO perfil (el recurso nunca sale de la petición) y deja la decisión registrada."""
        # CONTROL: AUTORIZACIÓN (PDP): el recurso se arma con la identidad de la sesión, no con nada de la petición: solo se
        # puede actuar sobre el perfil propio.
        autorizar(request, accion, Recurso(tipo="perfil", solicitante_id=request.user.usuario.pk))

    def _puede_ver_tramites(self, request):
        """El PDP decide (los roles de plataforma no ven trámites) y la base filtra por filas: aquí solo los propios, sin instituciones."""
        usuario = request.user.usuario
        # CONTROL: AUTORIZACIÓN (PDP): se fija el contexto de la base solo con la persona y SIN instituciones: la seguridad por
        # filas deja ver únicamente los trámites propios.
        fijar_contexto(usuario.pk, [])
        # CONTROL: AUTORIZACIÓN (PDP): se usa `evaluar` y no `autorizar` porque aquí una denegación no es un error: simplemente
        # no se cuentan ni exportan trámites.
        return evaluar(usuario, Accion.VER_TRAMITE, Recurso(tipo="tramite", solicitante_id=usuario.pk)).permitido


class MisDatos(_Propia):
    """Acceso (GET) y rectificación (PATCH) de los datos propios."""
    def get_throttles(self):
        throttles = super().get_throttles()
        # CONTROL: LÍMITES DE TASA: solo corregir suma el tope propio `corregir`.
        if self.request.method == "PATCH":
            throttles.append(TasaDeCorreccion())
        return throttles

    def get(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): ver los propios datos; el PDP registra la decisión.
        self._autorizar(request, Accion.VER_MIS_DATOS)
        usuario = request.user.usuario
        ahora = timezone.now()
        fila = Perfil.objects.filter(pk=usuario.pk).first()
        total = servicio.contar_tramites(usuario) if self._puede_ver_tramites(request) else 0
        # CONTROL: PRIVACIDAD: derecho de acceso (Ley 81): perfil con la cédula enmascarada, aviso aceptado y solicitudes.
        respuesta = Response({
            "cuenta": servicio.cuenta_a_dict(usuario),
            "perfil": servicio.perfil_a_dict(fila) if fila is not None else None,
            "campos_editables": servicio.CAMPOS_EDITABLES,
            "tramites": {"total": total},
            "aviso_aceptado": servicio.constancia_del_aviso(fila),
            "aviso_vigente": derechos.aviso_vigente(),
            "solicitudes": servicio.solicitudes_de(usuario, ahora),
            "solicitudes_abiertas_maximo": derechos.MAX_SOLICITUDES_ABIERTAS,
            "plazo_respuesta_dias_habiles": derechos.PLAZO_DIAS_HABILES,
        })
        respuesta["Cache-Control"] = "no-store"  # lleva datos personales: que ningún intermediario los guarde
        return respuesta

    def patch(self, request):
        usuario = request.user.usuario
        # CONTROL: AUTORIZACIÓN (PDP): corregir datos exige segundo factor reciente.
        # El PDP exige segundo factor reciente y que el perfil sea el propio; el recurso nunca sale del cuerpo
        self._autorizar(request, Accion.CORREGIR_MIS_DATOS)
        # CONTROL: VALIDACIÓN DE ENTRADAS: lista blanca de campos y los mismos validadores del registro. Un campo ajeno es un
        # error.
        campos, errores = lib_perfil.validar_correccion(request.data)
        if errores:
            return Response({"codigo": "datos_invalidos", "errores": errores}, status=status.HTTP_400_BAD_REQUEST)
        r = servicio.corregir_datos(usuario, campos, _ip(request))
        if r.codigo == "sin_perfil":
            return Response({"codigo": "sin_perfil", "detalle": "Esta cuenta no tiene datos personales que corregir."}, status=status.HTTP_404_NOT_FOUND)
        # CONTROL: PRIVACIDAD: correo usado por otra cuenta: 409 genérico, que no dice de quién es.
        if not r.ok:
            return Response({"codigo": r.codigo, "detalle": MENSAJE_EN_USO}, status=status.HTTP_409_CONFLICT)
        fila = Perfil.objects.get(pk=usuario.pk)
        respuesta = Response({"codigo": r.codigo, "campos_cambiados": r.detalle["campos"], "perfil": servicio.perfil_a_dict(fila)})
        respuesta["Cache-Control"] = "no-store"
        return respuesta


class MisDatosExportar(_Propia):
    """Portabilidad: un archivo JSON con todo lo propio, con la cédula completa: por eso el PDP exige segundo factor reciente."""

    # CONTROL: LÍMITES DE TASA: la exportación arma un documento grande y con la cédula completa; tiene su propio tope.
    throttle_scope = "exportar"

    def get(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): exportar entrega la cédula completa, por eso exige segundo factor reciente.
        self._autorizar(request, Accion.EXPORTAR_MIS_DATOS)
        usuario = request.user.usuario
        ahora = timezone.now()
        documento = servicio.exportar(usuario, self._puede_ver_tramites(request), ahora)
        # CONTROL: AUDITORÍA INALTERABLE: cada exportación queda registrada (cuántos trámites, nunca el contenido).
        registrar_evento(usuario.pk, "datos_personales_exportados", _ip(request), {"tramites": len(documento["tramites"])})
        respuesta = Response(documento)
        # CONTROL: PRIVACIDAD: portabilidad: se descarga como archivo; `no-store` evita que el navegador o un intermediario
        # guarden la cédula completa.
        respuesta["Content-Disposition"] = f'attachment; filename="siget-mis-datos-{usuario.username}-{date.today().isoformat()}.json"'
        respuesta["Cache-Control"] = "no-store"
        return respuesta


MENSAJES_SOLICITUD = {
    "demasiadas_abiertas": "Ya tienes {abiertas} solicitudes abiertas (el máximo es {maximo}). Espera su respuesta antes de enviar otra.",
}


class MisSolicitudes(_Propia):
    """Solicitudes de rectificación, cancelación y oposición de la propia persona: listarlas (GET) y crear una (POST)."""
    def get(self, request):
        self._autorizar(request, Accion.VER_MIS_DATOS)
        respuesta = Response({"solicitudes": servicio.solicitudes_de(request.user.usuario), "plazo_respuesta_dias_habiles": derechos.PLAZO_DIAS_HABILES,
                              "abiertas_maximo": derechos.MAX_SOLICITUDES_ABIERTAS})
        respuesta["Cache-Control"] = "no-store"
        return respuesta

    def post(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): crear una solicitud; el PDP registra la decisión.
        self._autorizar(request, Accion.CREAR_SOLICITUD_DATOS)
        # CONTROL: VALIDACIÓN DE ENTRADAS: tipo de la lista cerrada y detalle de largo acotado.
        datos, errores = derechos.validar_solicitud(_datos(request))
        if errores:
            return Response({"codigo": "datos_invalidos", "errores": errores}, status=status.HTTP_400_BAD_REQUEST)
        r = servicio.crear_solicitud(request.user.usuario, datos[0], datos[1], _ip(request))
        # Tope de solicitudes abiertas alcanzado.
        if not r.ok:
            return Response({"codigo": r.codigo, "detalle": MENSAJES_SOLICITUD[r.codigo].format(**r.detalle)}, status=status.HTTP_409_CONFLICT)
        return Response(r.detalle["solicitud"], status=status.HTTP_201_CREATED)
