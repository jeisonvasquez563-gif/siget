"""Códigos de restablecimiento de contraseña (lógica pura, reloj inyectado).

Un operador de identidades emite un código de UN solo uso y lo entrega a la persona por un canal externo (no hay correo en el
laboratorio). El código en claro solo existe en la respuesta que lo emite y en manos de la persona: en la base queda su SHA-256.
Tiene 60 bits de entropía (12 caracteres de un alfabeto sin ambigüedades) y vence a los 15 minutos, así que adivinarlo no es viable.
"""
import hashlib
import re
import secrets
from datetime import datetime, timedelta
from typing import Optional

# CONTROL: AUTENTICACIÓN: vida corta: un código filtrado o olvidado deja de servir pronto.
VIGENCIA = timedelta(minutes=15)
# Sin 0/O/1/I/L: se lee y se dicta por teléfono sin confundirse
ALFABETO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LARGO = 12


# CONTROL: AUTENTICACIÓN: se usa `secrets` (generador criptográfico) y no `random`, que es predecible. 31 símbolos por 12
# posiciones son unos 59 bits.
def nuevo_codigo() -> str:
    """Devuelve un código aleatorio con formato XXXX-XXXX-XXXX."""
    crudo = "".join(secrets.choice(ALFABETO) for _ in range(LARGO))
    return "-".join(crudo[i:i + 4] for i in range(0, LARGO, 4))


# CONTROL: VALIDACIÓN DE ENTRADAS: se acepta solo lo que tiene exactamente la forma de un código (largo y alfabeto); lo demás es
# None y ni siquiera se consulta la base.
def normalizar(codigo) -> Optional[str]:
    """Quita guiones y espacios y pasa a mayúsculas; devuelve None si no tiene la forma de un código."""
    if not isinstance(codigo, str):
        return None
    limpio = re.sub(r"[\s\-]", "", codigo).upper()
    return limpio if len(limpio) == LARGO and all(c in ALFABETO for c in limpio) else None


# CONTROL: AUTENTICACIÓN: en la base solo se guarda el SHA-256 del código normalizado. Un hash rápido alcanza porque el código
# es aleatorio y vence a los 15 minutos; la búsqueda se hace por esta huella.
def huella(codigo_normalizado: str) -> str:
    """SHA-256 (hex) del código ya normalizado."""
    return hashlib.sha256(codigo_normalizado.encode()).hexdigest()


# CONTROL: AUTENTICACIÓN: un solo uso (`usado_en` vacío) y dentro de la vigencia. Sirve para restablecimientos e invitaciones.
def vigente(vence_en: datetime, usado_en: Optional[datetime], ahora: datetime) -> bool:
    """Verdadero si el código no se usó y aún no venció."""
    return usado_en is None and ahora < vence_en
