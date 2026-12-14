"""Modelos de identidad: la persona con sus atributos de sujeto, sus roles en instituciones y los datos personales.

Son los atributos que el PDP usa para decidir (`identidad.sujeto.construir_sujeto`). Las tablas las crea y protege la base de datos;
estos modelos solo las mapean.

CONTROL: SEPARACIÓN DE FUNCIONES: el rol de plataforma y las membresías de institución son excluyentes (lo impone la base) y nadie se
asigna roles a sí mismo.
CONTROL DUAL: `Aprobacion` registra quién propone y quién aprueba cada alta.
"""
from django.db import models

from apps.catalogo.models import Institucion
from apps.nucleo.modelos import ModeloDeEsquema


class Usuario(ModeloDeEsquema):
    """Persona con sus atributos de sujeto (ABAC). Todavía no es el modelo de autenticación de Django.

    CONTROL: AUTORIZACIÓN (PDP): `estado_cuenta`, `nivel_aseguramiento`, `rol_plataforma` y `mfa_verificado_en` son los atributos que el PDP
    lee en cada petición. La contraseña se guarda solo como hash (Argon2, ver `settings.PASSWORD_HASHERS`), nunca en claro."""

    ESTADOS_CUENTA = [("activa", "Activa"), ("bloqueada", "Bloqueada"), ("suspendida", "Suspendida")]
    ROLES_PLATAFORMA = [
        ("ninguno", "Ninguno"),
        ("operador_infraestructura", "Operador de infraestructura"),
        ("operador_identidades", "Operador de identidades"),
        ("operador_catalogo", "Operador de catálogo"),
        ("operador_seguridad", "Operador de seguridad"),
        ("custodio_secretos", "Custodio de secretos"),
        ("auditor", "Auditor"),
    ]

    username = models.TextField(unique=True)
    password_hash = models.TextField()
    nivel_aseguramiento = models.SmallIntegerField(default=1)
    estado_cuenta = models.TextField(choices=ESTADOS_CUENTA, default="activa")
    # CONTROL: SEPARACIÓN DE FUNCIONES: un rol de plataforma excluye cualquier membresía en instituciones (lo impone la base)
    rol_plataforma = models.TextField(choices=ROLES_PLATAFORMA, default="ninguno")
    # CONTROL: SESIONES Y TOKENS: cuándo se verificó el segundo factor por última vez; el PDP lo compara con la ventana «reciente»
    mfa_verificado_en = models.DateTimeField(null=True, blank=True)
    # Segundo factor y bloqueo por intentos (migración 004). El secreto TOTP se guarda CIFRADO.
    mfa_secreto = models.TextField(null=True, blank=True)
    mfa_activo = models.BooleanField(default=False)
    mfa_ultimo_paso = models.BigIntegerField(null=True, blank=True)
    # CONTROL DE INTENTOS FALLIDOS: fallos seguidos de la cuenta y hasta cuándo queda bloqueada (la lógica está en apps/autenticacion/bloqueo.py)
    intentos_fallidos = models.IntegerField(default=0)
    bloqueado_hasta = models.DateTimeField(null=True, blank=True)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta(ModeloDeEsquema.Meta):
        db_table = "usuario"

    def __str__(self):
        return self.username


class MembresiasVigentes(models.Manager):
    """Solo las membresías no revocadas: todo el código que decide accesos usa este manager, así una revocación surte efecto al instante.

    CONTROL: AUTORIZACIÓN (PDP): como filtra por defecto, un olvido no deja viva una membresía quitada; para ver las revocadas hay que
    pedirlo expresamente con `Membresia.todas`."""

    def get_queryset(self):
        return super().get_queryset().filter(revocada_en__isnull=True)


class Membresia(ModeloDeEsquema):
    """Rol de una persona dentro de una institución. Nadie se asigna a sí mismo (lo impone la base).

    Quitar a alguien no borra la fila: se REVOCA (migración 011) y queda quién dio el acceso y quién lo quitó.
    CONTROL: SEPARACIÓN DE FUNCIONES: `asignado_por` y `revocada_por` dejan constancia de quién gestionó a quién (la coordinación a su
    personal, nunca a sí misma). CONTROL: AUDITORÍA INALTERABLE: como no se borra, el historial de accesos se conserva.
    `Membresia.objects` devuelve solo las vigentes; `Membresia.todas`, también las revocadas.
    """

    ROLES = [
        ("ciudadano", "Ciudadano"),
        ("funcionario", "Funcionario"),
        ("supervisor", "Supervisor"),
        ("coordinador_institucional", "Coordinador institucional"),
    ]

    pk = models.CompositePrimaryKey("usuario", "institucion", "rol")
    usuario = models.ForeignKey(Usuario, on_delete=models.DO_NOTHING, db_column="usuario_id", related_name="membresias")
    institucion = models.ForeignKey(Institucion, on_delete=models.DO_NOTHING, db_column="institucion_id")
    rol = models.TextField(choices=ROLES)
    asignado_por = models.ForeignKey(Usuario, on_delete=models.DO_NOTHING, db_column="asignado_por", related_name="+")
    creado_en = models.DateTimeField(auto_now_add=True)
    revocada_en = models.DateTimeField(null=True, blank=True)
    revocada_por = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.DO_NOTHING, db_column="revocada_por", related_name="+")

    objects = MembresiasVigentes()
    todas = models.Manager()

    class Meta(ModeloDeEsquema.Meta):
        db_table = "membresia"


