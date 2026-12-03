-- ============================================================================
-- Migracion 024: vuelta a las seis instituciones originales (las de la 005); las seis que agrego la 023 quedan ocultas
-- ============================================================================
-- Se ejecuta como siget_owner (duenio de los objetos), en UNA transaccion, DESPUES de la 023 (y de la 020, por el disparador de tipo_tramite).
--
-- Por que se OCULTA y no se BORRA: siget.catalogo_cambio es inalterable (disparador catalogo_cambio_inalterable) y guarda filas de los tipos de
-- tramite de esas instituciones (el alta de cada tipo, hecha por la 023). Borrar una institucion o un tipo obligaria a borrar esas filas, y
-- esa garantia no se toca. Ocultar conserva todo: instituciones, tipos, versiones y rastro.
--
-- * Columna nueva siget.institucion.activa (boolean NOT NULL DEFAULT true). Las 12 instituciones existentes quedan activas; esta migracion
--   desactiva SOLO las seis de la 023: Registro Publico de Panama, Ministerio de Comercio e Industrias (Panama Emprende), ATTT, MEDUCA, IDAAN
--   y Municipio de San Miguelito. Se identifican por NOMBRE (los ids cambian de una base a otra).
-- * Sus tipos de tramite (los 11 para la ciudadania y las 6 solicitudes interinstitucionales) pasan a activo = false, con el mismo criterio
--   que uso la 023 para los «Tramite de demostracion»: tipo_tramite_valida sube la version y tipo_tramite_registra deja en catalogo_cambio la
--   accion «desactivado» con actor nulo (queda como evidencia). Los tramites que existieran de esos tipos seguirian su curso (hoy no hay ninguno).
-- * Permisos: ninguno nuevo. app_role tiene SELECT e INSERT sobre siget.institucion a nivel de tabla (diseno-roles-permisos.sql) y NO tiene UPDATE
--   sobre ninguna columna de institucion: no puede cambiar `activa`. El SELECT de la columna nueva lo cubre el de la tabla (tambien el de
--   pgadmin_lectura, 009); auditor_role no lee institucion. No hay RLS ni vistas sobre institucion. Ocultar o mostrar una institucion solo lo
--   hace el duenio, por migracion.
-- * Barrera en la base (segunda barrera; la primera es el filtro de la API): una institucion inactiva no admite membresias nuevas ni tipos de
--   tramite activos. Dos disparadores BEFORE (institucion_activa_membresia y institucion_activa_tipo), SECURITY DEFINER con ruta de busqueda
--   fija. El de tipo_tramite solo mira el alta y el paso de inactivo a activo; los tipos ya inactivos y los demas cambios no se tocan. Toman
--   FOR SHARE sobre la fila de la institucion: mientras se crea la membresia o el tipo, nadie la desactiva (su UPDATE espera). No cubren la
--   reactivacion de una membresia revocada (UPDATE de revocada_en): en las seis no hay ninguna.
-- * Para revertir: UPDATE siget.institucion SET activa = true WHERE nombre IN (...) y despues reactivar sus tipos (activo = true; el orden
--   importa: con la institucion inactiva la base rechaza activar un tipo). Ver docs/runbook.md, seccion 53.
-- * Es idempotente: se puede repetir sin cambiar nada (IF NOT EXISTS, UPDATE con la misma condicion, CREATE OR REPLACE y DROP TRIGGER IF EXISTS).
-- ============================================================================
BEGIN;
SET LOCAL ROLE siget_owner;

-- ---------------------------------------------------------------------------
-- 1. Columna nueva
-- ---------------------------------------------------------------------------
ALTER TABLE siget.institucion ADD COLUMN IF NOT EXISTS activa boolean NOT NULL DEFAULT true;

-- ---------------------------------------------------------------------------
-- 2. Barrera: una institucion inactiva no admite membresias nuevas ni tipos de tramite activos
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION siget.institucion_activa_membresia() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
  SET search_path = siget, pg_temp AS $$
DECLARE
  v_activa boolean;
BEGIN
  -- FOR SHARE: mientras se crea la membresia, nadie desactiva la institucion (su UPDATE espera a que termine esta transaccion)
  SELECT activa INTO v_activa FROM siget.institucion WHERE id = NEW.institucion_id FOR SHARE;
  IF FOUND AND NOT v_activa THEN
    RAISE EXCEPTION 'Institucion inactiva: no admite membresias nuevas';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION siget.institucion_activa_membresia() FROM PUBLIC;
DROP TRIGGER IF EXISTS institucion_activa_membresia ON siget.membresia;
CREATE TRIGGER institucion_activa_membresia BEFORE INSERT ON siget.membresia
  FOR EACH ROW EXECUTE FUNCTION siget.institucion_activa_membresia();

CREATE OR REPLACE FUNCTION siget.institucion_activa_tipo() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
  SET search_path = siget, pg_temp AS $$
DECLARE
  v_activa boolean;
BEGIN
  -- Solo importa un tipo que queda activo siendo nuevo o que estaba inactivo
  IF NEW.activo AND (TG_OP = 'INSERT' OR NOT OLD.activo) THEN
    SELECT activa INTO v_activa FROM siget.institucion WHERE id = NEW.institucion_id FOR SHARE;
    IF FOUND AND NOT v_activa THEN
      RAISE EXCEPTION 'Institucion inactiva: no admite tipos de tramite activos';
    END IF;
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION siget.institucion_activa_tipo() FROM PUBLIC;
DROP TRIGGER IF EXISTS institucion_activa_tipo ON siget.tipo_tramite;
CREATE TRIGGER institucion_activa_tipo BEFORE INSERT OR UPDATE OF activo ON siget.tipo_tramite
  FOR EACH ROW EXECUTE FUNCTION siget.institucion_activa_tipo();

-- ---------------------------------------------------------------------------
-- 3. Los tipos de las seis de la 023 se desactivan (antes que las instituciones, aunque el orden no importa para esta barrera)
-- ---------------------------------------------------------------------------
UPDATE siget.tipo_tramite SET activo = false
 WHERE activo
   AND institucion_id IN (SELECT id FROM siget.institucion
                           WHERE nombre IN ('Registro Público de Panamá', 'Ministerio de Comercio e Industrias (Panamá Emprende)', 'ATTT', 'MEDUCA', 'IDAAN', 'Municipio de San Miguelito'));

-- ---------------------------------------------------------------------------
-- 4. Las seis instituciones de la 023 se ocultan (no se borran)
-- ---------------------------------------------------------------------------
UPDATE siget.institucion SET activa = false
 WHERE activa
   AND nombre IN ('Registro Público de Panamá', 'Ministerio de Comercio e Industrias (Panamá Emprende)', 'ATTT', 'MEDUCA', 'IDAAN', 'Municipio de San Miguelito');

COMMIT;
