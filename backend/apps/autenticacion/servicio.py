"""Lógica de autenticación que usa la base de datos.

Los fallos esperados (contraseña mala, código inválido, cuenta bloqueada) NO se lanzan como excepciones:
se devuelven en un `Resultado`. Así los contadores de intentos y los eventos de seguridad se guardan
aunque la petición termine en 401 (una excepción de DRF revertiría la transacción y se perdería el
registro del intento).
"""
import hashlib
import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Optional

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.catalogo.models import Institucion
from apps.identidad.models import Membresia, Perfil, Usuario

from . import bloqueo, canales, contrasenas, derechos, mfa, perfil, politica_sesion, restablecimiento, tokens
from .models import EventoSeguridad, Invitacion, Restablecimiento, Sesion

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,31}$")
ROLES_CON_MFA_SIEMPRE = {"funcionario", "supervisor", "coordinador_institucional"}


@dataclass
class Resultado:
    ok: bool
    codigo: str = ""
    access: str = ""
    refresh: str = ""
    scope: str = ""
    expira_en: int = 0
    detalle: dict = field(default_factory=dict)


def registrar_evento(actor_id, evento, ip, detalle=None):
    EventoSeguridad.objects.create(actor_id=actor_id, evento=evento, ip=ip, detalle=detalle or {})


def _huella(texto: str) -> str:
    return hashlib.sha256((texto or "").encode("utf-8")).hexdigest()[:12]


def mfa_obligatorio(usuario, roles_membresia) -> bool:
    """El personal de las instituciones y los roles de plataforma siempre; el ciudadano según la configuración."""
    if usuario.rol_plataforma != "ninguno":
        return True
    if set(roles_membresia) & ROLES_CON_MFA_SIEMPRE:
        return True
    return settings.SIGET_MFA_CIUDADANO_OBLIGATORIO


def _scope_para(usuario) -> str:
    roles = list(Membresia.objects.filter(usuario=usuario).values_list("rol", flat=True))
    pendiente = mfa_obligatorio(usuario, roles) and not usuario.mfa_activo
    return tokens.SCOPE_ENROLAR_MFA if pendiente else tokens.SCOPE_COMPLETO


def _crear_sesion(usuario, scope, ip, ahora, evento, vencimiento_anterior=None) -> Resultado:
    refresh = tokens.nuevo_refresh()
    expira = ahora + timedelta(seconds=settings.SIGET_REFRESH_TTL_SEGUNDOS)
    if vencimiento_anterior is not None:
        expira = politica_sesion.vencimiento_heredado(vencimiento_anterior, ahora, settings.SIGET_REFRESH_TTL_SEGUNDOS)
    sesion = Sesion.objects.create(usuario=usuario, refresh_hash=tokens.hash_refresh(refresh), ip=ip, expira_en=expira)
    access = tokens.emitir_access(settings.SIGET_JWT_KEY, usuario.pk, sesion.pk, scope, ahora,
                                  settings.SIGET_ACCESS_TTL_SEGUNDOS, settings.SIGET_EMISOR)
    registrar_evento(usuario.pk, evento, ip, {"scope": scope, "sesion": str(sesion.pk)})
    return Resultado(True, evento, access=access, refresh=refresh, scope=scope, expira_en=settings.SIGET_ACCESS_TTL_SEGUNDOS)


# CONTROL DE INTENTOS FALLIDOS: cuántos bloqueos lleva la cuenta, para elegir el escalón del próximo (5, 15 o 60 minutos; ver bloqueo.py)
def _bloqueos_recientes(usuario_id, ahora) -> int:
    """Bloqueos de la cuenta desde su último inicio de sesión exitoso (con tope de 24 h): define el escalón del próximo."""
    desde = ahora - bloqueo.MEMORIA
    ultimo_ok = (EventoSeguridad.objects.filter(actor_id=usuario_id, evento="login_ok")
                 .order_by("-creado_en").values_list("creado_en", flat=True).first())
    if ultimo_ok is not None and ultimo_ok > desde:
        desde = ultimo_ok
    return EventoSeguridad.objects.filter(actor_id=usuario_id, evento="cuenta_bloqueada", creado_en__gt=desde).count()


