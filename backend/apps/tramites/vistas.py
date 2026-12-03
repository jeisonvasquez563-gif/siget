"""API de trámites.

Cómo se protege cada petición (Zero Trust, "nunca confiar, siempre verificar"):
1. Autenticación: token válido, sesión vigente, cuenta activa, scope completo.
2. Contexto RLS: se fija quién es y a qué instituciones pertenece, solo para esta transacción; la base filtra
   las filas aunque el resto fallara.
3. PDP: se consulta con los atributos del sujeto, del recurso y del entorno, y la decisión (también las
   negadas) queda registrada.
4. La base valida otra vez: transiciones de estado y auditoría en la misma transacción.

Lo que la persona no puede ver, para ella no existe (404): no se distingue "no existe" de "no es tuyo".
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
MOTIVO_MINIMO, MOTIVO_MAXIMO = 10, 2000
DESTINOS_CON_MOTIVO = {"Rechazado", "En Subsanacion"}  # además de cerrar una subsanación (En Subsanacion -> En Tramitacion)


def _datos(request):
    return request.data if isinstance(request.data, dict) else {}


def _recurso(tramite, destino=None):
    return Recurso(tipo="tramite", institucion_id=tramite.institucion_id, solicitante_id=tramite.solicitante_id,
                   funcionario_asignado_id=tramite.funcionario_asignado_id, estado=tramite.estado, estado_destino=destino)


def _error(codigo, detalle, http, errores=None):
    cuerpo = {"codigo": codigo, "detalle": detalle}
    if errores:
        cuerpo["errores"] = errores  # por campo: {id_del_campo: mensaje}
    return Response(cuerpo, status=http)


def _fijar_motivo(motivo):
    """El motivo viaja a la base como `siget.motivo`, local a la transacción: el trigger lo valida y lo guarda en el historial.
    Debe llamarse dentro de `transaction.atomic()`, justo antes del UPDATE de estado (la base lo limpia al terminar la sentencia)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('siget.motivo', %s, true)", [motivo or ""])


def _validar_contenido(request, tipo_id, definicion, datos):
    """Valida `datos` contra la definición del formulario del tipo `tipo_id`. Devuelve `(contenido, None)` o `(None, respuesta_de_error)`.
    Un formulario mal definido es un fallo del catálogo, no de quien envía: 503 y un evento de seguridad (sin datos personales)."""
    try:
        contenido, errores = formulario.validar_datos(definicion, datos)
    except formulario.FormularioMalDefinido:
        registrar_evento(request.user.usuario.pk, "formulario_no_disponible", None, {"tipo_tramite": tipo_id})
        return None, _error("formulario_no_disponible", "El formulario de este trámite no está disponible por ahora. Inténtalo más tarde.",
                            status.HTTP_503_SERVICE_UNAVAILABLE)
    if errores:
        return None, _error("datos_invalidos", "Los datos del trámite no cumplen con su formulario.", status.HTTP_400_BAD_REQUEST, errores)
    return contenido, None


class _Base(APIView):
    permission_classes = [exige_scope(SCOPE_COMPLETO)]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "api"

    def check_permissions(self, request):
        super().check_permissions(request)
        usuario = request.user.usuario
        # Solo cuentan las instituciones donde atiende trámites: coordinar personas no da acceso a los datos de los trámites
        self.instituciones = sorted({m.institucion_id for m in _membresias(usuario) if m.rol in ROLES_QUE_ATIENDEN})
        fijar_contexto(usuario.pk, self.instituciones)

    def _es_personal(self, tramite):
        return tramite.institucion_id in self.instituciones

    def _tramite_visible(self, pk):
        if entero_positivo(pk) is None:
            raise NotFound()
        tramite = Tramite.objects.select_related("tipo_tramite", "institucion").filter(pk=pk).first()
        if tramite is None:  # RLS ya filtró lo ajeno: para quien pregunta, no existe
            raise NotFound()
        return tramite

    def _respuesta(self, pk, http=status.HTTP_200_OK):
        tramite = self._tramite_visible(pk)
        return Response(tramite_a_dict(tramite, self._es_personal(tramite), timezone.now(), detalle=True), status=http)


class TasaDeCreacion(UserRateThrottle):
    """Tope propio para crear trámites (solo el POST): cada uno es una fila más en la base y en la auditoría."""

    scope = "crear_tramite"


class TasaDeSubida(UserRateThrottle):
    """Tope propio para subir documentos (solo el POST): cada uno ocupa disco cifrado, hasta el tamaño máximo permitido."""

    scope = "subir_documentos"


