"""API de trámites.

Cómo se protege cada petición (Zero Trust, "nunca confiar, siempre verificar"):
1. Autenticación: token válido, sesión vigente, cuenta activa, scope completo.
2. Contexto RLS: se fija quién es y a qué instituciones pertenece, solo para esta transacción; la base filtra
   las filas aunque el resto fallara.
3. PDP: se consulta con los atributos del sujeto, del recurso y del entorno, y la decisión (también las
   negadas) queda registrada.
4. La base valida otra vez: transiciones de estado y auditoría en la misma transacción.

Lo que la persona no puede ver, para ella no existe (404): no se distingue "no existe" de "no es tuyo".

Además: tope de peticiones por persona (uno general y otros propios para crear trámites y subir documentos), validación de cada entrada
antes de tocar la base, documentos validados por su contenido y cifrados antes de llegar al disco, y evento de auditoría en cada operación
que cambia algo.
"""
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from apps.auditoria.models import EventoAuditoria
from apps.autenticacion.autenticacion import exige_scope
from apps.autenticacion.tokens import SCOPE_COMPLETO
from apps.autorizacion.pdp import Accion, Recurso
from apps.autorizacion.permisos import _membresias, autorizar
from apps.catalogo.models import TipoTramite, feriados_entre
from apps.identidad.models import Membresia
from apps.nucleo.contexto import fijar_contexto
from apps.autenticacion.servicio import registrar_evento
from apps.tramites import almacen, documentos, formulario
from apps.tramites.models import Documento, Tramite

from .serializacion import (ESTADOS_FINALES, ESTADOS_VALIDOS, calcular_fecha_limite, constancia_a_dict, entero_positivo, evento_a_dict, pagina_de,
                            paginacion, texto, tramite_a_dict)


ROLES_QUE_ATIENDEN = {"funcionario", "supervisor"}
# CONTROL: VALIDACIÓN DE ENTRADAS: largo del texto libre de las decisiones (motivo y respuesta): ni una palabra suelta ni un documento entero.
MOTIVO_MINIMO, MOTIVO_MAXIMO = 10, 2000
DESTINOS_CON_MOTIVO = {"Rechazado", "En Subsanacion"}  # además de cerrar una subsanación (En Subsanacion -> En Tramitacion)


def _datos(request):
    """El cuerpo solo cuenta si es un objeto JSON; una lista, un texto o un nulo se tratan como vacío y fallan la validación de cada campo."""
    return request.data if isinstance(request.data, dict) else {}


def _recurso(tramite, destino=None):
    """Atributos del trámite que el PDP necesita para decidir. Salen de la fila leída bajo RLS, nunca del cuerpo de la petición."""
    return Recurso(tipo="tramite", institucion_id=tramite.institucion_id, solicitante_id=tramite.solicitante_id,
                   funcionario_asignado_id=tramite.funcionario_asignado_id, estado=tramite.estado, estado_destino=destino)


def _error(codigo, detalle, http, errores=None):
    """Cuerpo de error uniforme `{codigo, detalle[, errores]}`: mensajes propios, sin trazas ni texto interno de la base."""
    cuerpo = {"codigo": codigo, "detalle": detalle}
    if errores:
        cuerpo["errores"] = errores  # por campo: {id_del_campo: mensaje}
    return Response(cuerpo, status=http)


def _fijar_motivo(motivo):
    """El motivo viaja a la base como `siget.motivo`, local a la transacción: el trigger lo valida y lo guarda en el historial.
    Debe llamarse dentro de `transaction.atomic()`, justo antes del UPDATE de estado (la base lo limpia al terminar la sentencia)."""
    with connection.cursor() as cursor:
        # CONTROL: VALIDACIÓN DE ENTRADAS: el motivo viaja como PARÁMETRO (no concatenado), así que no hay inyección SQL. El `true` lo hace local a la
        # transacción: no puede filtrarse a otra petición que reutilice la conexión.
        cursor.execute("SELECT set_config('siget.motivo', %s, true)", [motivo or ""])


def _validar_contenido(request, tipo_id, definicion, datos):
    """Valida `datos` contra la definición del formulario del tipo `tipo_id`. Devuelve `(contenido, None)` o `(None, respuesta_de_error)`.
    Un formulario mal definido es un fallo del catálogo, no de quien envía: 503 y un evento de seguridad (sin datos personales)."""
    try:
        # CONTROL: VALIDACIÓN DE ENTRADAS: el contenido se valida contra la definición del formulario (campos conocidos, tipos, rangos, largos); lo no previsto se rechaza.
        contenido, errores = formulario.validar_datos(definicion, datos)
    except formulario.FormularioMalDefinido:
        # CONTROL: AUDITORÍA INALTERABLE: el fallo del catálogo queda en los eventos de seguridad, sin datos personales ni el contenido recibido.
        registrar_evento(request.user.usuario.pk, "formulario_no_disponible", None, {"tipo_tramite": tipo_id})
        return None, _error("formulario_no_disponible", "El formulario de este trámite no está disponible por ahora. Inténtalo más tarde.",
                            status.HTTP_503_SERVICE_UNAVAILABLE)
    if errores:
        return None, _error("datos_invalidos", "Los datos del trámite no cumplen con su formulario.", status.HTTP_400_BAD_REQUEST, errores)
    return contenido, None