# CONTROL DE INTENTOS FALLIDOS: cada contraseña o código incorrecto pasa por aquí. Suma 1 al contador; al 3.º fallo bloquea la cuenta
# (bloqueo.tras_fallo) y deja el evento «cuenta_bloqueada» en la bitácora de seguridad (inalterable).
def _registrar_fallo(usuario, ip, ahora, motivo, evento="login_fallido") -> Resultado:
    """Cuenta el fallo para el bloqueo progresivo. `evento` solo cambia cómo se llama en la bitácora (el cambio de contraseña
    desde la sesión usa `cambio_contrasena_fallido`); el conteo y el bloqueo son los mismos."""
    previos = _bloqueos_recientes(usuario.pk, ahora) if usuario.intentos_fallidos + 1 >= bloqueo.MAX_INTENTOS else 0
    intentos, hasta = bloqueo.tras_fallo(usuario.intentos_fallidos, ahora, previos)
    Usuario.objects.filter(pk=usuario.pk).update(intentos_fallidos=intentos, bloqueado_hasta=hasta)
    registrar_evento(usuario.pk, evento, ip, {"motivo": motivo, "bloqueada": hasta is not None})
    if hasta is not None:
        registrar_evento(usuario.pk, "cuenta_bloqueada", ip, {"hasta": hasta.isoformat(), "minutos": int((hasta - ahora).total_seconds() // 60), "bloqueos_previos": previos})
    return Resultado(False, "credenciales_invalidas")


# --------------------------------------------------------------------------- registro e inicio de sesión

def registrar_usuario(username, password, ip, datos_personales=None, hoy=None, invitacion=None, modo=None, ahora=None,
                      acepta_aviso=None) -> Resultado:
    """Crea la cuenta y su perfil en una sola transacción: o quedan las dos cosas o ninguna.

    Según SIGET_REGISTRO: «cerrado» no crea cuentas; «invitacion» exige un código vigente, que se gasta en la MISMA transacción
    en que se crea la cuenta (si algo falla, el código sigue sirviendo). Los datos se validan ANTES que el código, así un error
    de formulario no gasta la invitación. Cualquier problema con el código responde lo mismo («invitación inválida»).

    `acepta_aviso` debe ser exactamente `True`: la persona leyó el aviso de privacidad (Ley 81). Se guarda la versión y la hora.
    Se valida con el resto de los datos, antes que la invitación."""
    modo = modo or settings.SIGET_REGISTRO
    ahora = ahora or timezone.now()
    if modo == "cerrado":
        registrar_evento(None, "registro_rechazado", ip, {"motivo": "registro_cerrado"})
        return Resultado(False, "registro_cerrado")
    username = (username or "").strip().lower() if isinstance(username, str) else ""
    errores = []
    if not USERNAME_RE.match(username):
        errores.append("el usuario debe tener de 3 a 32 caracteres: minúsculas, números, punto, guion o guion bajo")
    errores += contrasenas.errores_de_contrasena(password, username)
    perfil_datos, errores_perfil = perfil.validar(datos_personales if isinstance(datos_personales, dict) else {}, hoy or timezone.localdate())
    errores += errores_perfil
    if acepta_aviso is not True:  # ni «true» como texto ni 1: tiene que ser el booleano
        errores.append(derechos.MENSAJE_ACEPTA_AVISO)
    if errores:
        return Resultado(False, "datos_invalidos", detalle={"errores": errores})
    clave = settings.SIGET_MFA_KEY
    try:
        with transaction.atomic():
            fila_invitacion = None
            if modo == "invitacion":
                normal = restablecimiento.normalizar(invitacion)
                fila_invitacion = (Invitacion.objects.select_for_update().filter(codigo_hash=restablecimiento.huella(normal)).first()
                                   if normal else None)
                if fila_invitacion is None or not restablecimiento.vigente(fila_invitacion.vence_en, fila_invitacion.usada_en, ahora):
                    registrar_evento(None, "registro_rechazado", ip, {"motivo": "invitacion_invalida", "huella": _huella(username)})
                    return Resultado(False, "invitacion_invalida")
            usuario = Usuario.objects.create(username=username, password_hash=contrasenas.hashear(password))
            if fila_invitacion is not None:
                Invitacion.objects.filter(pk=fila_invitacion.pk).update(usada_en=ahora, usada_por=usuario.pk)
            Perfil.objects.create(
                usuario=usuario, nombre=perfil_datos["nombre"], apellidos=perfil_datos["apellidos"],
                cedula_cifrada=perfil.cifrar_cedula(clave, perfil_datos["cedula"]), cedula_huella=perfil.huella_cedula(clave, perfil_datos["cedula"]),
                fecha_nacimiento=perfil_datos["fecha_nacimiento"], provincia=perfil_datos["provincia"], ciudad=perfil_datos["ciudad"],
                correo=perfil_datos["correo"], aviso_version=derechos.AVISO_VERSION, aviso_leido_en=ahora,
            )
    except IntegrityError:
        # Usuario, cédula o correo ya registrados: se responde igual para no revelar quién está registrado
        return Resultado(False, "usuario_existente")
    # sin datos personales: la bitácora de seguridad nunca lleva cédula ni correo
    registrar_evento(usuario.pk, "registro", ip, {"invitacion": fila_invitacion.pk} if fila_invitacion is not None else None)
    return Resultado(True, "registrado", detalle={"id": usuario.pk})


def iniciar_sesion(username, password, codigo_mfa, ip, ahora=None, canal=None, institucion_id=None) -> Resultado:
    ahora = ahora or timezone.now()
    username = (username or "").strip().lower() if isinstance(username, str) else ""
    password = password if isinstance(password, str) else ""
    with transaction.atomic():
        usuario = Usuario.objects.select_for_update().filter(username=username).first() if username else None
        if usuario is None:
            contrasenas.verificacion_falsa(password)
            registrar_evento(None, "login_fallido", ip, {"motivo": "usuario_desconocido", "huella": _huella(username)})
            return Resultado(False, "credenciales_invalidas")
        # CONTROL DE INTENTOS FALLIDOS: una cuenta bloqueada no entra ni con la contraseña correcta. Se hace igual el cálculo de Argon2
        # (verificacion_falsa) para que el tiempo de respuesta no delate que está bloqueada.
        if bloqueo.esta_bloqueado(usuario.bloqueado_hasta, ahora):
            contrasenas.verificacion_falsa(password)
            registrar_evento(usuario.pk, "login_rechazado_bloqueada", ip)
            return Resultado(False, "credenciales_invalidas")
        if not contrasenas.verificar(password, usuario.password_hash):
            return _registrar_fallo(usuario, ip, ahora, "contrasena_incorrecta")  # CONTROL DE INTENTOS FALLIDOS: contraseña incorrecta
        if usuario.estado_cuenta != "activa":
            registrar_evento(usuario.pk, "login_cuenta_no_activa", ip, {"estado": usuario.estado_cuenta})
            return Resultado(False, "credenciales_invalidas")

        paso = None
        if usuario.mfa_activo:
            if not codigo_mfa:
                return Resultado(False, "mfa_requerido")
            secreto = mfa.descifrar(settings.SIGET_MFA_KEY, usuario.mfa_secreto)
            paso = mfa.paso_valido(secreto, codigo_mfa, ahora, usuario.mfa_ultimo_paso)
            if paso is None:
                return _registrar_fallo(usuario, ip, ahora, "mfa_incorrecto")  # CONTROL DE INTENTOS FALLIDOS: código TOTP incorrecto

        campos = {"intentos_fallidos": 0, "bloqueado_hasta": None}  # CONTROL DE INTENTOS FALLIDOS: entrar bien reinicia el contador
        if paso is not None:
            campos.update(mfa_ultimo_paso=paso, mfa_verificado_en=ahora)
        Usuario.objects.filter(pk=usuario.pk).update(**campos)
        if canal is not None:
            membresias = list(Membresia.objects.filter(usuario=usuario).values_list("rol", "institucion_id"))
            if not canales.permitido(canal, institucion_id, usuario.rol_plataforma, membresias):
                # Ya probó quién es (contraseña y segundo factor): se le dice por qué puerta debe entrar. No se abre ninguna sesión.
                correcta = canales.canal_de(usuario.rol_plataforma, membresias)
                registrar_evento(usuario.pk, "login_canal_incorrecto", ip, {"canal": canal if isinstance(canal, str) else None, "correcto": correcta})
                nombres = list(Institucion.objects.filter(pk__in=canales.instituciones_del_personal(membresias)).order_by("nombre").values_list("nombre", flat=True))
                return Resultado(False, "canal_incorrecto", detalle={"acceso_correcto": correcta, "instituciones": nombres if correcta == canales.INSTITUCION else []})
        return _crear_sesion(usuario, _scope_para(usuario), ip, ahora, "login_ok")


# --------------------------------------------------------------------------- refresco y cierre

def _revocar_todas(usuario_id):
    Sesion.objects.filter(usuario_id=usuario_id, revocada=False).update(revocada=True)


def refrescar(refresh_token, ip, ahora=None) -> Resultado:
    """Rota el token de refresco (un solo uso). Reusar uno ya gastado revoca TODAS las sesiones de la persona."""
    ahora = ahora or timezone.now()
    if not isinstance(refresh_token, str) or not refresh_token:
        return Resultado(False, "refresh_invalido")
    with transaction.atomic():
        sesion = (Sesion.objects.select_for_update(of=("self",)).select_related("usuario")
                  .filter(refresh_hash=tokens.hash_refresh(refresh_token)).first())
        if sesion is None:
            return Resultado(False, "refresh_invalido")
        usuario = sesion.usuario
        if sesion.reemplazada_por_id is not None:
            _revocar_todas(usuario.pk)
            registrar_evento(usuario.pk, "refresh_reuso", ip, {"sesion": str(sesion.pk)})
            return Resultado(False, "refresh_invalido")
        if sesion.revocada or sesion.expira_en <= ahora or usuario.estado_cuenta != "activa":
            return Resultado(False, "refresh_invalido")
        if politica_sesion.inactiva(sesion.creado_en, ahora, settings.SIGET_REFRESH_MAX_EDAD_SEGUNDOS):
            # Nadie usó la sesión durante demasiado tiempo: se cierra y queda constancia (se devuelve, no se lanza, para que se guarde)
            Sesion.objects.filter(pk=sesion.pk).update(revocada=True)
            registrar_evento(usuario.pk, "sesion_cerrada_por_inactividad", ip, {"sesion": str(sesion.pk)})
            return Resultado(False, "refresh_invalido")
        nuevo = _crear_sesion(usuario, _scope_para(usuario), ip, ahora, "refresh_ok", vencimiento_anterior=sesion.expira_en)
        nueva_sesion = Sesion.objects.get(refresh_hash=tokens.hash_refresh(nuevo.refresh))
        Sesion.objects.filter(pk=sesion.pk).update(revocada=True, reemplazada_por=nueva_sesion)
        return nuevo


def cerrar_sesion(usuario_id, sesion_id, ip):
    Sesion.objects.filter(pk=sesion_id, usuario_id=usuario_id).update(revocada=True)
    registrar_evento(usuario_id, "logout", ip, {"sesion": str(sesion_id)})


# --------------------------------------------------------------------------- segundo factor

def enrolar_mfa(usuario, ip) -> Resultado:
    if usuario.mfa_activo:
        return Resultado(False, "mfa_ya_activo")
    secreto = mfa.nuevo_secreto()
    Usuario.objects.filter(pk=usuario.pk).update(mfa_secreto=mfa.cifrar(settings.SIGET_MFA_KEY, secreto), mfa_ultimo_paso=None)
    registrar_evento(usuario.pk, "mfa_enrolamiento_iniciado", ip)
    return Resultado(True, "enrolamiento", detalle={"secreto": secreto, "uri": mfa.uri_de_aprovisionamiento(secreto, usuario.username)})


# CONTROL DE INTENTOS FALLIDOS: un código TOTP incorrecto dentro de una sesión (por ejemplo, al confirmar una acción sensible) también cuenta.
def _codigo_incorrecto_en_sesion(usuario, ip, ahora, motivo) -> Resultado:
    """Un código malo dentro de una sesión también cuenta: 3 fallos bloquean y cierran todas las sesiones."""
    intentos, hasta = bloqueo.tras_fallo(usuario.intentos_fallidos, ahora)
    Usuario.objects.filter(pk=usuario.pk).update(intentos_fallidos=intentos, bloqueado_hasta=hasta)
    registrar_evento(usuario.pk, motivo, ip, {"bloqueada": hasta is not None})
    if hasta is not None:
        _revocar_todas(usuario.pk)
        registrar_evento(usuario.pk, "cuenta_bloqueada", ip, {"hasta": hasta.isoformat(), "origen": "mfa_en_sesion"})
    return Resultado(False, "mfa_invalido")


def _validar_codigo(usuario, codigo, ip, ahora, evento_fallo) -> Optional[Resultado]:
    """Devuelve None si el código es válido (y ya registra el paso usado); si no, el Resultado del fallo."""
    if not usuario.mfa_secreto:
        return Resultado(False, "mfa_sin_enrolar")
    if bloqueo.esta_bloqueado(usuario.bloqueado_hasta, ahora):
        return Resultado(False, "mfa_invalido")
    secreto = mfa.descifrar(settings.SIGET_MFA_KEY, usuario.mfa_secreto)
    paso = mfa.paso_valido(secreto, codigo, ahora, usuario.mfa_ultimo_paso)
    if paso is None:
        return _codigo_incorrecto_en_sesion(usuario, ip, ahora, evento_fallo)
    Usuario.objects.filter(pk=usuario.pk).update(
        mfa_ultimo_paso=paso, mfa_verificado_en=ahora, intentos_fallidos=0, bloqueado_hasta=None)
    return None


def confirmar_mfa(usuario, codigo, sesion_id, ip, ahora=None) -> Resultado:
    """Activa el segundo factor tras comprobar un primer código; devuelve un acceso completo."""
    ahora = ahora or timezone.now()
    if usuario.mfa_activo:
        return Resultado(False, "mfa_ya_activo")
    with transaction.atomic():
        usuario = Usuario.objects.select_for_update().get(pk=usuario.pk)
        fallo = _validar_codigo(usuario, codigo, ip, ahora, "mfa_confirmacion_fallida")
        if fallo is not None:
            return fallo
        Usuario.objects.filter(pk=usuario.pk).update(mfa_activo=True)
        registrar_evento(usuario.pk, "mfa_activado", ip)
        access = tokens.emitir_access(settings.SIGET_JWT_KEY, usuario.pk, sesion_id, tokens.SCOPE_COMPLETO, ahora,
                                      settings.SIGET_ACCESS_TTL_SEGUNDOS, settings.SIGET_EMISOR)
        return Resultado(True, "mfa_activado", access=access, scope=tokens.SCOPE_COMPLETO, expira_en=settings.SIGET_ACCESS_TTL_SEGUNDOS)


def verificar_mfa(usuario, codigo, ip, ahora=None) -> Resultado:
    """Reautenticación escalonada: renueva `mfa_verificado_en`, que el PDP exige reciente para acciones sensibles."""
    ahora = ahora or timezone.now()
    if not usuario.mfa_activo:
        return Resultado(False, "mfa_sin_enrolar")
    with transaction.atomic():
        usuario = Usuario.objects.select_for_update().get(pk=usuario.pk)
        fallo = _validar_codigo(usuario, codigo, ip, ahora, "mfa_verificacion_fallida")
        if fallo is not None:
            return fallo
        registrar_evento(usuario.pk, "mfa_verificado", ip)
        return Resultado(True, "mfa_verificado")



# --------------------------------------------------------------------------- recuperación de contraseña asistida

def emitir_restablecimiento(operador, objetivo, ip, ahora=None) -> Resultado:
    """El operador de identidades emite un código para `objetivo`. Devuelve el código en claro UNA vez; en la base solo queda su hash.

    Los códigos anteriores sin usar de esa persona dejan de servir (solo uno vigente a la vez)."""
    ahora = ahora or timezone.now()
    if objetivo.pk == operador.pk:
        return Resultado(False, "no_a_si_mismo")
    if objetivo.estado_cuenta == "suspendida":
        return Resultado(False, "cuenta_suspendida")
    codigo = restablecimiento.nuevo_codigo()
    with transaction.atomic():
        Restablecimiento.objects.filter(usuario=objetivo, usado_en__isnull=True).update(usado_en=ahora)
        Restablecimiento.objects.create(usuario=objetivo, codigo_hash=restablecimiento.huella(restablecimiento.normalizar(codigo)),
                                        emitido_por=operador, vence_en=ahora + restablecimiento.VIGENCIA)
        registrar_evento(operador.pk, "restablecimiento_emitido", ip, {"objetivo": objetivo.pk, "vence_minutos": int(restablecimiento.VIGENCIA.total_seconds() // 60)})
    return Resultado(True, "restablecimiento_emitido", detalle={"codigo_restablecimiento": codigo, "vence_en": (ahora + restablecimiento.VIGENCIA).isoformat()})


def emitir_invitacion(operador, nota, ip, ahora=None) -> Resultado:
    """El operador de identidades emite una invitación para crear UNA cuenta. El código en claro se devuelve UNA vez; en la base
    solo queda su hash. La nota (para quién es, sin datos personales) ayuda a saber qué invitaciones siguen pendientes."""
    ahora = ahora or timezone.now()
    nota = nota.strip() if isinstance(nota, str) else ""
    if len(nota) > 120:
        return Resultado(False, "datos_invalidos", detalle={"errores": ["la nota admite hasta 120 caracteres"]})
    codigo = restablecimiento.nuevo_codigo()
    vence = ahora + timedelta(days=settings.SIGET_INVITACION_DIAS)
    with transaction.atomic():
        fila = Invitacion.objects.create(codigo_hash=restablecimiento.huella(restablecimiento.normalizar(codigo)), emitida_por=operador,
                                         nota=nota, vence_en=vence)
        registrar_evento(operador.pk, "invitacion_emitida", ip, {"invitacion": fila.pk, "vence_dias": settings.SIGET_INVITACION_DIAS})
    return Resultado(True, "invitacion_emitida", detalle={"id": fila.pk, "codigo_invitacion": codigo, "vence_en": vence.isoformat()})


def invitaciones(ahora=None, limite=50):
    """Metadatos de las invitaciones más recientes (nunca el código): para que el operador vea cuáles siguen pendientes."""
    ahora = ahora or timezone.now()
    filas = Invitacion.objects.order_by("-creado_en", "-id")[:limite]
    return [{"id": f.pk, "nota": f.nota, "emitida_por": f.emitida_por_id, "creado_en": f.creado_en.isoformat(),
             "vence_en": f.vence_en.isoformat(), "usada": f.usada_en is not None,
             "estado": "usada" if f.usada_en else ("vigente" if ahora < f.vence_en else "vencida")} for f in filas]


def restablecer_contrasena(username, codigo, nueva, ip, ahora=None) -> Resultado:
    """Usa un código para fijar una contraseña nueva. Cualquier fallo responde lo mismo («código inválido»): no se revela
    si la cuenta existe, si el código era de otra persona ni si ya venció. El segundo factor sigue exigiéndose al entrar."""
    ahora = ahora or timezone.now()
    username = (username or "").strip().lower() if isinstance(username, str) else ""
    normal = restablecimiento.normalizar(codigo)
    with transaction.atomic():
        fila = None
        if username and normal:
            fila = (Restablecimiento.objects.select_for_update(of=("self",)).select_related("usuario")
                    .filter(codigo_hash=restablecimiento.huella(normal), usuario__username=username).first())
        if fila is None or not restablecimiento.vigente(fila.vence_en, fila.usado_en, ahora) or fila.usuario.estado_cuenta == "suspendida":
            registrar_evento(fila.usuario_id if fila else None, "restablecimiento_rechazado", ip, {"huella": _huella(username)})
            contrasenas.verificacion_falsa(nueva if isinstance(nueva, str) else "")
            return Resultado(False, "codigo_invalido")
        errores = contrasenas.errores_de_contrasena(nueva, username)
        if errores:
            # El código NO se gasta: la persona puede corregir y reintentar dentro de su vigencia
            return Resultado(False, "datos_invalidos", detalle={"errores": errores})
        usuario = fila.usuario
        Usuario.objects.filter(pk=usuario.pk).update(password_hash=contrasenas.hashear(nueva), intentos_fallidos=0, bloqueado_hasta=None)
        Restablecimiento.objects.filter(pk=fila.pk).update(usado_en=ahora)
        _revocar_todas(usuario.pk)
        registrar_evento(usuario.pk, "contrasena_restablecida", ip, {"emitido_por": fila.emitido_por_id})
    return Resultado(True, "contrasena_restablecida")


# --------------------------------------------------------------------------- cambio de contraseña desde la sesión

def cambiar_contrasena(usuario_id, sesion_id, actual, nueva, ip, ahora=None) -> Resultado:
    """La propia persona cambia su contraseña con la sesión abierta (el PDP ya exigió el segundo factor reciente).

    La contraseña actual se verifica con la misma función que el inicio de sesión y un error cuenta como intento fallido para el
    mismo bloqueo progresivo (si bloquea, se cierran TODAS las sesiones, como un código malo dentro de la sesión); en la bitácora
    queda como `cambio_contrasena_fallido`. Al cambiarla se revocan TODAS las sesiones, también la actual (si alguien tenía robado su
    refresco o su acceso, deja de servir), y en la misma transacción se abre una sesión nueva con refresco y acceso nuevos: la persona
    sigue sin volver a entrar. La actual queda como reemplazada, así que reusar su refresco viejo dispara la revocación por reuso.
    El evento no lleva contraseñas, solo cuántas otras sesiones se cerraron."""
    ahora = ahora or timezone.now()
    # Una contraseña actual más larga que el tope de la política nunca puede ser la correcta: no se hashea
    actual = actual if isinstance(actual, str) and len(actual) <= contrasenas.MAXIMO else ""
    with transaction.atomic():
        usuario = Usuario.objects.select_for_update().filter(pk=usuario_id).first()
        if usuario is None:
            return Resultado(False, "credenciales_invalidas")
        if bloqueo.esta_bloqueado(usuario.bloqueado_hasta, ahora):
            contrasenas.verificacion_falsa(actual)
            registrar_evento(usuario.pk, "cambio_contrasena_rechazado_bloqueada", ip)
            return Resultado(False, "credenciales_invalidas")
        if not contrasenas.verificar(actual, usuario.password_hash):
            # CONTROL DE INTENTOS FALLIDOS: equivocarse con la contraseña actual al cambiarla también cuenta; si bloquea, se cierran todas las sesiones
            fallo = _registrar_fallo(usuario, ip, ahora, "contrasena_actual_incorrecta", evento="cambio_contrasena_fallido")
            if Usuario.objects.filter(pk=usuario.pk, bloqueado_hasta__isnull=False).exists():
                _revocar_todas(usuario.pk)
            return fallo
        errores = contrasenas.errores_de_contrasena(nueva, usuario.username)
        if not errores and nueva == actual:
            errores = ["debe ser distinta de la actual"]
        if errores:
            return Resultado(False, "datos_invalidos", detalle={"errores": errores})
        Usuario.objects.filter(pk=usuario.pk).update(password_hash=contrasenas.hashear(nueva), intentos_fallidos=0, bloqueado_hasta=None)
        vencimiento = Sesion.objects.filter(pk=sesion_id, usuario_id=usuario.pk).values_list("expira_en", flat=True).first()
        cerradas = Sesion.objects.filter(usuario_id=usuario.pk, revocada=False).exclude(pk=sesion_id).update(revocada=True)
        Sesion.objects.filter(pk=sesion_id, usuario_id=usuario.pk).update(revocada=True)
        nuevo = _crear_sesion(usuario, _scope_para(usuario), ip, ahora, "sesion_nueva_tras_cambio_contrasena", vencimiento_anterior=vencimiento)
        Sesion.objects.filter(pk=sesion_id, usuario_id=usuario.pk).update(
            reemplazada_por=Sesion.objects.get(refresh_hash=tokens.hash_refresh(nuevo.refresh)))
        registrar_evento(usuario.pk, "contrasena_cambiada", ip, {"sesiones_cerradas": cerradas})
    return Resultado(True, "contrasena_cambiada", access=nuevo.access, refresh=nuevo.refresh, scope=nuevo.scope, expira_en=nuevo.expira_en,
                     detalle={"sesiones_cerradas": cerradas})
