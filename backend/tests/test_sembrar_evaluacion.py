"""Cuentas de evaluación: el comando `sembrar_evaluacion`.

Sin base de datos (como el resto de las pruebas de CI): el comando se prueba contra una base en memoria que imita lo que usa
(Usuario, Membresia, Institucion, los eventos de seguridad, la revocación de sesiones y la transacción, que revierte si algo
falla). Lo que toca la base real (disparadores y permisos de `app_role`) se comprueba al correr el comando con --ensayo en VM1
(docs/runbook.md, sección 54).
"""
import copy
import re
from contextlib import contextmanager
from io import StringIO
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.autenticacion import contrasenas, mfa
from apps.autenticacion import servicio as auth
from apps.nucleo.management.commands import sembrar_evaluacion as sembrar

ORIGINALES = ["Alcaldía (Municipio de Panamá)", "Ministerio Público / 311", "AMPYME", "MINSA", "MOP", "MiAmbiente"]
OCULTAS = ["Registro Público de Panamá", "ATTT", "MEDUCA"]
FORMATO = r"[a-z2-9]{4}(-[a-z2-9]{4}){3}"
PREFIJO = "ev7k"


# --------------------------------------------------------------------------- base en memoria

class _Consulta:
    def __init__(self, filas):
        self.filas = filas

    def __iter__(self):
        return iter(list(self.filas))

    def order_by(self, *_):
        return _Consulta(sorted(self.filas, key=lambda f: f.pk))

    def update(self, **campos):
        for fila in self.filas:
            for k, v in campos.items():
                setattr(fila, k, v)
        return len(self.filas)


class _Usuarios:
    def __init__(self, bd):
        self.bd = bd

    def filter(self, **criterios):
        def cumple(f):
            return all((f.username in v) if k == "username__in" else getattr(f, k) == v for k, v in criterios.items())
        return _Consulta([f for f in self.bd.usuarios if cumple(f)])

    def create(self, **campos):
        u = SimpleNamespace(**{"pk": len(self.bd.usuarios) + 1, "estado_cuenta": "activa", **campos})
        self.bd.usuarios.append(u)
        return u

    def get_or_create(self, username, defaults):
        for u in self.bd.usuarios:
            if u.username == username:
                return u, False
        return self.create(username=username, nivel_aseguramiento=1, rol_plataforma="ninguno", mfa_activo=False, **defaults), True


class _Instituciones:
    def __init__(self, bd):
        self.bd = bd

    def filter(self, **criterios):
        return _Consulta([i for i in self.bd.instituciones if all(getattr(i, k) == v for k, v in criterios.items())])

    def all(self):
        return _Consulta(list(self.bd.instituciones))


class _Membresias:
    def __init__(self, bd):
        self.bd = bd

    def create(self, usuario, institucion, rol, asignado_por):
        # lo que imponen los disparadores y la restricción de la base
        assert usuario.rol_plataforma == "ninguno", "un rol de plataforma no puede tener membresías de institución"
        assert institucion.activa, "una institución inactiva no admite membresías nuevas"
        assert asignado_por.pk != usuario.pk, "nadie se asigna a sí mismo"
        self.bd.membresias.append(SimpleNamespace(usuario=usuario, institucion=institucion, rol=rol, asignado_por=asignado_por))


class _BD:
    def __init__(self, instituciones=ORIGINALES, ocultas=OCULTAS):
        self.usuarios, self.membresias, self.eventos, self.revocadas = [], [], [], []
        self.instituciones = [SimpleNamespace(pk=n, nombre=nombre, activa=True) for n, nombre in enumerate(instituciones, 1)]
        self.instituciones += [SimpleNamespace(pk=100 + n, nombre=nombre, activa=False) for n, nombre in enumerate(ocultas, 1)]
        self.confirmaciones = self.reversiones = 0

    @contextmanager
    def atomic(self):
        foto = copy.deepcopy((self.usuarios, self.membresias, self.eventos, self.revocadas))
        try:
            yield
        except BaseException:
            self.usuarios, self.membresias, self.eventos, self.revocadas = foto
            self.reversiones += 1
            raise
        self.confirmaciones += 1


