"""Contexto de sesión para Row Level Security.

CONTROL: SEGURIDAD POR FILAS (RLS) -- este módulo es el puente entre el PDP y las políticas de la base.

Las políticas RLS de la base filtran con `siget.ctx_usuario()` y `siget.ctx_instituciones()`, que leen
las variables `app.usuario_id` y `app.instituciones`. El backend las fija **solo para la transacción
actual** (`set_config(..., true)`), después de que el PDP permitió la petición. Por eso la API debe
correr con `ATOMIC_REQUESTS = True`: al terminar la transacción el contexto desaparece y la
siguiente petición arranca sin ningún privilegio heredado.
"""
from django.db import connection


def formatear_instituciones(instituciones):
    """Lista de ids -> '1,3' (ordenada, sin duplicados). Rechaza lo que no sea un entero positivo."""
    # CONTROL: VALIDACIÓN DE ENTRADAS -- el valor termina en una variable de sesión que la base interpreta como lista de
    # ids; aceptar solo enteros positivos evita inyectar texto arbitrario (otra institución, comas extra) en el filtro RLS.
    # `bool` es subclase de `int` en Python, por eso se excluye de forma explícita.
    ids = set()
    for valor in instituciones:
        if isinstance(valor, bool) or not isinstance(valor, int) or valor <= 0:
            raise ValueError(f"id de institución inválido: {valor!r}")
        ids.add(valor)
    return ",".join(str(i) for i in sorted(ids))


def fijar_contexto(usuario_id, instituciones=()):
    """Fija el contexto RLS para la transacción en curso. Debe llamarse dentro de `transaction.atomic()`."""
    # CONTROL: VALIDACIÓN DE ENTRADAS -- mismo criterio para el id de usuario: nunca se concatena texto sin validar.
    if isinstance(usuario_id, bool) or not isinstance(usuario_id, int) or usuario_id <= 0:
        raise ValueError(f"id de usuario inválido: {usuario_id!r}")
    with connection.cursor() as cursor:
        # CONTROL: SEGURIDAD POR FILAS (RLS) -- el tercer argumento `true` hace el valor LOCAL a la transacción: al
        # confirmarla o revertirla desaparece y ninguna otra petición (ni otra conexión del pool) hereda el privilegio.
        # Los valores viajan como parámetros, no interpolados en el SQL.
        cursor.execute(
            "SELECT set_config('app.usuario_id', %s, true), set_config('app.instituciones', %s, true)",
            [str(usuario_id), formatear_instituciones(instituciones)],
        )