class _Base(APIView):
    """Base de las vistas de trámites: exige acceso completo, aplica el tope de tasa y fija el contexto RLS antes de cualquier consulta."""
    permission_classes = [exige_scope(SCOPE_COMPLETO)]
    # CONTROL: LÍMITES DE TASA: tope general por persona autenticada (`api`, 120 por minuto en config/settings.py); crear y subir tienen además el suyo.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "api"

    def check_permissions(self, request):
        super().check_permissions(request)
        usuario = request.user.usuario
        # Solo cuentan las instituciones donde atiende trámites: coordinar personas no da acceso a los datos de los trámites
        self.instituciones = sorted({m.institucion_id for m in _membresias(usuario) if m.rol in ROLES_QUE_ATIENDEN})
        # CONTROL: SEGURIDAD POR FILAS (RLS): se fija quién es y qué instituciones atiende, solo para esta transacción. Desde aquí la base filtra
        # cada consulta por sí misma; si el código de una vista olvidara un filtro, igual no vería filas ajenas.
        fijar_contexto(usuario.pk, self.instituciones)

    def _es_personal(self, tramite):
        return tramite.institucion_id in self.instituciones

    def _tramite_visible(self, pk):
        # CONTROL: VALIDACIÓN DE ENTRADAS: el id debe ser un entero positivo que quepa en un bigint; cualquier otra cosa es 404 sin tocar la base.
        if entero_positivo(pk) is None:
            raise NotFound()
        # CONTROL: SEGURIDAD POR FILAS (RLS): la consulta no lleva filtro de dueño, lo pone la base. Un trámite ajeno da el mismo 404 que uno que no
        # existe: no se confirma la existencia de un id (evita enumerar trámites y el acceso directo a objetos ajenos, IDOR).
        tramite = Tramite.objects.select_related("tipo_tramite", "institucion").filter(pk=pk).first()
        if tramite is None:  # RLS ya filtró lo ajeno: para quien pregunta, no existe
            raise NotFound()
        return tramite

    def _respuesta(self, pk, http=status.HTTP_200_OK):
        tramite = self._tramite_visible(pk)
        return Response(tramite_a_dict(tramite, self._es_personal(tramite), timezone.now(), detalle=True), status=http)


class TasaDeCreacion(UserRateThrottle):
    """Tope propio para crear trámites (solo el POST): cada uno es una fila más en la base y en la auditoría."""

    # CONTROL: LÍMITES DE TASA: por persona autenticada, no por IP; la cuota está en `DEFAULT_THROTTLE_RATES` (20 por hora).
    scope = "crear_tramite"


class TasaDeSubida(UserRateThrottle):
    """Tope propio para subir documentos (solo el POST): cada uno ocupa disco cifrado, hasta el tamaño máximo permitido."""

    # CONTROL: LÍMITES DE TASA: por persona autenticada, no por IP; la cuota está en `DEFAULT_THROTTLE_RATES` (30 por hora).
    scope = "subir_documentos"


