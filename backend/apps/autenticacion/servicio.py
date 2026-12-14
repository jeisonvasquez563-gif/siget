"""Lógica de autenticación que usa la base de datos.

Los fallos esperados (contraseña mala, código inválido, cuenta bloqueada) NO se lanzan como excepciones: se devuelven en un
`Resultado`. Así los contadores de intentos y los eventos de seguridad se guardan aunque la petición termine en 401 (una
excepción de DRF revertiría la transacción y se perdería el registro del intento).

Controles que implementa:
- CONTROL: AUTENTICACIÓN: verificación Argon2 sin filtrar por tiempo ni por mensaje si el usuario existe, política de
  contraseñas, restablecimiento asistido.
- CONTROL: SEGUNDO FACTOR: TOTP obligatorio según el rol, enrolamiento, anti-repetición del código y reautenticación escalonada.
- CONTROL: SESIONES Y TOKENS: sesión con refresco opaco de un solo uso, detección de reuso, revocación, inactividad y
  vencimiento absoluto.
- Bloqueo progresivo por intentos fallidos: ver los puntos marcados en este archivo y el detalle en bloqueo.py.
- CONTROL: AUDITORÍA INALTERABLE: cada hecho de seguridad queda en la bitácora de solo inserción, sin secretos ni datos
  personales.
- CONTROL: CIFRADO y CONTROL: PRIVACIDAD: cédula cifrada, aviso de privacidad con constancia, mensajes que no revelan quién está
  registrado."""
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

# CONTROL: VALIDACIÓN DE ENTRADAS: lista blanca del nombre de usuario (minúsculas, números, punto, guion y guion bajo; 3 a 32
# caracteres, empezando por letra o número): sin espacios ni caracteres de control, y siempre en minúsculas para que «Ana» y
# «ana» no sean dos cuentas.
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,31}$")
# CONTROL: SEGUNDO FACTOR: el personal de las instituciones siempre usa TOTP; el ciudadano depende de la configuración (ver
# `mfa_obligatorio`).
ROLES_CON_MFA_SIEMPRE = {"funcionario", "supervisor", "coordinador_institucional"}


@dataclass
class Resultado:
    """Respuesta de las operaciones de este módulo. `ok` y `codigo` dicen qué pasó; `access`, `refresh`, `scope` y `expira_en`
    solo se llenan cuando hay tokens; `detalle` lleva datos de apoyo (nunca secretos de otra persona)."""
    ok: bool
    codigo: str = ""
    access: str = ""
    refresh: str = ""
    scope: str = ""
    expira_en: int = 0
    detalle: dict = field(default_factory=dict)


# CONTROL: AUDITORÍA INALTERABLE: único punto por el que pasan los eventos de seguridad (tabla de solo inserción).
def registrar_evento(actor_id, evento, ip, detalle=None):
    """Deja un evento en la bitácora de seguridad. El `detalle` nunca debe llevar contraseñas, códigos, cédula ni correo."""
    EventoSeguridad.objects.create(actor_id=actor_id, evento=evento, ip=ip, detalle=detalle or {})


# CONTROL: PRIVACIDAD: de un nombre de usuario desconocido solo se guarda una huella truncada de 12 caracteres: permite agrupar
# intentos contra el mismo nombre sin conservar lo tecleado, que podría ser una contraseña escrita en el campo equivocado.
def _huella(texto: str) -> str:
    """SHA-256 truncado del texto, para correlacionar eventos sin guardar el dato original."""
    return hashlib.sha256((texto or "").encode("utf-8")).hexdigest()[:12]


# CONTROL: SEGUNDO FACTOR: quién debe tener TOTP. Decide el servidor; el cliente no puede pedir quedar exento.
def mfa_obligatorio(usuario, roles_membresia) -> bool:
    """El personal de las instituciones y los roles de plataforma siempre; el ciudadano según la configuración."""
    if usuario.rol_plataforma != "ninguno":
        return True
    if set(roles_membresia) & ROLES_CON_MFA_SIEMPRE:
        return True
    return settings.SIGET_MFA_CIUDADANO_OBLIGATORIO


# CONTROL: SEGUNDO FACTOR: mientras falte activar un TOTP obligatorio, solo se entrega un token restringido (`enrolar_mfa`) que
# no sirve para el resto de la API.
def _scope_para(usuario) -> str:
    """Alcance del token que corresponde a la cuenta en este momento: `completo` o `enrolar_mfa` (segundo factor obligatorio aún
    sin activar)."""
    roles = list(Membresia.objects.filter(usuario=usuario).values_list("rol", flat=True))
    pendiente = mfa_obligatorio(usuario, roles) and not usuario.mfa_activo
    return tokens.SCOPE_ENROLAR_MFA if pendiente else tokens.SCOPE_COMPLETO