@pytest.fixture
def bd(monkeypatch):
    base = _BD()
    monkeypatch.setattr(sembrar, "Usuario", SimpleNamespace(objects=_Usuarios(base)))
    monkeypatch.setattr(sembrar, "Institucion", SimpleNamespace(objects=_Instituciones(base)))
    monkeypatch.setattr(sembrar, "Membresia", SimpleNamespace(objects=_Membresias(base)))
    monkeypatch.setattr(sembrar.transaction, "atomic", base.atomic)
    monkeypatch.setattr(sembrar.auth, "_revocar_todas", lambda uid: base.revocadas.append(uid))
    monkeypatch.setattr(sembrar.auth, "registrar_evento", lambda actor, evento, ip, detalle=None: base.eventos.append((actor, evento, ip, detalle)))
    return base


def _correr(*args):
    salida, errores = StringIO(), StringIO()
    call_command("sembrar_evaluacion", *args, stdout=salida, stderr=errores)
    return salida.getvalue(), errores.getvalue()


def _lineas(salida):
    return [linea.split("|") for linea in salida.splitlines()]


# --------------------------------------------------------------------------- el prefijo

@pytest.mark.parametrize("prefijo", ["a", "abcdefg", "AB", "ab.c", "ab_c", "ab-c", "ñandú", "a b", "", "ab\n"])
def test_un_prefijo_invalido_falla_sin_crear_nada(bd, prefijo):
    with pytest.raises(CommandError):
        _correr("--prefijo", prefijo)
    assert bd.usuarios == [] and bd.eventos == []


def test_el_prefijo_es_obligatorio(bd):
    with pytest.raises(CommandError):
        _correr()
    assert bd.usuarios == []


@pytest.mark.parametrize("prefijo", ["ab", "a1", "99", "abcdef", "a1b2c3"])
def test_los_prefijos_validos_de_2_a_6_se_aceptan(bd, prefijo):
    salida, _ = _correr("--prefijo", prefijo)
    assert len(salida.splitlines()) == 29 and all(l.startswith(f"{prefijo}.") for l in salida.splitlines())


# --------------------------------------------------------------------------- las 29 cuentas

def test_crea_29_cuentas_con_los_nombres_los_roles_y_los_niveles_correctos(bd):
    salida, _ = _correr("--prefijo", PREFIJO)
    filas = _lineas(salida)
    assert len(filas) == 29 and all(len(f) == 4 for f in filas)
    p = PREFIJO
    esperadas = {f"{p}.ciudadano1": ("ninguno", 1), f"{p}.ciudadano2": ("ninguno", 1),
                 f"{p}.infraestructura": ("operador_infraestructura", 2),
                 f"{p}.identidades1": ("operador_identidades", 2), f"{p}.identidades2": ("operador_identidades", 2),
                 f"{p}.catalogo1": ("operador_catalogo", 2), f"{p}.catalogo2": ("operador_catalogo", 2),
                 f"{p}.seguridad1": ("operador_seguridad", 2), f"{p}.seguridad2": ("operador_seguridad", 2),
                 f"{p}.secretos": ("custodio_secretos", 2), f"{p}.auditor": ("auditor", 3)}
    for ident in ["alcaldia", "mp311", "ampyme", "minsa", "mop", "miambiente"]:
        for sufijo in ["funcionario", "supervisor", "coordinador"]:
            esperadas[f"{p}.{ident}.{sufijo}"] = ("ninguno", 2)
    assert {u.username: (u.rol_plataforma, u.nivel_aseguramiento) for u in bd.usuarios if u.username != "siembra.tecnica"} == esperadas
    assert [f[0] for f in filas] == [u.username for u in bd.usuarios if u.username != "siembra.tecnica"]


