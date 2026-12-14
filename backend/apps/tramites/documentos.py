"""Documentos adjuntos (PT-8): validación, nombres y cifrado por archivo. Funciones puras, sin base de datos ni disco.

Reglas:
- Solo PDF, PNG y JPEG, detectados por el CONTENIDO (bytes mágicos), y la extensión debe coincidir con lo detectado: un
  ejecutable o un HTML renombrado a .pdf se rechaza. No se aceptan SVG ni HTML (pueden llevar scripts).
- Tamaño máximo de 5 MB.
- El nombre que manda el cliente es solo para mostrar: se sanea y nunca se usa como ruta. La ubicación en disco la genera el
  servidor (32 caracteres aleatorios).
- Cada archivo se cifra con AES-256-GCM (clave aparte, `podman secret`) y un nonce aleatorio. Los datos autenticados atan
  el archivo a su trámite y a su ubicación: copiado a otro trámite o renombrado en disco, no se descifra.
"""
import hashlib
import os
import re
import secrets
import unicodedata
from urllib.parse import quote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# CONTROL: VALIDACIÓN DE ARCHIVOS: tope de tamaño (5 MB) y de largo del nombre. Acota el disco y la memoria que puede gastar una sola subida
# (denegación de servicio) y lo que se guarda en la base.
TAMANO_MAXIMO = 5 * 1024 * 1024
NOMBRE_MAXIMO = 120
# Cabecera del formato cifrado: permite reconocer un archivo que no es de SIGET y deja abierta la puerta a otra versión del formato.
MAGIA = b"SGD1"  # cabecera del formato cifrado de SIGET (versión 1)
# CONTROL: VALIDACIÓN DE ARCHIVOS: lista cerrada (allow-list) de tipos, cada uno con sus extensiones y sus bytes mágicos. Lo que no está aquí
# se rechaza; no se intenta adivinar ni «arreglar» un archivo.
TIPOS = {
    "application/pdf": ({".pdf"}, (b"%PDF-",)),
    "image/png": ({".png"}, (b"\x89PNG\r\n\x1a\n",)),
    "image/jpeg": ({".jpg", ".jpeg"}, (b"\xff\xd8\xff",)),
}
EXTENSIONES = {ext: tipo for tipo, (exts, _) in TIPOS.items() for ext in exts}


class DocumentoAlterado(Exception):
    """El archivo cifrado no corresponde a su trámite, a su ubicación o fue modificado."""


def _extension(nombre: str) -> str:
    base = nombre.rsplit(".", 1)
    return "." + base[1].lower() if len(base) == 2 else ""


def validar(nombre, contenido: bytes):
    """Devuelve (tipo_mime, None) si el archivo es aceptable, o (None, motivo)."""
    # CONTROL: VALIDACIÓN DE ARCHIVOS: las comprobaciones van de la más barata a la más cara y todas son sobre lo que SE RECIBIÓ, no sobre lo
    # que el cliente declara: vacío, tamaño, extensión permitida, tipo por contenido y, al final, que ambos coincidan.
    if not contenido:
        return None, "vacio"
    if len(contenido) > TAMANO_MAXIMO:
        return None, "demasiado_grande"
    # La extensión se toma del nombre ya saneado (el mismo que se guardará): un nombre con caracteres de dirección (RTL) o de control no puede
    # disfrazar la extensión real.
    extension = _extension(sanear_nombre(nombre))
    if extension not in EXTENSIONES:
        return None, "extension_no_permitida"
    # El tipo sale de los PRIMEROS BYTES del contenido (firma del formato), nunca del `Content-Type` ni de la extensión que manda el cliente,
    # porque ambos se falsifican con solo renombrar el archivo.
    detectado = next((tipo for tipo, (_, firmas) in TIPOS.items() if contenido.startswith(firmas)), None)
    if detectado is None:
        return None, "contenido_no_permitido"
    # La extensión debe corresponder al tipo detectado: un ejecutable o un HTML renombrado a .pdf ya cayó por la firma, y un PNG con extensión
    # .pdf también cae aquí, para que lo que se le muestra a la persona sea lo que el archivo realmente es.
    if EXTENSIONES[extension] != detectado:
        return None, "extension_no_coincide"
    return detectado, None


