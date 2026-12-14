"""Política de contraseñas y hash Argon2. Prima la longitud sobre las reglas de composición (NIST SP 800-63B).

Controles que implementa:
- CONTROL: AUTENTICACIÓN: política de contraseñas (largo mínimo y máximo, lista de comunes, repeticiones y secuencias), hash
  Argon2 con sal propia y verificación sin filtrar por tiempo cuando el usuario no existe."""
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import CommonPasswordValidator
from django.core.exceptions import ValidationError

# CONTROL: AUTENTICACIÓN: mínimo de 12 caracteres (la longitud pesa más que las reglas de composición) y máximo de 128: el tope
# acota el costo de Argon2, para que nadie agote la CPU mandando contraseñas enormes.
MINIMO = 12
MAXIMO = 128
_comunes = CommonPasswordValidator()
# Hash señuelo para `verificacion_falsa`; se calcula la primera vez que hace falta, no al importar el módulo.
_hash_falso = None
# Filas de teclado y alfabeto: se usan para rechazar secuencias previsibles de 8 o más caracteres seguidos («qwertyui»,
# «12345678», «zyxwvuts»).
_FILAS = ("qwertyuiop", "asdfghjkl", "zxcvbnm", "1234567890", "abcdefghijklmnopqrstuvwxyz")


def _es_comun(contrasena: str) -> bool:
    """La lista de Django solo compara contraseñas exactas: también se detectan repeticiones de una palabra
    común ("passwordpassword") y secuencias de teclado o de alfabeto de 8 o más caracteres."""
    texto = contrasena.lower()
    candidatas = {contrasena, texto}
    # Detecta una palabra común repetida («passwordpassword»): si el texto es un bloque repetido, el bloque también se compara
    # con la lista.
    for largo in range(1, len(texto) // 2 + 1):
        if len(texto) % largo == 0 and texto[:largo] * (len(texto) // largo) == texto:
            candidatas.add(texto[:largo])
    for candidata in candidatas:
        try:
            _comunes.validate(candidata)
        except ValidationError:
            return True
    # Secuencias de teclado o de alfabeto, en ambos sentidos, aunque vayan dentro de una contraseña más larga.
    for fila in _FILAS:
        for orden in (fila, fila[::-1]):
            for i in range(len(orden) - 7):
                if orden[i:i + 8] in texto:
                    return True
    return False


# CONTROL: AUTENTICACIÓN: política de contraseñas, aplicada siempre en el servidor (registro, restablecimiento y cambio).
def errores_de_contrasena(contrasena, usuario: str):
    """Devuelve la lista de motivos por los que la contraseña no sirve (vacía = aceptable). Los mensajes dicen qué regla falla,
    nunca revelan datos de otras cuentas."""
    errores = []
    # CONTROL: VALIDACIÓN DE ENTRADAS: un valor que no es texto se trata como demasiado corto. Se corta aquí para no seguir
    # evaluando basura.
    if not isinstance(contrasena, str) or len(contrasena) < MINIMO:
        errores.append(f"debe tener al menos {MINIMO} caracteres")
        return errores
    # Tope superior (ver MAXIMO): impide forzar a Argon2 a procesar entradas gigantes.
    if len(contrasena) > MAXIMO:
        errores.append(f"debe tener como máximo {MAXIMO} caracteres")
    # Una contraseña que contiene el nombre de usuario es lo primero que probaría un atacante.
    if usuario and usuario.lower() in contrasena.lower():
        errores.append("no puede contener el nombre de usuario")
    if len(set(contrasena)) < 5:
        errores.append("es demasiado repetitiva")
    if _es_comun(contrasena):
        errores.append("es una contraseña demasiado común o una secuencia previsible")
    return errores


# CONTROL: AUTENTICACIÓN: en la base solo se guarda el hash; la contraseña en claro no se almacena ni se registra.
def hashear(contrasena: str) -> str:
    """Hash Argon2 con sal aleatoria propia (el algoritmo lo fija la configuración de Django)."""
    return make_password(contrasena)  # Argon2 (único hasher configurado)


def inutilizable() -> str:
    """Hash que ninguna contraseña verifica (cuentas de prueba o sin contraseña); evita guardar valores fijos como "x"."""
    return make_password(None)


# CONTROL: AUTENTICACIÓN: la comparación la hace Django/Argon2, que compara el hash en tiempo constante; no se compara nunca con
# `==`.
def verificar(contrasena: str, hash_guardado: str) -> bool:
    """True si `contrasena` corresponde al hash guardado."""
    return check_password(contrasena, hash_guardado)


# CONTROL: AUTENTICACIÓN: el login de un usuario inexistente (o de una cuenta bloqueada) cuesta lo mismo que uno real, así el
# tiempo de respuesta no sirve para saber qué usuarios existen.
def verificacion_falsa(contrasena: str) -> bool:
    """Gasta el mismo tiempo que una verificación real cuando el usuario no existe (evita medir por tiempo)."""
    global _hash_falso
    if _hash_falso is None:
        _hash_falso = make_password("contraseña-que-nadie-conoce-0123456789")
    # El resultado se descarta a propósito: solo importa gastar el mismo cálculo de Argon2 que una verificación real.
    check_password(contrasena, _hash_falso)
    return False
