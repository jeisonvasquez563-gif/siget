"""Consolas de los operadores de plataforma: identidades, catálogo, seguridad, secretos e infraestructura.

Reglas comunes (las impone el PDP en cada petición, y la base por debajo):
- Cada acción exige el rol de plataforma que le corresponde y un segundo factor reciente.
- Nunca se devuelven datos de trámites ni datos personales: una persona es su identificador, su usuario y su estado.
- Quien propone un alta no la aprueba (control dual); nadie actúa sobre su propia cuenta.
- Todo queda en los eventos de seguridad (inalterables) y en las decisiones del PDP.

Esta capa solo traduce HTTP: autoriza con el PDP, valida la forma de lo recibido y delega en `servicio.py`, que aplica el efecto y deja el rastro.
Los mensajes de error son fijos: nunca se devuelve texto de excepciones ni datos de la cuenta sobre la que se actúa.
"""
from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.autenticacion import servicio as auth
from apps.autenticacion.autenticacion import exige_scope
from apps.autenticacion.tokens import SCOPE_COMPLETO
from apps.autorizacion.pdp import Accion, Recurso
from apps.autorizacion.permisos import autorizar
from apps.identidad.models import Aprobacion, SolicitudDerecho, Usuario
from apps.nucleo.contexto import fijar_contexto
from apps.tramites.serializacion import entero_positivo, paginacion

from . import servicio

# Qué tipo de alta gestiona cada operador (el PDP lo vuelve a comprobar)
# CONTROL: CONTROL DUAL: el tipo de alta sale del rol de quien opera, nunca del cliente: identidades propone coordinadores y catálogo propone
# instituciones. Lo aprueba otra persona (ver `AprobacionResolver`).
ALTA_DE_ROL = {"operador_identidades": "alta_coordinador", "operador_catalogo": "alta_institucion"}

# CONTROL: PRIVACIDAD: texto fijo por código de error; la respuesta de un fallo no lleva datos de la cuenta objetivo ni mensajes internos.
MENSAJES = {
    "no_a_si_mismo": "No puedes hacer esto sobre tu propia cuenta.",
    # CONTROL: SEPARACIÓN DE FUNCIONES: quien emitió el código de contraseña no restablece el segundo factor de esa cuenta, y viceversa (ver `servicio.py`).
    "conflicto_de_funciones": "Ya hiciste la otra mitad del restablecimiento de esta cuenta en las últimas 24 horas: lo debe hacer otra persona.",
    "no_corresponde": "La cuenta no está en un estado en el que se pueda hacer esto.",
    "ya_resuelta": "Esta propuesta o solicitud ya fue resuelta.",
    "sin_segundo_factor": "Esa cuenta no tiene segundo factor activo.",
    "cuenta_suspendida": "La cuenta está suspendida.",
    "ya_revisada": "Esta alerta ya fue revisada o descartada.",
}


def _ip(request):
    """IP del cliente, solo para dejarla en los eventos de seguridad; nunca se usa para decidir un acceso."""
    return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR")


def _campo(request, nombre):
    """Un campo del cuerpo, si el cuerpo es un objeto JSON; cualquier otra forma se trata como vacía."""
    datos = request.data if isinstance(request.data, dict) else {}
    return datos.get(nombre)


def _responder(r, creado=False):
    """Traduce el `Resultado` del servicio a HTTP: 2xx si salió bien, 400 con los errores de validación y 409 con un mensaje fijo para el resto."""
    if r.ok:
        return Response({"codigo": r.codigo, **(r.detalle or {})}, status=status.HTTP_201_CREATED if creado else status.HTTP_200_OK)
    if r.codigo == "datos_invalidos":
        return Response({"codigo": r.codigo, "errores": r.detalle["errores"]}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"codigo": r.codigo, "detalle": MENSAJES.get(r.codigo, "No se pudo completar la operación.")}, status=status.HTTP_409_CONFLICT)


