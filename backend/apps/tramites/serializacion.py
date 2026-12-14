"""Entrada y salida de la API de trámites: funciones puras, sin base de datos.

Qué se muestra depende de quién mira. La persona que pidió el trámite ve la institución, el estado y las
fechas (la "unidad responsable" y la fase que reconoce la Ley 83 de 2012, Art. 4 num. 8); el personal de la
institución ve además los identificadores de las personas y el detalle interno. Nunca se muestra de más.

Controles: minimización de lo que se devuelve según quién mira (privacidad), validación estricta de ids y de paginación, y cálculo del
plazo en días hábiles de Panamá.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ESTADOS_VALIDOS = {"Pendiente", "En Tramitacion", "En Subsanacion", "Aprobado", "Rechazado", "Desistido"}
ESTADOS_FINALES = {"Aprobado", "Rechazado", "Desistido"}  # Desistido: la persona solicitante desistió (migración 021)
LIMITE_DEFECTO, LIMITE_MAXIMO = 20, 100
BIGINT_MAXIMO = 2**63 - 1
ZONA_PANAMA = ZoneInfo("America/Panama")


def entero_positivo(valor):
    """Un entero positivo de verdad: rechaza booleanos, textos, decimales y lo que no cabe en la base."""
    # CONTROL: VALIDACIÓN DE ENTRADAS: `bool` es subclase de `int` (True valdría 1) y los números gigantes desbordarían el bigint de la base: ambos se rechazan.
    if isinstance(valor, bool) or not isinstance(valor, int) or not 0 < valor <= BIGINT_MAXIMO:
        return None
    return valor


def texto(valor):
    """El valor solo si es un texto; cualquier otro tipo del JSON (número, lista, objeto) se trata como ausente."""
    return valor if isinstance(valor, str) else None


def paginacion(parametros):
    """`limite` y `desplazamiento` de la consulta. Devuelve (limite, desplazamiento) o None si son inválidos."""
    def leer(nombre, defecto, minimo, maximo):
        crudo = parametros.get(nombre)
        if crudo is None:
            return defecto
        # CONTROL: VALIDACIÓN DE ENTRADAS: solo dígitos ASCII (sin signo, decimales ni dígitos de otros alfabetos) y dentro de un rango fijo: no existe un límite «infinito».
        if not isinstance(crudo, str) or not crudo.isascii() or not crudo.isdigit():
            return None
        numero = int(crudo)
        return numero if minimo <= numero <= maximo else None

    limite = leer("limite", LIMITE_DEFECTO, 1, LIMITE_MAXIMO)
    desplazamiento = leer("desplazamiento", 0, 0, 1_000_000)
    if limite is None or desplazamiento is None:
        return None
    return limite, desplazamiento


def pagina_de(resultados, total, limite, desplazamiento):
    """Cuerpo de una página del listado: lo que pide la interfaz para paginar («Página X de Y») sin adivinar.
    `total` cuenta TODAS las filas que la persona puede ver con el filtro aplicado (la base ya filtra por filas), no solo las de la página."""
    return {"resultados": resultados, "total": total, "limite": limite, "desplazamiento": desplazamiento}


def sumar_dias_habiles(inicio, dias, feriados):
    """`inicio` más `dias` días hábiles (lunes a viernes que no son feriado), a la misma hora y en hora de Panamá.

    Se cuentan los días hábiles siguientes al de inicio: si se inicia un viernes, el primer día hábil es el lunes; si se
    inicia en fin de semana o feriado, se cuenta desde el siguiente día hábil. `feriados` es un conjunto de `date`.
    """
    if isinstance(dias, bool) or not isinstance(dias, int) or dias < 0:
        raise ValueError(f"el plazo debe ser un entero de días mayor o igual a cero: {dias!r}")
    local = inicio.astimezone(ZONA_PANAMA)
    fecha, restantes = local.date(), dias
    while restantes:
        fecha += timedelta(days=1)
        if fecha.weekday() < 5 and fecha not in feriados:
            restantes -= 1
    return datetime.combine(fecha, local.timetz())


def calcular_fecha_limite(ahora, sla_dias, feriados):
    """Plazo del trámite en días hábiles de Panamá (los feriados vienen de la tabla `feriado`)."""
    return sumar_dias_habiles(ahora, sla_dias, feriados)


def esta_vencido(fecha_limite, estado, ahora):
    """Un trámite está vencido si pasó su fecha límite y aún no tiene resolución final."""
    return fecha_limite is not None and estado not in ESTADOS_FINALES and fecha_limite < ahora


def _iso(valor):
    return valor.isoformat() if valor is not None else None


def tramite_a_dict(tramite, personal, ahora, detalle=False):
    """Un trámite para la respuesta de la API. `personal` decide cuánto se muestra; `detalle` agrega el contenido y la copia del formulario."""
    datos = {
        "id": tramite.pk,
        "tipo_tramite": {"id": tramite.tipo_tramite_id, "nombre": tramite.tipo_tramite.nombre},
        "institucion": {"id": tramite.institucion_id, "nombre": tramite.institucion.nombre},
        "estado": tramite.estado,
        "fecha_limite": _iso(tramite.fecha_limite),
        "vencido": esta_vencido(tramite.fecha_limite, tramite.estado, ahora),
        "escalado": tramite.escalado_en is not None,  # superó su plazo y lo atiende la supervisión
        "creado_en": _iso(tramite.creado_en),
    }
    # CONTROL: PRIVACIDAD: minimización por rol. El personal ve identificadores y sensibilidad; la persona solicitante solo ve si ya tiene a alguien asignado, no quién.
    if personal:
        datos.update(solicitante_id=tramite.solicitante_id, funcionario_asignado_id=tramite.funcionario_asignado_id,
                     sensibilidad=tramite.sensibilidad, escalado_en=_iso(tramite.escalado_en))
    else:
        datos["asignado"] = tramite.funcionario_asignado_id is not None  # quién, no: es dato del personal
    # CONTROL: PRIVACIDAD: el contenido (`datos`) solo va en el detalle, nunca en el listado.
    if detalle:  # el listado no lleva el contenido (pesa): solo el detalle y la exportación
        datos["datos"] = tramite.datos
        datos["formulario"] = tramite.formulario  # la copia del trámite, no la vigente del tipo: la coordinación puede haberlo cambiado después
    return datos


def datos_con_etiquetas(formulario, datos):
    """Lo que la persona respondió, en el orden del formulario y con las etiquetas de ESE formulario (la copia del trámite): una lista de
    `{id, etiqueta, tipo, valor}`. Solo los campos respondidos; lo que ya no está en el formulario no se inventa ni se muestra."""
    datos = datos if isinstance(datos, dict) else {}
    respondidos = []
    for campo in formulario if isinstance(formulario, list) else []:
        if isinstance(campo, dict) and campo.get("id") in datos:
            respondidos.append({"id": campo["id"], "etiqueta": campo.get("etiqueta", campo["id"]), "tipo": campo.get("tipo"), "valor": datos[campo["id"]]})
    return respondidos


def constancia_a_dict(tramite, documentos, ahora):
    """Constancia del trámite: lo que consta al pedirla, para quien lo presentó (los `datos` son los VIGENTES a `emitida_en`, no los del envío original). `documentos`: los adjuntos (solo sus nombres)."""
    return {
        "numero": tramite.pk,
        "tipo_tramite": {"id": tramite.tipo_tramite_id, "nombre": tramite.tipo_tramite.nombre},
        "institucion": {"id": tramite.institucion_id, "nombre": tramite.institucion.nombre},
        "presentado_en": _iso(tramite.creado_en),
        "fecha_limite": _iso(tramite.fecha_limite),
        "estado": tramite.estado,
        "datos": datos_con_etiquetas(tramite.formulario, tramite.datos),
        "documentos": [{"id": d.pk, "nombre": d.nombre} for d in documentos],
        "emitida_en": _iso(ahora),
    }


def _motivo_de(atributos):
    """El motivo guardado en `atributos`, solo si es un texto (los atributos son JSON libre: no se confía en su forma)."""
    motivo = atributos.get("motivo") if isinstance(atributos, dict) else None
    return motivo if isinstance(motivo, str) else None


def _motivo_para_la_persona(evento):
    """La persona que pidió el trámite lee el motivo solo cuando es para ella: al rechazarlo, al pedirle una subsanación, al cerrarla
    (la respuesta de ella misma o el cierre del personal, ambos En Subsanacion -> En Tramitacion) y al desistir (son sus propias palabras).
    El resto de los motivos son comentarios internos del personal (y texto libre que podría llevar datos de terceros): no se le muestran."""
    # CONTROL: PRIVACIDAD: la persona solo lee motivos de cambios de estado que le conciernen; los comentarios internos y los de otras acciones no salen.
    if evento.accion != "cambio_estado":
        return None
    destino_para_ella = evento.estado_nuevo in {"Rechazado", "En Subsanacion", "Desistido"}
    cierre_de_subsanacion = evento.estado_anterior == "En Subsanacion" and evento.estado_nuevo == "En Tramitacion"
    return _motivo_de(evento.atributos) if destino_para_ella or cierre_de_subsanacion else None


def evento_a_dict(evento, personal):
    datos = {
        "id": evento.pk, "accion": evento.accion, "estado_anterior": evento.estado_anterior,
        "estado_nuevo": evento.estado_nuevo, "institucion_id": evento.institucion_id, "creado_en": _iso(evento.creado_en),
        # Del resto de `atributos` solo se ve el motivo (el personal, todos; la persona, los de las transiciones que le conciernen)
        "motivo": _motivo_de(evento.atributos) if personal else _motivo_para_la_persona(evento),
    }
    # CONTROL: PRIVACIDAD: el personal ve además quién actuó y los atributos completos; la persona solicitante, ninguno de los dos.
    if personal:
        datos.update(actor_id=evento.actor_id, atributos=evento.atributos)
    return datos
