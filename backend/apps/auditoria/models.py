"""Modelos de las bitácoras que lee la consola de auditoría: eventos de trámites y decisiones del PDP.

CONTROL: AUDITORÍA INALTERABLE: ambos heredan de `SoloInsercion`. Nadie edita ni borra su historial: el ORM lo impide aquí (segunda
barrera) y la base lo impone con permisos y un trigger (primera barrera). Así quien cometa un abuso no puede borrar su rastro.
"""
from django.db import models

from apps.identidad.models import Usuario
from apps.nucleo.modelos import SoloInsercion
from apps.tramites.models import ESTADOS, Tramite


class EventoAuditoria(SoloInsercion):
    """Libro de actuaciones. De solo inserción: la base lo impone con permisos y un trigger.

    CONTROL: AUDITORÍA INALTERABLE: quién hizo qué sobre cada trámite y qué cambió de estado. Se llena por la base, no por esta aplicación."""

    tramite = models.ForeignKey(Tramite, on_delete=models.DO_NOTHING, db_column="tramite_id")
    institucion_id = models.IntegerField()
    actor = models.ForeignKey(Usuario, null=True, on_delete=models.DO_NOTHING, db_column="actor_id", related_name="+")
    accion = models.TextField()
    estado_anterior = models.TextField(choices=ESTADOS, null=True, blank=True)
    estado_nuevo = models.TextField(choices=ESTADOS, null=True, blank=True)
    atributos = models.JSONField(default=dict)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta(SoloInsercion.Meta):
        db_table = "evento_auditoria"


class DecisionPdp(SoloInsercion):
    """Cada decisión de acceso, permitida o negada, con la política que la motivó.

    CONTROL: AUDITORÍA INALTERABLE: bitácora de solo inserción.
    CONTROL: AUTORIZACIÓN (PDP): registro de decisiones. Lo escribe `permisos._registrar_decision`; sirve para detectar intentos de acceso
    indebido y para demostrar que cada acción permitida tuvo una política que la respaldó."""

    actor = models.ForeignKey(Usuario, null=True, on_delete=models.DO_NOTHING, db_column="actor_id", related_name="+")
    accion = models.TextField()
    recurso = models.TextField(null=True, blank=True)
    permitido = models.BooleanField()
    politica = models.TextField(null=True, blank=True)
    atributos = models.JSONField(default=dict)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta(SoloInsercion.Meta):
        db_table = "decision_pdp"
