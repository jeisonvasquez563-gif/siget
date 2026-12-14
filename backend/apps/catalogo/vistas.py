"""Catálogo de instituciones y trámites: lectura para cualquier persona autenticada.

Es información pública de las instituciones (qué trámites existen y su plazo), no datos de trámites de
nadie: por eso no pasa por el PDP. Sí exige un acceso completo y tiene límite de tasa.
"""
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.autenticacion.autenticacion import exige_scope
from apps.autenticacion.tokens import SCOPE_COMPLETO
from apps.tramites.serializacion import entero_positivo

from .models import Institucion, TipoTramite


class _Lectura(APIView):
    permission_classes = [exige_scope(SCOPE_COMPLETO)]
    throttle_classes = [ScopedRateThrottle]
    # CONTROL: LÍMITES DE TASA: tope general por persona autenticada (`api`); es una lectura pública, pero no anónima ni ilimitada.
    throttle_scope = "api"


class InstitucionesLista(_Lectura):
    """Instituciones activas (id, nombre y tipo): una inactiva no se ofrece a la ciudadanía."""
    def get(self, request):
        return Response([{"id": i.pk, "nombre": i.nombre, "tipo": i.tipo} for i in Institucion.objects.filter(activa=True).order_by("id")])


class TiposTramiteLista(_Lectura):
    """Tipos de trámite ofrecidos (activos y de instituciones activas), con su formulario y requisitos; se puede filtrar por institución."""
    def get(self, request):
        # Un tipo desactivado no se ofrece para trámites nuevos (migración 020): la coordinación lo ve en su propio módulo. Tampoco los de una institución inactiva (024)
        consulta = TipoTramite.objects.filter(activo=True, institucion__activa=True).select_related("institucion").order_by("id")
        crudo = request.query_params.get("institucion")
        if crudo is not None:
            # CONTROL: VALIDACIÓN DE ENTRADAS: el filtro es un id; solo dígitos ASCII y dentro del rango de un bigint. Se usa como parámetro del ORM, nunca como SQL.
            if not crudo.isascii() or not crudo.isdigit() or entero_positivo(int(crudo)) is None:
                return Response({"codigo": "datos_invalidos", "detalle": "`institucion` debe ser un id válido."}, status=400)
            consulta = consulta.filter(institucion_id=int(crudo))
        return Response([{"id": t.pk, "nombre": t.nombre, "sla_dias": t.sla_dias, "audiencia": t.audiencia, "formulario": t.formulario,
                          "requisitos": t.requisitos, "institucion": {"id": t.institucion_id, "nombre": t.institucion.nombre}} for t in consulta])
