"""Migración 024 (vuelta a las seis instituciones originales): una institución inactiva (`activa = false`) no se ofrece en ninguna lista.

Sin base de datos: el ORM se sustituye por un doble que aplica los filtros que la vista le pide sobre unas filas de ejemplo, así que la prueba
falla si la vista deja de pedir `activa=True`. Lo que decide la base (la columna, los permisos y la barrera de los disparadores) lo prueba
`database/pruebas-instituciones-originales.sql`.
"""
import pathlib
import re
from types import SimpleNamespace

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.autenticacion import vistas as vistas_auth
from apps.catalogo import vistas
from apps.catalogo.models import Institucion
from apps.plataforma import servicio

RAIZ = pathlib.Path(__file__).resolve().parents[2]
SQL = (RAIZ / "database" / "migraciones" / "024-instituciones-originales.sql").read_text(encoding="utf-8")
OCULTAS = ["Registro Público de Panamá", "Ministerio de Comercio e Industrias (Panamá Emprende)", "ATTT", "MEDUCA", "IDAAN", "Municipio de San Miguelito"]
ORIGINALES = ["Alcaldía (Municipio de Panamá)", "Ministerio Público / 311", "AMPYME", "MINSA", "MOP", "MiAmbiente"]


def _valor(fila, ruta):
    for parte in ruta.split("__"):
        fila = getattr(fila, parte)
    return fila


class _Consulta:
    """Lo mínimo de un QuerySet: filter (con `__`), select_related, order_by, first, exists e iteración."""

    def __init__(self, filas, filtros):
        self.filas, self.filtros = filas, filtros

    def filter(self, **criterios):
        self.filtros.append(criterios)
        return _Consulta([f for f in self.filas if all(_valor(f, k) == v for k, v in criterios.items())], self.filtros)

    def select_related(self, *a):
        return self

    def order_by(self, *a):
        return self

    def first(self):
        return self.filas[0] if self.filas else None

    def exists(self):
        return bool(self.filas)

    def __iter__(self):
        return iter(self.filas)


def _instituciones():
    filas = [SimpleNamespace(pk=n + 1, id=n + 1, nombre=nombre, tipo="real", activa=True) for n, nombre in enumerate(ORIGINALES)]
    filas += [SimpleNamespace(pk=n + 7, id=n + 7, nombre=nombre, tipo="real", activa=False) for n, nombre in enumerate(OCULTAS)]
    return filas


def _tipos(instituciones):
    # un tipo ACTIVO en cada institución, también en las inactivas: el filtro por institución es el que las oculta aunque un tipo siga activo
    return [SimpleNamespace(pk=i.pk, nombre=f"Trámite de {i.nombre}", sla_dias=5, audiencia="ciudadania", formulario=[], requisitos={}, activo=True,
                            institucion_id=i.pk, institucion=i) for i in instituciones]


@pytest.fixture
def doble(monkeypatch):
    instituciones = _instituciones()
    filtros = []
    gestor = SimpleNamespace(filter=lambda **c: _Consulta(instituciones, filtros).filter(**c), order_by=lambda *a: _Consulta(instituciones, filtros))
    tipos = _tipos(instituciones)
    monkeypatch.setattr(vistas, "Institucion", SimpleNamespace(objects=gestor))
    monkeypatch.setattr(vistas, "TipoTramite", SimpleNamespace(objects=SimpleNamespace(filter=lambda **c: _Consulta(tipos, filtros).filter(**c))))
    monkeypatch.setattr(vistas_auth, "Institucion", SimpleNamespace(objects=gestor))
    monkeypatch.setattr(servicio, "Institucion", SimpleNamespace(objects=gestor))
    monkeypatch.setattr("rest_framework.throttling.ScopedRateThrottle.allow_request", lambda self, request, view: True)
    return SimpleNamespace(instituciones=instituciones, filtros=filtros)


def _pedir(vista, ruta="/x/", autenticado=True):
    peticion = APIRequestFactory().get(ruta, secure=True)
    if autenticado:
        force_authenticate(peticion, user=SimpleNamespace(usuario=SimpleNamespace(pk=7), claims=SimpleNamespace(scope="completo"), is_authenticated=True, pk=7))
    return vista.as_view()(peticion)