class TramitesColeccion(_Base):
    """Lista (paginada) y crea trámites. Crear tiene un tope de tasa adicional."""
    def get_throttles(self):
        throttles = super().get_throttles()
        # Solo el POST suma el tope propio: leer la lista no se cuenta como crear.
        if self.request.method == "POST":
            throttles.append(TasaDeCreacion())
        return throttles

    def get(self, request):
        usuario = request.user.usuario
        # CONTROL: AUTORIZACIÓN (PDP): listar no apunta a un trámite concreto, así que el PDP decide si esta persona puede ver trámites (los roles
        # de plataforma no) y deja registrada la decisión, también si la niega.
        # CONTROL: SEGURIDAD POR FILAS (RLS): la lista no lleva filtro de dueño; la base devuelve solo las filas que le corresponden.
        autorizar(request, Accion.VER_TRAMITE, Recurso(tipo="tramite", solicitante_id=usuario.pk))
        # CONTROL: VALIDACIÓN DE ENTRADAS: `limite` (1 a 100) y `desplazamiento` acotados: nadie pide la tabla entera de un golpe.
        pagina = paginacion(request.query_params)
        if pagina is None:
            return _error("paginacion_invalida", "limite (1 a 100) y desplazamiento deben ser enteros válidos.", status.HTTP_400_BAD_REQUEST)
        limite, desplazamiento = pagina
        # CONTROL: VALIDACIÓN DE ENTRADAS: el filtro admite un único valor (`1`); nada de lo recibido se interpola en la consulta.
        escalados = request.query_params.get("escalados")
        if escalados not in (None, "1"):
            return _error("filtro_invalido", "`escalados` solo admite el valor 1.", status.HTTP_400_BAD_REQUEST)
        ahora = timezone.now()
        consulta = Tramite.objects.select_related("tipo_tramite", "institucion").order_by("-creado_en", "-id")
        if escalados:
            consulta = consulta.filter(escalado_en__isnull=False)
        filas = list(consulta[desplazamiento:desplazamiento + limite])
        # CONTROL: PRIVACIDAD: el listado no lleva `datos` ni `formulario` (solo el detalle): viaja menos información personal por cada consulta.
        # `total`: cuántos trámites ve la persona con este filtro (la base ya filtra por filas), para paginar sin adivinar
        return Response(pagina_de([tramite_a_dict(t, self._es_personal(t), ahora) for t in filas], consulta.count(), limite, desplazamiento))

    def post(self, request):
        usuario = request.user.usuario
        # CONTROL: VALIDACIÓN DE ENTRADAS: el id del tipo debe ser un entero válido; el cuerpo es hostil hasta que se demuestre lo contrario.
        tipo_id = entero_positivo(_datos(request).get("tipo_tramite"))
        if tipo_id is None:
            return _error("datos_invalidos", "Indica `tipo_tramite` con el id de un trámite del catálogo.", status.HTTP_400_BAD_REQUEST)
        tipo = TipoTramite.objects.select_related("institucion").filter(pk=tipo_id).first()
        if tipo is None:
            return _error("tipo_tramite_inexistente", "Ese trámite no existe en el catálogo.", status.HTTP_404_NOT_FOUND)
        # CONTROL: AUTORIZACIÓN (PDP): el solicitante siempre es quien actúa (sale del token): cualquier otro campo del cuerpo se ignora, así nadie crea
        # trámites a nombre de otra persona. El PDP evalúa también la audiencia del tipo (ciudadanía, institución o ambas).
        autorizar(request, Accion.CREAR_TRAMITE, Recurso(tipo="tramite", institucion_id=tipo.institucion_id, solicitante_id=usuario.pk,
                                                                     audiencia=tipo.audiencia))
        if not tipo.activo:  # la coordinación lo desactivó: no admite trámites nuevos (los que ya existen siguen su curso; la base también lo impide)
            return _error("tipo_tramite_inactivo", "Ese trámite ya no se ofrece. Elige otro del catálogo.", status.HTTP_400_BAD_REQUEST)
        # Se valida con el formulario vigente del tipo: es el mismo que copiará la base al crear el trámite (migración 020)
        contenido, fallo = _validar_contenido(request, tipo.pk, tipo.formulario, _datos(request).get("datos", {}))
        if fallo:
            return fallo
        ahora = timezone.now()
        # Holgura amplia: un plazo de N días hábiles nunca ocupa más de N*3 + 30 días calendario
        feriados = feriados_entre(ahora.date(), ahora.date() + timedelta(days=tipo.sla_dias * 3 + 30))
        try:
            with transaction.atomic():  # punto de guardado: si la base rechaza el contenido, la petición sigue viva para responder 400
                # `formulario`: la base pone su propia copia del formulario del tipo y descarta lo que se le mande; aquí solo se manda el mismo
                tramite = Tramite.objects.create(tipo_tramite=tipo, institucion=tipo.institucion, solicitante=usuario, datos=contenido,
                                                 formulario=tipo.formulario, fecha_limite=calcular_fecha_limite(ahora, tipo.sla_dias, feriados))
        # La base es la segunda barrera del tamaño del contenido (CHECK `tramite_datos`): si salta, es un 400 de validación y no un error del servidor.
        except IntegrityError as error:
            if "tramite_datos" not in str(error):  # solo el CHECK del contenido (tamaño u objeto); cualquier otro fallo sí es un error del servidor
                raise
            return _error("datos_invalidos", "Los datos del trámite no cumplen con su formulario.", status.HTTP_400_BAD_REQUEST,
                          {formulario.CLAVE_GENERAL: "El contenido es demasiado grande."})
        # CONTROL: AUDITORÍA INALTERABLE: la creación queda en el libro de actuaciones (solo inserción: la aplicación no puede modificarlo ni borrarlo).
        # El actor sale del token, no del cuerpo; la petición es una sola transacción (ATOMIC_REQUESTS), así que trámite y evento van juntos o ninguno.
        EventoAuditoria.objects.create(tramite=tramite, institucion_id=tipo.institucion_id, actor_id=usuario.pk, accion="creacion",
                                       estado_nuevo=tramite.estado, atributos={"tipo_tramite": tipo.pk, "sla_dias": tipo.sla_dias,
                                                                                         "plazo": "dias_habiles"})
        return self._respuesta(tramite.pk, status.HTTP_201_CREATED)


class TramiteDetalle(_Base):
    """Detalle de un trámite: la persona solicitante o el personal de su institución; el resto recibe 404."""
    def get(self, request, pk):
        tramite = self._tramite_visible(pk)
        # CONTROL: AUTORIZACIÓN (PDP): aunque la fila sea visible bajo RLS, el PDP decide con los atributos de la persona, del recurso y del entorno.
        autorizar(request, Accion.VER_TRAMITE, _recurso(tramite))
        return Response(tramite_a_dict(tramite, self._es_personal(tramite), timezone.now(), detalle=True))


