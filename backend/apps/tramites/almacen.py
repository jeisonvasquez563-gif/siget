"""Archivos cifrados de los documentos en disco (volumen propio). La ubicación la genera el servidor y se valida siempre:
nada de lo que manda el cliente llega a una ruta.

Aquí solo hay bytes ya cifrados (AES-256-GCM, ver `documentos.cifrar`): quien leyera el volumen sin la clave de documentos no obtendría
el contenido. El volumen es propio y cada archivo queda con permisos 600 (solo el usuario del servicio).
"""
import os
import re
from pathlib import Path

from django.conf import settings

_UBICACION = re.compile(r"^[0-9a-f]{32}$")


def _ruta(ubicacion: str) -> Path:
    # CONTROL: VALIDACIÓN DE ENTRADAS: solo se acepta el formato que genera el servidor (32 hexadecimales en minúscula). Sin separadores ni «..»
    # no hay recorrido de directorios (path traversal) aunque un valor ajeno llegara hasta aquí; `fullmatch` impide además que un salto de línea final pase.
    if not isinstance(ubicacion, str) or not _UBICACION.fullmatch(ubicacion):
        raise ValueError("ubicación de documento inválida")
    return Path(settings.SIGET_DOCS_DIR) / ubicacion[:2] / ubicacion


def guardar(ubicacion: str, cifrado: bytes) -> None:
    """Escribe el archivo de una sola vez (O_EXCL: nunca pisa otro) con permisos 600."""
    ruta = _ruta(ubicacion)
    ruta.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # CONTROL: CIFRADO: lo que se escribe ya es el texto cifrado (cabecera SGD1 + nonce + GCM): en disco nunca hay contenido en claro.
    # O_EXCL hace fallar la escritura si la ubicación ya existe, así una colisión no pisa el archivo de otro trámite; 0o600 y la carpeta en 0o700
    # dejan el archivo legible solo para el usuario del servicio.
    descriptor = os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(descriptor, "wb") as archivo:
        archivo.write(cifrado)
        archivo.flush()
        # fsync: el archivo está en disco antes de que la base lo referencie; si no, una caída dejaría una fila apuntando a nada.
        os.fsync(archivo.fileno())


def leer(ubicacion: str) -> bytes:
    """Bytes cifrados tal como están en disco; descifrarlos y comprobar su integridad es tarea de `documentos.descifrar`."""
    return _ruta(ubicacion).read_bytes()


def descartar(ubicacion: str) -> None:
    """Solo para deshacer una carga cuya fila no llegó a la base (el archivo quedaría huérfano)."""
    try:
        _ruta(ubicacion).unlink()
    except FileNotFoundError:
        pass