def sanear_nombre(nombre) -> str:
    """Nombre seguro para mostrar: sin ruta, sin caracteres de control ni de dirección, NFC y con largo acotado."""
    if not isinstance(nombre, str):
        return "documento"
    # CONTROL: VALIDACIÓN DE ARCHIVOS: el nombre del cliente es solo texto para mostrar. Se descarta cualquier ruta (evita «../» y rutas absolutas),
    # se normaliza, se quitan los caracteres de control y de dirección (que invierten el texto) y se acota el largo conservando la extensión.
    nombre = re.split(r"[\\/]", nombre)[-1]                       # nunca una ruta, venga de Windows o de Linux
    nombre = unicodedata.normalize("NFC", nombre)
    nombre = "".join(c for c in nombre if unicodedata.category(c)[0] != "C")  # control, formato (RTL override) y demás
    nombre = re.sub(r"\s+", " ", nombre).strip(" .")
    if not nombre or set(nombre) <= {"."}:
        return "documento"
    if len(nombre) > NOMBRE_MAXIMO:
        extension = _extension(nombre)
        nombre = nombre[: NOMBRE_MAXIMO - len(extension)] + extension
    return nombre


def nueva_ubicacion() -> str:
    """Ubicación en disco: 128 bits aleatorios generados por el servidor. No se puede adivinar ni depende del nombre que mande el cliente."""
    return secrets.token_hex(16)


def huella(contenido: bytes) -> str:
    """SHA-256 del contenido en claro. Se guarda en la base y se recalcula al descargar: segunda comprobación de integridad, además de la etiqueta GCM."""
    return hashlib.sha256(contenido).hexdigest()


def _aad(tramite_id: int, ubicacion: str) -> bytes:
    """Datos autenticados de GCM: atan el cifrado al trámite y a la ubicación. No viajan en el archivo; se reconstruyen al descifrar."""
    return f"siget-documento:{tramite_id}:{ubicacion}".encode()


def _clave(clave) -> AESGCM:
    # CONTROL: CIFRADO: AES-256 exige exactamente 32 bytes; una clave corta o de otro tipo es un error de configuración y se falla antes de cifrar nada.
    if not isinstance(clave, bytes) or len(clave) != 32:
        raise ValueError("la clave de documentos debe tener 32 bytes")
    return AESGCM(clave)


def cifrar(clave: bytes, contenido: bytes, tramite_id: int, ubicacion: str) -> bytes:
    """Cifra con AES-256-GCM. Devuelve MAGIA + nonce (12 bytes) + texto cifrado con su etiqueta de autenticación."""
    # CONTROL: CIFRADO: nonce aleatorio de 96 bits en cada cifrado. Repetir un nonce con la misma clave rompería la confidencialidad y la autenticidad de GCM.
    nonce = os.urandom(12)
    return MAGIA + nonce + _clave(clave).encrypt(nonce, contenido, _aad(tramite_id, ubicacion))


def descifrar(clave: bytes, cifrado: bytes, tramite_id: int, ubicacion: str) -> bytes:
    """Descifra y verifica. Lanza `DocumentoAlterado` si el archivo no es de SIGET, fue modificado o no corresponde a ese trámite y esa ubicación."""
    if not cifrado.startswith(MAGIA) or len(cifrado) < len(MAGIA) + 12 + 16:
        raise DocumentoAlterado("no es un documento cifrado por SIGET")
    nonce, cuerpo = cifrado[len(MAGIA):len(MAGIA) + 12], cifrado[len(MAGIA) + 12:]
    # CONTROL: CIFRADO: GCM comprueba la etiqueta de autenticación ANTES de entregar un solo byte. Cualquier bit cambiado, o unos datos autenticados
    # distintos (otro trámite, otra ubicación), produce `InvalidTag`: no se devuelve contenido dudoso.
    try:
        return _clave(clave).decrypt(nonce, cuerpo, _aad(tramite_id, ubicacion))
    except InvalidTag as error:
        raise DocumentoAlterado("el documento fue alterado o no corresponde a este trámite") from error


def content_disposition(nombre: str) -> str:
    """Siempre como descarga (nunca se abre en la página) y con el nombre codificado según RFC 6266 / 5987."""
    # CONTROL: VALIDACIÓN DE ARCHIVOS: `attachment` obliga al navegador a descargar en vez de renderizar, de modo que un archivo nunca se ejecuta
    # dentro del origen de SIGET. El nombre vuelve a sanearse y se codifica para que no pueda inyectar cabeceras (comillas, «;» o saltos de línea).
    seguro = sanear_nombre(nombre)
    ascii_ = seguro.encode("ascii", "ignore").decode().replace('"', "").replace(";", "") or "documento"
    return f"attachment; filename=\"{ascii_}\"; filename*=UTF-8''{quote(seguro, safe='')}"