class TramiteEstado(_Base):
    """Cambio de estado por el personal (tramitar, aprobar, rechazar, pedir o cerrar una subsanación). La base valida la transición y la audita."""
    def post(self, request, pk):
        tramite = self._tramite_visible(pk)
        # CONTROL: VALIDACIÓN DE ENTRADAS: el estado pedido debe ser un texto de la lista cerrada de estados; lo demás es 400 antes de consultar al PDP.
        destino = texto(_datos(request).get("estado"))
        if destino not in ESTADOS_VALIDOS:
            return _error("datos_invalidos", "`estado` debe ser uno de: " + ", ".join(sorted(ESTADOS_VALIDOS)) + ".", status.HTTP_400_BAD_REQUEST)
        # CONTROL: AUTORIZACIÓN (PDP): decide con el destino pedido (quién puede llevar el trámite a qué estado) y va ANTES de validar el motivo,
        # para que un 403 no revele qué reglas de motivo existen.
        # CONTROL: SEPARACIÓN DE FUNCIONES: el PDP también niega gestionar como funcionario un trámite propio (conflicto de interés).
        autorizar(request, Accion.CAMBIAR_ESTADO, _recurso(tramite, destino))  # primero el PDP: quien no puede decidir no aprende nada del motivo
        # El motivo es obligatorio al rechazar, al pedir subsanación y al cerrarla; en las demás transiciones es opcional
        # CONTROL: VALIDACIÓN DE ENTRADAS: rechazar, pedir y cerrar una subsanación exigen motivo: la decisión debe poder explicarse a la persona y quedar en el historial.
        exige_motivo = destino in DESTINOS_CON_MOTIVO or tramite.estado == "En Subsanacion"
        crudo = _datos(request).get("motivo")
        motivo = None
        if crudo is not None and not (isinstance(crudo, str) and not crudo.strip() and not exige_motivo):
            motivo, error = formulario.validar_texto_libre(crudo, MOTIVO_MINIMO, MOTIVO_MAXIMO)
            if error:
                return _error("datos_invalidos", f"`motivo`: {error}", status.HTTP_400_BAD_REQUEST, {"motivo": error})
        if exige_motivo and motivo is None:
            return _error("motivo_obligatorio", f"Indica el `motivo` ({MOTIVO_MINIMO} a {MOTIVO_MAXIMO} caracteres) de esta decisión.",
                          status.HTTP_400_BAD_REQUEST, {"motivo": "Este campo es obligatorio."})
        try:
            with transaction.atomic():
                _fijar_motivo(motivo)
                # `estado=` en el filtro: si alguien lo cambió entre tanto, no se pisa su cambio (concurrencia optimista).
                # La base valida la transición y el motivo, y escribe la auditoría en esta misma transacción.
                # CONTROL: AUDITORÍA INALTERABLE: el disparador del estado deja el evento junto al cambio; no hay camino para cambiar el estado sin rastro.
                # No se bloquea la fila (sin `select_for_update`): la concurrencia es optimista y quien llega segundo recibe 409.
                filas = Tramite.objects.filter(pk=tramite.pk, estado=tramite.estado).update(estado=destino)
        # La base rechazó el cambio (transición no permitida, motivo ausente o política RLS): 409 con texto propio, sin repetir el mensaje interno de la base.
        except DatabaseError:
            return _error("transicion_rechazada", "La base de datos rechazó la transición.", status.HTTP_409_CONFLICT)
        if filas != 1:
            return _error("conflicto", "El trámite cambió mientras se procesaba. Consúltalo de nuevo.", status.HTTP_409_CONFLICT)
        return self._respuesta(tramite.pk)


