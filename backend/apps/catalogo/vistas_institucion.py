"""Catálogo de trámites de UNA institución, para su coordinación: ver todos los tipos (también los desactivados), crear, cambiar y ver el historial.

Cómo se protege cada petición (igual que en trámites): autenticación con acceso completo; contexto de seguridad por filas fijado ANTES de
tocar nada (el disparador de la migración 020 y la política del historial leen `siget.ctx_usuario()`); el PDP decide con
`GESTIONAR_CATALOGO_INSTITUCION` (coordinación vigente de ESA institución con segundo factor reciente) antes de buscar o escribir; y la base
valida otra vez. Un tipo que no es de esa institución, para quien pregunta, no existe (404). Nada se borra: un tipo se desactiva.

Al editar, la persona manda la `version` del tipo que estaba viendo: si otra persona lo cambió entre tanto, es 409 y no se pisa (la base la lleva
y la sube en cada cambio real). Si la base responde que no hay permiso (42501: la persona dejó de ser coordinadora entre el PDP y el cambio, o
algo sorteó al PDP), es 403 y queda un evento de seguridad, no un 400 de «no cumple las reglas».

Cada alta y cada cambio del catálogo lo registra la base en `catalogo_cambio` (inalterable, con la persona que lo hizo); la aplicación no escribe
ese historial y por eso no puede omitirlo ni falsearlo.
"""
from django.db import DatabaseError, transaction
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.autenticacion.autenticacion import exige_scope
from apps.autenticacion.servicio import registrar_evento
from apps.autenticacion.tokens import SCOPE_COMPLETO
from apps.autorizacion.pdp import Accion, Recurso
from apps.autorizacion.permisos import autorizar
from apps.nucleo.contexto import fijar_contexto
from apps.tramites.serializacion import entero_positivo, pagina_de, paginacion

from . import gestion
from .models import CatalogoCambio, Institucion, TipoTramite

PREFIJO_DE_LA_BASE = "Catalogo: "  # los mensajes de los disparadores de la migración 020 son propios y no llevan datos de nadie
CODIGOS_DE_LA_BASE = {"P0001", "23514", "23505", "42501"}  # regla del disparador, CHECK, nombre repetido y falta de permiso
NOMBRE_REPETIDO = "Ya existe un trámite con ese nombre en esta institución."
SIN_PERMISO = "No tienes autorización para esta operación."  # el mismo texto que da el PDP
VERSION_VIEJA = "Otra persona cambió este trámite mientras lo editabas. Recarga para ver la versión actual y vuelve a aplicar tu cambio."


def _error(codigo, detalle, http, errores=None):
    """Cuerpo de error uniforme `{codigo, detalle[, errores]}`, igual que en las vistas de trámites."""
    cuerpo = {"codigo": codigo, "detalle": detalle}
    if errores:
        cuerpo["errores"] = errores
    return Response(cuerpo, status=http)


def _rechazo_de_la_base(error, request, institucion):
    """La base rechazó el cambio (aunque la API ya lo había validado: otra persona cambió algo entre tanto, o falló una regla que aquí no se
    replica). Devuelve la respuesta (400; 403 si fue por falta de permiso, con un evento de seguridad), o `None` si NO es un rechazo esperado:
    ese caso es un fallo real y debe seguir como 500."""
    causa = getattr(error, "__cause__", None)
    codigo = getattr(causa, "sqlstate", None)
    if codigo not in CODIGOS_DE_LA_BASE:
        return None
    if codigo == "42501":
        # CONTROL: AUDITORÍA INALTERABLE: defensa en profundidad. Aunque el PDP haya dicho que sí, la base puede negar (la persona dejó de ser coordinadora
        # entre una cosa y la otra); ese intento queda como evento de seguridad.
        # Solo quién, dónde y qué intentó: ni el cuerpo ni el texto del error de la base (que puede nombrar tablas o columnas)
        registrar_evento(request.user.usuario.pk, "catalogo_denegado_por_la_base", None, {"institucion": institucion, "metodo": request.method})
        return _error("acceso_denegado", SIN_PERMISO, status.HTTP_403_FORBIDDEN)
    if codigo == "23505":
        return _error("datos_invalidos", NOMBRE_REPETIDO, status.HTTP_400_BAD_REQUEST, {"nombre": NOMBRE_REPETIDO})
    mensaje = getattr(getattr(causa, "diag", None), "message_primary", "") or ""
    # CONTROL: PRIVACIDAD: solo se repite a quien consulta el texto de los disparadores propios (prefijo `Catalogo: `); cualquier otro mensaje de la base no sale.
    if codigo == "P0001" and mensaje.startswith(PREFIJO_DE_LA_BASE):
        detalle = mensaje[len(PREFIJO_DE_LA_BASE):].strip()
        return _error("catalogo_rechazado", f"La base de datos rechazó el cambio: {detalle}.", status.HTTP_400_BAD_REQUEST)
    return _error("catalogo_rechazado", "La base de datos rechazó el cambio: no cumple las reglas del catálogo.", status.HTTP_400_BAD_REQUEST)


