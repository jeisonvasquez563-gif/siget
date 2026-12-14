"""Tokens de acceso (JWT firmado y de vida corta) y de refresco (opaco, solo se guarda su hash).

El reloj se inyecta (`ahora`) para poder probar los vencimientos. El algoritmo está FIJADO al validar: nunca se acepta el que
declare el token (ataque de confusión de algoritmo, p. ej. `none`).

Controles que implementa:
- CONTROL: SESIONES Y TOKENS: JWT HS256 con emisor, vencimiento y scope obligatorios, y refresco opaco de 384 bits del que solo
  se guarda el SHA-256."""
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime

import jwt

# CONTROL: SESIONES Y TOKENS: un único algoritmo, fijo en el servidor, para firmar y para verificar.
ALGORITMO = "HS256"
SCOPE_COMPLETO = "completo"
SCOPE_ENROLAR_MFA = "enrolar_mfa"
# Los scopes son una lista cerrada: `completo` (todo) o `enrolar_mfa` (solo activar el segundo factor). Un token con otro valor
# se rechaza.
SCOPES = {SCOPE_COMPLETO, SCOPE_ENROLAR_MFA}
TOLERANCIA_RELOJ = 120  # segundos: absorbe un ajuste del reloj (NTP, VMware) sin aceptar tokens del futuro lejano


class TokenInvalido(Exception):
    """El token no se puede aceptar (firma, emisor, vencimiento, scope o claims). El mensaje es solo la causa técnica para
    pruebas y registros; al cliente nunca se le detalla."""
    pass


@dataclass(frozen=True)
class Claims:
    """Lo que el servidor toma de un token ya verificado: quién (`usuario_id`), de qué sesión (`sesion_id`), con qué alcance
    (`scope`) y cuándo vence."""
    usuario_id: int
    sesion_id: str
    scope: str
    expira: int


# CONTROL: SESIONES Y TOKENS: emisión del access token (vida corta).
def emitir_access(clave, usuario_id, sesion_id, scope, ahora: datetime, ttl_segundos: int, emisor: str) -> str:
    """JWT firmado con `iss`, `sub`, `sid` (sesión), `scope`, `iat`, `exp` y `jti` único. Al ligarse a una sesión, revocarla lo
    deja inservible."""
    if scope not in SCOPES:
        raise ValueError(f"scope desconocido: {scope}")
    # El tiempo sale del reloj inyectado y no del de la librería.
    ts = int(ahora.timestamp())
    return jwt.encode(
        {"iss": emisor, "sub": str(usuario_id), "sid": str(sesion_id), "scope": scope,
         "iat": ts, "exp": ts + ttl_segundos, "jti": uuid.uuid4().hex},
        clave, algorithm=ALGORITMO,
    )


# CONTROL: SESIONES Y TOKENS: verificación del access token. Cualquier fallo termina en `TokenInvalido`.
def decodificar_access(clave, token: str, ahora: datetime, emisor: str) -> Claims:
    """Verifica firma, emisor, vencimiento, emisión no futura y scope, y devuelve los claims. No consulta la base: la
    comprobación de sesión y cuenta la hace AutenticacionJWT."""
    try:
        datos = jwt.decode(
            # `algorithms` con una sola entrada: se ignora el `alg` del encabezado del token, lo que bloquea `none` y la
            # confusión entre algoritmos simétricos y asimétricos. El emisor también se exige.
            token, clave, algorithms=[ALGORITMO], issuer=emisor,
            # Los tiempos se validan abajo con el reloj inyectado (no el de la librería)
            options={"require": ["exp", "iat", "sub", "sid", "scope", "iss"], "verify_exp": False, "verify_iat": False},
        )
        # El instante exacto de `exp` ya cuenta como vencido (`<=`).
        if int(datos["exp"]) <= int(ahora.timestamp()):
            raise TokenInvalido("token vencido")
        # Se tolera un adelanto de reloj limitado; un `iat` más lejano indica un token fabricado o un reloj roto, y se rechaza.
        if int(datos["iat"]) > int(ahora.timestamp()) + TOLERANCIA_RELOJ:
            raise TokenInvalido("token emitido en el futuro")
        if datos["scope"] not in SCOPES:
            raise TokenInvalido("scope desconocido")
        return Claims(usuario_id=int(datos["sub"]), sesion_id=str(datos["sid"]), scope=datos["scope"], expira=int(datos["exp"]))
    # Los errores propios se relanzan tal cual. Cualquier otro error de la librería o de conversión se reduce al nombre de su
    # clase: sin mensajes que revelen detalles de la firma o de la clave.
    except TokenInvalido:
        raise
    except (jwt.PyJWTError, ValueError, KeyError, TypeError) as error:
        raise TokenInvalido(type(error).__name__) from error


# CONTROL: SESIONES Y TOKENS: 48 bytes aleatorios del sistema (384 bits), opacos: no llevan datos ni se pueden falsificar. Solo
# la persona los tiene; el servidor guarda únicamente el hash.
def nuevo_refresh() -> str:
    return secrets.token_urlsafe(48)


# CONTROL: SESIONES Y TOKENS: así se busca la sesión sin guardar el token.
def hash_refresh(token: str) -> str:
    """El token tiene 384 bits de entropía: un hash simple basta (no hay nada que adivinar por fuerza bruta)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