class _Plataforma(APIView):
    """Base de las consolas: acceso completo y tope de tasa; cada vista llama al PDP con la acción que le corresponde."""
    permission_classes = [exige_scope(SCOPE_COMPLETO)]
    throttle_classes = [ScopedRateThrottle]
    # CONTROL: LÍMITES DE TASA: tope general por persona autenticada; son operaciones sensibles y no deben poder automatizarse sin freno.
    throttle_scope = "api"

    def yo(self, request):
        return request.user.usuario


def _persona(pk):
    """La cuenta objetivo, o 404. Se llama DESPUÉS del PDP: quien no puede actuar no averigua qué ids existen."""
    return get_object_or_404(Usuario, pk=pk)


# --------------------------------------------------------------------------- personas (identidades y seguridad)

class Personas(_Plataforma):
    """Lista de cuentas (con búsqueda por usuario) para los operadores de identidades y de seguridad."""
    def get(self, request):
        accion = Accion.BLOQUEAR_CUENTA if self.yo(request).rol_plataforma == "operador_seguridad" else Accion.RESTABLECER_MFA
        # CONTROL: AUTORIZACIÓN (PDP): cada operador pide la acción de su función (seguridad: bloquear; identidades: restablecer el segundo factor) y exige segundo factor reciente.
        autorizar(request, accion, Recurso(tipo="usuario"))
        # CONTROL: VALIDACIÓN DE ENTRADAS: la búsqueda se recorta a 40 caracteres y va al ORM como parámetro, nunca como SQL.
        q = request.query_params.get("q", "")[:40]
        # CONTROL: PRIVACIDAD: solo id, usuario, estado y rol; ni hash de contraseña, ni secreto del segundo factor, ni datos personales (ver `servicio.personas`).
        return Response({"personas": servicio.personas(q)})


class PersonaRestablecerContrasena(_Plataforma):
    """Emite un código de un solo uso para restablecer la contraseña de otra cuenta; la respuesta lo lleva en claro, una única vez."""
    def post(self, request, pk):
        # CONTROL: AUTORIZACIÓN (PDP): solo el operador de identidades, con segundo factor reciente.
        autorizar(request, Accion.RESTABLECER_MFA, Recurso(tipo="usuario"))
        # CONTROL: SEPARACIÓN DE FUNCIONES: `emitir_codigo` rechaza si este mismo operador restableció el segundo factor de esa cuenta en las últimas 24 horas.
        r = servicio.emitir_codigo(self.yo(request), _persona(pk), _ip(request))
        respuesta = _responder(r, creado=True)
        # CONTROL: PRIVACIDAD: la respuesta trae un secreto en claro; ningún navegador ni intermediario debe guardarla.
        respuesta["Cache-Control"] = "no-store"  # lleva el código en claro: que nada lo guarde
        return respuesta


class Invitaciones(_Plataforma):
    """Invitaciones para crear cuenta (registro por invitación). Solo el operador de identidades, con segundo factor reciente."""

    def get(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): solo el operador de identidades, con segundo factor reciente.
        autorizar(request, Accion.EMITIR_INVITACION, Recurso(tipo="usuario"))
        return Response({"modo_registro": settings.SIGET_REGISTRO, "invitaciones": auth.invitaciones()})

    def post(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): emitir una invitación es dar permiso de crear una cuenta, y exige lo mismo que verlas.
        autorizar(request, Accion.EMITIR_INVITACION, Recurso(tipo="usuario"))
        datos = request.data if isinstance(request.data, dict) else {}
        r = auth.emitir_invitacion(self.yo(request), datos.get("nota", ""), _ip(request))
        respuesta = _responder(r, creado=True)
        # CONTROL: PRIVACIDAD: la invitación se devuelve en claro una sola vez; no debe quedar en ninguna caché.
        respuesta["Cache-Control"] = "no-store"  # lleva el código en claro: que nada lo guarde
        return respuesta


class PersonaRestablecerMfa(_Plataforma):
    """Quita el segundo factor de otra cuenta y cierra sus sesiones, para que la persona lo registre de nuevo."""
    def post(self, request, pk):
        # CONTROL: AUTORIZACIÓN (PDP): solo el operador de identidades; la separación frente a la contraseña la aplica `servicio.restablecer_mfa`.
        autorizar(request, Accion.RESTABLECER_MFA, Recurso(tipo="usuario"))
        return _responder(servicio.restablecer_mfa(self.yo(request), _persona(pk), _ip(request)))


