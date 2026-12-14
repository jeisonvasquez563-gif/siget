"""Gestión del equipo de una institución: la coordinación asigna y quita personal (funcionarios y supervisores).

CONTROL: SEPARACIÓN DE FUNCIONES: quien administra a las personas (la coordinación) no atiende trámites, y quien los atiende no se asigna
roles; nadie modifica su propio acceso. CONTROL: AUDITORÍA INALTERABLE: cada cambio del equipo deja un evento de seguridad.

Reglas (las impone el PDP en la vista y, debajo, la base de datos):
- Solo la coordinación de ESA institución, con segundo factor reciente. Nadie se asigna ni se quita a sí mismo.
- La coordinación no gestiona coordinaciones: esas las da de alta la plataforma con control dual.
- Quitar a alguien es REVOCAR su membresía (no se borra): queda quién dio el acceso y quién lo quitó. Surte efecto de inmediato
  porque cada petición vuelve a leer las membresías vigentes.
- No se puede quitar a quien aún tiene trámites abiertos asignados: la coordinación no ve trámites (seguridad por filas), así que
  solo recibe un conteo de una función de la base y debe pedirle a supervisión que los reasigne primero.
"""
from django.db import connection, transaction
from django.utils import timezone

from apps.autenticacion.servicio import Resultado, registrar_evento
from apps.catalogo.models import Institucion

from .models import Membresia, Usuario

ROLES_GESTIONABLES = ("funcionario", "supervisor")


def rol_valido(rol) -> bool:
    """CONTROL: VALIDACIÓN DE ENTRADAS: lista blanca del rol que llega en el cuerpo de la petición (y que además debe ser un `str`).

    CONTROL: SEPARACIÓN DE FUNCIONES: «coordinador_institucional» no está en la lista, así que por esta vía nadie crea coordinaciones."""
    return isinstance(rol, str) and rol in ROLES_GESTIONABLES


def otro_rol(rol):
    return "supervisor" if rol == "funcionario" else "funcionario"


def dar_rol(persona, institucion, rol, por):
    """Crea la membresía o reactiva una revocada (la clave primaria es persona + institución + rol).

    Queda `asignado_por` con quien dio el acceso. La base impide que `por` sea la misma persona (nadie se asigna a sí mismo)."""
    fila = Membresia.todas.filter(usuario=persona, institucion=institucion, rol=rol).first()
    if fila is None:
        Membresia.todas.create(usuario=persona, institucion=institucion, rol=rol, asignado_por=por)
    elif fila.revocada_en is not None:
        Membresia.todas.filter(usuario=persona, institucion=institucion, rol=rol).update(revocada_en=None, revocada_por=None, asignado_por=por)


def _revocar(persona, institucion, roles, por):
    """Revoca (no borra): el acceso se corta en la siguiente petición y queda quién lo quitó y cuándo."""
    Membresia.objects.filter(usuario=persona, institucion=institucion, rol__in=roles).update(revocada_en=timezone.now(), revocada_por=por)


def tramites_abiertos(persona_id, institucion_id) -> int:
    """Solo un número: la función de la base no devuelve nada más (la coordinación no ve trámites).

    CONTROL: SEGURIDAD POR FILAS (RLS): la coordinación no puede leer la tabla de trámites (la base se lo impide), así que consulta esta
    función de la base (SECURITY DEFINER, migración 011) que expone únicamente el conteo y nada que identifique al solicitante."""
    with connection.cursor() as c:
        c.execute("select siget.tramites_abiertos_de(%s, %s)", [persona_id, institucion_id])
        return c.fetchone()[0]


def _contexto(institucion_id):
    """Busca la institución; un identificador que no existe se responde igual que uno que no corresponde (sin pistas)."""
    return Institucion.objects.filter(pk=institucion_id).first()


