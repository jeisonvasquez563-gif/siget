"""Contraseñas de las cuentas de demostración: fuertes y tipeables.

Cuatro grupos de cuatro caracteres separados por guiones (xxxx-xxxx-xxxx-xxxx) de un alfabeto sin caracteres ambiguos
(sin 0, O, 1, l ni I): se dictan y se tipean sin confundirse. Con 31 símbolos y 16 posiciones son unos 79 bits de entropía
(la lista anterior de 32 palabras más 4 dígitos daba unos 28). Lo usan `sembrar_demo` y `rotar_cuentas_demo`.

CONTROL: SECRETOS -- las contraseñas no están escritas en ningún archivo del repositorio: se generan en el momento, con un
generador criptográfico, y quien las pide las muestra una sola vez. Mitiga el uso de credenciales por defecto o
conocidas (contraseñas publicadas en el código) y el adivinado por fuerza bruta.
"""
import math
import secrets

from apps.autenticacion import contrasenas

ALFABETO = "abcdefghjkmnpqrstuvwxyz23456789"
GRUPOS = 4
LARGO_GRUPO = 4
ENTROPIA_MINIMA_BITS = 75


def bits_de_entropia() -> float:
    """Entropía teórica en bits de una contraseña generada (longitud x log2 del alfabeto)."""
    return GRUPOS * LARGO_GRUPO * math.log2(len(ALFABETO))


def contrasena_nueva(usuario: str) -> str:
    """Genera una contraseña con `secrets` que cumple la política de la plataforma para ese usuario (reintenta si no)."""
    # CONTROL: AUTENTICACIÓN -- se valida con la misma política que la plataforma aplica a cualquier contraseña (largo,
    # parecido con el usuario, etc.); `secrets` (y no `random`) evita contraseñas predecibles.
    while True:
        c = "-".join("".join(secrets.choice(ALFABETO) for _ in range(LARGO_GRUPO)) for _ in range(GRUPOS))
        if not contrasenas.errores_de_contrasena(c, usuario):
            return c