def _version_del_cuerpo(cuerpo):
    """`(version, error)`: la versión que la persona estaba editando; obligatoria, un entero positivo."""
    version = entero_positivo(cuerpo.get("version"))
    # CONTROL: VALIDACIÓN DE ENTRADAS: la versión es obligatoria y debe caber en el entero de la base.
    if version is None or version > 2**31 - 1:
        return None, "Indica la versión del trámite que estás editando (un número entero)."
    return version, None


class _Coordinacion(APIView):
    """Base de las vistas de gestión: acceso completo, tope de tasa y contexto de seguridad por filas sin instituciones."""
    permission_classes = [exige_scope(SCOPE_COMPLETO)]
    throttle_classes = [ScopedRateThrottle]
    # CONTROL: LÍMITES DE TASA: tope general por persona autenticada.
    throttle_scope = "api"

    def check_permissions(self, request):
        super().check_permissions(request)
        # CONTROL: SEPARACIÓN DE FUNCIONES: coordinar el catálogo no da acceso a los trámites de la institución: el contexto se fija sin instituciones y la
        # base no le deja ver trámites por esa vía.
        # Sin instituciones: coordinar el catálogo no da acceso a los trámites. Solo hace falta quién es (disparador y política del historial)
        fijar_contexto(request.user.usuario.pk, [])

    @staticmethod
    def autorizar_coordinacion(request, institucion):
        """Toda operación del catálogo pasa por aquí: el PDP exige ser coordinación vigente de ESA institución con segundo factor reciente."""
        # CONTROL: AUTORIZACIÓN (PDP): el recurso lleva la institución de la ruta; tener un id válido no basta, hay que coordinar justo esa institución.
        autorizar(request, Accion.GESTIONAR_CATALOGO_INSTITUCION, Recurso(tipo="tipo_tramite", institucion_id=institucion))

    @staticmethod
    def datos(request):
        return request.data if isinstance(request.data, dict) else {}


class TiposDeInstitucion(_Coordinacion):
    def get(self, request, institucion):
        # CONTROL: AUTORIZACIÓN (PDP): lo primero, antes de buscar nada: quien no coordina esta institución no averigua si existe ni qué trámites tiene.
        self.autorizar_coordinacion(request, institucion)
        inst = Institucion.objects.filter(pk=institucion).first()
        if inst is None:
            raise NotFound()
        tipos = TipoTramite.objects.filter(institucion_id=institucion).order_by("nombre", "id")
        return Response({"institucion": {"id": inst.pk, "nombre": inst.nombre}, "tipos": [gestion.tipo_a_dict(t) for t in tipos]})

    def post(self, request, institucion):
        # CONTROL: AUTORIZACIÓN (PDP): se autoriza antes de validar el cuerpo, para que un 400 no sirva de sondeo a quien no coordina.
        self.autorizar_coordinacion(request, institucion)
        # CONTROL: VALIDACIÓN DE ENTRADAS: todo se limpia y se valida antes de tocar la base; la institución sale de la ruta (ya autorizada), no del cuerpo.
        limpio, errores = gestion.validar(self.datos(request))
        if errores:
            return _error("datos_invalidos", "Los datos del trámite no cumplen las reglas del catálogo.", status.HTTP_400_BAD_REQUEST, errores)
        # Nombre repetido (sin distinguir mayúsculas) en la misma institución: aquí se avisa con claridad y la base lo impide otra vez con una restricción única.
        if TipoTramite.objects.filter(institucion_id=institucion, nombre__iexact=limpio["nombre"]).exists():
            return _error("datos_invalidos", NOMBRE_REPETIDO, status.HTTP_400_BAD_REQUEST, {"nombre": NOMBRE_REPETIDO})
        try:
            with transaction.atomic():  # punto de guardado: si la base rechaza, la petición sigue viva para responder 400
                # CONTROL: AUDITORÍA INALTERABLE: `limpio` solo trae columnas editables. El alta la anota el disparador de la base en `catalogo_cambio`, con la persona
                # del contexto como actor: la aplicación no escribe ese historial.
                tipo = TipoTramite.objects.create(institucion_id=institucion, **limpio)
        except DatabaseError as error:
            respuesta = _rechazo_de_la_base(error, request, institucion)
            if respuesta is None:
                raise
            return respuesta
        return Response(gestion.tipo_a_dict(tipo), status=status.HTTP_201_CREATED)