# CONTROL: SESIONES Y TOKENS: abre una sesión nueva (la usan el login, el refresco y el cambio de contraseña).
def _crear_sesion(usuario, scope, ip, ahora, evento, vencimiento_anterior=None) -> Resultado:
    """Crea la fila de `Sesion` y devuelve el access token (cuerpo) y el refresco (cookie). Si viene `vencimiento_anterior`, la
    sesión hereda ese vencimiento en lugar de empezar otro de cero."""
    # El refresco en claro solo existe en esta variable y en la respuesta; a la base va únicamente su hash.
    refresh = tokens.nuevo_refresh()
    expira = ahora + timedelta(seconds=settings.SIGET_REFRESH_TTL_SEGUNDOS)
    # Duración absoluta: renovar no alarga la sesión original (politica_sesion.vencimiento_heredado).
    if vencimiento_anterior is not None:
        expira = politica_sesion.vencimiento_heredado(vencimiento_anterior, ahora, settings.SIGET_REFRESH_TTL_SEGUNDOS)
    sesion = Sesion.objects.create(usuario=usuario, refresh_hash=tokens.hash_refresh(refresh), ip=ip, expira_en=expira)
    # El access token queda ligado a esta sesión (`sid`): revocar la sesión lo inutiliza aunque no haya vencido.
    access = tokens.emitir_access(settings.SIGET_JWT_KEY, usuario.pk, sesion.pk, scope, ahora,
                                  settings.SIGET_ACCESS_TTL_SEGUNDOS, settings.SIGET_EMISOR)
    # CONTROL: AUDITORÍA INALTERABLE: se registra el alcance y el id de sesión, nunca el token ni su hash.
    registrar_evento(usuario.pk, evento, ip, {"scope": scope, "sesion": str(sesion.pk)})
    return Resultado(True, evento, access=access, refresh=refresh, scope=scope, expira_en=settings.SIGET_ACCESS_TTL_SEGUNDOS)


