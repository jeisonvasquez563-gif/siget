"""Qué módulos de la plataforma le corresponden a cada persona.

Es solo la ayuda para armar el menú: la interfaz NUNCA decide qué se puede hacer. Cada petición vuelve a pasar por el
PDP y por la base (RLS), así que un módulo mostrado de más no abre ningún acceso. Python puro, sin base de datos.

CONTROL: AUTORIZACIÓN (PDP): este módulo NO es un control de acceso, y está dicho a propósito: ocultar una opción del menú no protege
nada. La autorización real ocurre en `pdp.py` en cada petición. Aquí solo se refleja la separación de funciones para no mostrarle a
cada persona opciones que de todos modos le serían denegadas.
"""
DISPONIBLE, PROXIMAMENTE = "disponible", "proximamente"

CATALOGO = {
    "mis_tramites": ("Mis trámites", "Consulta el estado y el historial de los trámites que iniciaste.", DISPONIBLE),
    "nuevo_tramite": ("Iniciar un trámite", "Elige una institución y un trámite del catálogo.", DISPONIBLE),
    "directorio": ("Directorio", "Instituciones y los trámites que ofrecen: plazo, documentos necesarios y qué pasa después.", DISPONIBLE),
    "bandeja": ("Bandeja de la institución", "Trámites de tu institución: revisarlos y cambiar su estado.", DISPONIBLE),
    "supervision": ("Supervisión", "Reasigna trámites y atiende los escalados de tu institución.", DISPONIBLE),
    "equipo": ("Equipo de la institución", "Personal y roles de tu institución.", DISPONIBLE),
    "indicadores": ("Indicadores", "Cifras de tu institución: trámites por estado, vencidos, escalados, tiempo de resolución y carga por funcionario.", DISPONIBLE),
    "catalogo_institucion": ("Catálogo de la institución", "Los trámites que ofrece tu institución: crea, edita, activa o desactiva, y consulta quién cambió qué.", DISPONIBLE),
    "mis_documentos": ("Mis documentos", "Todos los documentos que adjuntaste en tus trámites, con su descarga y el enlace a cada trámite.", DISPONIBLE),
    "mis_datos": ("Mis datos", "Consulta, corrige y descarga tus datos personales (Ley 81) y envía solicitudes sobre ellos.", DISPONIBLE),
    "seguridad": ("Mi seguridad", "Tu rol, tus instituciones, tu segundo factor y lo que Zero Trust te permite.", DISPONIBLE),
    "mfa": ("Segundo factor (MFA)", "Cómo se protege tu cuenta con un código que cambia cada 30 segundos, y tu actividad reciente.", DISPONIBLE),
    "prueba_acceso": ("Acceso a trámites", "Comprueba en vivo que tu rol de plataforma no puede ver trámites.", DISPONIBLE),
    "consola_infraestructura": ("Infraestructura", "Estado de la base de datos y del servicio, y vencimiento del certificado (solo lectura).", DISPONIBLE),
    "consola_identidades": ("Identidades", "Restablece contraseñas y segundo factor, y da de alta a las coordinadoras con control dual.", DISPONIBLE),
    "consola_catalogo": ("Catálogo", "Alta de instituciones con control dual.", DISPONIBLE),
    "consola_seguridad": ("Respuesta a incidentes", "Bloquea cuentas, revoca sesiones, mira los eventos de seguridad y revisa las alertas.", DISPONIBLE),
    "consola_secretos": ("Custodia de secretos", "Registra la rotación de secretos y avisa cuándo toca.", DISPONIBLE),
    "ayuda": ("Ayuda", "Preguntas frecuentes en lenguaje llano: trámites, estados, segundo factor, tus datos y, si atiendes trámites, la bandeja.", DISPONIBLE),
    "auditoria": ("Auditoría", "Consulta del registro inalterable de eventos y de decisiones de acceso, y de las alertas de seguridad.", DISPONIBLE),
}

# CONTROL: SEPARACIÓN DE FUNCIONES: cada rol de plataforma ve únicamente su consola (la misma partición que impone el PDP).
_POR_ROL_PLATAFORMA = {
    "operador_infraestructura": ["consola_infraestructura"],
    "operador_identidades": ["consola_identidades"],
    "operador_catalogo": ["consola_catalogo"],
    "operador_seguridad": ["consola_seguridad"],
    "custodio_secretos": ["consola_secretos"],
    "auditor": ["auditoria"],
}


# Todas las personas pueden ver su propia seguridad y cómo funciona el segundo factor (transparencia)
_TRANSPARENCIA = ["seguridad", "mfa"]


def _entrada(identificador):
    nombre, descripcion, estado = CATALOGO[identificador]
    return {"id": identificador, "nombre": nombre, "descripcion": descripcion, "estado": estado}


def modulos_para(rol_plataforma, roles_en_instituciones):
    """Lista de módulos del menú de una persona. `roles_en_instituciones`: los roles (texto) que la persona tiene en cualquier institución.

    Un rol de plataforma devuelve solo su consola; el resto se arma con los roles de institución, sin sumar nada a lo que el PDP permite."""
    if rol_plataforma != "ninguno":
        # Un rol de plataforma excluye al resto (lo impone la base): sin trámites, solo su consola
        ids = _POR_ROL_PLATAFORMA.get(rol_plataforma, []) + ["prueba_acceso", *_TRANSPARENCIA, "ayuda"]
        return [_entrada(i) for i in ids]
    roles = set(roles_en_instituciones)
    ids = ["mis_tramites", "nuevo_tramite", "directorio", "mis_datos", "mis_documentos"]  # las cuentas de plataforma no tienen perfil de persona ni trámites propios: no los ven
    if roles & {"funcionario", "supervisor"}:
        ids.append("bandeja")
    if "supervisor" in roles:
        ids.append("supervision")
    if roles & {"supervisor", "coordinador_institucional"}:
        ids.append("equipo")
    if "coordinador_institucional" in roles:
        ids.append("catalogo_institucion")  # solo la coordinación gestiona el catálogo; el PDP lo vuelve a decidir en cada petición
    if roles & {"supervisor", "coordinador_institucional"}:
        ids.append("indicadores")  # la coordinación tampoco ve trámites, pero sí las cifras agregadas; el PDP y la base lo vuelven a decidir
    ids.extend(_TRANSPARENCIA)
    ids.append("ayuda")
    return [_entrada(i) for i in ids]