def agregar(coordinador, institucion_id, username, rol, ip):
    """Da a una persona activa el rol de funcionario o supervisor en la institución de la coordinación.

    CONTROL: VALIDACIÓN DE ENTRADAS: el rol, el nombre de usuario y el estado de la cuenta se comprueban antes de escribir.
    CONTROL: SEPARACIÓN DE FUNCIONES: rechaza al propio coordinador (`no_a_si_mismo`) y a las cuentas de plataforma, que no pueden ser
    personal de una institución."""
    institucion = _contexto(institucion_id)
    if institucion is None:
        return Resultado(False, "no_existe")
    if not rol_valido(rol):
        return Resultado(False, "datos_invalidos", detalle={"errores": ["el rol debe ser «funcionario» o «supervisor»"]})
    username = username.strip().lower() if isinstance(username, str) else ""
    persona = Usuario.objects.filter(username=username).first() if username else None
    errores = []
    if persona is None:
        errores.append("no existe esa persona")
    elif persona.pk == coordinador.pk:
        # CONTROL: SEPARACIÓN DE FUNCIONES: nadie se otorga acceso a sí mismo
        return Resultado(False, "no_a_si_mismo")
    elif persona.rol_plataforma != "ninguno":
        errores.append("una cuenta de plataforma no puede ser personal de una institución")
    elif persona.estado_cuenta != "activa":
        errores.append("la cuenta no está activa")
    elif Membresia.objects.filter(usuario=persona, institucion=institucion, rol=rol).exists():
        errores.append(f"ya es {rol} de esta institución")
    if errores:
        return Resultado(False, "datos_invalidos", detalle={"errores": errores})
    with transaction.atomic():
        dar_rol(persona, institucion, rol, coordinador)
        # CONTROL: AUDITORÍA INALTERABLE: el alta y su registro van en la misma transacción; no hay cambio de acceso sin evento
        registrar_evento(coordinador.pk, "equipo_miembro_agregado", ip, {"objetivo": persona.pk, "institucion": institucion.pk, "rol": rol})
    return Resultado(True, "miembro_agregado")


def cambiar_rol(coordinador, institucion_id, persona_id, rol_nuevo, ip):
    """Pasa a una persona de funcionario a supervisor o al revés: da el nuevo rol y revoca el anterior en una sola transacción.

    CONTROL: SEPARACIÓN DE FUNCIONES: nadie cambia su propio rol, y solo se cambia a quien ya es personal con el otro rol."""
    institucion = _contexto(institucion_id)
    persona = Usuario.objects.filter(pk=persona_id).first()
    if institucion is None or persona is None:
        return Resultado(False, "no_existe")
    if not rol_valido(rol_nuevo):
        return Resultado(False, "datos_invalidos", detalle={"errores": ["el rol debe ser «funcionario» o «supervisor»"]})
    if persona.pk == coordinador.pk:
        # CONTROL: SEPARACIÓN DE FUNCIONES: nadie cambia su propio rol
        return Resultado(False, "no_a_si_mismo")
    if not Membresia.objects.filter(usuario=persona, institucion=institucion, rol=otro_rol(rol_nuevo)).exists():
        return Resultado(False, "no_corresponde")  # no es personal con el otro rol
    with transaction.atomic():
        dar_rol(persona, institucion, rol_nuevo, coordinador)
        _revocar(persona, institucion, [otro_rol(rol_nuevo)], coordinador)
        # CONTROL: AUDITORÍA INALTERABLE: queda de qué rol a qué rol y quién lo hizo
        registrar_evento(coordinador.pk, "equipo_rol_cambiado", ip, {"objetivo": persona.pk, "institucion": institucion.pk, "de": otro_rol(rol_nuevo), "a": rol_nuevo})
    return Resultado(True, "rol_cambiado")


def quitar(coordinador, institucion_id, persona_id, ip):
    """Revoca el acceso de una persona del personal. Se niega si aún tiene trámites abiertos asignados.

    CONTROL: SEPARACIÓN DE FUNCIONES: nadie se quita a sí mismo, y la coordinación solo gestiona funcionarios y supervisores.
    Se exige la reasignación previa para no dejar trámites de ciudadanos huérfanos, sin alguien que los atienda."""
    institucion = _contexto(institucion_id)
    persona = Usuario.objects.filter(pk=persona_id).first()
    if institucion is None or persona is None:
        return Resultado(False, "no_existe")
    if persona.pk == coordinador.pk:
        # CONTROL: SEPARACIÓN DE FUNCIONES: nadie se quita a sí mismo
        return Resultado(False, "no_a_si_mismo")
    roles = list(Membresia.objects.filter(usuario=persona, institucion=institucion, rol__in=ROLES_GESTIONABLES).values_list("rol", flat=True))
    if not roles:
        return Resultado(False, "no_corresponde")
    abiertos = tramites_abiertos(persona.pk, institucion.pk)
    if abiertos:
        return Resultado(False, "tiene_tramites_abiertos", detalle={"tramites_abiertos": abiertos})
    with transaction.atomic():
        _revocar(persona, institucion, roles, coordinador)
        # CONTROL: AUDITORÍA INALTERABLE: la revocación y su evento son atómicos
        registrar_evento(coordinador.pk, "equipo_miembro_quitado", ip, {"objetivo": persona.pk, "institucion": institucion.pk, "roles": sorted(roles)})
    return Resultado(True, "miembro_quitado")
