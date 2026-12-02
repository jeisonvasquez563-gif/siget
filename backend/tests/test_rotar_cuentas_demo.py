"""Rotación de las credenciales de demostración: el generador y el comando `rotar_cuentas_demo`.

Sin base de datos (como el resto de las pruebas de CI): el comando se prueba contra una base en memoria que imita lo que usa
(Usuario, Sesion, los eventos de seguridad y la transacción, que revierte si algo falla). Lo que toca la base real (permisos de
UPDATE del rol de la aplicación) se comprueba al correr el comando con --ensayo en VM1 (docs/runbook.md, sección 49).
"""
import copy
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import StringIO
from types import SimpleNamespace

import pyotp
import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.autenticacion import contrasenas, mfa
from apps.nucleo import credenciales_demo
from apps.nucleo.management.commands import rotar_cuentas_demo as rotar
from apps.nucleo.management.commands import sembrar_demo

PERSONAS = sembrar_demo.PERSONAS
ANTES = datetime(2026, 11, 1, tzinfo=timezone.utc)
FORMATO = r"[a-z2-9]{4}(-[a-z2-9]{4}){3}"
SECRETO_VIEJO = mfa.nuevo_secreto()  # se genera en cada corrida: ningún secreto escrito en el código (Gitleaks)


# --------------------------------------------------------------------------- el generador

def test_la_contrasena_tiene_cuatro_grupos_de_cuatro_con_el_alfabeto_sin_ambiguos():
    for _ in range(300):
        c = credenciales_demo.contrasena_nueva("ana.ciudadana")
        assert re.fullmatch(FORMATO, c)
        assert set(c.replace("-", "")) <= set(credenciales_demo.ALFABETO)
        assert not set("01OlIi") & set(c)


def test_la_contrasena_tiene_al_menos_75_bits_y_no_se_repite():
    assert credenciales_demo.bits_de_entropia() >= credenciales_demo.ENTROPIA_MINIMA_BITS == 75
    assert len({credenciales_demo.contrasena_nueva("x.usuario") for _ in range(500)}) == 500


def test_la_contrasena_pasa_la_politica_de_la_plataforma():
    for usuario, *_ in PERSONAS:
        assert contrasenas.errores_de_contrasena(credenciales_demo.contrasena_nueva(usuario), usuario) == []


def test_si_la_politica_rechaza_se_reintenta(monkeypatch):
    respuestas = iter([["rechazada"], ["rechazada"], []])
    monkeypatch.setattr(credenciales_demo.contrasenas, "errores_de_contrasena", lambda c, u: next(respuestas))
    assert re.fullmatch(FORMATO, credenciales_demo.contrasena_nueva("ana.ciudadana"))
    assert next(respuestas, "agotado") == "agotado"  # las tres respuestas se consumieron


def test_sembrar_demo_usa_el_generador_compartido():
    assert sembrar_demo.credenciales_demo is credenciales_demo
    assert not hasattr(sembrar_demo, "PALABRAS") and not hasattr(sembrar_demo, "_contrasena")


# --------------------------------------------------------------------------- base en memoria

class _Consulta:
    def __init__(self, filas):
        self.filas = filas

    def __iter__(self):
        return iter(list(self.filas))

    def count(self):
        return len(self.filas)

    def update(self, **campos):
        for fila in self.filas:
            for k, v in campos.items():
                setattr(fila, k, v)
        return len(self.filas)


class _Manager:
    def __init__(self, bd, tabla):
        self.bd, self.tabla = bd, tabla

    def filter(self, **criterios):
        def cumple(fila):
            for k, v in criterios.items():
                if k == "username__in":
                    ok = fila.username in v
                else:
                    ok = getattr(fila, k) == v
                if not ok:
                    return False
            return True
        return _Consulta([f for f in getattr(self.bd, self.tabla) if cumple(f)])


class _BD:
    def __init__(self):
        self.usuarios, self.sesiones, self.eventos, self.membresias, self.tramites = [], [], [], ["m1", "m2"], ["t1"]
        self.confirmaciones = self.reversiones = 0

    @contextmanager
    def atomic(self):
        foto = copy.deepcopy((self.usuarios, self.sesiones, self.eventos))
        try:
            yield
        except BaseException:
            self.usuarios, self.sesiones, self.eventos = foto
            self.reversiones += 1
            raise
        self.confirmaciones += 1

    def agregar(self, username, **extra):
        campos = dict(pk=len(self.usuarios) + 1, username=username, estado_cuenta="activa", bloqueado_hasta=None, intentos_fallidos=0,
                      password_hash=contrasenas.hashear(f"vieja-{username}-contrasena"), mfa_secreto=mfa.cifrar(settings.SIGET_MFA_KEY, SECRETO_VIEJO),
                      mfa_activo=True, mfa_verificado_en=ANTES, mfa_ultimo_paso=123456)
        campos.update(extra)
        self.usuarios.append(SimpleNamespace(**campos))
        return self.usuarios[-1]

    def sesion(self, usuario, revocada=False):
        self.sesiones.append(SimpleNamespace(usuario_id=usuario.pk, revocada=revocada))