def test_cada_cuenta_de_institucion_tiene_su_membresia_del_rol_correcto_y_las_demas_ninguna(bd):
    _correr("--prefijo", PREFIJO)
    roles = {"funcionario": "funcionario", "supervisor": "supervisor", "coordinador": "coordinador_institucional"}
    por_usuario = {m.usuario.username: m for m in bd.membresias}
    assert len(bd.membresias) == len(por_usuario) == 18
    nombres = {"alcaldia": "Alcaldía (Municipio de Panamá)", "mp311": "Ministerio Público / 311", "ampyme": "AMPYME",
               "minsa": "MINSA", "mop": "MOP", "miambiente": "MiAmbiente"}
    for ident, nombre in nombres.items():
        for sufijo, rol in roles.items():
            m = por_usuario[f"{PREFIJO}.{ident}.{sufijo}"]
            assert (m.institucion.nombre, m.rol) == (nombre, rol)
    assert all(m.asignado_por.username == "siembra.tecnica" and m.asignado_por.estado_cuenta == "suspendida" for m in bd.membresias)


def test_las_descripciones_sirven_para_quien_evalua(bd):
    salida, _ = _correr("--prefijo", PREFIJO)
    desc = {f[0].removeprefix(f"{PREFIJO}."): f[1] for f in _lineas(salida)}
    assert desc["mop.funcionario"] == "Funcionario del MOP"
    assert desc["ampyme.supervisor"] == "Supervisor de AMPYME"
    assert desc["minsa.coordinador"] == "Coordinación institucional del MINSA"
    assert desc["identidades1"] == "Operador de identidades (1 de 2, control dual)"
    assert desc["identidades2"] == "Operador de identidades (2 de 2, control dual)"
    assert desc["auditor"] == "Auditor" and "Ciudadano" in desc["ciudadano1"]
    assert len(set(desc.values())) == 29 and all("|" not in d for d in desc.values())


def test_cada_cuenta_sale_con_segundo_factor_enrolado_y_una_clave_que_sirve(bd):
    salida, _ = _correr("--prefijo", PREFIJO)
    por_nombre = {u.username: u for u in bd.usuarios}
    for usuario, _, clave, secreto in _lineas(salida):
        u = por_nombre[usuario]
        assert re.fullmatch(FORMATO, clave) and re.fullmatch(r"[A-Z2-7]{32}", secreto)
        assert contrasenas.verificar(clave, u.password_hash)
        assert u.mfa_activo is True and u.mfa_verificado_en is not None
        assert mfa.descifrar(sembrar.settings.SIGET_MFA_KEY, u.mfa_secreto) == secreto


def test_las_contrasenas_cumplen_la_politica_y_no_se_repiten(bd):
    salida, _ = _correr("--prefijo", PREFIJO)
    claves = [f[2] for f in _lineas(salida)]
    assert len(set(claves)) == 29
    for usuario, _, clave, _ in _lineas(salida):
        assert contrasenas.errores_de_contrasena(clave, usuario) == []


def test_se_deja_un_evento_de_seguridad_por_cuenta_creada_sin_credenciales(bd):
    salida, _ = _correr("--prefijo", PREFIJO)
    assert len(bd.eventos) == 29 and {e[1] for e in bd.eventos} == {"cuenta_evaluacion_creada"}
    assert {e[0] for e in bd.eventos} == {u.pk for u in bd.usuarios if u.username != "siembra.tecnica"}
    texto = repr(bd.eventos)
    assert not any(clave in texto for _, _, clave, _ in _lineas(salida))


# --------------------------------------------------------------------------- instituciones activas

def test_solo_se_crean_cuentas_de_las_instituciones_activas(bd):
    salida, _ = _correr("--prefijo", PREFIJO)
    assert not any(x in salida for x in (".registropublico", ".attt", ".meduca", ".registro")) and len(_lineas(salida)) == 29
    assert {m.institucion.nombre for m in bd.membresias} == set(ORIGINALES)