class PersonaBloquear(_Plataforma):
    """Bloquea una cuenta con motivo obligatorio y cierra sus sesiones."""
    def post(self, request, pk):
        # CONTROL: AUTORIZACIÓN (PDP): solo el operador de seguridad, con segundo factor reciente.
        autorizar(request, Accion.BLOQUEAR_CUENTA, Recurso(tipo="usuario"))
        return _responder(servicio.cambiar_estado_cuenta(self.yo(request), _persona(pk), True, _campo(request, "motivo"), _ip(request)))


class PersonaDesbloquear(_Plataforma):
    """Desbloquea una cuenta bloqueada por un operador (no reactiva las suspendidas)."""
    def post(self, request, pk):
        # CONTROL: AUTORIZACIÓN (PDP): bloquear y desbloquear son una misma función del operador de seguridad.
        autorizar(request, Accion.BLOQUEAR_CUENTA, Recurso(tipo="usuario"))
        return _responder(servicio.cambiar_estado_cuenta(self.yo(request), _persona(pk), False, "", _ip(request)))


class PersonaRevocarSesiones(_Plataforma):
    """Cierra todas las sesiones de una cuenta, sin bloquearla."""
    def post(self, request, pk):
        # CONTROL: AUTORIZACIÓN (PDP): solo el operador de seguridad; `servicio.revocar_sesiones` impide además que lo haga sobre su propia cuenta.
        autorizar(request, Accion.REVOCAR_SESION, Recurso(tipo="usuario"))
        return _responder(servicio.revocar_sesiones(self.yo(request), _persona(pk), _ip(request)))


class EventosSeguridad(_Plataforma):
    """Eventos de seguridad recientes (con filtro por nombre de evento), solo para quien puede bloquear cuentas."""
    def get(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): el registro de eventos lo ve el operador de seguridad.
        autorizar(request, Accion.BLOQUEAR_CUENTA, Recurso(tipo="usuario"))
        return Response({"eventos": servicio.eventos_recientes(request.query_params.get("evento", "")[:60])})


# --------------------------------------------------------------------------- alertas ante patrones sospechosos (PT-10)

class Alertas(_Plataforma):
    """Las alertas que deja el detector (migración 019). El operador de seguridad las ve y las revisa; el auditor solo las ve.
    Devuelve el identificador y el usuario de la persona involucrada (nunca nombre, cédula ni correo), la IP y contadores."""

    def get(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): el operador de seguridad las ve y las revisa; el auditor solo las ve.
        autorizar(request, Accion.VER_ALERTAS, Recurso(tipo="alerta"))
        # CONTROL: VALIDACIÓN DE ENTRADAS: `limite` y `desplazamiento` acotados.
        pagina = paginacion(request.query_params)
        if pagina is None:
            return Response({"codigo": "paginacion_invalida", "detalle": "limite (1 a 100) y desplazamiento deben ser enteros válidos."}, status=status.HTTP_400_BAD_REQUEST)
        # CONTROL: VALIDACIÓN DE ENTRADAS: el filtro de estado admite solo valores de una lista cerrada; el resto es 400.
        estado = request.query_params.get("estado", "")
        if estado and estado not in servicio.ESTADOS_DE_ALERTA:
            return Response({"codigo": "datos_invalidos", "errores": ["el estado debe ser «abierta», «revisada» o «descartada»"]}, status=status.HTTP_400_BAD_REQUEST)
        limite, desplazamiento = pagina
        yo = self.yo(request)
        # CONTROL: SEGURIDAD POR FILAS (RLS): el auditor lee por su propia conexión (`auditor_role`, solo SELECT); el operador, por la de la aplicación, donde
        # la política de la base solo muestra las alertas a un operador de seguridad activo.
        if yo.rol_plataforma == "auditor":
            bd = "auditoria"  # su propia conexión: solo SELECT
        else:
            bd = "default"
            fijar_contexto(yo.pk)  # la seguridad por filas solo muestra las alertas a un operador de seguridad activo
        cuerpo = servicio.alertas(estado, limite, desplazamiento, bd)
        # CONTROL: PRIVACIDAD: la alerta lleva el identificador y el usuario de la persona (nunca nombre, cédula ni correo), la IP y contadores.
        respuesta = Response({**cuerpo, "limite": limite, "desplazamiento": desplazamiento})
        # CONTROL: PRIVACIDAD: son datos de seguridad de personas concretas; no deben quedar en cachés.
        respuesta["Cache-Control"] = "no-store"
        return respuesta


