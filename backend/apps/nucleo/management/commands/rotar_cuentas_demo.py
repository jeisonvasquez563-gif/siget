"""Rota las credenciales de las cuentas de demostración que YA existen, sin tocar sus trámites ni sus membresías.

- Por cada persona de `PERSONAS` que exista: contraseña nueva (fuerte, ver `credenciales_demo`), secreto TOTP nuevo (cifrado),
  segundo factor activo y verificado ahora, y el último paso TOTP usado en NULL (el secreto es nuevo: el contador anterior no
  tiene sentido). Se revocan TODAS sus sesiones y se deja un evento de seguridad, igual que al restablecer una contraseña.
- No toca `siembra.tecnica`, ninguna cuenta fuera de `PERSONAS` ni las cuentas bloqueadas o suspendidas (las avisa por stderr).
  Tampoco toca `intentos_fallidos` ni `bloqueado_hasta`: si una cuenta sigue bloqueada por intentos, lo avisa y la rota igual.
- Todo en una sola transacción: o se rotan todas o ninguna. Las credenciales se imprimen DESPUÉS de confirmar la transacción.
- Imprime en stdout SOLO una línea por cuenta rotada, con el formato de `sembrar_demo`: usuario|descripcion|contrasena|secreto_totp.
  Redirigir stdout directo a un archivo local (nunca a pantalla ni a git). Todo lo demás va a stderr.

Controles que implementa:
- CONTROL: SECRETOS -- las credenciales nuevas salen solo por stdout, tras confirmar, hacia un archivo local fuera del repositorio.
- CONTROL: AUTENTICACIÓN -- contraseña nueva con la política de la plataforma y revocación de todas las sesiones abiertas.
- CONTROL: SEGUNDO FACTOR -- secreto TOTP nuevo, cifrado en la base, y contador de pasos reiniciado.
- CONTROL: AUDITORÍA INALTERABLE -- cada rotación deja un evento de seguridad (solo inserción).
Mitiga que las credenciales de una demostración ya vista por otras personas sigan siendo válidas.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.autenticacion import contrasenas, mfa
from apps.autenticacion import servicio as auth
from apps.autenticacion.models import Sesion
from apps.identidad.models import Usuario
from apps.nucleo import credenciales_demo
from apps.nucleo.management.commands.sembrar_demo import PERSONAS

CUENTA_TECNICA = "siembra.tecnica"
EVENTO = "credenciales_demo_rotadas"


class _Revertir(Exception):
    """Señal interna para salir de `transaction.atomic()` y que Django revierta todo (modo `--ensayo`)."""

    pass


class Command(BaseCommand):
    help = "Rota la contraseña y el secreto TOTP de las cuentas de demostración existentes y revoca sus sesiones."

    def add_arguments(self, parser):
        parser.add_argument("--solo", help="Lista de usuarios separados por coma (deben estar en PERSONAS); por defecto, todas.")
        parser.add_argument("--ensayo", action="store_true", help="Hace todo dentro de una transacción que se revierte y no imprime credenciales.")

    def handle(self, *args, **opciones):
        """Elige las cuentas, rota dentro de una transacción y recién después imprime las credenciales."""
        descripciones = {p[0]: p[1] for p in PERSONAS}
        elegidos = self._elegidos(opciones["solo"], descripciones)
        if opciones["ensayo"]:
            # El ensayo ejecuta la rotación real y la revierte con una excepción: se prueba todo sin cambiar contraseñas
            # ni sesiones, y por eso tampoco imprime credenciales (no existirían en la base).
            try:
                with transaction.atomic():
                    rotadas = self._rotar(elegidos, descripciones)
                    raise _Revertir()
            except _Revertir:
                pass
            self.stdout.write("# ENSAYO: todo se revirtió, no quedó ningún dato")
            self.stderr.write(f"ensayo: se rotarían {len(rotadas)} cuenta(s)")
            return
        # CONTROL: SECRETOS -- atomicidad: o se rotan todas o ninguna, así no queda un lote a medias con credenciales perdidas.
        with transaction.atomic():
            rotadas = self._rotar(elegidos, descripciones)
        for linea in rotadas:  # recién con la transacción confirmada: si algo falló antes, no se imprimió ninguna credencial
            self.stdout.write(linea)
        self.stderr.write(f"rotadas {len(rotadas)} cuenta(s): sus sesiones se revocaron y hay que reenrolar el TOTP en las apps")

    def _elegidos(self, solo, descripciones):
        """Resuelve `--solo`; rechaza usuarios fuera de `PERSONAS` para no rotar por error una cuenta real."""
        # CONTROL: VALIDACIÓN DE ENTRADAS -- solo se aceptan nombres de la lista cerrada `PERSONAS`.
        if solo is None:
            return list(descripciones)
        pedidos = [u.strip() for u in solo.split(",") if u.strip()]
        if not pedidos:
            raise CommandError("--solo no trae ningún usuario")
        fuera = [u for u in pedidos if u not in descripciones]
        if fuera:
            raise CommandError(f"no están en PERSONAS: {', '.join(fuera)}")
        return [u for u in descripciones if u in pedidos]  # en el orden de PERSONAS, sin repetidos

    def _aviso(self, texto):
        """Avisos por stderr, para que stdout contenga únicamente líneas de credenciales."""
        self.stderr.write(f"aviso: {texto}")

    def _rotar(self, elegidos, descripciones):
        """Rota cada cuenta elegida y devuelve las líneas `usuario|descripcion|contrasena|secreto_totp` (sin imprimirlas)."""
        ahora = timezone.now()
        existentes = {u.username: u for u in Usuario.objects.filter(username__in=elegidos)}
        lineas = []
        for usuario in elegidos:
            persona = existentes.get(usuario)
            # La cuenta técnica está suspendida a propósito (solo sirve de asignadora): rotarla le daría una credencial usable.
            if usuario == CUENTA_TECNICA or persona is None:
                self._aviso(f"{usuario} no existe, se omite")
                continue
            if persona.estado_cuenta != "activa":
                self._aviso(f"{usuario} está {persona.estado_cuenta}: no se rota")
                continue
            if persona.bloqueado_hasta is not None and persona.bloqueado_hasta > ahora:
                self._aviso(f"{usuario} sigue bloqueada por intentos fallidos hasta {persona.bloqueado_hasta.isoformat()}: se rota pero el bloqueo no se toca")
            # CONTROL: AUTENTICACIÓN / SEGUNDO FACTOR -- hash Argon2 de la contraseña nueva y secreto TOTP cifrado con la
            # clave de la plataforma; en la base nunca queda ninguno en claro.
            clave, secreto = credenciales_demo.contrasena_nueva(usuario), mfa.nuevo_secreto()
            Usuario.objects.filter(pk=persona.pk).update(
                password_hash=contrasenas.hashear(clave), mfa_secreto=mfa.cifrar(settings.SIGET_MFA_KEY, secreto),
                mfa_activo=True, mfa_verificado_en=ahora, mfa_ultimo_paso=None)
            # CONTROL: AUTENTICACIÓN -- sin revocar las sesiones, quien tuviera una sesión abierta con la credencial vieja la conservaría.
            cerradas = Sesion.objects.filter(usuario_id=persona.pk, revocada=False).count()
            auth._revocar_todas(persona.pk)
            # CONTROL: AUDITORÍA INALTERABLE -- queda constancia de quién perdió sus sesiones y de qué origen (sin credenciales).
            auth.registrar_evento(persona.pk, EVENTO, None, {"sesiones_cerradas": cerradas, "origen": "rotar_cuentas_demo"})
            lineas.append(f"{usuario}|{descripciones[usuario]}|{clave}|{secreto}")
        return lineas
