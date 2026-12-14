"""Cabecera `Cache-Control` por defecto de las respuestas.

La API devuelve datos de una persona concreta: ni el navegador ni un intermediario deben guardarlos. Si una vista ya definió
su propia política (por ejemplo, una descarga), se respeta; si no, la respuesta sale con `no-store`. También alcanza a `/salud/`:
es una respuesta mínima y que no se guarde en caché es lo que se quiere de un chequeo de salud.

CONTROL: CABECERAS Y TLS -- `Cache-Control: no-store` mitiga la exposición de datos personales en cachés del navegador, de
un proxy o de un equipo compartido (alguien que pulse «atrás» o revise el historial tras cerrar sesión).
"""


class SinCacheSalvoQueSeIndique:
    """Middleware que agrega `Cache-Control: no-store` a toda respuesta que no declare su propia política."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        respuesta = self.get_response(request)
        # CONTROL: CABECERAS Y TLS -- el valor por defecto es el restrictivo: una vista nueva queda protegida sin acordarse de pedirlo.
        if "Cache-Control" not in respuesta:
            respuesta["Cache-Control"] = "no-store"
        return respuesta