def test_el_modelo_mapea_la_columna_activa_con_valor_por_defecto_true():
    campo = Institucion._meta.get_field("activa")
    assert campo.column == "activa" and campo.default is True and campo.get_internal_type() == "BooleanField"


def test_el_catalogo_de_instituciones_no_lista_las_inactivas(doble):
    r = _pedir(vistas.InstitucionesLista)
    assert r.status_code == 200
    assert [i["nombre"] for i in r.data] == ORIGINALES
    assert not {i["nombre"] for i in r.data} & set(OCULTAS)


def test_las_instituciones_publicas_del_login_del_personal_no_incluyen_las_inactivas(doble):
    r = _pedir(vistas_auth.InstitucionesPublicas, autenticado=False)
    assert r.status_code == 200
    assert sorted(i["nombre"] for i in r.data) == sorted(ORIGINALES)


def test_el_catalogo_de_tipos_no_ofrece_tipos_de_una_institucion_inactiva_aunque_sigan_activos(doble):
    r = _pedir(vistas.TiposTramiteLista)
    assert r.status_code == 200
    assert [t["institucion"]["nombre"] for t in r.data] == ORIGINALES
    assert {"institucion__activa": True} == {k: v for f in doble.filtros for k, v in f.items() if k == "institucion__activa"}


def test_pedir_los_tipos_de_una_institucion_inactiva_devuelve_una_lista_vacia(doble):
    r = _pedir(vistas.TiposTramiteLista, f"/x/?institucion={doble.instituciones[-1].pk}")
    assert r.status_code == 200 and r.data == []


def test_no_se_propone_una_coordinacion_en_una_institucion_inactiva(doble, monkeypatch):
    persona = SimpleNamespace(rol_plataforma="ninguno", estado_cuenta="activa")
    monkeypatch.setattr(servicio, "validar_objetivo", lambda accion, datos: ({"usuario": "ana", "institucion_id": datos["institucion_id"]}, []))
    monkeypatch.setattr(servicio, "Usuario", SimpleNamespace(objects=SimpleNamespace(filter=lambda **c: SimpleNamespace(first=lambda: persona))))
    monkeypatch.setattr(servicio, "Membresia", SimpleNamespace(objects=SimpleNamespace(filter=lambda **c: SimpleNamespace(exists=lambda: False))))
    oculta = servicio.proponer(SimpleNamespace(pk=1), "alta_coordinador", {"institucion_id": doble.instituciones[-1].pk}, "198.51.100.7")
    assert not oculta.ok and oculta.detalle["errores"] == ["la institución no existe"]


# --------------------------------------------------------------------------- el archivo de la migración

def _sin_comentarios():
    return "\n".join(l for l in SQL.splitlines() if not l.lstrip().startswith("--"))


def test_la_migracion_oculta_solo_las_seis_de_la_023_por_nombre_y_no_borra_nada():
    sql = _sin_comentarios()
    bloques = re.findall(r"nombre IN \(('[^']+'(?:,\s*'[^']+')*)\)", sql)
    assert len(bloques) == 2 and all(re.findall(r"'([^']+)'", b) == OCULTAS for b in bloques)
    assert "UPDATE siget.institucion SET activa = false" in sql and "UPDATE siget.tipo_tramite SET activo = false" in sql
    assert not re.search(r"\b(DELETE|TRUNCATE|DROP TABLE|DROP COLUMN)\b", sql.upper())
    assert not re.search(r"\bid\s*(=|IN)\s*\(?\s*\d", sql)  # por nombre, nunca por id


def test_la_migracion_es_una_transaccion_idempotente_del_duenio_sin_permisos_nuevos():
    sql = _sin_comentarios()
    assert SQL.count("BEGIN;") == 1 and SQL.rstrip().endswith("COMMIT;") and "SET LOCAL ROLE siget_owner;" in SQL
    assert "ADD COLUMN IF NOT EXISTS activa boolean NOT NULL DEFAULT true" in sql
    assert "GRANT" not in sql.replace("REVOKE ALL", "")  # app_role no recibe UPDATE sobre institucion
    assert sql.count("DROP TRIGGER IF EXISTS") == 2 and sql.count("CREATE OR REPLACE FUNCTION") == 2
    assert "SECURITY DEFINER" in sql and "SET search_path = siget, pg_temp" in sql