@pytest.fixture
def bd(monkeypatch):
    base = _BD()
    monkeypatch.setattr(rotar, "Usuario", SimpleNamespace(objects=_Manager(base, "usuarios")))
    monkeypatch.setattr(rotar, "Sesion", SimpleNamespace(objects=_Manager(base, "sesiones")))
    monkeypatch.setattr(rotar.transaction, "atomic", base.atomic)
    monkeypatch.setattr(rotar.auth, "_revocar_todas", lambda uid: _Manager(base, "sesiones").filter(usuario_id=uid, revocada=False).update(revocada=True))
    monkeypatch.setattr(rotar.auth, "registrar_evento", lambda actor, evento, ip, detalle=None: base.eventos.append((actor, evento, ip, detalle)))
    return base


def _correr(*args):
    salida, errores = StringIO(), StringIO()
    call_command("rotar_cuentas_demo", *args, stdout=salida, stderr=errores)
    return salida.getvalue(), errores.getvalue()


def _sembrar_todo(bd):
    for usuario, *_ in PERSONAS:
        bd.sesion(bd.agregar(usuario))
    tecnica = bd.agregar("siembra.tecnica", estado_cuenta="suspendida")
    ajena = bd.agregar("otra.persona")
    bd.sesion(ajena)
    return tecnica, ajena


def _por_nombre(bd, nombre):
    return next(u for u in bd.usuarios if u.username == nombre)


# --------------------------------------------------------------------------- el comando

def test_rota_hash_secreto_y_segundo_factor_de_cada_persona_y_la_vieja_deja_de_servir(bd):
    _sembrar_todo(bd)
    antes = {u.username: (u.password_hash, u.mfa_secreto) for u in bd.usuarios}
    salida, _ = _correr()
    lineas = salida.splitlines()
    assert len(lineas) == len(PERSONAS)
    ahora = datetime.now(timezone.utc)
    for linea, (usuario, descripcion, *_) in zip(lineas, PERSONAS):
        nombre, desc, clave, secreto = linea.split("|")
        assert (nombre, desc) == (usuario, descripcion)
        assert re.fullmatch(FORMATO, clave) and re.fullmatch(r"[A-Z2-7]{32}", secreto)
        u = _por_nombre(bd, usuario)
        assert (u.password_hash, u.mfa_secreto) != antes[usuario]
        assert contrasenas.verificar(clave, u.password_hash)
        assert not contrasenas.verificar(f"vieja-{usuario}-contrasena", u.password_hash)
        assert mfa.descifrar(settings.SIGET_MFA_KEY, u.mfa_secreto) == secreto != SECRETO_VIEJO
        assert u.mfa_activo is True and u.mfa_verificado_en > ANTES and u.mfa_ultimo_paso is None
        # con el secreto nuevo (y el contador en NULL) el código sirve para entrar; uno del secreto viejo, no
        assert mfa.paso_valido(secreto, pyotp.TOTP(secreto).at(ahora), ahora, u.mfa_ultimo_paso) is not None
        assert mfa.paso_valido(secreto, pyotp.TOTP(SECRETO_VIEJO).at(ahora), ahora, None) is None


def test_revoca_todas_las_sesiones_de_las_personas_y_deja_un_evento_por_cuenta(bd):
    _, ajena = _sembrar_todo(bd)
    bd.sesion(_por_nombre(bd, "ana.ciudadana"), revocada=True)
    _correr()
    assert all(s.revocada for s in bd.sesiones if s.usuario_id != ajena.pk)
    assert [s.revocada for s in bd.sesiones if s.usuario_id == ajena.pk] == [False]
    assert len(bd.eventos) == len(PERSONAS)
    assert all(e[1] == "credenciales_demo_rotadas" and e[3]["origen"] == "rotar_cuentas_demo" for e in bd.eventos)
    assert {e[3]["sesiones_cerradas"] for e in bd.eventos} == {1}  # la de Ana ya estaba revocada: no cuenta dos veces


def test_no_toca_la_cuenta_tecnica_ni_cuentas_ajenas_ni_membresias_ni_tramites(bd):
    tecnica, ajena = _sembrar_todo(bd)
    fotos = (copy.deepcopy(tecnica), copy.deepcopy(ajena))
    salida, _ = _correr()
    assert "siembra.tecnica" not in salida and "otra.persona" not in salida
    assert (tecnica, ajena) == fotos
    assert bd.membresias == ["m1", "m2"] and bd.tramites == ["t1"]


