"""Crea las cuentas de evaluación de TODOS los roles y de TODAS las instituciones activas (para quien evalúa la plataforma).

- 29 cuentas con las 6 instituciones activas de hoy: 2 ciudadanos, 3 por institución activa (funcionario, supervisor y
  coordinador institucional) y 9 de plataforma (infraestructura, identidades x2, catálogo x2, seguridad x2, secretos y auditor).
  Los roles con control dual (identidades y catálogo) tienen dos cuentas porque quien propone no aprueba; seguridad también,
  para que una pueda desbloquear a la otra.
- El prefijo (`--prefijo`, obligatorio, de 2 a 6 caracteres [a-z0-9]) se elige al ejecutar: los nombres reales no quedan en el
  repositorio y nadie los puede adivinar para bloquearlos. El nombre más largo posible, `{p}.{inst}.coordinador` con una
  institución de 10 caracteres y un prefijo de 6, tiene 29 caracteres (el límite de la plataforma es 32).
- Las cuentas se crean como las crearía el registro (Argon2) y con el segundo factor ya enrolado, igual que `sembrar_demo`.
  Son cuentas de prueba: no llevan datos personales (el perfil es opcional y no se crea).
- Idempotente: una cuenta que ya existe no se toca. Una sola transacción; las credenciales se imprimen DESPUÉS de confirmarla.
- Imprime en stdout SOLO una línea por cuenta nueva, con el formato de `sembrar_demo`: usuario|descripcion|contrasena|secreto_totp.
  Redirigir stdout directo a un archivo local (nunca a pantalla ni a git). Todo lo demás va a stderr.
- `--ensayo`: todo dentro de una transacción que se revierte; no imprime credenciales y dice por stderr cuántas crearía.
- `--suspender`: al terminar la evaluación, suspende esas cuentas (las que existan) y revoca sus sesiones; no borra nada.
"""
import re
import unicodedata

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.autenticacion import contrasenas, mfa
from apps.autenticacion import servicio as auth
from apps.catalogo.models import Institucion
from apps.identidad.models import Membresia, Usuario
from apps.nucleo import credenciales_demo

CUENTA_TECNICA = "siembra.tecnica"
EVENTO_CREADA = "cuenta_evaluacion_creada"
EVENTO_SUSPENDIDA = "cuenta_evaluacion_suspendida"
PREFIJO_RE = re.compile(r"^[a-z0-9]{2,6}$")
LARGO_MAXIMO = 32  # igual que `servicio.USERNAME_RE`: de 3 a 32 caracteres
LARGO_MAXIMO_INSTITUCION = 10  # 6 (prefijo) + 1 + 10 + 1 + 11 ("coordinador") = 29 <= 32

# nombre de la institución -> (identificador corto y estable, «del MOP» / «de AMPYME»: lo que sigue a «Funcionario»)
INSTITUCIONES = {
    "Alcaldía (Municipio de Panamá)": ("alcaldia", "de la Alcaldía de Panamá"),
    "Ministerio Público / 311": ("mp311", "del Ministerio Público / 311"),
    "AMPYME": ("ampyme", "de AMPYME"),
    "MINSA": ("minsa", "del MINSA"),
    "MOP": ("mop", "del MOP"),
    "MiAmbiente": ("miambiente", "de MiAmbiente"),
}

# (sufijo del usuario, descripción, rol de membresía) de cada cuenta por institución
ROLES_INSTITUCION = [
    ("funcionario", "Funcionario {de}", "funcionario"),
    ("supervisor", "Supervisor {de}", "supervisor"),
    ("coordinador", "Coordinación institucional {de}", "coordinador_institucional"),
]

# (sufijo del usuario, descripción, rol_plataforma, nivel_aseguramiento)
CIUDADANOS = [
    ("ciudadano1", "Ciudadano de prueba (1 de 2)", "ninguno", 1),
    ("ciudadano2", "Ciudadano de prueba (2 de 2)", "ninguno", 1),
]
PLATAFORMA = [
    ("infraestructura", "Operador de infraestructura", "operador_infraestructura", 2),
    ("identidades1", "Operador de identidades (1 de 2, control dual)", "operador_identidades", 2),
    ("identidades2", "Operador de identidades (2 de 2, control dual)", "operador_identidades", 2),
    ("catalogo1", "Operador de catálogo (1 de 2, control dual)", "operador_catalogo", 2),
    ("catalogo2", "Operador de catálogo (2 de 2, control dual)", "operador_catalogo", 2),
    ("seguridad1", "Operador de seguridad (1 de 2, puede desbloquear a la otra cuenta)", "operador_seguridad", 2),
    ("seguridad2", "Operador de seguridad (2 de 2, puede desbloquear a la otra cuenta)", "operador_seguridad", 2),
    ("secretos", "Custodio de secretos", "custodio_secretos", 2),
    ("auditor", "Auditor", "auditor", 3),
]


class _Revertir(Exception):
    pass


def identificador(nombre: str) -> str:
    """Identificador corto de una institución: el del mapa o, si no está, el nombre sin tildes, solo [a-z0-9] y a lo sumo 10."""
    if nombre in INSTITUCIONES:
        return INSTITUCIONES[nombre][0]
    sin_tildes = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", sin_tildes.lower())[:LARGO_MAXIMO_INSTITUCION]