class TipoDeInstitucion(_Coordinacion):
    def patch(self, request, institucion, pk):
        # CONTROL: AUTORIZACIÓN (PDP): se autoriza antes de mirar el trámite; sin permiso, un id de otra institución y uno inexistente son indistinguibles.
        self.autorizar_coordinacion(request, institucion)
        # CONTROL: VALIDACIÓN DE ENTRADAS: el id del tipo debe ser un entero válido.
        if entero_positivo(pk) is None:
            raise NotFound()
        # El filtro por institución ata el tipo a la institución ya autorizada: no se puede editar el tipo de otra institución cruzando ids (IDOR).
        tipo = TipoTramite.objects.filter(pk=pk, institucion_id=institucion).first()
        if tipo is None:  # de otra institución o inexistente: para quien pregunta, no existe
            raise NotFound()
        cuerpo = self.datos(request)
        # CONTROL: VALIDACIÓN DE ENTRADAS: `version` se separa porque no es un dato del tipo sino la prueba de qué versión estaba viendo la persona.
        limpio, errores = gestion.validar({k: v for k, v in cuerpo.items() if k != "version"}, parcial=True)
        version, error_version = _version_del_cuerpo(cuerpo)
        if error_version:
            errores = {**(errores or {}), "version": error_version}
        if errores:
            return _error("datos_invalidos", "Los datos del trámite no cumplen las reglas del catálogo.", status.HTTP_400_BAD_REQUEST, errores)
        # Primera comprobación de la versión (rápida); la definitiva es el filtro `version=` del UPDATE, que cubre la carrera entre esta lectura y la escritura.
        if version != tipo.version:  # lo que la persona veía ya no es lo vigente: no se le pisa a quien lo cambió
            return _error("version_desactualizada", VERSION_VIEJA, status.HTTP_409_CONFLICT)
        if "nombre" in limpio and TipoTramite.objects.filter(institucion_id=institucion, nombre__iexact=limpio["nombre"]).exclude(pk=tipo.pk).exists():
            return _error("datos_invalidos", NOMBRE_REPETIDO, status.HTTP_400_BAD_REQUEST, {"nombre": NOMBRE_REPETIDO})
        cambios = {campo: valor for campo, valor in limpio.items() if getattr(tipo, campo) != valor}
        if cambios:  # lo que no cambió no se escribe (y la base tampoco deja registro)
            try:
                with transaction.atomic():
                    # `version=` en el filtro: si otra persona cambió el tipo entre la lectura y este UPDATE, no se escribe nada (concurrencia optimista)
                    filas = TipoTramite.objects.filter(pk=tipo.pk, institucion_id=institucion, version=version).update(**cambios)
            except DatabaseError as error:
                respuesta = _rechazo_de_la_base(error, request, institucion)
                if respuesta is None:
                    raise
                return respuesta
            if filas != 1:
                return _error("version_desactualizada", VERSION_VIEJA, status.HTTP_409_CONFLICT)
            tipo = TipoTramite.objects.get(pk=tipo.pk)
        return Response(gestion.tipo_a_dict(tipo))


class CambiosDeInstitucion(_Coordinacion):
    def get(self, request, institucion):
        # CONTROL: AUTORIZACIÓN (PDP): el historial solo lo ve la coordinación de esa institución (y la base lo filtra otra vez).
        self.autorizar_coordinacion(request, institucion)
        # CONTROL: VALIDACIÓN DE ENTRADAS: `limite` y `desplazamiento` acotados.
        pagina = paginacion(request.query_params)
        if pagina is None:
            return _error("paginacion_invalida", "limite (1 a 100) y desplazamiento deben ser enteros válidos.", status.HTTP_400_BAD_REQUEST)
        limite, desplazamiento = pagina
        # CONTROL: SEGURIDAD POR FILAS (RLS): la política de la base ya deja ver solo lo de las instituciones donde esta persona es coordinadora;
        # el filtro es por claridad.
        consulta = CatalogoCambio.objects.filter(institucion_id=institucion).select_related("tipo_tramite", "actor").order_by("-id")
        filas = list(consulta[desplazamiento:desplazamiento + limite])
        return Response(pagina_de([gestion.cambio_a_dict(c) for c in filas], consulta.count(), limite, desplazamiento))