def test_las_cuentas_suspendidas_o_bloqueadas_se_avisan_por_stderr_y_no_se_rotan(bd):
    for usuario, *_ in PERSONAS:
        bd.agregar(usuario)
    suspendida, bloqueada = _por_nombre(bd, "fabio.mop"), _por_nombre(bd, "flor.mop")
    suspendida.estado_cuenta, bloqueada.estado_cuenta = "suspendida", "bloqueada"
    antes = (copy.deepcopy(suspendida), copy.deepcopy(bloqueada))
    salida, errores = _correr()
    assert "fabio.mop" not in salida and "flor.mop" not in salida and len(salida.splitlines()) == len(PERSONAS) - 2
    assert "fabio.mop está suspendida" in errores and "flor.mop está bloqueada" in errores
    assert (suspendida, bloqueada) == antes


def test_un_bloqueo_por_intentos_se_avisa_y_no_se_modifica(bd):
    bd.agregar("ana.ciudadana", intentos_fallidos=2, bloqueado_hasta=datetime.now(timezone.utc) + timedelta(hours=1))
    salida, errores = _correr("--solo", "ana.ciudadana")
    u = _por_nombre(bd, "ana.ciudadana")
    assert salida.startswith("ana.ciudadana|") and "sigue bloqueada por intentos fallidos" in errores
    assert u.intentos_fallidos == 2 and u.bloqueado_hasta is not None


def test_las_personas_que_no_existen_se_omiten_con_aviso(bd):
    bd.agregar("ana.ciudadana")
    salida, errores = _correr()
    assert len(salida.splitlines()) == 1 and "beto.ciudadano no existe" in errores


def test_solo_rota_un_subconjunto_en_el_orden_de_personas(bd):
    _sembrar_todo(bd)
    antes = {u.username: u.password_hash for u in bd.usuarios}
    salida, _ = _correr("--solo", "aldo.auditor, ana.ciudadana")
    assert [linea.split("|")[0] for linea in salida.splitlines()] == ["ana.ciudadana", "aldo.auditor"]
    cambiados = {u.username for u in bd.usuarios if u.password_hash != antes[u.username]}
    assert cambiados == {"ana.ciudadana", "aldo.auditor"}


@pytest.mark.parametrize("solo", ["siembra.tecnica", "ana.ciudadana,otra.persona", " , "])
def test_solo_con_un_usuario_fuera_de_personas_falla_sin_tocar_nada(bd, solo):
    _sembrar_todo(bd)
    antes = copy.deepcopy(bd.usuarios)
    with pytest.raises(CommandError):
        _correr("--solo", solo)
    assert bd.usuarios == antes and bd.eventos == []


def test_el_ensayo_no_cambia_nada_y_no_imprime_credenciales(bd):
    _sembrar_todo(bd)
    antes = copy.deepcopy((bd.usuarios, bd.sesiones))
    salida, errores = _correr("--ensayo")
    assert salida.strip() == "# ENSAYO: todo se revirtió, no quedó ningún dato"
    assert "|" not in salida + errores and f"se rotarían {len(PERSONAS)} cuenta(s)" in errores
    assert (bd.usuarios, bd.sesiones) == antes and bd.eventos == [] and bd.reversiones == 1 and bd.confirmaciones == 0


def test_si_algo_falla_a_mitad_no_se_rota_ninguna_ni_se_imprime_nada(bd, monkeypatch):
    _sembrar_todo(bd)
    antes = copy.deepcopy((bd.usuarios, bd.sesiones))
    llamadas = []

    def falla_en_la_cuarta(actor, evento, ip, detalle=None):
        llamadas.append(actor)
        if len(llamadas) == 4:
            raise RuntimeError("falla simulada")
        bd.eventos.append((actor, evento, ip, detalle))

    monkeypatch.setattr(rotar.auth, "registrar_evento", falla_en_la_cuarta)
    salida, errores = StringIO(), StringIO()
    with pytest.raises(RuntimeError):
        call_command("rotar_cuentas_demo", stdout=salida, stderr=errores)
    assert salida.getvalue() == "" and (bd.usuarios, bd.sesiones) == antes and bd.eventos == []


def test_en_modo_real_solo_se_imprimen_lineas_de_credenciales_y_lo_demas_va_a_stderr(bd):
    _sembrar_todo(bd)
    salida, errores = _correr()
    assert all(linea.count("|") == 3 for linea in salida.splitlines()) and "reenrolar el TOTP" in errores
    assert bd.confirmaciones == 1
