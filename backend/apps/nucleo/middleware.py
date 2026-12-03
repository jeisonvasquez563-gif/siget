"""Cabecera `Cache-Control` por defecto de las respuestas.

La API devuelve datos de una persona concreta: ni el navegador ni un intermediario deben guardarlos. Si una vista ya definió
su propia política (por ejemplo, una descarga), se respeta; si no, la respuesta sale con `no-store`. También alcanza a `/salud/`:
es una respuesta mínima y que no se guarde en caché es lo que se quiere de un chequeo de salud.
"""


class SinCacheSalvoQueSeIndique:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        respuesta = self.get_response(request)
        if "Cache-Control" not in respuesta:
            respuesta["Cache-Control"] = "no-store"
        return respuesta