def test_una_institucion_activa_fuera_del_mapa_recibe_un_identificador_seguro(monkeypatch):
    base = _BD(ORIGINALES + ["Ministerio de Educación y Cultura (MEDUCA) Ñandú"], ocultas=[])
    monkeypatch.setattr(sembrar, "Usuario", SimpleNamespace(objects=_Usuarios(base)))
    monkeypatch.setattr(sembrar, "Institucion", SimpleNamespace(objects=_Instituciones(base)))
    monkeypatch.setattr(sembrar, "Membresia", SimpleNamespace(objects=_Membresias(base)))
    monkeypatch.setattr(sembrar.transaction, "atomic", base.atomic)
    monkeypatch.setattr(sembrar.auth, "registrar_evento", lambda *a, **k: None)
    salida, _ = _correr("--prefijo", "abcdef")
    nuevos = [f for f in _lineas(salida) if "ministerio" in f[0]]
    assert [f[0] for f in nuevos] == [f"abcdef.ministerio.{s}" for s in ("funcionario", "supervisor", "coordinador")]
    assert len(_lineas(salida)) == 32 and nuevos[0][1] == "Funcionario de Ministerio de Educación y Cultura (MEDUCA) Ñandú"
    assert sembrar.identificador("Dirección Ñ-Única/2ª") == "direccionn"  # sin tildes, solo [a-z0-9], a lo sumo 10


def test_dos_instituciones_con_el_mismo_identificador_fallan_sin_crear_nada(monkeypatch):
    base = _BD(ORIGINALES + ["Instituto Nuevo Uno", "Instituto-Nuevo Uno"], ocultas=[])
    monkeypatch.setattr(sembrar, "Usuario", SimpleNamespace(objects=_Usuarios(base)))
    monkeypatch.setattr(sembrar, "Institucion", SimpleNamespace(objects=_Instituciones(base)))
    monkeypatch.setattr(sembrar.transaction, "atomic", base.atomic)
    with pytest.raises(CommandError):
        _correr("--prefijo", PREFIJO)
    assert base.usuarios == []


# --------------------------------------------------------------------------- largo de los nombres

def test_el_nombre_mas_largo_entra_en_el_limite_de_la_plataforma(bd):
    salida, _ = _correr("--prefijo", "abcdef")
    nombres = [f[0] for f in _lineas(salida)]
    assert max(map(len, nombres)) == 29 == len("abcdef.miambiente.coordinador") <= 32
    assert all(auth.USERNAME_RE.match(n) for n in nombres)


def test_un_identificador_derivado_largo_se_recorta_para_no_pasar_de_32(monkeypatch):
    base = _BD(["Superintendencia de Bancos de la Republica"], ocultas=[])
    monkeypatch.setattr(sembrar, "Institucion", SimpleNamespace(objects=_Instituciones(base)))
    nombres = [c[0] for c in sembrar.cuentas("abcdef", base.instituciones)]
    assert max(map(len, nombres)) <= 32 and all(auth.USERNAME_RE.match(n) for n in nombres)


# --------------------------------------------------------------------------- idempotencia

def test_una_segunda_corrida_no_crea_ni_imprime_nada_y_no_toca_las_cuentas(bd):
    _correr("--prefijo", PREFIJO)
    foto = copy.deepcopy((bd.usuarios, bd.membresias, bd.eventos))
    salida, errores = _correr("--prefijo", PREFIJO)
    assert salida == "" and "29 cuenta(s) ya existían" in errores
    assert (bd.usuarios, bd.membresias, bd.eventos) == foto


def test_si_falta_alguna_solo_se_crea_esa_y_las_existentes_no_cambian(bd):
    _correr("--prefijo", PREFIJO)
    borrada = next(u for u in bd.usuarios if u.username == f"{PREFIJO}.mop.supervisor")
    bd.usuarios.remove(borrada)
    intactas = {u.username: copy.deepcopy(u) for u in bd.usuarios}
    salida, _ = _correr("--prefijo", PREFIJO)
    assert [f[0] for f in _lineas(salida)] == [f"{PREFIJO}.mop.supervisor"]
    assert all(next(u for u in bd.usuarios if u.username == n) == antes for n, antes in intactas.items())


def test_otro_prefijo_crea_otro_juego_completo(bd):
    _correr("--prefijo", PREFIJO)
    salida, _ = _correr("--prefijo", "otro2")
    assert len(salida.splitlines()) == 29 and len(bd.usuarios) == 59  # 58 + la cuenta técnica


