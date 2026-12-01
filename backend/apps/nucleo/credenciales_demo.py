"""Contraseñas de las cuentas de demostración: fuertes y tipeables.

Cuatro grupos de cuatro caracteres separados por guiones (xxxx-xxxx-xxxx-xxxx) de un alfabeto sin caracteres ambiguos
(sin 0, O, 1, l ni I): se dictan y se tipean sin confundirse. Con 31 símbolos y 16 posiciones son unos 79 bits de entropía
(la lista anterior de 32 palabras más 4 dígitos daba unos 28). Lo usan `sembrar_demo` y `rotar_cuentas_demo`.
"""
import math
import secrets

from apps.autenticacion import contrasenas

ALFABETO = "abcdefghjkmnpqrstuvwxyz23456789"
GRUPOS = 4
LARGO_GRUPO = 4
ENTROPIA_MINIMA_BITS = 75


def bits_de_entropia() -> float:
    return GRUPOS * LARGO_GRUPO * math.log2(len(ALFABETO))


def contrasena_nueva(usuario: str) -> str:
    """Genera una contraseña con `secrets` que cumple la política de la plataforma para ese usuario (reintenta si no)."""
    while True:
        c = "-".join("".join(secrets.choice(ALFABETO) for _ in range(LARGO_GRUPO)) for _ in range(GRUPOS))
        if not contrasenas.errores_de_contrasena(c, usuario):
            return c