class TramiteSubsanacion(_Base):
    """La persona que pidió el trámite responde una subsanación: el trámite vuelve a «En Tramitacion» con su respuesta como motivo y,
    si la manda, con el contenido corregido. Todo en una transacción; la base la acota (RLS y triggers de la migración 017)."""

    def post(self, request, pk):
        tramite = self._tramite_visible(pk)
        cuerpo = _datos(request)
        # CONTROL: AUTORIZACIÓN (PDP): decide quién puede responder la subsanación (la persona solicitante) con el destino fijo «En Tramitacion».
        autorizar(request, Accion.RESPONDER_SUBSANACION, _recurso(tramite, "En Tramitacion"))
        if tramite.estado != "En Subsanacion":
            return _error("no_en_subsanacion", "El trámite no está en subsanación.", status.HTTP_409_CONFLICT)
        # CONTROL: VALIDACIÓN DE ENTRADAS: la respuesta es texto libre de la persona: sin caracteres de control ni invisibles, con largo mínimo y máximo.
        respuesta, error = formulario.validar_texto_libre(cuerpo.get("respuesta"), MOTIVO_MINIMO, MOTIVO_MAXIMO)
        if error:
            return _error("datos_invalidos", f"`respuesta`: {error}", status.HTTP_400_BAD_REQUEST, {"respuesta": error})
        cambios = {"estado": "En Tramitacion"}
        # CONTROL: VALIDACIÓN DE ENTRADAS: los datos corregidos se validan COMPLETOS con la copia inmutable del formulario del trámite, no con la vigente del tipo.
        if "datos" in cuerpo:  # si viene, reemplaza al contenido anterior y se valida completo contra la copia del formulario del TRÁMITE (no la vigente del tipo)
            contenido, fallo = _validar_contenido(request, tramite.tipo_tramite_id, tramite.formulario, cuerpo["datos"])
            if fallo:
                return fallo
            cambios["datos"] = contenido
        try:
            with transaction.atomic():
                # CONTROL: AUDITORÍA INALTERABLE: la respuesta viaja como motivo y la base la guarda en el historial junto con el cambio de estado.
                # CONTROL: SEGURIDAD POR FILAS (RLS): la política de la migración 017 solo deja actualizar a la persona solicitante y solo desde esta transición.
                _fijar_motivo(respuesta)
                filas = Tramite.objects.filter(pk=tramite.pk, estado="En Subsanacion").update(**cambios)  # concurrencia optimista
        except DatabaseError:
            return _error("transicion_rechazada", "La base de datos rechazó la respuesta.", status.HTTP_409_CONFLICT)
        if filas != 1:
            return _error("conflicto", "El trámite cambió mientras se procesaba. Consúltalo de nuevo.", status.HTTP_409_CONFLICT)
        return self._respuesta(tramite.pk)


class TramiteDesistir(_Base):
    """La persona que pidió el trámite desiste de él (migración 021): pasa a «Desistido», un estado final, con un motivo obligatorio.
    Solo ella (el PDP exige además segundo factor reciente: no se deshace) y mientras el trámite no esté resuelto (409). Todo en una
    transacción; la base la acota otra vez (política RLS, disparadores y transiciones). Lo ajeno no existe para quien pregunta (404)."""

    def post(self, request, pk):
        tramite = self._tramite_visible(pk)
        # CONTROL: AUTORIZACIÓN (PDP): solo la persona solicitante y con segundo factor reciente: desistir es definitivo y no se deshace.
        autorizar(request, Accion.DESISTIR_TRAMITE, _recurso(tramite, "Desistido"))  # primero el PDP: quien no puede desistir no aprende nada del motivo
        if tramite.estado in ESTADOS_FINALES:
            return _error("tramite_resuelto", "El trámite ya está resuelto: no se puede desistir de él.", status.HTTP_409_CONFLICT)
        crudo = _datos(request).get("motivo")
        # CONTROL: VALIDACIÓN DE ENTRADAS: aquí el motivo es siempre obligatorio y se limpia igual que el de las demás decisiones.
        if crudo is None:
            return _error("motivo_obligatorio", f"Indica el `motivo` ({MOTIVO_MINIMO} a {MOTIVO_MAXIMO} caracteres) por el que desistes.",
                          status.HTTP_400_BAD_REQUEST, {"motivo": "Este campo es obligatorio."})
        motivo, error = formulario.validar_texto_libre(crudo, MOTIVO_MINIMO, MOTIVO_MAXIMO)
        if error:
            return _error("datos_invalidos", f"`motivo`: {error}", status.HTTP_400_BAD_REQUEST, {"motivo": error})
        try:
            with transaction.atomic():
                _fijar_motivo(motivo)
                # `estado=` en el filtro: si alguien lo cambió entre tanto, no se pisa su cambio (concurrencia optimista).
                # La base valida la transición, el motivo y que quien actualiza sea la persona solicitante, y escribe la auditoría y el aviso.
                # CONTROL: SEGURIDAD POR FILAS (RLS): la política `tramite_desistir` (migración 021) vuelve a limitar el UPDATE a la persona solicitante.
                # CONTROL: AUDITORÍA INALTERABLE: el desistimiento queda en el historial con su motivo, escrito por la base en esta misma transacción.
                filas = Tramite.objects.filter(pk=tramite.pk, estado=tramite.estado).update(estado="Desistido")
        except DatabaseError:
            return _error("transicion_rechazada", "La base de datos rechazó el desistimiento.", status.HTTP_409_CONFLICT)
        if filas != 1:
            return _error("conflicto", "El trámite cambió mientras se procesaba. Consúltalo de nuevo.", status.HTTP_409_CONFLICT)
        return self._respuesta(tramite.pk)