class TramitesColeccion(_Base):
    def get_throttles(self):
        throttles = super().get_throttles()
        if self.request.method == "POST":
            throttles.append(TasaDeCreacion())
        return throttles

    def get(self, request):
        usuario = request.user.usuario
        # Listar no apunta a un trámite concreto: el PDP decide si esta persona puede ver trámites (los roles de
        # plataforma no) y la base devuelve solo las filas que le corresponden (RLS).
        autorizar(request, Accion.VER_TRAMITE, Recurso(tipo="tramite", solicitante_id=usuario.pk))
        pagina = paginacion(request.query_params)
        if pagina is None:
            return _error("paginacion_invalida", "limite (1 a 100) y desplazamiento deben ser enteros válidos.", status.HTTP_400_BAD_REQUEST)
        limite, desplazamiento = pagina
        escalados = request.query_params.get("escalados")
        if escalados not in (None, "1"):
            return _error("filtro_invalido", "`escalados` solo admite el valor 1.", status.HTTP_400_BAD_REQUEST)
        ahora = timezone.now()
        consulta = Tramite.objects.select_related("tipo_tramite", "institucion").order_by("-creado_en", "-id")
        if escalados:
            consulta = consulta.filter(escalado_en__isnull=False)
        filas = list(consulta[desplazamiento:desplazamiento + limite])
        # `total`: cuántos trámites ve la persona con este filtro (la base ya filtra por filas), para paginar sin adivinar
        return Response(pagina_de([tramite_a_dict(t, self._es_personal(t), ahora) for t in filas], consulta.count(), limite, desplazamiento))

    def post(self, request):
        usuario = request.user.usuario
        tipo_id = entero_positivo(_datos(request).get("tipo_tramite"))
        if tipo_id is None:
            return _error("datos_invalidos", "Indica `tipo_tramite` con el id de un trámite del catálogo.", status.HTTP_400_BAD_REQUEST)
        tipo = TipoTramite.objects.select_related("institucion").filter(pk=tipo_id).first()
        if tipo is None:
            return _error("tipo_tramite_inexistente", "Ese trámite no existe en el catálogo.", status.HTTP_404_NOT_FOUND)
        # El solicitante siempre es quien actúa: cualquier otro campo del cuerpo se ignora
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
        except IntegrityError as error:
            if "tramite_datos" not in str(error):  # solo el CHECK del contenido (tamaño u objeto); cualquier otro fallo sí es un error del servidor
                raise
            return _error("datos_invalidos", "Los datos del trámite no cumplen con su formulario.", status.HTTP_400_BAD_REQUEST,
                          {formulario.CLAVE_GENERAL: "El contenido es demasiado grande."})
        EventoAuditoria.objects.create(tramite=tramite, institucion_id=tipo.institucion_id, actor_id=usuario.pk, accion="creacion",
                                       estado_nuevo=tramite.estado, atributos={"tipo_tramite": tipo.pk, "sla_dias": tipo.sla_dias,
                                                                                         "plazo": "dias_habiles"})
        return self._respuesta(tramite.pk, status.HTTP_201_CREATED)


class TramiteDetalle(_Base):
    def get(self, request, pk):
        tramite = self._tramite_visible(pk)
        autorizar(request, Accion.VER_TRAMITE, _recurso(tramite))
        return Response(tramite_a_dict(tramite, self._es_personal(tramite), timezone.now(), detalle=True))


class TramiteEstado(_Base):
    def post(self, request, pk):
        tramite = self._tramite_visible(pk)
        destino = texto(_datos(request).get("estado"))
        if destino not in ESTADOS_VALIDOS:
            return _error("datos_invalidos", "`estado` debe ser uno de: " + ", ".join(sorted(ESTADOS_VALIDOS)) + ".", status.HTTP_400_BAD_REQUEST)
        autorizar(request, Accion.CAMBIAR_ESTADO, _recurso(tramite, destino))  # primero el PDP: quien no puede decidir no aprende nada del motivo
        # El motivo es obligatorio al rechazar, al pedir subsanación y al cerrarla; en las demás transiciones es opcional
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
                filas = Tramite.objects.filter(pk=tramite.pk, estado=tramite.estado).update(estado=destino)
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
        autorizar(request, Accion.RESPONDER_SUBSANACION, _recurso(tramite, "En Tramitacion"))
        if tramite.estado != "En Subsanacion":
            return _error("no_en_subsanacion", "El trámite no está en subsanación.", status.HTTP_409_CONFLICT)
        respuesta, error = formulario.validar_texto_libre(cuerpo.get("respuesta"), MOTIVO_MINIMO, MOTIVO_MAXIMO)
        if error:
            return _error("datos_invalidos", f"`respuesta`: {error}", status.HTTP_400_BAD_REQUEST, {"respuesta": error})
        cambios = {"estado": "En Tramitacion"}
        if "datos" in cuerpo:  # si viene, reemplaza al contenido anterior y se valida completo contra la copia del formulario del TRÁMITE (no la vigente del tipo)
            contenido, fallo = _validar_contenido(request, tramite.tipo_tramite_id, tramite.formulario, cuerpo["datos"])
            if fallo:
                return fallo
            cambios["datos"] = contenido
        try:
            with transaction.atomic():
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
        autorizar(request, Accion.DESISTIR_TRAMITE, _recurso(tramite, "Desistido"))  # primero el PDP: quien no puede desistir no aprende nada del motivo
        if tramite.estado in ESTADOS_FINALES:
            return _error("tramite_resuelto", "El trámite ya está resuelto: no se puede desistir de él.", status.HTTP_409_CONFLICT)
        crudo = _datos(request).get("motivo")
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
        # Sin `institucion_id` en el recurso, la regla del personal no aplica: solo quien pidió el trámite lo ve (el personal de la institución recibe 403)
        autorizar(request, Accion.VER_TRAMITE, Recurso(tipo="tramite", solicitante_id=tramite.solicitante_id))
        adjuntos = Documento.objects.filter(tramite_id=tramite.pk).order_by("id")
        respuesta = Response(constancia_a_dict(tramite, adjuntos, timezone.now()))
        respuesta["Cache-Control"] = "no-store"  # lleva los datos que la persona envió: que ningún intermediario los guarde
        return respuesta


