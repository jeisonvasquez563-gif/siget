"""Adaptador entre el modelo `Usuario` y el `Sujeto` que entiende el PDP.

CONTROL: AUTORIZACIÓN (PDP): los atributos del sujeto se toman del registro de la base de datos y de las membresías vigentes, no de
lo que diga el token ni la petición; así un token viejo no conserva privilegios que ya se quitaron."""
from apps.autorizacion.pdp import Sujeto


def construir_sujeto(usuario, membresias=()):
    """`membresias`: iterable de objetos `Membresia` (o pares (institucion_id, rol)) del usuario.

    Devuelve un `Sujeto` inmutable. Quien llama debe pasar solo membresías vigentes (ver `permisos._membresias`)."""
    pares = set()
    for m in membresias:
        if isinstance(m, tuple):
            pares.add(m)
        else:
            pares.add((m.institucion_id, m.rol))
    return Sujeto(
        id=usuario.pk,
        estado_cuenta=usuario.estado_cuenta,
        nivel_aseguramiento=usuario.nivel_aseguramiento,
        mfa_verificado_en=usuario.mfa_verificado_en,
        rol_plataforma=usuario.rol_plataforma,
        membresias=frozenset(pares),
    )
