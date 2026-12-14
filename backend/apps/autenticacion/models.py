"""Tablas de autenticación: sesiones, eventos de seguridad, restablecimientos de contraseña e invitaciones.

Ninguna guarda un secreto en claro: del token de refresco y de los códigos de un solo uso solo queda su hash. Las tablas son
`managed = False`: el esquema, los permisos y los triggers los define la migración SQL, no Django.

Controles que reflejan:
- CONTROL: SESIONES Y TOKENS: `Sesion` (refresco solo como hash, rotación enlazada, revocación).
- CONTROL: AUDITORÍA INALTERABLE: `EventoSeguridad` (solo inserción).
- CONTROL: AUTENTICACIÓN: códigos de restablecimiento e invitación de un solo uso."""
import uuid

from django.db import models

from apps.identidad.models import Usuario
from apps.nucleo.modelos import ModeloDeEsquema, SoloInsercion


# CONTROL: SESIONES Y TOKENS: una fila por sesión abierta. Cada refresco gasta la fila y crea otra enlazada, lo que da la cadena
# de rotación necesaria para detectar el reuso de un token.
class Sesion(ModeloDeEsquema):
    """Una sesión. El token de refresco solo existe como hash; rota en cada uso y puede revocarse."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    usuario = models.ForeignKey(Usuario, on_delete=models.DO_NOTHING, db_column="usuario_id", related_name="sesiones")
    # CONTROL: SESIONES Y TOKENS: solo el SHA-256 del refresco, nunca el token: una filtración de la base no permite hacerse
    # pasar por nadie. `unique` hace que la búsqueda por hash dé como mucho una sesión.
    refresh_hash = models.TextField(unique=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    # Vencimiento absoluto: las renovaciones lo heredan, no lo extienden (ver politica_sesion.py).
    expira_en = models.DateTimeField()
    # Revocación del lado del servidor: AutenticacionJWT la consulta en cada petición, así que invalida también el access token
    # vigente.
    revocada = models.BooleanField(default=False)
    # CONTROL: SESIONES Y TOKENS: si un refresco ya gastado (con `reemplazada_por`) vuelve a presentarse, es señal de que
    # alguien copió el token: ver `servicio.refrescar`.
    reemplazada_por = models.ForeignKey("self", null=True, blank=True, on_delete=models.DO_NOTHING, db_column="reemplazada_por", related_name="+")
    # IP de origen de la sesión, para trazabilidad en la actividad de la cuenta.
    ip = models.TextField(null=True, blank=True)

    class Meta(ModeloDeEsquema.Meta):
        db_table = "sesion"


# CONTROL: AUDITORÍA INALTERABLE: bitácora de seguridad. `SoloInsercion` bloquea el UPDATE desde el ORM y la base lo impone con
# permisos y triggers: ni un atacante con acceso a la aplicación puede borrar su rastro ni reiniciar la escalera de bloqueos.
class EventoSeguridad(SoloInsercion):
    """Autenticación y seguridad: inicios de sesión, fallos, bloqueos, reuso de tokens. Solo inserción."""

    actor = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.DO_NOTHING, db_column="actor_id", related_name="+")
    evento = models.TextField()
    ip = models.TextField(null=True, blank=True)
    # CONTROL: PRIVACIDAD: el detalle nunca lleva contraseñas, códigos, cédula ni correo; solo identificadores, motivos y
    # nombres de campos.
    detalle = models.JSONField(default=dict)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta(SoloInsercion.Meta):
        db_table = "evento_seguridad"


# CONTROL: AUTENTICACIÓN: recuperación asistida de contraseña. En la base solo está el SHA-256 del código, que vence y se gasta
# una sola vez.
class Restablecimiento(ModeloDeEsquema):
    """Código de un solo uso para fijar una contraseña nueva (migración 010). Solo se guarda su SHA-256."""

    usuario = models.ForeignKey(Usuario, on_delete=models.DO_NOTHING, db_column="usuario_id", related_name="+")
    codigo_hash = models.TextField(unique=True)
    # Quién emitió el código (queda también en la bitácora): trazabilidad de una acción sensible del operador.
    emitido_por = models.ForeignKey(Usuario, on_delete=models.DO_NOTHING, db_column="emitido_por", related_name="+")
    creado_en = models.DateTimeField(auto_now_add=True)
    vence_en = models.DateTimeField()
    # Un código usado (`usado_en` con fecha) no vuelve a servir.
    usado_en = models.DateTimeField(null=True, blank=True)

    class Meta(ModeloDeEsquema.Meta):
        db_table = "restablecimiento"


# CONTROL: AUTENTICACIÓN: registro por invitación. Mismo esquema de un solo uso que el restablecimiento: solo se guarda el hash
# y se marca quién la usó y cuándo.
class Invitacion(ModeloDeEsquema):
    """Código de un solo uso para crear una cuenta cuando el registro es por invitación (migración 014). Solo se guarda su SHA-256."""

    codigo_hash = models.TextField(unique=True)
    emitida_por = models.ForeignKey(Usuario, on_delete=models.DO_NOTHING, db_column="emitida_por", related_name="+")
    nota = models.TextField(default="")
    creado_en = models.DateTimeField(auto_now_add=True)
    vence_en = models.DateTimeField()
    usada_en = models.DateTimeField(null=True, blank=True)
    usada_por = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.DO_NOTHING, db_column="usada_por", related_name="+")

    class Meta(ModeloDeEsquema.Meta):
        db_table = "invitacion"