class AlertaRevisar(_Plataforma):
    """Revisa o descarta una alerta abierta, una sola vez y con nota obligatoria."""
    def post(self, request, pk):
        # CONTROL: AUTORIZACIÓN (PDP): solo el operador de seguridad revisa; el auditor puede ver las alertas pero no cambiarlas.
        autorizar(request, Accion.REVISAR_ALERTA, Recurso(tipo="alerta"))  # primero el PDP: quien no puede, no se entera de si existe
        # CONTROL: VALIDACIÓN DE ENTRADAS: el id debe ser un entero válido; si no, 404.
        if entero_positivo(pk) is None:
            raise NotFound()
        yo = self.yo(request)
        # CONTROL: SEGURIDAD POR FILAS (RLS): la política de la base solo deja leer y revisar alertas a un operador de seguridad activo.
        fijar_contexto(yo.pk)
        r = servicio.revisar_alerta(yo, pk, request.data, _ip(request))
        if r.codigo == "no_existe":
            raise NotFound()
        return _responder(r)


# --------------------------------------------------------------------------- solicitudes sobre datos personales (Ley 81)

class SolicitudesDatos(_Plataforma):
    """Las solicitudes de rectificación, cancelación y oposición de las personas. Solo el operador de identidades, con segundo factor reciente.
    Devuelve identificador y usuario de quien pide y su solicitud: nunca nombre, cédula, correo ni trámites."""

    def get(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): solo el operador de identidades, con segundo factor reciente.
        autorizar(request, Accion.CONSULTAR_SOLICITUDES_DATOS, Recurso(tipo="solicitud_derecho"))
        # CONTROL: VALIDACIÓN DE ENTRADAS: el filtro se recorta y `servicio.solicitudes_de_datos` lo compara con una lista cerrada.
        estado = request.query_params.get("estado", "")[:20]
        ahora = timezone.now()
        lista = servicio.solicitudes_de_datos(estado, ahora)
        if lista is None:
            return Response({"codigo": "datos_invalidos", "errores": ["el estado debe ser «recibida», «atendida» o «rechazada»"]}, status=status.HTTP_400_BAD_REQUEST)
        respuesta = Response({"solicitudes": lista, "resumen": servicio.resumen_solicitudes_de_datos(ahora)})
        # CONTROL: PRIVACIDAD: nunca nombre, cédula, correo ni trámites; solo identificador, usuario y lo que la persona pide.
        respuesta["Cache-Control"] = "no-store"  # lleva el detalle de lo que pide cada persona
        return respuesta


class SolicitudDatosResponder(_Plataforma):
    """Atiende o rechaza una solicitud de datos personales (Ley 81), una sola vez y con respuesta escrita."""
    def post(self, request, pk):
        # CONTROL: AUTORIZACIÓN (PDP): solo el operador de identidades.
        autorizar(request, Accion.RESPONDER_SOLICITUD_DATOS, Recurso(tipo="solicitud_derecho"))  # primero el PDP: quien no puede, no se entera de si existe
        # El PDP ya decidió: aquí solo llega quien puede responder, así que un 404 no sirve para sondear qué solicitudes existen.
        solicitud = get_object_or_404(SolicitudDerecho.objects.select_related("usuario"), pk=pk)
        estado, respuesta = _campo(request, "estado"), _campo(request, "respuesta")
        return _responder(servicio.responder_solicitud_de_datos(self.yo(request), solicitud, estado, respuesta, _ip(request)))


