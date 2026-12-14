"""Punto de decisión de acceso (PDP) de SIGET: ABAC con denegar por defecto.

Modelo NIST SP 800-162 / 800-207. La decisión se toma con atributos del sujeto, del recurso y del
entorno. Python puro: sin base de datos, para que sea fácil de probar y de razonar.

Orden de evaluación:
1. Reglas de denegación (anulan todo lo demás).
2. Reglas de permiso (alguna debe permitir).
3. Si ninguna permite, se deniega. Si algo falla, también se deniega (*fail closed*).

CONTROL: AUTORIZACIÓN (PDP): este módulo es el único lugar donde se decide si una acción se permite. Cada política es una función
pequeña que mira atributos (quién es, sobre qué recurso, en qué momento) y devuelve una `Decision` con el nombre de la política que la
motivó; ese nombre es lo que queda registrado (ver `permisos.evaluar`). Amenazas que cubre: acceso horizontal entre personas o entre
instituciones (IDOR), escalada de privilegios, uso de una sesión robada para acciones sensibles (se exige segundo factor reciente) y
conflictos de interés.
CONTROL: SEPARACIÓN DE FUNCIONES: las denegaciones separan los roles (la plataforma no toca trámites, nadie gestiona un trámite propio,
cada operador solo su tipo de alta) y CONTROL DUAL impide que una misma persona proponga y apruebe.
La base de datos (RLS, triggers) vuelve a imponer lo esencial: el PDP es la primera barrera, no la única.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Callable, Optional

registro = logging.getLogger("siget.pdp")


class Accion(str, Enum):
    """Catálogo cerrado de acciones que el PDP sabe decidir.

    CONTROL: AUTORIZACIÓN (PDP): una vista solo puede pedir una acción de esta lista, y una acción que ninguna política permite
    explícitamente queda denegada. Agregar una función nueva a la plataforma obliga a declarar aquí su acción y a escribir quién puede."""

    VER_TRAMITE = "ver_tramite"
    CREAR_TRAMITE = "crear_tramite"
    CAMBIAR_ESTADO = "cambiar_estado"
    REASIGNAR_TRAMITE = "reasignar_tramite"
    ESCALAR_TRAMITE = "escalar_tramite"
    ADJUNTAR_DOCUMENTO = "adjuntar_documento"
    RESPONDER_SUBSANACION = "responder_subsanacion"
    VER_DOCUMENTO = "ver_documento"
    GESTIONAR_USUARIOS_INSTITUCION = "gestionar_usuarios_institucion"
    GESTIONAR_CATALOGO_INSTITUCION = "gestionar_catalogo_institucion"
    PROPONER_ALTA = "proponer_alta"
    APROBAR_ALTA = "aprobar_alta"
    ADMINISTRAR_INFRAESTRUCTURA = "administrar_infraestructura"
    RESTABLECER_MFA = "restablecer_mfa"
    EMITIR_INVITACION = "emitir_invitacion"
    BLOQUEAR_CUENTA = "bloquear_cuenta"
    REVOCAR_SESION = "revocar_sesion"
    ROTAR_SECRETOS = "rotar_secretos"
    CONSULTAR_AUDITORIA = "consultar_auditoria"
    CONSULTAR_DECISIONES = "consultar_decisiones"
    VER_MIS_DATOS = "ver_mis_datos"
    EXPORTAR_MIS_DATOS = "exportar_mis_datos"
    CREAR_SOLICITUD_DATOS = "crear_solicitud_datos"
    CORREGIR_MIS_DATOS = "corregir_mis_datos"
    CONSULTAR_SOLICITUDES_DATOS = "consultar_solicitudes_datos"
    RESPONDER_SOLICITUD_DATOS = "responder_solicitud_datos"
    CAMBIAR_CONTRASENA = "cambiar_contrasena"
    VER_MIS_NOTIFICACIONES = "ver_mis_notificaciones"
    VER_ALERTAS = "ver_alertas"
    REVISAR_ALERTA = "revisar_alerta"
    DESISTIR_TRAMITE = "desistir_tramite"
    VER_INDICADORES_INSTITUCION = "ver_indicadores_institucion"


# Transiciones válidas de un trámite (espejo de siget.transicion en la base, que es la autoridad).
# CONTROL: AUTORIZACIÓN (PDP): el PDP no permite un cambio de estado fuera de este grafo (p. ej. saltar de Pendiente a Aprobado) y la base
# lo vuelve a rechazar; así un funcionario no puede resolver un trámite sin pasar por la tramitación ni reabrir uno ya resuelto.
TRANSICIONES = {
    "Pendiente": {"En Tramitacion", "Desistido"},
    "En Tramitacion": {"En Subsanacion", "Aprobado", "Rechazado", "Desistido"},
    "En Subsanacion": {"En Tramitacion", "Desistido"},
    "Aprobado": set(),
    "Rechazado": set(),
    "Desistido": set(),
}
# Destinos que solo toma la persona solicitante (migración 021: la base los rechaza si quien actualiza no es ella). El personal nunca los pone.
DESTINOS_DE_LA_PERSONA_SOLICITANTE = {"Desistido"}

# CONTROL: SEPARACIÓN DE FUNCIONES: cada rol de plataforma tiene un solo cometido (infraestructura, identidades, catálogo, seguridad,
# secretos, auditoría) y ninguno ve trámites ni tiene membresías en instituciones; nadie concentra la administración completa.
ROLES_PLATAFORMA = {
    "operador_infraestructura", "operador_identidades", "operador_catalogo",
    "operador_seguridad", "custodio_secretos", "auditor",
}


@dataclass(frozen=True)
class Sujeto:
    """Atributos de quien pide la acción. Inmutable (`frozen`): ninguna política puede alterarlos durante la decisión.

    Los arma `identidad.sujeto.construir_sujeto` con datos leídos de la base en cada petición, nunca del token ni de la solicitud."""

    id: int
    estado_cuenta: str = "activa"
    nivel_aseguramiento: int = 1
    mfa_verificado_en: Optional[datetime] = None
    rol_plataforma: str = "ninguno"
    # (institucion_id, rol), con rol en {funcionario, supervisor, coordinador_institucional}
    membresias: frozenset = frozenset()


@dataclass(frozen=True)
class Recurso:
    """Atributos del objeto sobre el que se actúa. Cada vista lo construye con datos de la base, no con lo que diga el cliente
    (si el cliente eligiera `solicitante_id` o `institucion_id`, podría hacerse pasar por el dueño del recurso)."""

    tipo: str  # tramite, documento, usuario, tipo_tramite, alta_institucion, alta_coordinador, ...
    institucion_id: Optional[int] = None
    solicitante_id: Optional[int] = None
    funcionario_asignado_id: Optional[int] = None
    estado: Optional[str] = None
    estado_destino: Optional[str] = None
    propuesto_por: Optional[int] = None
    # a quién va dirigido el trámite que se inicia: ciudadania, institucion (de una institución a otra) o ambas
    audiencia: str = "ciudadania"


@dataclass(frozen=True)
class Entorno:
    """Contexto de la petición: la hora y los parámetros de la política de segundo factor (vienen de la configuración)."""

    ahora: datetime
    mfa_reciente_minutos: int = 15
    mfa_ciudadano_obligatorio: bool = True


@dataclass(frozen=True)
class Decision:
    """Resultado del PDP: si se permite, qué política lo decidió y un motivo. Es lo que se registra en `decision_pdp`."""

    permitido: bool
    politica: str
    motivo: str = ""


# ----------------------------------------------------------------------------- utilidades

def _mfa_reciente(s: Sujeto, e: Entorno) -> bool:
    """CONTROL: SESIONES Y TOKENS: ¿verificó el segundo factor hace poco? Las acciones que cambian estado o datos sensibles lo
    exigen (autenticación escalonada): una sesión robada o abandonada ya no alcanza para ellas pasada la ventana configurada."""
    if s.mfa_verificado_en is None:
        return False
    return e.ahora - s.mfa_verificado_en <= timedelta(minutes=e.mfa_reciente_minutos)


def _roles_en(s: Sujeto, institucion_id: Optional[int]) -> set:
    """Roles del sujeto SOLO en esa institución: un rol en otra no cuenta (evita el acceso entre instituciones).
    Sin institución en el recurso no hay roles, de modo que una política que dependa del rol no se activa."""
    if institucion_id is None:
        return set()
    return {rol for (inst, rol) in s.membresias if inst == institucion_id}


def _es_ciudadano(s: Sujeto, e: Entorno) -> bool:
    """Persona sin rol de plataforma. Si el diseño exige MFA al ciudadano, debe haberlo activado."""
    if s.rol_plataforma != "ninguno":
        return False
    return (not e.mfa_ciudadano_obligatorio) or s.mfa_verificado_en is not None


def _sobre_su_tramite(s: Sujeto, r: Recurso) -> bool:
    """El trámite (o su documento) lo inició el propio sujeto: el vínculo que cierra el IDOR para la ciudadanía."""
    return r.tipo in {"tramite", "documento"} and r.solicitante_id == s.id


# ----------------------------------------------------------------------------- denegaciones

def _cuenta_activa(s, a, r, e):
    """CONTROL: AUTORIZACIÓN (PDP): una cuenta bloqueada o suspendida no puede nada, sea cual sea su rol. Corta de inmediato a una
    cuenta comprometida (bloqueo por el operador de seguridad o por intentos fallidos) aunque su sesión siga vigente."""
    if s.estado_cuenta != "activa":
        return Decision(False, "cuenta_no_activa", f"estado de la cuenta: {s.estado_cuenta}")


def _plataforma_sin_tramites(s, a, r, e):
    """CONTROL: SEPARACIÓN DE FUNCIONES: quien administra la plataforma (infraestructura, identidades, auditoría...) nunca lee ni
    toca trámites ni documentos de la ciudadanía; administrar el sistema no da acceso a los datos que el sistema protege."""
    if s.rol_plataforma != "ninguno" and r.tipo in {"tramite", "documento"}:
        return Decision(False, "plataforma_sin_acceso_a_tramites",
                        "los roles de plataforma no acceden a trámites ni a documentos")


def _conflicto_de_interes(s, a, r, e):
    """CONTROL: SEPARACIÓN DE FUNCIONES: un funcionario que también es solicitante no resuelve, reasigna ni escala su propio trámite
    (se aprobaría o aceleraría a sí mismo). La denegación va antes que cualquier permiso, así que ningún rol la salta."""
    if a in {Accion.CAMBIAR_ESTADO, Accion.REASIGNAR_TRAMITE, Accion.ESCALAR_TRAMITE} \
            and r.tipo == "tramite" and r.solicitante_id == s.id:
        return Decision(False, "conflicto_de_interes", "no se gestiona un trámite propio como funcionario")


def _control_dual(s, a, r, e):
    """CONTROL DUAL: quien propuso un alta (institución o coordinación) no puede aprobarla; hace falta una segunda persona. Evita que
    un solo operador, o una sola cuenta comprometida, cree instituciones o coordinaciones por su cuenta. La base lo impone también."""
    if a == Accion.APROBAR_ALTA and r.propuesto_por == s.id:
        return Decision(False, "control_dual", "quien propone un alta no puede aprobarla")


def _personal_no_inicia_en_su_institucion(s, a, r, e):
    """CONTROL: SEPARACIÓN DE FUNCIONES: el personal de una institución no inicia trámites ante ella misma: quien atiende no puede
    ser a la vez el solicitante (variante del conflicto de interés al crear el trámite)."""
    if a == Accion.CREAR_TRAMITE and r.tipo == "tramite" and _roles_en(s, r.institucion_id):
        return Decision(False, "personal_no_inicia_en_su_institucion",
                        "el personal de una institución no inicia trámites en su propia institución")


def _audiencia_no_corresponde(s, a, r, e):
    """CONTROL: AUTORIZACIÓN (PDP): cada tipo de trámite declara a quién va dirigido (ciudadanía, instituciones o ambas). El personal
    (quien tiene membresías) solo inicia los de institución a institución y la ciudadanía solo los suyos, aunque conozca el identificador."""
    if a != Accion.CREAR_TRAMITE or r.tipo != "tramite" or r.audiencia == "ambas":
        return None
    es_personal = bool(s.membresias)
    if (es_personal and r.audiencia == "ciudadania") or (not es_personal and r.audiencia == "institucion"):
        return Decision(False, "audiencia_no_corresponde",
                        f"este trámite es para {'la ciudadanía' if r.audiencia == 'ciudadania' else 'otras instituciones'}")


# CONTROL: AUTORIZACIÓN (PDP): se evalúan TODAS antes de los permisos y la primera que niega decide; ningún permiso las anula.
DENEGACIONES: list[Callable] = [_cuenta_activa, _plataforma_sin_tramites, _conflicto_de_interes, _control_dual,
                                _personal_no_inicia_en_su_institucion, _audiencia_no_corresponde]


# ----------------------------------------------------------------------------- permisos

def _ciudadano(s, a, r, e):
    """Política de la ciudadanía sobre lo SUYO.

    CONTROL: AUTORIZACIÓN (PDP): quién: una persona sin rol de plataforma y con segundo factor activado (`_es_ciudadano`). Qué: crear
    su trámite, ver o adjuntar documentos en sus trámites, responder una subsanación y desistir. Bajo qué atributo: el trámite o el
    documento tiene `solicitante_id` igual al id del sujeto. Por qué: lo ajeno no coincide, así que nunca hay un permiso que lo abra
    (evita que una persona vea o modifique trámites de otra). Desistir, que no se deshace, exige además segundo factor reciente."""
    if not _es_ciudadano(s, e):
        return None
    if a == Accion.CREAR_TRAMITE and r.tipo == "tramite" and r.solicitante_id == s.id:
        return Decision(True, "ciudadano_crea_su_tramite")
    if a in {Accion.VER_TRAMITE, Accion.ADJUNTAR_DOCUMENTO, Accion.VER_DOCUMENTO} and _sobre_su_tramite(s, r):
        return Decision(True, "ciudadano_sobre_lo_propio")
    if a == Accion.RESPONDER_SUBSANACION and r.tipo == "tramite" and r.solicitante_id == s.id:
        # Solo quien pidió el trámite, y sin segundo factor reciente (igual que adjuntar documentos): es la persona respondiendo
        # a la administración. Que el trámite esté «En Subsanacion» lo comprueba la vista (409) y la base lo impone (RLS y trigger).
        return Decision(True, "solicitante_responde_subsanacion")
    if a == Accion.DESISTIR_TRAMITE and r.tipo == "tramite" and r.solicitante_id == s.id and _mfa_reciente(s, e):
        # Solo quien pidió el trámite (sin rol de plataforma: lo exige `_es_ciudadano`) y con segundo factor reciente, porque no se deshace. Que el
        # trámite no esté ya resuelto lo comprueba la vista (409) y la base lo impone (transiciones, política RLS y disparadores de la 021).
        return Decision(True, "solicitante_desiste")


def _personal_de_tramites(s, a, r, e):
    """Política del personal que atiende trámites (funcionario y supervisor) sobre los de SU institución.

    CONTROL: AUTORIZACIÓN (PDP): quién: membresía vigente de funcionario o supervisor en `recurso.institucion_id` (una membresía en otra
    institución no cuenta). Ver: basta la membresía. Cambiar el trámite: exige segundo factor reciente (una sesión robada no resuelve
    trámites) y que la transición exista en TRANSICIONES; el supervisor cambia cualquiera de su institución y el funcionario solo
    los asignados a él o aún sin asignar. Reasignar y atender escalados: solo supervisión, porque redistribuye la carga de otras
    personas. El conflicto de interés (trámite propio) ya se negó antes."""
    roles = _roles_en(s, r.institucion_id)
    if r.tipo not in {"tramite", "documento"} or not roles & {"funcionario", "supervisor"}:
        return None
    if a in {Accion.VER_TRAMITE, Accion.VER_DOCUMENTO}:
        return Decision(True, "personal_ve_su_institucion")
    if not _mfa_reciente(s, e):
        return None  # las acciones que cambian el trámite exigen segundo factor reciente
    if a == Accion.CAMBIAR_ESTADO:
        # El destino debe ser una transición del grafo y no uno reservado a la persona solicitante (el personal no «desiste» por ella)
        destino_valido = (r.estado in TRANSICIONES and r.estado_destino in TRANSICIONES[r.estado]
                          and r.estado_destino not in DESTINOS_DE_LA_PERSONA_SOLICITANTE)
        if not destino_valido:
            return None
        if "supervisor" in roles:
            return Decision(True, "supervisor_cambia_estado")
        if r.funcionario_asignado_id in (None, s.id):
            return Decision(True, "funcionario_cambia_estado")
    if a in {Accion.REASIGNAR_TRAMITE, Accion.ESCALAR_TRAMITE} and "supervisor" in roles:
        return Decision(True, "supervisor_reasigna_o_atiende_escalados")


def _coordinador(s, a, r, e):
    """Política de la coordinación institucional.

    CONTROL: SEPARACIÓN DE FUNCIONES: la coordinación gestiona a las personas (equipo) y el catálogo de SU institución, con segundo
    factor reciente, pero ninguna política le da acceso a los trámites: administra quién atiende, no lo que se atiende. Lo
    mismo vale al revés: quien atiende trámites no gestiona personal (`_personal_de_tramites` no incluye estas acciones)."""
    if a not in {Accion.GESTIONAR_USUARIOS_INSTITUCION, Accion.GESTIONAR_CATALOGO_INSTITUCION}:
        return None
    if "coordinador_institucional" in _roles_en(s, r.institucion_id) and _mfa_reciente(s, e):
        return Decision(True, "coordinador_gestiona_su_institucion")


def _titular_de_sus_datos(s, a, r, e):
    """Los derechos sobre los propios datos (Ley 81): solo quien tiene perfil de persona (sin rol de plataforma) y solo sobre el suyo.
    Ver y pedir una solicitud no exigen segundo factor; exportar (lleva la cédula completa) y corregir, sí, reciente.
    Nombre, apellidos, cédula y nacimiento no se corrigen: van por solicitud."""
    if r.tipo != "perfil" or r.solicitante_id != s.id or s.rol_plataforma != "ninguno":
        return None
    if a == Accion.VER_MIS_DATOS:
        return Decision(True, "titular_consulta_sus_datos")
    if a == Accion.CREAR_SOLICITUD_DATOS:
        return Decision(True, "titular_pide_sobre_sus_datos")
    if a == Accion.EXPORTAR_MIS_DATOS and _mfa_reciente(s, e):
        return Decision(True, "titular_exporta_sus_datos")
    if a == Accion.CORREGIR_MIS_DATOS and _mfa_reciente(s, e):
        return Decision(True, "titular_corrige_sus_datos")


def _titular_de_su_cuenta(s, a, r, e):
    """Cambiar la propia contraseña: cualquier cuenta autenticada (incluidas las de plataforma, que es SU cuenta) y solo la suya,
    con segundo factor reciente: una sesión robada no alcanza para quedarse con la cuenta."""
    if a == Accion.CAMBIAR_CONTRASENA and r.tipo == "cuenta" and r.solicitante_id == s.id and _mfa_reciente(s, e):
        return Decision(True, "titular_cambia_su_contrasena")


def _titular_de_sus_notificaciones(s, a, r, e):
    """Leer y marcar las propias notificaciones: cualquier cuenta autenticada y activa (incluidas las de plataforma, que es SU cuenta) y
    solo las suyas. No exige segundo factor reciente: son avisos de lectura, y el detalle de cada trámite tiene sus propios controles."""
    if a == Accion.VER_MIS_NOTIFICACIONES and r.tipo == "notificacion" and r.solicitante_id == s.id:
        return Decision(True, "titular_ve_sus_notificaciones")


def _indicadores_de_la_institucion(s, a, r, e):
    """Las cifras agregadas de una institución (conteos y tiempos, sin datos de personas ni identificadores de trámites): solo la supervisión y la
    coordinación de ESA institución. No exige segundo factor reciente: es lectura de agregados y no cambia nada. La coordinación no ve trámites
    (la base se lo impide), pero sí estas cifras: salen de una función de la base que vuelve a comprobar el rol vigente."""
    if a == Accion.VER_INDICADORES_INSTITUCION and r.tipo == "indicadores"             and _roles_en(s, r.institucion_id) & {"supervisor", "coordinador_institucional"}:
        return Decision(True, "supervision_o_coordinacion_ve_indicadores")


_ACCIONES_POR_ROL_PLATAFORMA = {
    "operador_infraestructura": {Accion.ADMINISTRAR_INFRAESTRUCTURA},
    "operador_identidades": {Accion.PROPONER_ALTA, Accion.APROBAR_ALTA, Accion.RESTABLECER_MFA, Accion.EMITIR_INVITACION,
                             Accion.CONSULTAR_SOLICITUDES_DATOS, Accion.RESPONDER_SOLICITUD_DATOS},
    "operador_catalogo": {Accion.PROPONER_ALTA, Accion.APROBAR_ALTA},
    "operador_seguridad": {Accion.BLOQUEAR_CUENTA, Accion.REVOCAR_SESION, Accion.VER_ALERTAS, Accion.REVISAR_ALERTA},
    "custodio_secretos": {Accion.ROTAR_SECRETOS},
}
# CONTROL: SEPARACIÓN DE FUNCIONES: el operador de identidades solo da de alta coordinaciones y el de catálogo solo instituciones; ninguno
# puede crear el tipo de alta del otro. CONTROL DUAL: con `_control_dual` la propuesta y la aprobación son de personas distintas.
_ALTAS_POR_ROL = {"operador_identidades": "alta_coordinador", "operador_catalogo": "alta_institucion"}


def _operadores(s, a, r, e):
    """Política de los roles de plataforma (excepto el auditor), con segundo factor reciente.

    CONTROL: SEPARACIÓN DE FUNCIONES: cada rol solo puede las acciones de `_ACCIONES_POR_ROL_PLATAFORMA` (un operador de seguridad
    no administra identidades, un custodio no bloquea cuentas...). El nombre de la política incluye rol y acción para que la
    decisión registrada diga exactamente qué rol hizo qué. Los dos roles que proponen y aprueban altas pasan además por el control dual."""
    acciones = _ACCIONES_POR_ROL_PLATAFORMA.get(s.rol_plataforma)
    if acciones is None or a not in acciones or not _mfa_reciente(s, e):
        return None
    if a in {Accion.PROPONER_ALTA, Accion.APROBAR_ALTA} and r.tipo != _ALTAS_POR_ROL.get(s.rol_plataforma):
        return None  # cada operador solo gestiona el tipo de alta que le corresponde
    return Decision(True, f"{s.rol_plataforma}_{a.value}")


def _auditor(s, a, r, e):
    """CONTROL: AUDITORÍA INALTERABLE: política de quien vigila el registro. El auditor lee (nunca escribe): la auditoría, las decisiones y las alertas de seguridad. Nivel 3 y segundo factor reciente."""
    if s.rol_plataforma == "auditor" and a in {Accion.CONSULTAR_AUDITORIA, Accion.CONSULTAR_DECISIONES, Accion.VER_ALERTAS} \
            and s.nivel_aseguramiento >= 3 and _mfa_reciente(s, e):
        return Decision(True, "auditor_consulta")


# CONTROL: AUTORIZACIÓN (PDP): lista cerrada de políticas de permiso; basta una que permita. Una política nueva solo abre lo que dice su código.
PERMISOS: list[Callable] = [_ciudadano, _personal_de_tramites, _coordinador, _titular_de_sus_datos, _titular_de_su_cuenta, _titular_de_sus_notificaciones, _indicadores_de_la_institucion, _operadores, _auditor]


# ----------------------------------------------------------------------------- decisión

def decidir(sujeto: Sujeto, accion: Accion, recurso: Recurso, entorno: Entorno) -> Decision:
    """Devuelve siempre una decisión. Ante cualquier error, deniega (fail closed).

    CONTROL: AUTORIZACIÓN (PDP): punto único de decisión. Primero las denegaciones (anulan todo), luego los permisos, y si ninguno
    permite se niega por defecto: una acción que nadie contempló, o un atributo que falta, termina en denegación y no en permiso."""
    try:
        for regla in DENEGACIONES:
            resultado = regla(sujeto, accion, recurso, entorno)
            if resultado is not None:
                return resultado
        for regla in PERMISOS:
            resultado = regla(sujeto, accion, recurso, entorno)
            if resultado is not None and resultado.permitido:
                return resultado
        # CONTROL: AUTORIZACIÓN (PDP): denegación por defecto
        return Decision(False, "sin_regla_que_permita", "ninguna política permite la acción")
    except Exception as error:  # noqa: BLE001 - cualquier fallo del PDP se traduce en denegación
        # CONTROL: AUTORIZACIÓN (PDP): ante un error (dato inesperado, bug en una política) no se permite nada, y queda en el registro técnico
        registro.exception("Fallo del PDP: se deniega")
        return Decision(False, "fallo_del_pdp", type(error).__name__)
