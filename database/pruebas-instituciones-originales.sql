-- ============================================================================
-- SIGET: pruebas de la migracion 024 (vuelta a las seis instituciones originales: las de la 023 quedan ocultas, no borradas)
-- Se ejecuta como el superusuario del contenedor, DESPUES de aplicar las migraciones 020, 021, 023 y 024, dentro de una transaccion que se
-- revierte (no deja nada guardado):  psql -v ON_ERROR_STOP=1 -f pruebas-instituciones-originales.sql  ... y termina en ROLLBACK.
-- Se puede ensayar en produccion ANTES de aplicar la 024 solo en lo que no depende de ella: sin la 024 FALLAN las comprobaciones de la
-- columna `activa` (lo esperado) y el script no cambia nada.
-- Cada prueba imprime PASA o FALLA con RAISE NOTICE y al final hay un resumen.
-- Lee el catalogo real tal como lo dejo la migracion (las 12 instituciones, sus 6 ocultas y los 17 tipos de estas) y crea solo lo suyo:
-- una institucion activa (p024_inst) y personas (p024_*) para comprobar la barrera. No se usa psql -1 (el archivo ya trae su BEGIN y su ROLLBACK).
-- Aun con ROLLBACK, correrlo consume valores de secuencias (ids de tipo_tramite, catalogo_cambio, usuario...): quedan huecos, no borrados.
-- ============================================================================
BEGIN;

CREATE TEMP TABLE _res (ok boolean NOT NULL, texto text NOT NULL) ON COMMIT DROP;