# --------------------------------------------------------------------------- aprobaciones (control dual)

class Aprobaciones(_Plataforma):
    """Propuestas de alta pendientes y nuevas. Cada operador propone solo el tipo de alta de su rol."""
    def _tipo(self, request):
        return ALTA_DE_ROL.get(self.yo(request).rol_plataforma, "alta_institucion")

    def get(self, request):
        tipo = self._tipo(request)
        # CONTROL: AUTORIZACIÓN (PDP): el recurso lleva el tipo de alta del rol; el PDP rechaza que un operador proponga un alta que no es de su función.
        autorizar(request, Accion.PROPONER_ALTA, Recurso(tipo=tipo))
        return Response({"accion": tipo, "aprobaciones": servicio.listar_aprobaciones(tipo)})

    def post(self, request):
        # CONTROL: CONTROL DUAL: aquí solo se PROPONE. El alta no tiene efecto hasta que otra persona la apruebe (`AprobacionResolver`).
        tipo = self._tipo(request)  # el tipo sale del rol, nunca del cliente
        # CONTROL: AUTORIZACIÓN (PDP): la misma comprobación al proponer: la lista y la propuesta exigen lo mismo.
        autorizar(request, Accion.PROPONER_ALTA, Recurso(tipo=tipo))
        datos = request.data if isinstance(request.data, dict) else {}
        return _responder(servicio.proponer(self.yo(request), tipo, datos, _ip(request)), creado=True)


class AprobacionResolver(_Plataforma):
    """Aprueba o rechaza una propuesta de alta. Quien la propuso no puede resolverla."""
    def post(self, request, pk):
        aprobacion = get_object_or_404(Aprobacion.objects.select_related("propuesto_por"), pk=pk)
        # CONTROL: CONTROL DUAL: el recurso lleva `propuesto_por` y el PDP niega la aprobación a quien propuso. Una sola persona no puede crear y activar un alta.
        # CONTROL: AUTORIZACIÓN (PDP): además exige el rol del tipo de alta y segundo factor reciente.
        autorizar(request, Accion.APROBAR_ALTA, Recurso(tipo=aprobacion.accion, propuesto_por=aprobacion.propuesto_por_id))
        # CONTROL: VALIDACIÓN DE ENTRADAS: la decisión debe ser un texto; `servicio.resolver` la compara con «aprobar» o «rechazar».
        decision = _campo(request, "decision")
        return _responder(servicio.resolver(self.yo(request), aprobacion, decision if isinstance(decision, str) else "", _ip(request)))


# --------------------------------------------------------------------------- secretos e infraestructura

class Secretos(_Plataforma):
    """Consola de secretos: estado de rotación de cada uno y registro de una rotación. Nunca maneja valores."""
    def get(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): solo el custodio de secretos, con segundo factor reciente; ver el estado exige lo mismo que registrar.
        autorizar(request, Accion.ROTAR_SECRETOS, Recurso(tipo="secreto"))
        return Response({"secretos": servicio.estado_secretos()})

    def post(self, request):
        # CONTROL: SECRETOS: se registra QUE se rotó, cuándo y quién; el valor del secreto jamás entra por la API.
        autorizar(request, Accion.ROTAR_SECRETOS, Recurso(tipo="secreto"))
        secreto, nota = _campo(request, "secreto"), _campo(request, "nota")
        return _responder(servicio.registrar_rotacion(self.yo(request), secreto if isinstance(secreto, str) else "", nota or "", _ip(request)), creado=True)


class Infraestructura(_Plataforma):
    """Estado de la base y del proceso, solo lectura, para el operador de infraestructura."""
    def get(self, request):
        # CONTROL: AUTORIZACIÓN (PDP): solo el operador de infraestructura. Es de solo lectura: no toca contenedores ni lee datos de trámites.
        autorizar(request, Accion.ADMINISTRAR_INFRAESTRUCTURA, Recurso(tipo="infraestructura"))
        return Response(servicio.salud())
