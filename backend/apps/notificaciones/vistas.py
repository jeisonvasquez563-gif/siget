"""API de notificaciones (PT-9): las de la propia persona y nada más.

- CONTROL: SEGURIDAD POR FILAS (RLS): el contexto de seguridad por filas se fija igual que en los trámites; la base solo deja ver y marcar las filas con `usuario_id` igual
  al de la persona (migración 018). Lo ajeno responde 404, como un trámite ajeno: no se distingue «no existe» de «no es tuyo».
- CONTROL: AUTORIZACIÓN (PDP): el PDP decide con `ver_mis_notificaciones` (cualquier cuenta activa, sobre las propias, sin segundo factor reciente).
- CONTROL: SEGURIDAD POR FILAS (RLS): toda consulta filtra además por `usuario_id` de la persona: segunda barrera por si la seguridad por filas fallara o se relajara.
- CONTROL: AUDITORÍA INALTERABLE: la lectura (GET) es la consulta periódica de la campana: registra en `decision_pdp` solo las denegaciones. Las escrituras (marcar
  leída, leer todas) registran siempre. Ver runbook 42.
- La aplicación no crea ni borra notificaciones: las genera la base al cambiar el trámite. Solo las marca como leídas, una vez.
- Las respuestas no se guardan en caché: son datos de la persona.
"""
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.autenticacion.autenticacion import exige_scope
from apps.autenticacion.tokens import SCOPE_COMPLETO
from apps.autorizacion.pdp import Accion, Recurso
from apps.autorizacion.permisos import _membresias, autorizar
from apps.nucleo.contexto import fijar_contexto
from apps.notificaciones.models import Notificacion
from apps.notificaciones.serializacion import notificacion_a_dict
from apps.tramites.models import Tramite
from apps.tramites.serializacion import entero_positivo, pagina_de, paginacion
from apps.tramites.vistas import ROLES_QUE_ATIENDEN, _error


class _Propias(APIView):
    """Base de las vistas de notificaciones: autenticación completa, cuota «api» y contexto de la persona para la RLS.

    CONTROL: SESIONES Y TOKENS: exige token de alcance completo. CONTROL: LÍMITES DE TASA: la cuota «api» cubre el sondeo periódico de la campana."""

    permission_classes = [exige_scope(SCOPE_COMPLETO)]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "api"

    def check_permissions(self, request):
        super().check_permissions(request)
        usuario = request.user.usuario
        # Mismas instituciones que en los trámites: sirven para ver el nombre del trámite (si la base se lo deja ver); la lista de
        # notificaciones solo depende del usuario
        instituciones = sorted({m.institucion_id for m in _membresias(usuario) if m.rol in ROLES_QUE_ATIENDEN})
        # CONTROL: SEGURIDAD POR FILAS (RLS): fija persona e instituciones para esta transacción; termina con ella
        fijar_contexto(usuario.pk, instituciones)

    def _autorizar(self, request, registrar_permitidas=True):
        """El PDP decide sobre las PROPIAS notificaciones (el recurso nunca sale de la petición) y deja la decisión registrada
        (las permitidas solo si `registrar_permitidas`; las denegadas, siempre)."""
        # CONTROL: AUTORIZACIÓN (PDP): el recurso lleva el id de la propia persona, nunca un id del cliente: no se pueden pedir avisos ajenos
        autorizar(request, Accion.VER_MIS_NOTIFICACIONES, Recurso(tipo="notificacion", solicitante_id=request.user.usuario.pk),
                  registrar_permitidas=registrar_permitidas)

    @staticmethod
    def _mias(request):
        """Las notificaciones de la persona: el filtro explícito por usuario va además de la seguridad por filas de la base.

        CONTROL: SEGURIDAD POR FILAS (RLS): defensa en profundidad; si la política de la base se relajara por error, el filtro sigue protegiendo."""
        return Notificacion.objects.filter(usuario_id=request.user.usuario.pk)

    @staticmethod
    def _sin_cache(respuesta):
        respuesta["Cache-Control"] = "no-store"
        return respuesta

    def _no_leidas(self, request):
        return self._mias(request).filter(leida_en__isnull=True).count()


class NotificacionesColeccion(_Propias):
    """Listado paginado de las notificaciones propias, con el contador de no leídas."""

    def get(self, request):
        self._autorizar(request, registrar_permitidas=False)  # consulta de fondo de la campana: solo se registran las denegaciones
        pagina = paginacion(request.query_params)
        if pagina is None:
            return _error("paginacion_invalida", "limite (1 a 100) y desplazamiento deben ser enteros válidos.", status.HTTP_400_BAD_REQUEST)
        limite, desplazamiento = pagina
        solo_no_leidas = request.query_params.get("solo_no_leidas")
        # CONTROL: VALIDACIÓN DE ENTRADAS: el filtro solo admite el valor 1; cualquier otra cosa es 400
        if solo_no_leidas not in (None, "1"):
            return _error("filtro_invalido", "`solo_no_leidas` solo admite el valor 1.", status.HTTP_400_BAD_REQUEST)
        consulta = self._mias(request).order_by("-creada_en", "-id")
        if solo_no_leidas:
            consulta = consulta.filter(leida_en__isnull=True)
        filas = list(consulta[desplazamiento:desplazamiento + limite])
        # El trámite se pide aparte (y no con select_related): un INNER JOIN haría desaparecer la notificación de un trámite que la
        # persona ya no puede ver, y ella debe poder leerla y marcarla igual
        visibles = {t.pk: t for t in Tramite.objects.select_related("tipo_tramite", "institucion").filter(pk__in={n.tramite_id for n in filas})}
        cuerpo = pagina_de([notificacion_a_dict(n, visibles.get(n.tramite_id)) for n in filas], consulta.count(), limite, desplazamiento)
        cuerpo["no_leidas"] = self._no_leidas(request)
        return self._sin_cache(Response(cuerpo))


class NotificacionLeida(_Propias):
    """Marca una notificación propia como leída, una sola vez."""

    def post(self, request, pk):
        self._autorizar(request)
        # CONTROL: VALIDACIÓN DE ENTRADAS: el identificador de la ruta debe ser un entero positivo
        if entero_positivo(pk) is None:
            raise NotFound()
        notificacion = self._mias(request).filter(pk=pk).first()
        if notificacion is None:  # la base ya filtró lo ajeno: para quien pregunta, no existe
            raise NotFound()
        if notificacion.leida_en is None:
            # `leida_en is null` en el filtro: si otra petición ya la marcó, no se vuelve a escribir (la base no lo permite). La hora la fija la base.
            self._mias(request).filter(pk=pk, leida_en__isnull=True).update(leida_en=timezone.now())
        return self._sin_cache(Response({"id": pk, "leida": True, "no_leidas": self._no_leidas(request)}))


class NotificacionesLeerTodas(_Propias):
    """Marca como leídas todas las notificaciones pendientes de la persona (y solo las suyas)."""

    def post(self, request):
        self._autorizar(request)
        marcadas = self._mias(request).filter(leida_en__isnull=True).update(leida_en=timezone.now())
        return self._sin_cache(Response({"marcadas": marcadas, "no_leidas": self._no_leidas(request)}))