def cuentas(prefijo: str, instituciones):
    """Lista de (usuario, descripción, rol_plataforma, nivel, [(institución, rol)]) en el orden de entrega."""
    resultado = [(f"{prefijo}.{s}", d, rp, n, []) for s, d, rp, n in CIUDADANOS]
    vistos = {}
    for inst in instituciones:
        ident = identificador(inst.nombre)
        if not ident or vistos.setdefault(ident, inst.nombre) != inst.nombre:
            raise CommandError(f"no se puede derivar un identificador único para la institución «{inst.nombre}» (daría «{ident}»)")
        de = INSTITUCIONES[inst.nombre][1] if inst.nombre in INSTITUCIONES else f"de {inst.nombre}"
        for sufijo, descripcion, rol in ROLES_INSTITUCION:
            resultado.append((f"{prefijo}.{ident}.{sufijo}", descripcion.format(de=de), "ninguno", 2, [(inst, rol)]))
    resultado += [(f"{prefijo}.{s}", d, rp, n, []) for s, d, rp, n in PLATAFORMA]
    for usuario, *_ in resultado:
        if len(usuario) > LARGO_MAXIMO or not auth.USERNAME_RE.match(usuario):
            raise CommandError(f"el usuario «{usuario}» no cumple las reglas de nombre de la plataforma (3 a 32 caracteres [a-z0-9._-])")
    return resultado


class Command(BaseCommand):
    help = "Crea las cuentas de evaluación de todos los roles y de todas las instituciones activas (o las suspende con --suspender)."

    def add_arguments(self, parser):
        parser.add_argument("--prefijo", required=True, help="Prefijo de los nombres de usuario: de 2 a 6 caracteres, solo minúsculas y números.")
        parser.add_argument("--ensayo", action="store_true", help="Hace todo dentro de una transacción que se revierte y no imprime credenciales.")
        parser.add_argument("--suspender", action="store_true", help="Suspende las cuentas de evaluación existentes con ese prefijo y revoca sus sesiones.")

    def handle(self, *args, **opciones):
        prefijo = opciones["prefijo"]
        if not isinstance(prefijo, str) or not PREFIJO_RE.match(prefijo):
            raise CommandError("--prefijo debe tener de 2 a 6 caracteres, solo minúsculas y números (a-z, 0-9)")
        accion = self._suspender if opciones["suspender"] else self._sembrar
        if opciones["ensayo"]:
            try:
                with transaction.atomic():
                    resultado = accion(prefijo)
                    raise _Revertir()
            except _Revertir:
                pass
            self.stderr.write(f"ensayo: todo se revirtió, no quedó ningún dato; se {'suspenderían' if opciones['suspender'] else 'crearían'} {len(resultado)} cuenta(s)")
            return
        with transaction.atomic():
            resultado = accion(prefijo)
        if opciones["suspender"]:
            self.stderr.write(f"suspendidas {len(resultado)} cuenta(s): sus sesiones se revocaron")
            return
        for linea in resultado:  # recién con la transacción confirmada: si algo falló antes, no se imprimió ninguna credencial
            self.stdout.write(linea)
        self.stderr.write(f"creadas {len(resultado)} cuenta(s) de evaluación; guardar la salida estándar en un archivo local (no en git)")

    def _sembrar(self, prefijo):
        ahora = timezone.now()
        cuentas_todas = cuentas(prefijo, Institucion.objects.filter(activa=True).order_by("id"))
        existentes = {u.username for u in Usuario.objects.filter(username__in=[c[0] for c in cuentas_todas])}
        nuevas = [c for c in cuentas_todas if c[0] not in existentes]
        if existentes:
            self.stderr.write(f"aviso: {len(existentes)} cuenta(s) ya existían y no se tocaron")
        if not nuevas:
            return []
        # Nadie se asigna a sí mismo (lo impone la base): las membresías las asigna una cuenta técnica sin acceso
        asignador, _ = Usuario.objects.get_or_create(username=CUENTA_TECNICA, defaults={"password_hash": contrasenas.hashear(credenciales_demo.contrasena_nueva(CUENTA_TECNICA)), "estado_cuenta": "suspendida"})
        lineas = []
        for usuario, descripcion, plataforma, nivel, membresias in nuevas:
            clave, secreto = credenciales_demo.contrasena_nueva(usuario), mfa.nuevo_secreto()
            u = Usuario.objects.create(username=usuario, password_hash=contrasenas.hashear(clave), rol_plataforma=plataforma,
                                       nivel_aseguramiento=nivel, mfa_activo=True, mfa_secreto=mfa.cifrar(settings.SIGET_MFA_KEY, secreto),
                                       mfa_verificado_en=ahora)
            for institucion, rol in membresias:
                Membresia.objects.create(usuario=u, institucion=institucion, rol=rol, asignado_por=asignador)
            auth.registrar_evento(u.pk, EVENTO_CREADA, None, {"origen": "sembrar_evaluacion", "rol_plataforma": plataforma, "roles": [r for _, r in membresias]})
            lineas.append(f"{usuario}|{descripcion}|{clave}|{secreto}")
        return lineas

    def _suspender(self, prefijo):
        # Todas las instituciones, activas o no: una cuenta creada antes de que se ocultara una institución también se suspende
        nombres = [c[0] for c in cuentas(prefijo, Institucion.objects.all().order_by("id"))]
        suspendidas = []
        for persona in Usuario.objects.filter(username__in=nombres):
            if persona.estado_cuenta == "suspendida":
                continue
            anterior = persona.estado_cuenta
            Usuario.objects.filter(pk=persona.pk).update(estado_cuenta="suspendida")
            auth._revocar_todas(persona.pk)
            auth.registrar_evento(persona.pk, EVENTO_SUSPENDIDA, None, {"origen": "sembrar_evaluacion", "estado_anterior": anterior})
            suspendidas.append(persona.username)
        return suspendidas