CREATE FUNCTION pg_temp.r(p_ok boolean, p_texto text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO _res VALUES (coalesce(p_ok, false), p_texto);
  RAISE NOTICE '% %', CASE WHEN coalesce(p_ok, false) THEN 'PASA ' ELSE 'FALLA' END, p_texto;
END $$;
-- Ejecuta una sentencia y devuelve el SQLSTATE con el que fallo, o 'sin_error' si no fallo (en ese caso la deshace)
CREATE FUNCTION pg_temp.intenta(p_sql text) RETURNS text LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE p_sql;
  RAISE EXCEPTION 'sin_error' USING ERRCODE = 'P0099';
EXCEPTION
  WHEN SQLSTATE 'P0099' THEN RETURN 'sin_error';
  WHEN OTHERS THEN RETURN SQLSTATE;
END $$;
-- Igual, pero devuelve el mensaje del error (para distinguir la barrera de otro fallo que tambien sea P0001)
CREATE FUNCTION pg_temp.mensaje(p_sql text) RETURNS text LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE p_sql;
  RAISE EXCEPTION 'sin_error' USING ERRCODE = 'P0099';
EXCEPTION
  WHEN SQLSTATE 'P0099' THEN RETURN 'sin_error';
  WHEN OTHERS THEN RETURN SQLERRM;
END $$;
-- El contexto de sesion que fija la API (quien es y a que instituciones pertenece)
CREATE FUNCTION pg_temp.ctx(p_usuario int, p_instituciones text DEFAULT '') RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  PERFORM set_config('app.usuario_id', coalesce(p_usuario::text, ''), true);
  PERFORM set_config('app.instituciones', p_instituciones, true);
END $$;

CREATE TEMP TABLE _ocultas (nombre text NOT NULL) ON COMMIT DROP;
INSERT INTO _ocultas VALUES
  ('Registro Público de Panamá'), ('Ministerio de Comercio e Industrias (Panamá Emprende)'), ('ATTT'), ('MEDUCA'), ('IDAAN'), ('Municipio de San Miguelito');
CREATE TEMP TABLE _originales (nombre text NOT NULL) ON COMMIT DROP;
INSERT INTO _originales VALUES
  ('Alcaldía (Municipio de Panamá)'), ('Ministerio Público / 311'), ('AMPYME'), ('MINSA'), ('MOP'), ('MiAmbiente');

-- ---------------------------------------------------------------------------
-- 1. La columna y quienes quedan activos e inactivos
-- ---------------------------------------------------------------------------
DO $$
BEGIN
  PERFORM pg_temp.r(EXISTS (SELECT 1 FROM information_schema.columns
                             WHERE table_schema = 'siget' AND table_name = 'institucion' AND column_name = 'activa'
                               AND data_type = 'boolean' AND is_nullable = 'NO' AND column_default = 'true'),
                    'siget.institucion.activa existe: boolean, NOT NULL, por defecto true');
  PERFORM pg_temp.r((SELECT count(*) FROM siget.institucion i JOIN _originales o ON o.nombre = i.nombre WHERE i.activa) = 6,
                    'las seis instituciones originales (las de la 005) estan activas');
  PERFORM pg_temp.r((SELECT count(*) FROM siget.institucion i JOIN _ocultas o ON o.nombre = i.nombre WHERE NOT i.activa) = 6,
                    'las seis instituciones de la 023 estan inactivas (activa = false)');
  PERFORM pg_temp.r((SELECT count(*) FROM siget.institucion WHERE NOT activa) = 6,
                    'no hay ninguna otra institucion inactiva');
  PERFORM pg_temp.r((SELECT count(*) FROM siget.institucion WHERE nombre IN (SELECT nombre FROM _ocultas UNION SELECT nombre FROM _originales)) = 12,
                    'las 12 instituciones siguen en la base: no se borro ninguna');
END $$;

-- ---------------------------------------------------------------------------
-- 2. Los tipos de las ocultas: todos inactivos, ninguno borrado, con su rastro en catalogo_cambio (que no se altera)
-- ---------------------------------------------------------------------------
DO $$
BEGIN
  PERFORM pg_temp.r((SELECT count(*) FROM siget.tipo_tramite t JOIN siget.institucion i ON i.id = t.institucion_id
                       JOIN _ocultas o ON o.nombre = i.nombre) = 17,
                    'los 17 tipos de las seis instituciones ocultas siguen en la base (11 para la ciudadania y 6 interinstitucionales)');
  PERFORM pg_temp.r(NOT EXISTS (SELECT 1 FROM siget.tipo_tramite t JOIN siget.institucion i ON i.id = t.institucion_id
                                  JOIN _ocultas o ON o.nombre = i.nombre WHERE t.activo),
                    'ninguno de esos tipos esta activo (activo = false)');
  PERFORM pg_temp.r((SELECT count(DISTINCT c.tipo_tramite_id) FROM siget.catalogo_cambio c JOIN siget.institucion i ON i.id = c.institucion_id
                       JOIN _ocultas o ON o.nombre = i.nombre WHERE c.accion = 'desactivado' AND c.actor_id IS NULL) = 17,
                    'catalogo_cambio guarda la desactivacion de cada uno (accion desactivado, sin actor: la hizo el duenio al migrar)');
  PERFORM pg_temp.r((SELECT count(DISTINCT c.tipo_tramite_id) FROM siget.catalogo_cambio c JOIN siget.institucion i ON i.id = c.institucion_id
                       JOIN _ocultas o ON o.nombre = i.nombre WHERE c.accion = 'alta') = 17,
                    'y el alta de cada uno (la de la 023) sigue en catalogo_cambio: nada se borro');
  PERFORM pg_temp.r((SELECT count(*) FROM siget.tramite t JOIN siget.institucion i ON i.id = t.institucion_id JOIN _ocultas o ON o.nombre = i.nombre) = 0
                    AND (SELECT count(*) FROM siget.membresia m JOIN siget.institucion i ON i.id = m.institucion_id JOIN _ocultas o ON o.nombre = i.nombre) = 0,
                    'las seis ocultas no tienen tramites ni membresias (lo que permite ocultarlas sin afectar a nadie)');
END $$;

-- Las originales conservan lo que ofrecian: al menos un tramite activo para la ciudadania y su solicitud interinstitucional
DO $$
BEGIN
  PERFORM pg_temp.r((SELECT count(*) FROM siget.institucion i JOIN _originales o ON o.nombre = i.nombre
                      WHERE EXISTS (SELECT 1 FROM siget.tipo_tramite t WHERE t.institucion_id = i.id AND t.activo AND t.audiencia = 'ciudadania')
                        AND EXISTS (SELECT 1 FROM siget.tipo_tramite t WHERE t.institucion_id = i.id AND t.activo AND t.audiencia = 'institucion')) = 6,
                    'cada una de las seis originales sigue con un tramite activo para la ciudadania y su solicitud interinstitucional');
END $$;

-- ---------------------------------------------------------------------------
-- 3. Permisos: app_role lee `activa` pero no la cambia; nadie con rol de aplicacion puede ocultar o mostrar instituciones
-- ---------------------------------------------------------------------------
DO $$
DECLARE
  v_oculta int := (SELECT id FROM siget.institucion WHERE nombre = 'ATTT');
  v_origen int := (SELECT id FROM siget.institucion WHERE nombre = 'MOP');
  v_r jsonb := '{}'::jsonb;
BEGIN
  PERFORM pg_temp.r(has_column_privilege('app_role', 'siget.institucion', 'activa', 'SELECT'), 'app_role puede leer institucion.activa (el SELECT de la tabla cubre la columna nueva)');
  PERFORM pg_temp.r(NOT has_column_privilege('app_role', 'siget.institucion', 'activa', 'UPDATE')
                    AND NOT has_table_privilege('app_role', 'siget.institucion', 'UPDATE') AND NOT has_table_privilege('app_role', 'siget.institucion', 'DELETE'),
                    'app_role NO tiene UPDATE ni DELETE sobre institucion (ni sobre la columna activa)');
  PERFORM pg_temp.r(NOT has_column_privilege('auditor_role', 'siget.institucion', 'activa', 'UPDATE')
                    AND NOT has_table_privilege('auditor_role', 'siget.institucion', 'UPDATE'),
                    'auditor_role tampoco la cambia');
  EXECUTE 'SET LOCAL ROLE app_role';
  PERFORM pg_temp.ctx(NULL);
  v_r := v_r || jsonb_build_object(
    'mostrar', pg_temp.intenta(format('UPDATE siget.institucion SET activa = true WHERE id = %s', v_oculta)),
    'ocultar', pg_temp.intenta(format('UPDATE siget.institucion SET activa = false WHERE id = %s', v_origen)),
    'leer', pg_temp.intenta('SELECT activa FROM siget.institucion'),
    'alta', pg_temp.intenta($q$INSERT INTO siget.institucion (nombre, tipo) VALUES ('p024_alta_app', 'demostracion')$q$));
  EXECUTE 'RESET ROLE';
  PERFORM pg_temp.r(v_r ->> 'mostrar' = '42501' AND v_r ->> 'ocultar' = '42501', 'como app_role, cambiar institucion.activa se rechaza con 42501 (mostrar y ocultar)');
  PERFORM pg_temp.r(v_r ->> 'leer' = 'sin_error', 'como app_role, leer institucion.activa funciona');
  PERFORM pg_temp.r(v_r ->> 'alta' = 'sin_error', 'el alta de instituciones de la plataforma (INSERT de app_role) sigue funcionando: la institucion nace activa por defecto');
END $$;

-- ---------------------------------------------------------------------------
-- 4. Barrera en la base: una institucion inactiva no admite membresias nuevas ni tipos activos
-- ---------------------------------------------------------------------------
SET LOCAL ROLE siget_owner;
INSERT INTO siget.institucion (nombre, tipo) VALUES ('p024_inst', 'demostracion');
INSERT INTO siget.usuario (username, password_hash) VALUES ('p024_func', '!'), ('p024_coord', '!');
RESET ROLE;

DO $$
DECLARE
  v_inst_activa int := (SELECT id FROM siget.institucion WHERE nombre = 'p024_inst');
  v_inst_oculta int := (SELECT id FROM siget.institucion WHERE nombre = 'ATTT');
  v_func int := (SELECT id FROM siget.usuario WHERE username = 'p024_func');
  v_coord int := (SELECT id FROM siget.usuario WHERE username = 'p024_coord');
  v_tipo_oculto int := (SELECT t.id FROM siget.tipo_tramite t WHERE t.institucion_id = v_inst_oculta AND t.audiencia = 'ciudadania' ORDER BY t.id LIMIT 1);
  v_tipo_activo int := (SELECT t.id FROM siget.tipo_tramite t JOIN siget.institucion i ON i.id = t.institucion_id
                         WHERE i.nombre = 'MOP' AND t.activo AND t.audiencia = 'ciudadania');
  v_r jsonb := '{}'::jsonb;
  v_colados int;
BEGIN
  EXECUTE 'SET LOCAL ROLE siget_owner';
  v_r := v_r || jsonb_build_object(
    -- membresias
    'membresia_oculta', pg_temp.mensaje(format($q$INSERT INTO siget.membresia (usuario_id, institucion_id, rol, asignado_por) VALUES (%s, %s, 'funcionario', %s)$q$, v_func, v_inst_oculta, v_coord)),
    'membresia_activa', pg_temp.intenta(format($q$INSERT INTO siget.membresia (usuario_id, institucion_id, rol, asignado_por) VALUES (%s, %s, 'funcionario', %s)$q$, v_func, v_inst_activa, v_coord)),
    -- tipos de tramite: se copia un tipo valido de otra institucion (formulario y requisitos validos), solo cambia a donde va y si queda activo
    'tipo_nuevo_activo_en_oculta', pg_temp.mensaje(format(
      'INSERT INTO siget.tipo_tramite (institucion_id, nombre, sla_dias, audiencia, formulario, requisitos, activo) SELECT %s, ''p024 nuevo'', sla_dias, audiencia, formulario, requisitos, true FROM siget.tipo_tramite WHERE id = %s', v_inst_oculta, v_tipo_activo)),
    'tipo_nuevo_inactivo_en_oculta', pg_temp.intenta(format(
      'INSERT INTO siget.tipo_tramite (institucion_id, nombre, sla_dias, audiencia, formulario, requisitos, activo) SELECT %s, ''p024 nuevo inactivo'', sla_dias, audiencia, formulario, requisitos, false FROM siget.tipo_tramite WHERE id = %s', v_inst_oculta, v_tipo_activo)),
    'tipo_nuevo_activo_en_activa', pg_temp.intenta(format(
      'INSERT INTO siget.tipo_tramite (institucion_id, nombre, sla_dias, audiencia, formulario, requisitos, activo) SELECT %s, ''p024 nuevo'', sla_dias, audiencia, formulario, requisitos, true FROM siget.tipo_tramite WHERE id = %s', v_inst_activa, v_tipo_activo)),
    'activar_tipo_de_oculta', pg_temp.mensaje(format('UPDATE siget.tipo_tramite SET activo = true WHERE id = %s', v_tipo_oculto)),
    -- lo que NO debe bloquear: cambios sobre un tipo ya inactivo que no lo activan, y desactivar
    'renombrar_tipo_inactivo', pg_temp.intenta(format($q$UPDATE siget.tipo_tramite SET nombre = nombre || ' (p024)' WHERE id = %s$q$, v_tipo_oculto)),
    'desactivar_tipo_activo', pg_temp.intenta(format('UPDATE siget.tipo_tramite SET activo = false WHERE id = %s', v_tipo_activo)));
  EXECUTE 'RESET ROLE';

  PERFORM pg_temp.r(v_r ->> 'membresia_oculta' LIKE 'Institucion inactiva%', 'una membresia nueva en una institucion inactiva se rechaza (la base lo impide): ' || (v_r ->> 'membresia_oculta'));
  PERFORM pg_temp.r(v_r ->> 'membresia_activa' = 'sin_error', 'la misma membresia en una institucion activa si se admite');
  PERFORM pg_temp.r(v_r ->> 'tipo_nuevo_activo_en_oculta' LIKE 'Institucion inactiva%', 'un tipo de tramite NUEVO y activo en una institucion inactiva se rechaza');
  PERFORM pg_temp.r(v_r ->> 'tipo_nuevo_inactivo_en_oculta' = 'sin_error', 'un tipo nuevo pero inactivo en una institucion inactiva si se admite (no se ofrece)');
  PERFORM pg_temp.r(v_r ->> 'tipo_nuevo_activo_en_activa' = 'sin_error', 'un tipo nuevo y activo en una institucion activa si se admite');
  PERFORM pg_temp.r(v_r ->> 'activar_tipo_de_oculta' LIKE 'Institucion inactiva%', 'activar un tipo de una institucion inactiva se rechaza');
  PERFORM pg_temp.r(v_r ->> 'renombrar_tipo_inactivo' = 'sin_error', 'un cambio que no activa el tipo (renombrarlo) no se bloquea');
  PERFORM pg_temp.r(v_r ->> 'desactivar_tipo_activo' = 'sin_error', 'desactivar un tipo activo no se bloquea');

  -- Y la base sigue dejando los datos como estaban: la prueba no activo nada
  PERFORM pg_temp.r(NOT EXISTS (SELECT 1 FROM siget.tipo_tramite t JOIN siget.institucion i ON i.id = t.institucion_id JOIN _ocultas o ON o.nombre = i.nombre WHERE t.activo),
                    'despues de los intentos, ningun tipo de las instituciones ocultas quedo activo');
  v_colados := (SELECT count(*) FROM siget.tipo_tramite WHERE institucion_id = v_inst_oculta AND nombre = 'p024 nuevo');
  PERFORM pg_temp.r(v_colados = 0, 'y no se colo ningun tipo activo nuevo en una institucion oculta');
END $$;

-- ---------------------------------------------------------------------------
-- 5. Reversion: con activa = true y despues activo = true, los tipos vuelven (y queda el rastro: activado)
-- ---------------------------------------------------------------------------
DO $$
DECLARE
  v_inst int := (SELECT id FROM siget.institucion WHERE nombre = 'ATTT');
  v_tipo int := (SELECT t.id FROM siget.tipo_tramite t WHERE t.institucion_id = v_inst AND t.audiencia = 'ciudadania' ORDER BY t.id LIMIT 1);
  v_antes int;
BEGIN
  EXECUTE 'SET LOCAL ROLE siget_owner';
  SELECT count(*) INTO v_antes FROM siget.catalogo_cambio WHERE tipo_tramite_id = v_tipo AND accion = 'activado';
  UPDATE siget.institucion SET activa = true WHERE id = v_inst;
  UPDATE siget.tipo_tramite SET activo = true WHERE id = v_tipo;
  EXECUTE 'RESET ROLE';
  PERFORM pg_temp.r((SELECT activo FROM siget.tipo_tramite WHERE id = v_tipo)
                    AND (SELECT count(*) FROM siget.catalogo_cambio WHERE tipo_tramite_id = v_tipo AND accion = 'activado') = v_antes + 1,
                    'revertir funciona: activa = true y despues activo = true reactivan el tipo y catalogo_cambio guarda «activado»');
END $$;

DO $$
DECLARE
  v_total int;
  v_fallas int;
BEGIN
  SELECT count(*), count(*) FILTER (WHERE NOT ok) INTO v_total, v_fallas FROM _res;
  RAISE NOTICE 'RESUMEN: % de % comprobaciones PASAN, % FALLAN', v_total - v_fallas, v_total, v_fallas;
END $$;

ROLLBACK;