class TramiteConstancia(_Base):
    """Constancia de presentación: solo para quien pidió el trámite. Lleva número, tipo, institución, fecha y hora de presentación, fecha límite,
    estado actual, los datos enviados (con las etiquetas de la COPIA del formulario del trámite) y los nombres de los documentos adjuntos."""

    def get(self, request, pk):
        tramite = self._tramite_visible(pk)
        # CONTROL: AUTORIZACIÓN (PDP): sin `institucion_id` en el recurso, la regla del personal no aplica: solo quien pidió el trámite lo ve (el personal de la institución recibe 403)
        autorizar(request, Accion.VER_TRAMITE, Recurso(tipo="tramite", solicitante_id=tramite.solicitante_id))
        adjuntos = Documento.objects.filter(tramite_id=tramite.pk).order_by("id")
        respuesta = Response(constancia_a_dict(tramite, adjuntos, timezone.now()))
        # CONTROL: PRIVACIDAD: la constancia trae datos personales y solo los NOMBRES de los adjuntos, nunca su contenido; `no-store` evita copias en cachés.
        respuesta["Cache-Control"] = "no-store"  # lleva los datos que la persona envió: que ningún intermediario los guarde
        return respuesta


class TramiteReasignar(_Base):
    """El personal autorizado por el PDP reasigna un trámite a otra persona de la institución, o lo deja en cola (`funcionario_id` nulo)."""
    def post(self, request, pk):
        usuario = request.user.usuario
        tramite = self._tramite_visible(pk)
        datos = _datos(request)
        # CONTROL: VALIDACIÓN DE ENTRADAS: `funcionario_id` es obligatorio y debe ser un entero válido o nulo (cola); nada más pasa.
        if "funcionario_id" not in datos or (datos["funcionario_id"] is not None and entero_positivo(datos["funcionario_id"]) is None):
            return _error("datos_invalidos", "Indica `funcionario_id` (un id, o null para dejarlo en cola).", status.HTTP_400_BAD_REQUEST)
        nuevo = datos["funcionario_id"]
        # CONTROL: AUTORIZACIÓN (PDP): reasignar es una decisión de supervisión; se evalúa sobre el trámite visible, no sobre el destinatario.
        autorizar(request, Accion.REASIGNAR_TRAMITE, _recurso(tramite))
        if nuevo is not None:
            # Solo membresías VIGENTES: a quien se le quitó el acceso (revocada) no se le puede asignar un trámite. `Membresia.objects` ya
            # excluye las revocadas; el filtro explícito es la segunda barrera por si algún día cambia el manager
            es_personal = Membresia.objects.filter(usuario_id=nuevo, institucion_id=tramite.institucion_id,
                                                   rol__in=["funcionario", "supervisor"], revocada_en__isnull=True).exists()
            # CONTROL: SEPARACIÓN DE FUNCIONES: quien presentó el trámite no puede ser quien lo resuelva, aunque también sea personal de la institución
            # (conflicto de intereses). El destinatario se verifica en la base, no se confía en el id recibido.
            if not es_personal or nuevo == tramite.solicitante_id:
                return _error("destinatario_invalido", "Solo se puede asignar a personal de la misma institución que no sea el solicitante.", status.HTTP_400_BAD_REQUEST)
        anterior = tramite.funcionario_asignado_id
        Tramite.objects.filter(pk=tramite.pk).update(funcionario_asignado_id=nuevo)
        # CONTROL: AUDITORÍA INALTERABLE: la reasignación deja quién la hizo y de quién a quién; el cambio y el evento van en la misma transacción (ATOMIC_REQUESTS).
        EventoAuditoria.objects.create(tramite=tramite, institucion_id=tramite.institucion_id, actor_id=usuario.pk, accion="reasignacion",
                                       estado_anterior=tramite.estado, estado_nuevo=tramite.estado, atributos={"de": anterior, "a": nuevo})
        return self._respuesta(tramite.pk)


class TramiteHistorial(_Base):
    """Historial de un trámite (hasta 500 eventos), con el detalle que corresponde a quien mira."""
    def get(self, request, pk):
        tramite = self._tramite_visible(pk)
        # CONTROL: AUTORIZACIÓN (PDP): ver el historial exige poder ver el trámite.
        autorizar(request, Accion.VER_TRAMITE, _recurso(tramite))
        personal = self._es_personal(tramite)
        eventos = EventoAuditoria.objects.filter(tramite_id=tramite.pk).order_by("id")[:500]  # orden de inserción: `creado_en` no sirve, el trigger usa la hora de su transacción
        # CONTROL: PRIVACIDAD: `evento_a_dict` recorta por quién mira: la persona solicitante solo ve los motivos que le conciernen y no ve quién actuó.
        return Response({"tramite": tramite.pk, "eventos": [evento_a_dict(e, personal) for e in eventos]})


# --------------------------------------------------------------------------- documentos adjuntos (PT-8)

def _recurso_documento(tramite):
    """Atributos del trámite que el PDP necesita para decidir sobre sus documentos (misma fuente que `_recurso`)."""
    return Recurso(tipo="documento", institucion_id=tramite.institucion_id, solicitante_id=tramite.solicitante_id,
                   funcionario_asignado_id=tramite.funcionario_asignado_id, estado=tramite.estado)