# --------------------------------------------------------------------------- ensayo y transacción

def test_el_ensayo_no_crea_nada_y_no_imprime_credenciales(bd):
    salida, errores = _correr("--prefijo", PREFIJO, "--ensayo")
    assert salida == "" and "|" not in errores and "se crearían 29 cuenta(s)" in errores
    assert bd.usuarios == [] and bd.membresias == [] and bd.eventos == [] and bd.reversiones == 1 and bd.confirmaciones == 0


def test_si_algo_falla_a_mitad_no_se_crea_ninguna_ni_se_imprime_nada(bd, monkeypatch):
    llamadas = []

    def falla_en_la_octava(actor, evento, ip, detalle=None):
        llamadas.append(actor)
        if len(llamadas) == 8:
            raise RuntimeError("falla simulada")
        bd.eventos.append((actor, evento, ip, detalle))

    monkeypatch.setattr(sembrar.auth, "registrar_evento", falla_en_la_octava)
    salida, errores = StringIO(), StringIO()
    with pytest.raises(RuntimeError):
        call_command("sembrar_evaluacion", "--prefijo", PREFIJO, stdout=salida, stderr=errores)
    assert salida.getvalue() == "" and bd.usuarios == [] and bd.membresias == [] and bd.eventos == []


def test_en_modo_real_stdout_solo_trae_credenciales_y_lo_demas_va_a_stderr(bd):
    salida, errores = _correr("--prefijo", PREFIJO)
    assert all(linea.count("|") == 3 for linea in salida.splitlines()) and len(salida.splitlines()) == 29
    assert "creadas 29 cuenta(s)" in errores and bd.confirmaciones == 1


# --------------------------------------------------------------------------- suspender

def test_suspender_pasa_las_cuentas_a_suspendida_revoca_sesiones_y_deja_un_evento_cada_una(bd):
    _correr("--prefijo", PREFIJO)
    ajena = SimpleNamespace(pk=999, username="otra.persona", estado_cuenta="activa")
    bd.usuarios.append(ajena)
    bd.eventos.clear()
    salida, errores = _correr("--prefijo", PREFIJO, "--suspender")
    propias = [u for u in bd.usuarios if u.username.startswith(f"{PREFIJO}.")]
    assert salida == "" and len(propias) == 29 and "suspendidas 29 cuenta(s)" in errores
    assert all(u.estado_cuenta == "suspendida" for u in propias) and ajena.estado_cuenta == "activa"
    assert sorted(bd.revocadas) == sorted(u.pk for u in propias)
    assert len(bd.eventos) == 29 and {e[1] for e in bd.eventos} == {"cuenta_evaluacion_suspendida"}


def test_suspender_no_repite_las_ya_suspendidas_y_con_ensayo_no_cambia_nada(bd):
    _correr("--prefijo", PREFIJO)
    _por_nombre = {u.username: u for u in bd.usuarios}
    _por_nombre[f"{PREFIJO}.auditor"].estado_cuenta = "suspendida"
    bd.eventos.clear()
    _, errores = _correr("--prefijo", PREFIJO, "--suspender", "--ensayo")
    assert "se suspenderían 28 cuenta(s)" in errores and bd.eventos == []
    assert next(u for u in bd.usuarios if u.username == f"{PREFIJO}.mop.funcionario").estado_cuenta == "activa" and bd.revocadas == []


def test_suspender_tambien_alcanza_a_las_cuentas_de_una_institucion_que_se_oculto_despues(bd):
    _correr("--prefijo", PREFIJO)
    mop = next(i for i in bd.instituciones if i.nombre == "MOP")
    mop.activa = False
    _correr("--prefijo", PREFIJO, "--suspender")
    assert all(u.estado_cuenta == "suspendida" for u in bd.usuarios if u.username.startswith(f"{PREFIJO}."))


def test_suspender_con_un_prefijo_invalido_falla(bd):
    with pytest.raises(CommandError):
        _correr("--prefijo", "X", "--suspender")
