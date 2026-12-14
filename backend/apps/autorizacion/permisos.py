"""Clases de permiso de DRF y la función `autorizar`, que usan las vistas para consultar al PDP.

Es el pegamento entre las vistas y el motor de decisión (`pdp.py`): arma el sujeto y el entorno, decide, REGISTRA la decisión y
convierte una negativa en 403.

CONTROL: AUTORIZACIÓN (PDP): denegación por defecto en toda la API (`DenegarPorDefecto`), decisión por política y fallo cerrado: si no se
puede decidir o registrar, se niega.
CONTROL: AUDITORÍA INALTERABLE: cada decisión, permitida o negada, se escribe en `decision_pdp` (tabla de solo inserción) por una
conexión propia, de modo que ninguna acción permitida queda sin evidencia y las negadas sobreviven al rollback de la petición.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.permissions import BasePermission

from apps.autorizacion.pdp import Entorno, decidir
from apps.nucleo.errores import AccesoDenegado

registro = logging.getLogger("siget.pdp")


class DenegarPorDefecto(BasePermission):
    """Permiso por defecto de toda la API: niega. Una vista debe declarar explícitamente cómo se autoriza.

    CONTROL: AUTORIZACIÓN (PDP): denegación por defecto. Es el valor de `DEFAULT_PERMISSION_CLASSES`: si alguien agrega una vista y se
    olvida de declarar su permiso, queda cerrada en lugar de abierta (evita exponer un endpoint por descuido)."""

    message = "Acceso denegado: ninguna política lo permite."

    def has_permission(self, request, view):
        return False


def _membresias(usuario):
    """Las membresías de la persona, memorizadas durante la petición (varias consultas al PDP no repiten la consulta).

    CONTROL: AUTORIZACIÓN (PDP): salen de la base en cada petición (solo las vigentes, ver `MembresiasVigentes`) y no del token: una
    revocación o un cambio de rol surte efecto de inmediato, no cuando caduque la sesión. La memoria dura una sola petición."""
    from apps.identidad.models import Membresia

    memoria = getattr(usuario, "_membresias_memorizadas", None)
    if memoria is None:
        memoria = list(Membresia.objects.filter(usuario=usuario))
        usuario._membresias_memorizadas = memoria
    return memoria


def _registrar_decision(actor_id, accion, recurso, decision):
    """Guarda la decisión por una conexión aparte, en autocommit: una decisión negada hace que DRF revierta la
    transacción de la petición y, sin esto, se perdería justo el registro más importante.

    CONTROL: AUDITORÍA INALTERABLE: escribe en `decision_pdp`, que es de solo inserción (el modelo y la base lo impiden), y guarda
    quién, qué acción, sobre qué recurso, la política que decidió y el motivo, para poder reconstruir y detectar abusos después.
    CONTROL: AUTORIZACIÓN (PDP): registro de decisiones. La conexión `decisiones` es aparte de la de la petición (ver `settings.py`)."""
    from apps.auditoria.models import DecisionPdp

    DecisionPdp(
        actor_id=actor_id, accion=accion.value, recurso=recurso.tipo, permitido=decision.permitido, politica=decision.politica,
        atributos={"motivo": decision.motivo, "institucion_id": recurso.institucion_id},
    ).save(using="decisiones")


def evaluar(usuario, accion, recurso, registrar_permitidas=True):
    """Decide y REGISTRA la decisión. Si no se puede decidir o registrar, devuelve una denegación: no debe haber
    ninguna acción permitida sin su evidencia.

    `registrar_permitidas=False` es una excepción EXPLÍCITA y de uso acotado: solo para lecturas de fondo y repetitivas sobre lo propio
    (la consulta periódica de la campana de notificaciones), que dejarían una decisión «permitida» por minuto por pestaña sin valor de
    auditoría. Las denegaciones se registran SIEMPRE y las escrituras no deben usarla. Ver runbook 42.

    CONTROL: AUTORIZACIÓN (PDP): decidir y registrar van juntos; si cualquiera de los dos falla se devuelve una denegación («fallo
    cerrado»), porque permitir sin dejar evidencia rompería la trazabilidad."""
    from apps.autorizacion.pdp import Decision
    from apps.identidad.sujeto import construir_sujeto

    try:
        sujeto = construir_sujeto(usuario, _membresias(usuario))
        entorno = Entorno(ahora=timezone.now(), mfa_reciente_minutos=settings.SIGET_MFA_RECIENTE_MINUTOS,
                          mfa_ciudadano_obligatorio=settings.SIGET_MFA_CIUDADANO_OBLIGATORIO)
        decision = decidir(sujeto, accion, recurso, entorno)
        # CONTROL: AUDITORÍA INALTERABLE: las denegaciones NO se pueden omitir nunca; solo las lecturas permitidas de fondo pueden
        # (para que los intentos de acceso indebido, que son lo que interesa detectar, siempre queden registrados)
        if registrar_permitidas or not decision.permitido:
            _registrar_decision(usuario.pk, accion, recurso, decision)
        return decision
    except Exception:  # noqa: BLE001 - sin decisión registrada no se permite nada
        # CONTROL: AUTORIZACIÓN (PDP): fallo cerrado
        registro.exception("No se pudo decidir o registrar la decisión de acceso: se deniega")
        return Decision(False, "fallo_del_pdp", "no se pudo decidir o registrar")


def _mfa_reciente(usuario):
    """CONTROL: SESIONES Y TOKENS: mismo criterio que el del PDP, pero sobre el modelo. Solo sirve para la pista de reautenticación
    de `autorizar`; no decide ningún acceso (eso lo hace `pdp._mfa_reciente`)."""
    if not usuario.mfa_activo or usuario.mfa_verificado_en is None:
        return False
    return timezone.now() - usuario.mfa_verificado_en <= timedelta(minutes=settings.SIGET_MFA_RECIENTE_MINUTOS)


def autorizar(request, accion, recurso, registrar_permitidas=True):
    """Consulta al PDP; si no permite, lanza 403 (`registrar_permitidas`: ver `evaluar`; las denegaciones siempre se registran). El mensaje es siempre el mismo: no explica qué regla falló.

    Única pista que se da: si la persona tiene segundo factor pero hace rato que no lo verifica, se sugiere
    reautenticarse (es lo que la interfaz necesita para pedirle el código y reintentar).

    CONTROL: AUTORIZACIÓN (PDP): el cuerpo del 403 no dice qué política negó ni si el recurso existe; así un atacante no usa las
    respuestas para averiguar qué reglas hay ni qué identificadores son válidos.
    """
    usuario = request.user.usuario
    decision = evaluar(usuario, accion, recurso, registrar_permitidas=registrar_permitidas)
    if not decision.permitido:
        raise AccesoDenegado({
            "codigo": "acceso_denegado", "detalle": "No tienes autorización para esta operación.",
            "reautenticacion_sugerida": bool(usuario.mfa_activo and not _mfa_reciente(usuario)),
        })
    return decision


class PermisoPDP(BasePermission):
    """La vista declara `accion_pdp` (una `Accion`) y `recurso_pdp(request)` (devuelve un `Recurso`).

    Sin esa declaración explícita se niega. Úsese para vistas de un solo recurso conocido antes de ejecutarlas;
    las demás llaman a `autorizar` dentro de la vista, después de cargar el recurso.

    CONTROL: AUTORIZACIÓN (PDP): denegación por defecto (sin `accion_pdp` o `recurso_pdp` no pasa nada) y fallo cerrado si el recurso no
    se puede construir.
    CONTROL: SESIONES Y TOKENS: solo vale un token de alcance completo; los de alcance limitado (p. ej. el que solo permite enrolar el
    segundo factor) no sirven para operar la API.
    """

    message = "Acceso denegado."

    def has_permission(self, request, view):
        principal = request.user
        if principal is None or getattr(principal, "claims", None) is None or principal.claims.scope != "completo":
            return False
        accion = getattr(view, "accion_pdp", None)
        construir_recurso = getattr(view, "recurso_pdp", None)
        if accion is None or construir_recurso is None:
            return False
        try:
            recurso = construir_recurso(request)
        except Exception:  # noqa: BLE001
            registro.exception("No se pudo construir el recurso: se deniega")
            return False
        return evaluar(principal.usuario, accion, recurso).permitido