class TramiteReasignar(_Base):
    def post(self, request, pk):
        usuario = request.user.usuario
        tramite = self._tramite_visible(pk)
        datos = _datos(request)
        if "funcionario_id" not in datos or (datos["funcionario_id"] is not None and entero_positivo(datos["funcionario_id"]) is None):
            return _error("datos_invalidos", "Indica `funcionario_id` (un id, o null para dejarlo en cola).", status.HTTP_400_BAD_REQUEST)
        nuevo = datos["funcionario_id"]
        autorizar(request, Accion.REASIGNAR_TRAMITE, _recurso(tramite))
        if nuevo is not None:
            # Solo membresías VIGENTES: a quien se le quitó el acceso (revocada) no se le puede asignar un trámite. `Membresia.objects` ya
            # excluye las revocadas; el filtro explícito es la segunda barrera por si algún día cambia el manager
            es_personal = Membresia.objects.filter(usuario_id=nuevo, institucion_id=tramite.institucion_id,
                                                   rol__in=["funcionario", "supervisor"], revocada_en__isnull=True).exists()
            if not es_personal or nuevo == tramite.solicitante_id:
                return _error("destinatario_invalido", "Solo se puede asignar a personal de la misma institución que no sea el solicitante.", status.HTTP_400_BAD_REQUEST)
        anterior = tramite.funcionario_asignado_id
        Tramite.objects.filter(pk=tramite.pk).update(funcionario_asignado_id=nuevo)
        EventoAuditoria.objects.create(tramite=tramite, institucion_id=tramite.institucion_id, actor_id=usuario.pk, accion="reasignacion",
                                       estado_anterior=tramite.estado, estado_nuevo=tramite.estado, atributos={"de": anterior, "a": nuevo})
        return self._respuesta(tramite.pk)


class TramiteHistorial(_Base):
    def get(self, request, pk):
        tramite = self._tramite_visible(pk)
        autorizar(request, Accion.VER_TRAMITE, _recurso(tramite))
        personal = self._es_personal(tramite)
        eventos = EventoAuditoria.objects.filter(tramite_id=tramite.pk).order_by("id")[:500]  # orden de inserción: `creado_en` no sirve, el trigger usa la hora de su transacción
        return Response({"tramite": tramite.pk, "eventos": [evento_a_dict(e, personal) for e in eventos]})


# --------------------------------------------------------------------------- documentos adjuntos (PT-8)

def _recurso_documento(tramite):
    return Recurso(tipo="documento", institucion_id=tramite.institucion_id, solicitante_id=tramite.solicitante_id,
                   funcionario_asignado_id=tramite.funcionario_asignado_id, estado=tramite.estado)


def _documento_a_dict(d, personal):
    datos = {"id": d.pk, "nombre": d.nombre, "tipo": d.tipo_mime, "tamano": d.tamano, "creado_en": d.creado_en.isoformat()}
    if personal:
        datos.update(subido_por=d.subido_por_id, sha256=d.sha256)
    return datos


MENSAJES_DOCUMENTO = {
    "vacio": "El archivo está vacío.",
    "demasiado_grande": "El archivo supera los 5 MB.",
    "extension_no_permitida": "Solo se aceptan PDF, PNG o JPEG.",
    "contenido_no_permitido": "El contenido del archivo no es un PDF, PNG ni JPEG válido.",
    "extension_no_coincide": "La extensión del archivo no coincide con su contenido.",
}


