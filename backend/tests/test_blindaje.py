"""Blindaje previo a la prueba de penetración: error fijo ante un JSON roto, OPTIONS sin metadatos, `no-store` por defecto,
topes de tasa propios para subir documentos y crear trámites, y tope de la caché.

Sin base de datos: el límite de tasa se prueba con una memoria nueva por prueba y el cuerpo de las vistas se simula.
"""
import json
import uuid
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.core.cache.backends.locmem import LocMemCache
from django.http import HttpResponse
from django.test import RequestFactory
from rest_framework.exceptions import ParseError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.views import APIView

from apps.nucleo import errores
from apps.nucleo.middleware import SinCacheSalvoQueSeIndique
from apps.tramites import vistas


class _Eco(APIView):
    """Vista mínima y pública que lee el cuerpo (y por eso lo interpreta), con un docstring que no debe salir en OPTIONS."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []

    def post(self, request):
        return Response({"recibido": request.data})


# --------------------------------------------------------------------------- 1. JSON mal formado

def test_un_json_roto_responde_400_con_un_cuerpo_fijo_sin_detalles_del_analizador():
    peticion = APIRequestFactory().post("/x/", data='{"a": ', content_type="application/json", secure=True)
    respuesta = _Eco.as_view()(peticion)
    respuesta.render()
    cuerpo = json.loads(respuesta.content)
    assert respuesta.status_code == 400
    assert cuerpo == {"codigo": "cuerpo_invalido", "detalle": "El cuerpo de la petición no es un JSON válido."}
    assert "parse" not in respuesta.content.decode().lower() and "column" not in respuesta.content.decode()


def test_el_manejador_cambia_solo_el_cuerpo_de_parse_error_y_conserva_el_estado():
    respuesta = errores.manejador(ParseError("JSON parse error - Expecting value: line 1 column 13 (char 12)"), {})
    assert respuesta.status_code == 400 and respuesta.data == errores.CUERPO_INVALIDO


def test_el_manejador_no_comparte_el_diccionario_fijo_entre_respuestas():
    una = errores.manejador(ParseError("x"), {})
    una.data["otro"] = 1
    assert "otro" not in errores.CUERPO_INVALIDO


def test_los_demas_errores_siguen_igual():
    from rest_framework.exceptions import NotFound
    assert errores.manejador(NotFound(), {}).status_code == 404
    cuerpo = {"codigo": "x", "detalle": "y", "reautenticacion_sugerida": False}
    assert errores.manejador(errores.AccesoDenegado(cuerpo), {}).data == cuerpo


# --------------------------------------------------------------------------- 2. OPTIONS sin metadatos

def test_la_configuracion_no_tiene_clase_de_metadatos():
    assert settings.REST_FRAMEWORK["DEFAULT_METADATA_CLASS"] is None


def test_options_no_describe_la_vista():
    respuesta = _Eco.as_view()(APIRequestFactory().options("/x/", secure=True))
    respuesta.render()
    assert respuesta.status_code == 405
    texto = respuesta.content.decode()
    assert "Vista mínima" not in texto and "parses" not in texto and "renders" not in texto


@pytest.mark.parametrize("vista", [vistas.TramitesColeccion, vistas.TramiteDocumentos])
def test_options_de_las_vistas_reales_no_expone_metadatos(vista):
    assert vista.metadata_class is None


# --------------------------------------------------------------------------- 3. Cache-Control por defecto

def _pasar(respuesta):
    return SinCacheSalvoQueSeIndique(lambda peticion: respuesta)(RequestFactory().get("/x/"))


def test_sin_cache_control_la_respuesta_sale_con_no_store():
    assert _pasar(HttpResponse("{}"))["Cache-Control"] == "no-store"


def test_si_la_vista_ya_define_cache_control_se_respeta():
    respuesta = HttpResponse("{}")
    respuesta["Cache-Control"] = "private, max-age=60"
    assert _pasar(respuesta)["Cache-Control"] == "private, max-age=60"


def test_el_middleware_esta_registrado_y_alcanza_a_salud(client, settings):
    settings.ALLOWED_HOSTS = ["testserver"]
    assert "apps.nucleo.middleware.SinCacheSalvoQueSeIndique" in settings.MIDDLEWARE
    r = client.get("/salud/", secure=True)
    assert r.status_code == 200 and r["Cache-Control"] == "no-store"


# --------------------------------------------------------------------------- 4. topes de tasa propios

@pytest.fixture(autouse=True)
def tasa_aislada(monkeypatch):
    """Memoria nueva por prueba: el caché real es de archivo y sobreviviría entre ejecuciones."""
    for clase in (vistas.TasaDeCreacion, vistas.TasaDeSubida):
        monkeypatch.setattr(clase, "cache", LocMemCache(uuid.uuid4().hex, {}))


def _throttles(vista_clase, metodo):
    vista = vista_clase()
    vista.request = SimpleNamespace(method=metodo)
    return [type(t) for t in vista.get_throttles()]


def test_las_tasas_estan_definidas():
    tasas = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    assert tasas["subir_documentos"] == "30/hour" and tasas["crear_tramite"] == "20/hour"
    assert vistas.TasaDeSubida.scope == "subir_documentos" and vistas.TasaDeCreacion.scope == "crear_tramite"


def test_subir_documentos_aplica_su_tasa_solo_al_post():
    assert vistas.TasaDeSubida in _throttles(vistas.TramiteDocumentos, "POST")
    assert vistas.TasaDeSubida not in _throttles(vistas.TramiteDocumentos, "GET")
    assert vistas.TasaDeCreacion not in _throttles(vistas.TramiteDocumentos, "POST")


def test_crear_tramite_aplica_su_tasa_solo_al_post():
    assert vistas.TasaDeCreacion in _throttles(vistas.TramitesColeccion, "POST")
    assert vistas.TasaDeCreacion not in _throttles(vistas.TramitesColeccion, "GET")
    assert vistas.TasaDeSubida not in _throttles(vistas.TramitesColeccion, "POST")


def _peticion(metodo):
    peticion = getattr(APIRequestFactory(), metodo.lower())("/x/", secure=True)
    peticion.user = SimpleNamespace(pk=7, is_authenticated=True)
    return peticion


@pytest.mark.parametrize("clase,limite", [(vistas.TasaDeCreacion, 20), (vistas.TasaDeSubida, 30)])
def test_el_tope_corta_en_el_intento_siguiente_y_es_por_cuenta(clase, limite):
    peticion = _peticion("POST")
    throttle = clase()
    assert all(throttle.allow_request(peticion, None) for _ in range(limite))
    assert not clase().allow_request(peticion, None)
    otra = _peticion("POST")
    otra.user = SimpleNamespace(pk=8, is_authenticated=True)
    assert clase().allow_request(otra, None)


# --------------------------------------------------------------------------- 5. tope de la caché

def test_la_cache_de_archivos_tiene_tope_de_entradas():
    cache = settings.CACHES["default"]
    assert cache["BACKEND"].endswith("FileBasedCache") and cache["OPTIONS"] == {"MAX_ENTRIES": 10000}