# CONTROL DE INTENTOS FALLIDOS: cuántos bloqueos lleva la cuenta, para elegir el escalón del próximo (5, 15 o 60 minutos; ver bloqueo.py)
def _bloqueos_recientes(usuario_id, ahora) -> int:
    """Bloqueos de la cuenta desde su último inicio de sesión exitoso (con tope de 24 h): define el escalón del próximo."""
    # La escalera se calcula con la bitácora de solo inserción: quien está siendo atacado o ataca no puede borrar sus bloqueos
    # anteriores para volver al primer escalón.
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
    # Solo se consulta la bitácora cuando este fallo va a bloquear la cuenta (el 3.º): en los demás no hace falta saber el
    # escalón.
    previos = _bloqueos_recientes(usuario.pk, ahora) if usuario.intentos_fallidos + 1 >= bloqueo.MAX_INTENTOS else 0
    intentos, hasta = bloqueo.tras_fallo(usuario.intentos_fallidos, ahora, previos)
    # El llamador ya tiene la fila de la cuenta bloqueada con `select_for_update`: dos intentos simultáneos no se pisan el
    # contador.
    Usuario.objects.filter(pk=usuario.pk).update(intentos_fallidos=intentos, bloqueado_hasta=hasta)
    # CONTROL: AUDITORÍA INALTERABLE: se registra el motivo (contraseña o código), nunca el valor tecleado.
    registrar_evento(usuario.pk, evento, ip, {"motivo": motivo, "bloqueada": hasta is not None})
    if hasta is not None:
        registrar_evento(usuario.pk, "cuenta_bloqueada", ip, {"hasta": hasta.isoformat(), "minutos": int((hasta - ahora).total_seconds() // 60), "bloqueos_previos": previos})
    # Mismo resultado para contraseña mala y código malo: la respuesta no dice cuál de los dos factores falló.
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
    # Modo de alta: `abierto`, `invitacion` o `cerrado`. Por defecto sale de la configuración del servidor (SIGET_REGISTRO), no
    # de la petición.
    modo = modo or settings.SIGET_REGISTRO
    ahora = ahora or timezone.now()
    if modo == "cerrado":
        registrar_evento(None, "registro_rechazado", ip, {"motivo": "registro_cerrado"})
        return Resultado(False, "registro_cerrado")
    # CONTROL: VALIDACIÓN DE ENTRADAS: se acepta solo texto; el nombre se normaliza (sin espacios, en minúsculas) antes de
    # validar y de crear.
    username = (username or "").strip().lower() if isinstance(username, str) else ""
    errores = []
    if not USERNAME_RE.match(username):
        errores.append("el usuario debe tener de 3 a 32 caracteres: minúsculas, números, punto, guion o guion bajo")
    # CONTROL: AUTENTICACIÓN: política de contraseñas aplicada en el servidor.
    errores += contrasenas.errores_de_contrasena(password, username)
    # CONTROL: VALIDACIÓN DE ENTRADAS: todos los datos personales se validan y normalizan aquí; la interfaz solo ayuda.
    perfil_datos, errores_perfil = perfil.validar(datos_personales if isinstance(datos_personales, dict) else {}, hoy or timezone.localdate())
    errores += errores_perfil
    # CONTROL: PRIVACIDAD: sin aceptar el aviso de privacidad (Ley 81) no hay cuenta. La constancia de lectura se guarda más
    # abajo, en el perfil.
    if acepta_aviso is not True:  # ni «true» como texto ni 1: tiene que ser el booleano
        errores.append(derechos.MENSAJE_ACEPTA_AVISO)
    if errores:
        return Resultado(False, "datos_invalidos", detalle={"errores": errores})
    # CONTROL: SECRETOS: la clave maestra sale de la configuración, que la lee de un archivo de secretos o de una variable de
    # entorno; nunca está escrita en el código.
    clave = settings.SIGET_MFA_KEY
    # Cuenta, perfil e invitación se escriben en una sola transacción: o quedan todos o ninguno. Si algo falla, la invitación
    # sigue sirviendo.
    try:
        with transaction.atomic():
            fila_invitacion = None
            if modo == "invitacion":
                normal = restablecimiento.normalizar(invitacion)
                # `select_for_update` bloquea la fila: dos altas simultáneas con la misma invitación se serializan y la segunda
                # la encuentra ya usada, así que un código no sirve dos veces.
                fila_invitacion = (Invitacion.objects.select_for_update().filter(codigo_hash=restablecimiento.huella(normal)).first()
                                   if normal else None)
                if fila_invitacion is None or not restablecimiento.vigente(fila_invitacion.vence_en, fila_invitacion.usada_en, ahora):
                    registrar_evento(None, "registro_rechazado", ip, {"motivo": "invitacion_invalida", "huella": _huella(username)})
                    return Resultado(False, "invitacion_invalida")
            # CONTROL: AUTENTICACIÓN: solo se guarda el hash Argon2 de la contraseña.
            usuario = Usuario.objects.create(username=username, password_hash=contrasenas.hashear(password))
            if fila_invitacion is not None:
                Invitacion.objects.filter(pk=fila_invitacion.pk).update(usada_en=ahora, usada_por=usuario.pk)
            # CONTROL: CIFRADO: la cédula se guarda cifrada y, aparte, con una huella HMAC que permite detectar una cédula
            # repetida sin conservarla en claro.
            # CONTROL: PRIVACIDAD: se guarda la versión del aviso de privacidad aceptado y la hora, como constancia (Ley 81).
            Perfil.objects.create(
                usuario=usuario, nombre=perfil_datos["nombre"], apellidos=perfil_datos["apellidos"],
                cedula_cifrada=perfil.cifrar_cedula(clave, perfil_datos["cedula"]), cedula_huella=perfil.huella_cedula(clave, perfil_datos["cedula"]),
                fecha_nacimiento=perfil_datos["fecha_nacimiento"], provincia=perfil_datos["provincia"], ciudad=perfil_datos["ciudad"],
                correo=perfil_datos["correo"], aviso_version=derechos.AVISO_VERSION, aviso_leido_en=ahora,
            )
    except IntegrityError:
        # CONTROL: PRIVACIDAD: usuario, cédula y correo repetidos dan el mismo resultado.
        # Usuario, cédula o correo ya registrados: se responde igual para no revelar quién está registrado
        return Resultado(False, "usuario_existente")
    # CONTROL: AUDITORÍA INALTERABLE: el alta queda registrada.
    # sin datos personales: la bitácora de seguridad nunca lleva cédula ni correo
    registrar_evento(usuario.pk, "registro", ip, {"invitacion": fila_invitacion.pk} if fila_invitacion is not None else None)
    return Resultado(True, "registrado", detalle={"id": usuario.pk})


def iniciar_sesion(username, password, codigo_mfa, ip, ahora=None, canal=None, institucion_id=None) -> Resultado:
    """Primer paso del acceso: contraseña y, si la cuenta lo tiene, código TOTP; recién entonces se comprueba la puerta
    (`canal`) y se abre la sesión. Todos los fallos devuelven `credenciales_invalidas`, sin distinguir su causa."""
    ahora = ahora or timezone.now()
    username = (username or "").strip().lower() if isinstance(username, str) else ""
    password = password if isinstance(password, str) else ""
    with transaction.atomic():
        # `select_for_update` bloquea la fila de la cuenta durante todo el intento: sin él, muchas peticiones en paralelo
        # leerían el contador de fallos en 0 y esquivarían el bloqueo (condición de carrera).
        usuario = Usuario.objects.select_for_update().filter(username=username).first() if username else None
        if usuario is None:
            # CONTROL: AUTENTICACIÓN: usuario inexistente: se gasta el mismo tiempo de Argon2 que con uno real y se responde
            # igual, así ni el mensaje ni la demora permiten saber qué usuarios existen.
            contrasenas.verificacion_falsa(password)
            registrar_evento(None, "login_fallido", ip, {"motivo": "usuario_desconocido", "huella": _huella(username)})
            return Resultado(False, "credenciales_invalidas")
        # CONTROL DE INTENTOS FALLIDOS: una cuenta bloqueada no entra ni con la contraseña correcta. Se hace igual el cálculo de Argon2
        # (verificacion_falsa) para que el tiempo de respuesta no delate que está bloqueada.
        if bloqueo.esta_bloqueado(usuario.bloqueado_hasta, ahora):
            contrasenas.verificacion_falsa(password)
            registrar_evento(usuario.pk, "login_rechazado_bloqueada", ip)
            return Resultado(False, "credenciales_invalidas")
        # CONTROL: AUTENTICACIÓN: verificación Argon2. Se hace ANTES de mirar el estado de la cuenta: una cuenta suspendida y
        # una activa responden igual ante una contraseña mala.
        if not contrasenas.verificar(password, usuario.password_hash):
            return _registrar_fallo(usuario, ip, ahora, "contrasena_incorrecta")  # CONTROL DE INTENTOS FALLIDOS: contraseña incorrecta
        # Contraseña correcta pero cuenta no activa: no se abre sesión. El cliente recibe el mismo mensaje genérico; el estado
        # solo queda en la bitácora.
        if usuario.estado_cuenta != "activa":
            registrar_evento(usuario.pk, "login_cuenta_no_activa", ip, {"estado": usuario.estado_cuenta})
            return Resultado(False, "credenciales_invalidas")

        # CONTROL: SEGUNDO FACTOR: el código se exige DESPUÉS de comprobar la contraseña. `mfa_requerido` solo se le dice a
        # quien ya probó la contraseña correcta, así no se revela qué cuentas tienen TOTP.
        paso = None
        if usuario.mfa_activo:
            if not codigo_mfa:
                return Resultado(False, "mfa_requerido")
            # CONTROL: CIFRADO: el secreto TOTP se descifra solo en memoria, para comprobar este código.
            secreto = mfa.descifrar(settings.SIGET_MFA_KEY, usuario.mfa_secreto)
            # CONTROL: SEGUNDO FACTOR: devuelve el paso aceptado o None si el código es incorrecto o ya se usó.
            paso = mfa.paso_valido(secreto, codigo_mfa, ahora, usuario.mfa_ultimo_paso)
            if paso is None:
                return _registrar_fallo(usuario, ip, ahora, "mfa_incorrecto")  # CONTROL DE INTENTOS FALLIDOS: código TOTP incorrecto

        campos = {"intentos_fallidos": 0, "bloqueado_hasta": None}  # CONTROL DE INTENTOS FALLIDOS: entrar bien reinicia el contador
        # CONTROL: SEGUNDO FACTOR: se guarda el paso usado (ese código ya no sirve otra vez) y la hora de la verificación, que
        # el PDP exige reciente para acciones sensibles.
        if paso is not None:
            campos.update(mfa_ultimo_paso=paso, mfa_verificado_en=ahora)
        Usuario.objects.filter(pk=usuario.pk).update(**campos)
        # La puerta se comprueba DESPUÉS de las credenciales y del segundo factor: quien no las tiene no averigua nada sobre las
        # puertas (ver canales.py). No es un permiso, solo evita entrar por el lugar equivocado.
        if canal is not None:
            membresias = list(Membresia.objects.filter(usuario=usuario).values_list("rol", "institucion_id"))
            if not canales.permitido(canal, institucion_id, usuario.rol_plataforma, membresias):
                # Ya probó quién es (contraseña y segundo factor): se le dice por qué puerta debe entrar. No se abre ninguna sesión.
                correcta = canales.canal_de(usuario.rol_plataforma, membresias)
                registrar_evento(usuario.pk, "login_canal_incorrecto", ip, {"canal": canal if isinstance(canal, str) else None, "correcto": correcta})
                nombres = list(Institucion.objects.filter(pk__in=canales.instituciones_del_personal(membresias)).order_by("nombre").values_list("nombre", flat=True))
                return Resultado(False, "canal_incorrecto", detalle={"acceso_correcto": correcta, "instituciones": nombres if correcta == canales.INSTITUCION else []})
        # CONTROL: SESIONES Y TOKENS: solo aquí, con contraseña y segundo factor válidos, se abre una sesión. El evento
        # `login_ok` también marca dónde reinicia la escalera de bloqueos.
        return _crear_sesion(usuario, _scope_para(usuario), ip, ahora, "login_ok")


# --------------------------------------------------------------------------- refresco y cierre

# CONTROL: SESIONES Y TOKENS: revocación masiva de las sesiones de una persona.
def _revocar_todas(usuario_id):
    """Revoca TODAS las sesiones vivas de la persona. Se usa ante reuso de un refresco, bloqueo, restablecimiento o cambio de
    contraseña."""
    Sesion.objects.filter(usuario_id=usuario_id, revocada=False).update(revocada=True)


def refrescar(refresh_token, ip, ahora=None) -> Resultado:
    """Rota el token de refresco (un solo uso). Reusar uno ya gastado revoca TODAS las sesiones de la persona."""
    ahora = ahora or timezone.now()
    # CONTROL: VALIDACIÓN DE ENTRADAS: sin cookie, o con algo que no es texto, no se consulta la base.
    if not isinstance(refresh_token, str) or not refresh_token:
        return Resultado(False, "refresh_invalido")
    with transaction.atomic():
        # CONTROL: SESIONES Y TOKENS: la sesión se busca por el hash del token presentado. `select_for_update` bloquea la fila:
        # dos refrescos simultáneos con el mismo token no pueden ganar los dos; el segundo la verá ya reemplazada y se tratará
        # como reuso.
        sesion = (Sesion.objects.select_for_update(of=("self",)).select_related("usuario")
                  .filter(refresh_hash=tokens.hash_refresh(refresh_token)).first())
        if sesion is None:
            return Resultado(False, "refresh_invalido")
        usuario = sesion.usuario
        # CONTROL: SESIONES Y TOKENS: detección de reuso. Un refresco ya rotado que vuelve a presentarse significa que alguien
        # lo copió (el legítimo y el atacante lo tienen y no hay forma de saber cuál es cuál), así que se revocan TODAS las
        # sesiones de la persona y se registra el evento. Se devuelve, no se lanza, para que la revocación y el evento se
        # confirmen.
        if sesion.reemplazada_por_id is not None:
            _revocar_todas(usuario.pk)
            registrar_evento(usuario.pk, "refresh_reuso", ip, {"sesion": str(sesion.pk)})
            return Resultado(False, "refresh_invalido")
        # Revocada, vencida o cuenta ya no activa: se responde igual que un token desconocido.
        if sesion.revocada or sesion.expira_en <= ahora or usuario.estado_cuenta != "activa":
            return Resultado(False, "refresh_invalido")
        # CONTROL: SESIONES Y TOKENS: cierre por inactividad (politica_sesion.py): si pasó demasiado desde el último refresco,
        # nadie usaba la sesión.
        if politica_sesion.inactiva(sesion.creado_en, ahora, settings.SIGET_REFRESH_MAX_EDAD_SEGUNDOS):
            # Nadie usó la sesión durante demasiado tiempo: se cierra y queda constancia (se devuelve, no se lanza, para que se guarde)
            Sesion.objects.filter(pk=sesion.pk).update(revocada=True)
            registrar_evento(usuario.pk, "sesion_cerrada_por_inactividad", ip, {"sesion": str(sesion.pk)})
            return Resultado(False, "refresh_invalido")
        # CONTROL: SESIONES Y TOKENS: rotación de un solo uso. La sesión nueva hereda el vencimiento; la vieja queda revocada y
        # enlazada con su reemplazo (`reemplazada_por`), que es lo que después permite detectar el reuso. Se recalcula el scope
        # por si la cuenta cambió desde el último refresco.
        nuevo = _crear_sesion(usuario, _scope_para(usuario), ip, ahora, "refresh_ok", vencimiento_anterior=sesion.expira_en)
        nueva_sesion = Sesion.objects.get(refresh_hash=tokens.hash_refresh(nuevo.refresh))
        Sesion.objects.filter(pk=sesion.pk).update(revocada=True, reemplazada_por=nueva_sesion)
        return nuevo


# CONTROL: SESIONES Y TOKENS: logout. La revocación del lado del servidor invalida también el access token vigente (ver
# AutenticacionJWT).
def cerrar_sesion(usuario_id, sesion_id, ip):
    """Revoca la sesión indicada. Filtra también por `usuario_id`: nadie puede cerrar la sesión de otro aunque conozca su id."""
    Sesion.objects.filter(pk=sesion_id, usuario_id=usuario_id).update(revocada=True)
    registrar_evento(usuario_id, "logout", ip, {"sesion": str(sesion_id)})


# --------------------------------------------------------------------------- segundo factor

# CONTROL: SEGUNDO FACTOR: enrolamiento del TOTP.
def enrolar_mfa(usuario, ip) -> Resultado:
    """Genera un secreto nuevo, lo guarda cifrado y lo devuelve en claro UNA vez (con la URI del código QR). Todavía no activa
    nada: falta `confirmar_mfa`."""
    # No se puede volver a enrolar con el TOTP ya activo: si no, quien robara una sesión podría reemplazar el segundo factor de
    # la víctima por el suyo.
    if usuario.mfa_activo:
        return Resultado(False, "mfa_ya_activo")
    secreto = mfa.nuevo_secreto()
    # CONTROL: CIFRADO: a la base va solo el secreto cifrado. Se reinicia `mfa_ultimo_paso` para que la anti-repetición empiece
    # de cero con el secreto nuevo.
    Usuario.objects.filter(pk=usuario.pk).update(mfa_secreto=mfa.cifrar(settings.SIGET_MFA_KEY, secreto), mfa_ultimo_paso=None)
    registrar_evento(usuario.pk, "mfa_enrolamiento_iniciado", ip)
    return Resultado(True, "enrolamiento", detalle={"secreto": secreto, "uri": mfa.uri_de_aprovisionamiento(secreto, usuario.username)})


# CONTROL DE INTENTOS FALLIDOS: un código TOTP incorrecto dentro de una sesión (por ejemplo, al confirmar una acción sensible) también cuenta.
def _codigo_incorrecto_en_sesion(usuario, ip, ahora, motivo) -> Resultado:
    """Un código malo dentro de una sesión también cuenta: 3 fallos bloquean y cierran todas las sesiones."""
    # Se cuenta también el fallo de TOTP dentro de la sesión: si no, quien tuviera la contraseña y una sesión probaría códigos
    # sin límite. Aquí no se consulta la escalera: el bloqueo es siempre el primer escalón.
    intentos, hasta = bloqueo.tras_fallo(usuario.intentos_fallidos, ahora)
    Usuario.objects.filter(pk=usuario.pk).update(intentos_fallidos=intentos, bloqueado_hasta=hasta)
    registrar_evento(usuario.pk, motivo, ip, {"bloqueada": hasta is not None})
    if hasta is not None:
        # Al bloquear por códigos malos se cierran todas las sesiones: quien probaba códigos con una sesión robada la pierde.
        _revocar_todas(usuario.pk)
        registrar_evento(usuario.pk, "cuenta_bloqueada", ip, {"hasta": hasta.isoformat(), "origen": "mfa_en_sesion"})
    return Resultado(False, "mfa_invalido")


def _validar_codigo(usuario, codigo, ip, ahora, evento_fallo) -> Optional[Resultado]:
    """Devuelve None si el código es válido (y ya registra el paso usado); si no, el Resultado del fallo."""
    # CONTROL: SEGUNDO FACTOR: sin secreto enrolado no hay nada que verificar.
    if not usuario.mfa_secreto:
        return Resultado(False, "mfa_sin_enrolar")
    # Una cuenta bloqueada no puede seguir probando códigos ni siquiera con una sesión abierta; se responde igual que un código
    # malo.
    if bloqueo.esta_bloqueado(usuario.bloqueado_hasta, ahora):
        return Resultado(False, "mfa_invalido")
    # CONTROL: CIFRADO: descifrado en memoria, solo para esta comprobación.
    secreto = mfa.descifrar(settings.SIGET_MFA_KEY, usuario.mfa_secreto)
    # CONTROL: SEGUNDO FACTOR: mismo control que en el login (ventana de ±1 paso y rechazo de un paso ya usado).
    paso = mfa.paso_valido(secreto, codigo, ahora, usuario.mfa_ultimo_paso)
    if paso is None:
        return _codigo_incorrecto_en_sesion(usuario, ip, ahora, evento_fallo)
    # Código válido: se guarda el paso (anti-repetición), la hora de la verificación (reautenticación) y se reinicia el contador
    # de fallos.
    Usuario.objects.filter(pk=usuario.pk).update(
        mfa_ultimo_paso=paso, mfa_verificado_en=ahora, intentos_fallidos=0, bloqueado_hasta=None)
    return None


# CONTROL: SEGUNDO FACTOR: activación del TOTP tras demostrar que el autenticador de la persona produce códigos válidos.
def confirmar_mfa(usuario, codigo, sesion_id, ip, ahora=None) -> Resultado:
    """Activa el segundo factor tras comprobar un primer código; devuelve un acceso completo."""
    ahora = ahora or timezone.now()
    # Si ya está activo no hay nada que confirmar (evita reactivar y repetir el flujo).
    if usuario.mfa_activo:
        return Resultado(False, "mfa_ya_activo")
    with transaction.atomic():
        # La fila se bloquea para que dos confirmaciones simultáneas con el mismo código no pasen las dos.
        usuario = Usuario.objects.select_for_update().get(pk=usuario.pk)
        fallo = _validar_codigo(usuario, codigo, ip, ahora, "mfa_confirmacion_fallida")
        if fallo is not None:
            return fallo
        # Solo se activa después de un código válido: una cuenta no queda atada a un TOTP mal escaneado.
        Usuario.objects.filter(pk=usuario.pk).update(mfa_activo=True)
        registrar_evento(usuario.pk, "mfa_activado", ip)
        # CONTROL: SESIONES Y TOKENS: el token restringido de enrolamiento se cambia por uno `completo` de la MISMA sesión: no
        # se abre otra ni se rota el refresco.
        access = tokens.emitir_access(settings.SIGET_JWT_KEY, usuario.pk, sesion_id, tokens.SCOPE_COMPLETO, ahora,
                                      settings.SIGET_ACCESS_TTL_SEGUNDOS, settings.SIGET_EMISOR)
        return Resultado(True, "mfa_activado", access=access, scope=tokens.SCOPE_COMPLETO, expira_en=settings.SIGET_ACCESS_TTL_SEGUNDOS)


# CONTROL: SEGUNDO FACTOR: reautenticación escalonada. Quien lleva rato sin verificar el TOTP debe volver a hacerlo para
# acciones sensibles.
def verificar_mfa(usuario, codigo, ip, ahora=None) -> Resultado:
    """Reautenticación escalonada: renueva `mfa_verificado_en`, que el PDP exige reciente para acciones sensibles."""
    ahora = ahora or timezone.now()
    if not usuario.mfa_activo:
        return Resultado(False, "mfa_sin_enrolar")
    with transaction.atomic():
        # Misma serialización que al confirmar: un código no se acepta dos veces en paralelo.
        usuario = Usuario.objects.select_for_update().get(pk=usuario.pk)
        fallo = _validar_codigo(usuario, codigo, ip, ahora, "mfa_verificacion_fallida")
        if fallo is not None:
            return fallo
        registrar_evento(usuario.pk, "mfa_verificado", ip)
        return Resultado(True, "mfa_verificado")



# --------------------------------------------------------------------------- recuperación de contraseña asistida

# CONTROL: AUTENTICACIÓN: recuperación asistida de contraseña: la emite un operador y la entrega por un canal externo.
def emitir_restablecimiento(operador, objetivo, ip, ahora=None) -> Resultado:
    """El operador de identidades emite un código para `objetivo`. Devuelve el código en claro UNA vez; en la base solo queda su hash.

    Los códigos anteriores sin usar de esa persona dejan de servir (solo uno vigente a la vez)."""
    ahora = ahora or timezone.now()
    # Nadie se restablece a sí mismo: hace falta otra persona (separación de funciones), de modo que una cuenta de operador
    # comprometida no se auto-restablezca.
    if objetivo.pk == operador.pk:
        return Resultado(False, "no_a_si_mismo")
    # Una cuenta suspendida no se recupera por esta vía.
    if objetivo.estado_cuenta == "suspendida":
        return Resultado(False, "cuenta_suspendida")
    # El código en claro se devuelve una sola vez, al operador que lo emite; no se registra en ningún lado.
    codigo = restablecimiento.nuevo_codigo()
    with transaction.atomic():
        # Los códigos anteriores sin usar quedan inservibles: hay uno solo vigente por persona, y uno viejo filtrado no sirve.
        Restablecimiento.objects.filter(usuario=objetivo, usado_en__isnull=True).update(usado_en=ahora)
        # A la base va solo el SHA-256 del código normalizado.
        Restablecimiento.objects.create(usuario=objetivo, codigo_hash=restablecimiento.huella(restablecimiento.normalizar(codigo)),
                                        emitido_por=operador, vence_en=ahora + restablecimiento.VIGENCIA)
        # CONTROL: AUDITORÍA INALTERABLE: queda quién emitió el código y para quién, nunca el código.
        registrar_evento(operador.pk, "restablecimiento_emitido", ip, {"objetivo": objetivo.pk, "vence_minutos": int(restablecimiento.VIGENCIA.total_seconds() // 60)})
    return Resultado(True, "restablecimiento_emitido", detalle={"codigo_restablecimiento": codigo, "vence_en": (ahora + restablecimiento.VIGENCIA).isoformat()})


# CONTROL: AUTENTICACIÓN: registro por invitación: cada código permite crear una sola cuenta.
def emitir_invitacion(operador, nota, ip, ahora=None) -> Resultado:
    """El operador de identidades emite una invitación para crear UNA cuenta. El código en claro se devuelve UNA vez; en la base
    solo queda su hash. La nota (para quién es, sin datos personales) ayuda a saber qué invitaciones siguen pendientes."""
    ahora = ahora or timezone.now()
    nota = nota.strip() if isinstance(nota, str) else ""
    # CONTROL: VALIDACIÓN DE ENTRADAS: tope de largo. La nota es una ayuda para el operador y no debe llevar datos personales.
    if len(nota) > 120:
        return Resultado(False, "datos_invalidos", detalle={"errores": ["la nota admite hasta 120 caracteres"]})
    # Se devuelve en claro una sola vez; en la base queda el hash.
    codigo = restablecimiento.nuevo_codigo()
    vence = ahora + timedelta(days=settings.SIGET_INVITACION_DIAS)
    with transaction.atomic():
        fila = Invitacion.objects.create(codigo_hash=restablecimiento.huella(restablecimiento.normalizar(codigo)), emitida_por=operador,
                                         nota=nota, vence_en=vence)
        # CONTROL: AUDITORÍA INALTERABLE: se registra la invitación (id y vigencia), no su código.
        registrar_evento(operador.pk, "invitacion_emitida", ip, {"invitacion": fila.pk, "vence_dias": settings.SIGET_INVITACION_DIAS})
    return Resultado(True, "invitacion_emitida", detalle={"id": fila.pk, "codigo_invitacion": codigo, "vence_en": vence.isoformat()})


def invitaciones(ahora=None, limite=50):
    """Metadatos de las invitaciones más recientes (nunca el código): para que el operador vea cuáles siguen pendientes."""
    ahora = ahora or timezone.now()
    # CONTROL: PRIVACIDAD: minimización: solo metadatos; ni el código ni su hash salen de aquí.
    filas = Invitacion.objects.order_by("-creado_en", "-id")[:limite]
    return [{"id": f.pk, "nota": f.nota, "emitida_por": f.emitida_por_id, "creado_en": f.creado_en.isoformat(),
             "vence_en": f.vence_en.isoformat(), "usada": f.usada_en is not None,
             "estado": "usada" if f.usada_en else ("vigente" if ahora < f.vence_en else "vencida")} for f in filas]


# CONTROL: AUTENTICACIÓN: uso del código de restablecimiento.
def restablecer_contrasena(username, codigo, nueva, ip, ahora=None) -> Resultado:
    """Usa un código para fijar una contraseña nueva. Cualquier fallo responde lo mismo («código inválido»): no se revela
    si la cuenta existe, si el código era de otra persona ni si ya venció. El segundo factor sigue exigiéndose al entrar."""
    ahora = ahora or timezone.now()
    username = (username or "").strip().lower() if isinstance(username, str) else ""
    # CONTROL: VALIDACIÓN DE ENTRADAS: forma canónica del código; si no tiene la forma de un código, ni se consulta la base.
    normal = restablecimiento.normalizar(codigo)
    with transaction.atomic():
        fila = None
        if username and normal:
            # La fila del código se bloquea: dos usos simultáneos del mismo código no pueden ganar los dos. Se busca por huella
            # y por usuario a la vez, así un código de otra persona no sirve.
            fila = (Restablecimiento.objects.select_for_update(of=("self",)).select_related("usuario")
                    .filter(codigo_hash=restablecimiento.huella(normal), usuario__username=username).first())
        # CONTROL: AUTENTICACIÓN: código inexistente, de otra persona, usado, vencido o de cuenta suspendida: un solo resultado.
        # Se gasta igual el cálculo de Argon2 para que ni el tiempo diga cuál fue el caso, y se registra el intento.
        if fila is None or not restablecimiento.vigente(fila.vence_en, fila.usado_en, ahora) or fila.usuario.estado_cuenta == "suspendida":
            registrar_evento(fila.usuario_id if fila else None, "restablecimiento_rechazado", ip, {"huella": _huella(username)})
            contrasenas.verificacion_falsa(nueva if isinstance(nueva, str) else "")
            return Resultado(False, "codigo_invalido")
        # CONTROL: AUTENTICACIÓN: la contraseña nueva pasa por la misma política que en el registro.
        errores = contrasenas.errores_de_contrasena(nueva, username)
        if errores:
            # El código NO se gasta: la persona puede corregir y reintentar dentro de su vigencia
            return Resultado(False, "datos_invalidos", detalle={"errores": errores})
        # Éxito: contraseña nueva, contador de fallos en cero y bloqueo levantado; el código queda gastado y se revocan TODAS
        # las sesiones (puede que alguien más las tuviera). El segundo factor se sigue exigiendo al entrar.
        usuario = fila.usuario
        # CONTROL: AUTENTICACIÓN: se guarda el hash Argon2 de la contraseña nueva.
        Usuario.objects.filter(pk=usuario.pk).update(password_hash=contrasenas.hashear(nueva), intentos_fallidos=0, bloqueado_hasta=None)
        Restablecimiento.objects.filter(pk=fila.pk).update(usado_en=ahora)
        _revocar_todas(usuario.pk)
        # CONTROL: AUDITORÍA INALTERABLE: queda qué operador emitió el código; la contraseña no se registra.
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
        # Se bloquea la fila: dos cambios simultáneos no se pisan, y los intentos fallidos se cuentan sin carreras.
        usuario = Usuario.objects.select_for_update().filter(pk=usuario_id).first()
        if usuario is None:
            return Resultado(False, "credenciales_invalidas")
        if bloqueo.esta_bloqueado(usuario.bloqueado_hasta, ahora):
            contrasenas.verificacion_falsa(actual)
            registrar_evento(usuario.pk, "cambio_contrasena_rechazado_bloqueada", ip)
            return Resultado(False, "credenciales_invalidas")
        # CONTROL: AUTENTICACIÓN: la contraseña actual se verifica con la misma función que el login; sin ella, una sesión
        # robada bastaría para cambiar la contraseña y adueñarse de la cuenta.
        if not contrasenas.verificar(actual, usuario.password_hash):
            # CONTROL DE INTENTOS FALLIDOS: equivocarse con la contraseña actual al cambiarla también cuenta; si bloquea, se cierran todas las sesiones
            fallo = _registrar_fallo(usuario, ip, ahora, "contrasena_actual_incorrecta", evento="cambio_contrasena_fallido")
            if Usuario.objects.filter(pk=usuario.pk, bloqueado_hasta__isnull=False).exists():
                _revocar_todas(usuario.pk)
            return fallo
        errores = contrasenas.errores_de_contrasena(nueva, usuario.username)
        # La contraseña nueva debe ser distinta de la actual.
        if not errores and nueva == actual:
            errores = ["debe ser distinta de la actual"]
        if errores:
            return Resultado(False, "datos_invalidos", detalle={"errores": errores})
        # CONTROL: AUTENTICACIÓN: se guarda el hash Argon2 de la contraseña nueva y se reinicia el contador de fallos.
        Usuario.objects.filter(pk=usuario.pk).update(password_hash=contrasenas.hashear(nueva), intentos_fallidos=0, bloqueado_hasta=None)
        # CONTROL: SESIONES Y TOKENS: se conserva el vencimiento de la sesión actual para que la nueva no lo prolongue.
        vencimiento = Sesion.objects.filter(pk=sesion_id, usuario_id=usuario.pk).values_list("expira_en", flat=True).first()
        cerradas = Sesion.objects.filter(usuario_id=usuario.pk, revocada=False).exclude(pk=sesion_id).update(revocada=True)
        Sesion.objects.filter(pk=sesion_id, usuario_id=usuario.pk).update(revocada=True)
        nuevo = _crear_sesion(usuario, _scope_para(usuario), ip, ahora, "sesion_nueva_tras_cambio_contrasena", vencimiento_anterior=vencimiento)
        Sesion.objects.filter(pk=sesion_id, usuario_id=usuario.pk).update(
            reemplazada_por=Sesion.objects.get(refresh_hash=tokens.hash_refresh(nuevo.refresh)))
        # CONTROL: AUDITORÍA INALTERABLE: solo la cantidad de sesiones cerradas, nunca las contraseñas.
        registrar_evento(usuario.pk, "contrasena_cambiada", ip, {"sesiones_cerradas": cerradas})
    return Resultado(True, "contrasena_cambiada", access=nuevo.access, refresh=nuevo.refresh, scope=nuevo.scope, expira_en=nuevo.expira_en,
                     detalle={"sesiones_cerradas": cerradas})