class TramiteDocumentos(_Base):
    """Lista los documentos de un trámite y recibe uno nuevo. Es la ÚNICA vista que acepta multipart; el resto, solo JSON."""

    parser_classes = [MultiPartParser]

    def get_throttles(self):
        throttles = super().get_throttles()
        if self.request.method == "POST":
            throttles.append(TasaDeSubida())
        return throttles

    def get(self, request, pk):
        tramite = self._tramite_visible(pk)
        autorizar(request, Accion.VER_DOCUMENTO, _recurso_documento(tramite))
        personal = self._es_personal(tramite)
        filas = Documento.objects.filter(tramite_id=tramite.pk).order_by("id")
        return Response({"tramite": tramite.pk, "documentos": [_documento_a_dict(d, personal) for d in filas]})

    def post(self, request, pk):
        tramite = self._tramite_visible(pk)
        autorizar(request, Accion.ADJUNTAR_DOCUMENTO, _recurso_documento(tramite))
        if not settings.SIGET_DOCS_KEY:
            return _error("documentos_no_disponibles", "La carga de documentos no está habilitada.", status.HTTP_503_SERVICE_UNAVAILABLE)
        if tramite.estado in ESTADOS_FINALES:
            return _error("tramite_cerrado", "El trámite ya tiene una resolución final: no admite documentos.", status.HTTP_409_CONFLICT)
        if Documento.objects.filter(tramite_id=tramite.pk).count() >= settings.SIGET_DOCS_POR_TRAMITE:
            return _error("demasiados_documentos", f"Un trámite admite hasta {settings.SIGET_DOCS_POR_TRAMITE} documentos.", status.HTTP_409_CONFLICT)
        archivos = request.FILES.getlist("archivo")
        if len(archivos) != 1:
            return _error("datos_invalidos", "Envía exactamente un archivo en el campo `archivo`.", status.HTTP_400_BAD_REQUEST)
        archivo = archivos[0]
        if archivo.size > documentos.TAMANO_MAXIMO:  # antes de leerlo
            return _error("demasiado_grande", MENSAJES_DOCUMENTO["demasiado_grande"], status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        contenido = archivo.read(documentos.TAMANO_MAXIMO + 1)
        tipo, motivo = documentos.validar(archivo.name, contenido)
        if tipo is None:
            http = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE if motivo == "demasiado_grande" else status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
            return _error(motivo, MENSAJES_DOCUMENTO[motivo], http)
        ubicacion = documentos.nueva_ubicacion()
        almacen.guardar(ubicacion, documentos.cifrar(settings.SIGET_DOCS_KEY, contenido, tramite.pk, ubicacion))
        usuario = request.user.usuario
        try:
            with transaction.atomic():
                fila = Documento.objects.create(tramite=tramite, institucion_id=tramite.institucion_id, subido_por=usuario,
                                                nombre=documentos.sanear_nombre(archivo.name), tipo_mime=tipo, tamano=len(contenido),
                                                sha256=documentos.huella(contenido), ubicacion=ubicacion)
                EventoAuditoria.objects.create(tramite=tramite, institucion_id=tramite.institucion_id, actor_id=usuario.pk,
                                               accion="documento_adjuntado", estado_anterior=tramite.estado, estado_nuevo=tramite.estado,
                                               atributos={"documento": fila.pk, "tipo": tipo, "tamano": len(contenido)})
        except Exception:
            almacen.descartar(ubicacion)  # la fila no quedó: que no quede un archivo huérfano
            raise
        return Response(_documento_a_dict(fila, self._es_personal(tramite)), status=status.HTTP_201_CREATED)


class DocumentoDescarga(_Base):
    def get(self, request, pk, documento_id):
        tramite = self._tramite_visible(pk)
        autorizar(request, Accion.VER_DOCUMENTO, _recurso_documento(tramite))
        if entero_positivo(documento_id) is None:
            raise NotFound()
        fila = Documento.objects.filter(tramite_id=tramite.pk, pk=documento_id).first()
        if fila is None:
            raise NotFound()
        try:
            contenido = documentos.descifrar(settings.SIGET_DOCS_KEY, almacen.leer(fila.ubicacion), tramite.pk, fila.ubicacion)
        except (documentos.DocumentoAlterado, OSError, ValueError):
            contenido = None
        if contenido is None or documentos.huella(contenido) != fila.sha256:
            registrar_evento(request.user.usuario.pk, "documento_alterado", None, {"documento": fila.pk, "tramite": tramite.pk})
            return _error("documento_no_disponible", "El documento no se puede entregar: no supera la verificación de integridad.",
                          status.HTTP_500_INTERNAL_SERVER_ERROR)
        respuesta = HttpResponse(contenido, content_type=fila.tipo_mime)
        respuesta["Content-Disposition"] = documentos.content_disposition(fila.nombre)
        respuesta["X-Content-Type-Options"] = "nosniff"
        respuesta["Cache-Control"] = "no-store"
        respuesta["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return respuesta
