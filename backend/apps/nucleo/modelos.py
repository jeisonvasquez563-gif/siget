"""Base común de los modelos de SIGET.

El esquema `siget` lo crea y lo protege la base de datos (roles, RLS, triggers y permisos, ver
`database/diseno-roles-permisos.sql` y `database/migraciones/`). Django **no crea ni migra** estas
tablas: los modelos solo las mapean (`managed = False`). La base es la autoridad.

CONTROL: AUDITORÍA INALTERABLE -- `SoloInsercion` es la segunda barrera (en el ORM) de las tablas de auditoría y de
decisiones; la primera la imponen los permisos y los triggers de la base.
"""
from django.db import models


class ModeloDeEsquema(models.Model):
    """Base abstracta de los modelos que solo mapean tablas existentes (`managed = False`: sin migraciones de Django)."""

    class Meta:
        abstract = True
        managed = False


class SoloInsercion(ModeloDeEsquema):
    """Tablas inalterables (auditoría y decisiones): la aplicación solo inserta.

    La base lo impone con permisos y triggers; esto es una segunda barrera en el ORM.
    """

    class Meta:
        abstract = True
        managed = False

    def save(self, *args, **kwargs):
        # CONTROL: AUDITORÍA INALTERABLE -- un registro ya guardado no se puede reescribir: mitiga que un error de código o un
        # atacante con acceso a la aplicación altere o borre el rastro de lo ocurrido.
        if self.pk is not None and not self._state.adding:
            raise PermissionError(f"{self._meta.db_table} es de solo inserción: no se modifica")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        # CONTROL: AUDITORÍA INALTERABLE -- el borrado de una instancia se rechaza siempre (el borrado masivo por queryset lo frena la base con permisos y triggers).
        raise PermissionError(f"{self._meta.db_table} es de solo inserción: no se borra")
