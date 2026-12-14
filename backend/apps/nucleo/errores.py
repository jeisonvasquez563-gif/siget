"""Manejo de errores de la API.

DRF convierte a TEXTO todos los valores del `detail` de una excepción (un `True` llega como "True"), lo que
rompe el contrato de la API: una interfaz que haga `if (respuesta.reautenticacion_sugerida)` trataría "False"
como verdadero. `AccesoDenegado` lleva su cuerpo ya armado y el manejador lo devuelve tal cual, con los tipos reales.

CONTROL: MANEJO DE ERRORES -- las respuestas de error son genéricas: no revelan rutas, consultas, trazas ni mensajes de
las librerías internas (mitiga la divulgación de información que facilita un ataque posterior).
"""
from rest_framework.exceptions import ParseError, PermissionDenied

# El mensaje del analizador ("JSON parse error - Expecting value: line 1 column 13...") describe el interior del servidor: se responde siempre lo mismo
CUERPO_INVALIDO = {"codigo": "cuerpo_invalido", "detalle": "El cuerpo de la petición no es un JSON válido."}


class AccesoDenegado(PermissionDenied):
    """403 con cuerpo propio (código, detalle y banderas tipadas) que el PDP arma al denegar una acción."""

    def __init__(self, cuerpo):
        super().__init__(detail=cuerpo.get("detalle"))
        self.cuerpo = cuerpo


def manejador(exc, contexto):
    """Manejador de excepciones de DRF (`EXCEPTION_HANDLER`): unifica el cuerpo de los errores que se devuelven al cliente."""
    # Import diferido: `rest_framework.views` carga los permisos por defecto, que importan este módulo (ciclo)
    from rest_framework.views import exception_handler

    # La función de DRF también marca la transacción para revertirla: se conserva ese comportamiento
    respuesta = exception_handler(exc, contexto)
    # CONTROL: AUTORIZACIÓN (PDP) -- la denegación llega al cliente con el cuerpo que decidió el PDP, sin reescribirlo.
    if respuesta is not None and isinstance(exc, AccesoDenegado):
        respuesta.data = exc.cuerpo
    # CONTROL: MANEJO DE ERRORES -- un cuerpo mal formado recibe siempre el mismo mensaje, no el del analizador.
    elif respuesta is not None and isinstance(exc, ParseError):
        respuesta.data = dict(CUERPO_INVALIDO)
    return respuesta
