"""Segundo factor TOTP (RFC 6238). El secreto se guarda cifrado con Fernet; un código no sirve dos veces.

Controles que implementa:
- CONTROL: SEGUNDO FACTOR: códigos de 6 dígitos con paso de 30 s, ventana de ±1 paso por desfase de reloj y anti-repetición (un
  paso ya usado se rechaza).
- CONTROL: CIFRADO: el secreto TOTP nunca se guarda en claro."""
import hmac
from datetime import datetime
from typing import Optional

import pyotp
from cryptography.fernet import Fernet, InvalidToken

# CONTROL: SEGUNDO FACTOR: paso de 30 s, el valor estándar que esperan las aplicaciones autenticadoras.
PERIODO = 30
EMISOR = "SIGET"


class ErrorDeCifrado(Exception):
    """No se pudo descifrar el secreto guardado (clave equivocada o dato alterado). Se usa una excepción propia para no filtrar
    los detalles de la librería."""
    pass


# CONTROL: SEGUNDO FACTOR: secreto base32 aleatorio generado por pyotp, distinto para cada persona.
def nuevo_secreto() -> str:
    return pyotp.random_base32()


def uri_de_aprovisionamiento(secreto: str, usuario: str) -> str:
    """URI `otpauth://` para el código QR. Contiene el secreto en claro, por eso solo se entrega en la respuesta del
    enrolamiento."""
    return pyotp.TOTP(secreto, interval=PERIODO).provisioning_uri(name=usuario, issuer_name=EMISOR)


# CONTROL: CIFRADO: Fernet (AES-128-CBC con HMAC-SHA256, cifrado autenticado) con la clave SIGET_MFA_KEY: si alguien lee la base
# de datos, los secretos TOTP no le sirven sin esa clave, y un dato alterado no descifra.
def cifrar(clave: str, secreto: str) -> str:
    """Cifra el secreto TOTP para guardarlo en la base."""
    return Fernet(clave.encode()).encrypt(secreto.encode()).decode()


def descifrar(clave: str, cifrado: str) -> str:
    """Descifra el secreto TOTP; solo se llama en memoria, justo antes de comprobar un código."""
    try:
        return Fernet(clave.encode()).decrypt(cifrado.encode()).decode()
    # Una clave equivocada o un dato manipulado se convierten en el error propio: el llamador no necesita ver los detalles de la
    # librería.
    except (InvalidToken, ValueError) as error:
        raise ErrorDeCifrado("no se pudo descifrar el secreto TOTP") from error


# CONTROL: SEGUNDO FACTOR: verificación del código TOTP con anti-repetición.
def paso_valido(secreto: str, codigo, ahora: datetime, ultimo_paso: Optional[int], ventana: int = 1) -> Optional[int]:
    """Devuelve el paso de tiempo del código si es válido y NO se usó antes; si no, None.

    Acepta ±`ventana` pasos por desfase de reloj, y rechaza cualquier paso menor o igual al último usado
    (así el mismo código no sirve dos veces, aunque alguien lo haya visto).
    """
    # CONTROL: VALIDACIÓN DE ENTRADAS: el código debe ser texto de exactamente 6 dígitos ASCII; cualquier otra cosa se descarta
    # sin consultar el secreto.
    # isascii(): `isdigit()` acepta dígitos Unicode (p. ej. de ancho completo) y `compare_digest` falla con ellos
    if not isinstance(codigo, str) or len(codigo) != 6 or not (codigo.isascii() and codigo.isdigit()):
        return None
    totp = pyotp.TOTP(secreto, interval=PERIODO)
    base = int(ahora.timestamp()) // PERIODO
    # Anti-repetición: solo vale un paso mayor al último aceptado (`mfa_ultimo_paso` en la cuenta). Un código visto por encima
    # del hombro o interceptado por phishing en tiempo real no se puede reutilizar. La comparación usa `compare_digest` (tiempo
    # constante).
    encontrado = None
    for desfase in range(-ventana, ventana + 1):  # se revisan todos para no filtrar por tiempo cuál acertó
        paso = base + desfase
        if hmac.compare_digest(totp.at(paso * PERIODO), codigo) and (ultimo_paso is None or paso > ultimo_paso):
            encontrado = paso if encontrado is None else max(encontrado, paso)
    return encontrado