def _documento_a_dict(d, personal):
    datos = {"id": d.pk, "nombre": d.nombre, "tipo": d.tipo_mime, "tamano": d.tamano, "creado_en": d.creado_en.isoformat()}
    # CONTROL: PRIVACIDAD: quién lo subió y la huella son datos del personal; la persona solicitante ve solo lo suyo (nombre, tipo, tamaño, fecha).
    if personal:
        datos.update(subido_por=d.subido_por_id, sha256=d.sha256)
    return datos


# Un mensaje fijo por motivo de rechazo: no repiten lo que mandó el cliente (nombre, bytes) ni dan detalles internos.
MENSAJES_DOCUMENTO = {
    "vacio": "El archivo está vacío.",
    "demasiado_grande": "El archivo supera los 5 MB.",
    "extension_no_permitida": "Solo se aceptan PDF, PNG o JPEG.",
    "contenido_no_permitido": "El contenido del archivo no es un PDF, PNG ni JPEG válido.",
    "extension_no_coincide": "La extensión del archivo no coincide con su contenido.",
}


class TramiteDocumentos(_Base):
    """Lista los documentos de un trámite y recibe uno nuevo. Es la ÚNICA vista que acepta multipart; el resto, solo JSON."""

    # CONTROL: VALIDACIÓN DE ARCHIVOS: solo multipart: el archivo llega como parte de formulario y no puede venir embebido en un JSON.
    parser_classes = [MultiPartParser]

    def get_throttles(self):
        throttles = super().get_throttles()
        if self.request.method == "POST":
            throttles.append(TasaDeSubida())
        return throttles

    def get(self, request, pk):
        tramite = self._tramite_visible(pk)
        # CONTROL: AUTORIZACIÓN (PDP): listar documentos exige poder ver los documentos de ese trámite.
        autorizar(request, Accion.VER_DOCUMENTO, _recurso_documento(tramite))
        personal = self._es_personal(tramite)
        filas = Documento.objects.filter(tramite_id=tramite.pk).order_by("id")
        # CONTROL: PRIVACIDAD: el listado lleva solo metadatos; el contenido se pide aparte y pasa otra vez por el PDP.
        return Response({"tramite": tramite.pk, "documentos": [_documento_a_dict(d, personal) for d in filas]})

    def post(self, request, pk):
        tramite = self._tramite_visible(pk)
        # CONTROL: AUTORIZACIÓN (PDP): decide quién puede adjuntar; que el trámite no esté resuelto lo comprueba esta vista (409) y la base lo impone otra vez.
        autorizar(request, Accion.ADJUNTAR_DOCUMENTO, _recurso_documento(tramite))
        # CONTROL: CIFRADO: sin clave de documentos no se acepta nada. Nunca se guarda un archivo sin cifrar como solución de contingencia (falla cerrado).
        if not settings.SIGET_DOCS_KEY:
            return _error("documentos_no_disponibles", "La carga de documentos no está habilitada.", status.HTTP_503_SERVICE_UNAVAILABLE)
        # Un trámite con resolución final es expediente cerrado: no admite documentos nuevos (la base también lo impide, migración 015).
        if tramite.estado in ESTADOS_FINALES:
            return _error("tramite_cerrado", "El trámite ya tiene una resolución final: no admite documentos.", status.HTTP_409_CONFLICT)
        # CONTROL: VALIDACIÓN DE ARCHIVOS: cantidad. Tope de documentos por trámite para acotar el disco que puede ocupar uno solo. Es un tope blando (no
        # bloquea filas): dos subidas simultáneas podrían pasarlo por poco; el límite de tasa por persona lo mantiene acotado.
        if Documento.objects.filter(tramite_id=tramite.pk).count() >= settings.SIGET_DOCS_POR_TRAMITE:
            return _error("demasiados_documentos", f"Un trámite admite hasta {settings.SIGET_DOCS_POR_TRAMITE} documentos.", status.HTTP_409_CONFLICT)
        # CONTROL: VALIDACIÓN DE ARCHIVOS: exactamente un archivo, en el campo `archivo`; los envíos con varios o con otros nombres de campo se rechazan.
        archivos = request.FILES.getlist("archivo")
        if len(archivos) != 1:
            return _error("datos_invalidos", "Envía exactamente un archivo en el campo `archivo`.", status.HTTP_400_BAD_REQUEST)
        archivo = archivos[0]
        # CONTROL: VALIDACIÓN DE ARCHIVOS: tamaño. Primero el declarado, para rechazar sin leer; abajo se vuelve a comprobar sobre los bytes reales.
        if archivo.size > documentos.TAMANO_MAXIMO:  # antes de leerlo
            return _error("demasiado_grande", MENSAJES_DOCUMENTO["demasiado_grande"], status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        # Se lee como mucho un byte más que el tope: si el tamaño declarado mintiera, nunca se carga más de lo permitido y `validar` lo rechaza.
        contenido = archivo.read(documentos.TAMANO_MAXIMO + 1)
        # CONTROL: VALIDACIÓN DE ARCHIVOS: tipo por CONTENIDO (bytes mágicos), extensión coincidente y tamaño real; 413 si pesa de más, 415 si el tipo no se admite.
        tipo, motivo = documentos.validar(archivo.name, contenido)
        if tipo is None:
            http = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE if motivo == "demasiado_grande" else status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
            return _error(motivo, MENSAJES_DOCUMENTO[motivo], http)
        # CONTROL: CIFRADO: el archivo se cifra en memoria con AES-256-GCM, atado a este trámite y a esta ubicación, y solo entonces toca el disco.
        # Orden: primero el archivo, después la fila; si la fila falla, el archivo se descarta (más abajo).
        ubicacion = documentos.nueva_ubicacion()
        almacen.guardar(ubicacion, documentos.cifrar(settings.SIGET_DOCS_KEY, contenido, tramite.pk, ubicacion))
        usuario = request.user.usuario
        try:
            with transaction.atomic():
                # CONTROL: VALIDACIÓN DE ARCHIVOS: se guarda el nombre SANEADO (solo para mostrar). El tamaño y la huella se calculan del contenido real, no de lo que declara el cliente.
                fila = Documento.objects.create(tramite=tramite, institucion_id=tramite.institucion_id, subido_por=usuario,
                                                nombre=documentos.sanear_nombre(archivo.name), tipo_mime=tipo, tamano=len(contenido),
                                                sha256=documentos.huella(contenido), ubicacion=ubicacion)
                # CONTROL: AUDITORÍA INALTERABLE: queda quién adjuntó qué (id, tipo y tamaño). Sin el nombre del archivo: puede contener datos personales.
                EventoAuditoria.objects.create(tramite=tramite, institucion_id=tramite.institucion_id, actor_id=usuario.pk,
                                               accion="documento_adjuntado", estado_anterior=tramite.estado, estado_nuevo=tramite.estado,
                                               atributos={"documento": fila.pk, "tipo": tipo, "tamano": len(contenido)})
        except Exception:
            almacen.descartar(ubicacion)  # la fila no quedó: que no quede un archivo huérfano
            raise
        return Response(_documento_a_dict(fila, self._es_personal(tramite)), status=status.HTTP_201_CREATED)


class DocumentoDescarga(_Base):
    """Descarga un documento: lo descifra y verifica su integridad antes de entregarlo, siempre como adjunto."""
    def get(self, request, pk, documento_id):
        tramite = self._tramite_visible(pk)
        # CONTROL: AUTORIZACIÓN (PDP): descargar pasa por el PDP en cada petición, aunque la persona ya haya listado el documento.
        autorizar(request, Accion.VER_DOCUMENTO, _recurso_documento(tramite))
        # CONTROL: VALIDACIÓN DE ENTRADAS: el id del documento también debe ser un entero válido.
        if entero_positivo(documento_id) is None:
            raise NotFound()
        # El filtro por `tramite_id` ata el documento al trámite de la URL: no se puede pedir el documento de otro trámite cambiando solo `documento_id`
        # (IDOR). Un documento ajeno y uno inexistente dan el mismo 404.
        fila = Documento.objects.filter(tramite_id=tramite.pk, pk=documento_id).first()
        if fila is None:
            raise NotFound()
        try:
            # CONTROL: CIFRADO: se descifra con la clave del servidor y los mismos datos autenticados (trámite y ubicación). GCM falla si el archivo fue
            # alterado, copiado a otro trámite o renombrado en disco.
            contenido = documentos.descifrar(settings.SIGET_DOCS_KEY, almacen.leer(fila.ubicacion), tramite.pk, fila.ubicacion)
        except (documentos.DocumentoAlterado, OSError, ValueError):
            contenido = None
        # CONTROL: AUDITORÍA INALTERABLE: segunda verificación de integridad (SHA-256 guardado al subir). Si falla algo no se entrega nada y queda el evento
        # `documento_alterado`; el 500 no distingue entre archivo faltante y etiqueta inválida, para no dar pistas.
        if contenido is None or documentos.huella(contenido) != fila.sha256:
            registrar_evento(request.user.usuario.pk, "documento_alterado", None, {"documento": fila.pk, "tramite": tramite.pk})
            return _error("documento_no_disponible", "El documento no se puede entregar: no supera la verificación de integridad.",
                          status.HTTP_500_INTERNAL_SERVER_ERROR)
        # CONTROL: VALIDACIÓN DE ARCHIVOS: el tipo sale de la fila (validado al subir), nunca del cliente. Se entrega siempre como adjunto; `nosniff` impide que
        # el navegador reinterprete el tipo y la CSP `default-src 'none'; sandbox` anula cualquier script aunque el archivo llegara a abrirse.
        respuesta = HttpResponse(contenido, content_type=fila.tipo_mime)
        respuesta["Content-Disposition"] = documentos.content_disposition(fila.nombre)
        respuesta["X-Content-Type-Options"] = "nosniff"
        # CONTROL: PRIVACIDAD: el documento descifrado no debe quedar en cachés del navegador ni de intermediarios.
        respuesta["Cache-Control"] = "no-store"
        respuesta["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return respuesta