class Aprobacion(ModeloDeEsquema):
    """Control dual: quien propone un alta no puede aprobarla (lo impone la base).

    CONTROL DUAL: `propuesto_por` y `aprobado_por` deben ser personas distintas; el PDP lo niega (`_control_dual`) y la base lo rechaza."""

    ACCIONES = [("alta_institucion", "Alta de institución"), ("alta_coordinador", "Alta de coordinador")]
    ESTADOS = [("pendiente", "Pendiente"), ("aprobada", "Aprobada"), ("rechazada", "Rechazada")]

    accion = models.TextField(choices=ACCIONES)
    objetivo = models.TextField()
    propuesto_por = models.ForeignKey(Usuario, on_delete=models.DO_NOTHING, db_column="propuesto_por", related_name="+")
    aprobado_por = models.ForeignKey(Usuario, null=True, on_delete=models.DO_NOTHING, db_column="aprobado_por", related_name="+")
    estado = models.TextField(choices=ESTADOS, default="pendiente")
    creado_en = models.DateTimeField(auto_now_add=True)
    resuelto_en = models.DateTimeField(null=True, blank=True)

    class Meta(ModeloDeEsquema.Meta):
        db_table = "aprobacion"


class Perfil(ModeloDeEsquema):
    """Datos personales de quien se registra (migración 008). Tabla aparte, solo `app_role` la toca y sin DELETE.

    La cédula nunca se guarda en claro: `cedula_cifrada` (Fernet) y `cedula_huella` (HMAC, para impedir duplicados).
    Desde la migración 016 la persona puede corregir SOLO `correo`, `provincia` y `ciudad` (UPDATE por columna): hay que
    actualizar con `Perfil.objects.filter(...).update(...)` y esas tres columnas, nunca con `save()` (escribiría todas).
    """

    usuario = models.OneToOneField(Usuario, primary_key=True, on_delete=models.DO_NOTHING, db_column="usuario_id", related_name="perfil")
    nombre = models.TextField()
    apellidos = models.TextField()
    cedula_cifrada = models.TextField()
    cedula_huella = models.TextField(unique=True)
    fecha_nacimiento = models.DateField()
    provincia = models.TextField()
    ciudad = models.TextField()
    correo = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)
    # Migración 016: `actualizado_en` lo sella un trigger de la base; el aviso queda en NULL en los perfiles anteriores
    actualizado_en = models.DateTimeField(null=True, blank=True)
    aviso_version = models.TextField(null=True, blank=True)
    aviso_leido_en = models.DateTimeField(null=True, blank=True)

    class Meta(ModeloDeEsquema.Meta):
        db_table = "perfil"


class SolicitudDerecho(ModeloDeEsquema):
    """Rectificación, cancelación u oposición sobre los datos personales (migración 016, Ley 81 de 2019).

    La base la protege: solo se insertan y se responden (una sola vez, con quién respondió y qué), sin DELETE; el auditor y
    `pgadmin_lectura` no la leen porque el detalle puede contener datos personales.
    """

    TIPOS = [("rectificacion", "Rectificación"), ("cancelacion", "Cancelación"), ("oposicion", "Oposición")]
    ESTADOS = [("recibida", "Recibida"), ("atendida", "Atendida"), ("rechazada", "Rechazada")]

    usuario = models.ForeignKey(Usuario, on_delete=models.DO_NOTHING, db_column="usuario_id", related_name="solicitudes_derecho")
    tipo = models.TextField(choices=TIPOS)
    detalle = models.TextField()
    estado = models.TextField(choices=ESTADOS, default="recibida")
    creada_en = models.DateTimeField(auto_now_add=True)
    vence_en = models.DateTimeField()
    respondida_en = models.DateTimeField(null=True, blank=True)
    respondida_por = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.DO_NOTHING, db_column="respondida_por", related_name="+")
    respuesta = models.TextField(null=True, blank=True)

    class Meta(ModeloDeEsquema.Meta):
        db_table = "solicitud_derecho"
