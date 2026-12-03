"""Pruebas del PDP: por cada fila de la matriz de roles, un caso permitido y uno denegado."""
from datetime import datetime, timedelta, timezone

import pytest

from apps.autorizacion.pdp import ROLES_PLATAFORMA, Accion, Entorno, Recurso, Sujeto, decidir

AHORA = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
MOP, MINSA = 3, 2


def entorno(**kw):
    return Entorno(ahora=AHORA, **kw)


def mfa(minutos_atras):
    return AHORA - timedelta(minutes=minutos_atras)


def persona(id=10, **kw):
    kw.setdefault("mfa_verificado_en", mfa(2))
    return Sujeto(id=id, **kw)


def funcionario(institucion=MOP, **kw):
    return persona(membresias=frozenset({(institucion, "funcionario")}), **kw)


def supervisor(institucion=MOP, **kw):
    return persona(membresias=frozenset({(institucion, "supervisor")}), **kw)


def coordinador(institucion=MOP, **kw):
    return persona(membresias=frozenset({(institucion, "coordinador_institucional")}), **kw)


def tramite(institucion=MOP, **kw):
    kw.setdefault("solicitante_id", 99)
    kw.setdefault("estado", "En Tramitacion")
    return Recurso(tipo="tramite", institucion_id=institucion, **kw)


def permite(s, a, r, e=None):
    return decidir(s, a, r, e or entorno()).permitido


# --------------------------------------------------------------------------- ciudadano

class TestCiudadano:
    def test_crea_su_tramite(self):
        assert permite(persona(id=5), Accion.CREAR_TRAMITE, tramite(solicitante_id=5))

    def test_no_crea_a_nombre_de_otro(self):
        assert not permite(persona(id=5), Accion.CREAR_TRAMITE, tramite(solicitante_id=6))

    def test_ve_lo_propio_y_no_lo_ajeno(self):
        assert permite(persona(id=5), Accion.VER_TRAMITE, tramite(solicitante_id=5))
        assert not permite(persona(id=5), Accion.VER_TRAMITE, tramite(solicitante_id=6))

    def test_adjunta_documento_propio(self):
        doc = Recurso(tipo="documento", institucion_id=MOP, solicitante_id=5)
        assert permite(persona(id=5), Accion.ADJUNTAR_DOCUMENTO, doc)

    def test_responde_la_subsanacion_de_su_tramite_sin_segundo_factor_reciente(self):
        vencido = persona(id=5, mfa_verificado_en=mfa(600))
        r = tramite(solicitante_id=5, estado="En Subsanacion")
        assert permite(vencido, Accion.RESPONDER_SUBSANACION, r)
        assert decidir(vencido, Accion.RESPONDER_SUBSANACION, r, entorno()).politica == "solicitante_responde_subsanacion"

    def test_no_responde_la_subsanacion_de_otra_persona(self):
        assert not permite(persona(id=5), Accion.RESPONDER_SUBSANACION, tramite(solicitante_id=6, estado="En Subsanacion"))

    def test_no_responde_sin_haber_activado_el_segundo_factor(self):
        assert not permite(persona(id=5, mfa_verificado_en=None), Accion.RESPONDER_SUBSANACION, tramite(solicitante_id=5, estado="En Subsanacion"))

    def test_el_personal_no_responde_en_nombre_de_la_persona(self):
        assert not permite(funcionario(), Accion.RESPONDER_SUBSANACION, tramite(solicitante_id=99, estado="En Subsanacion"))
        assert not permite(supervisor(), Accion.RESPONDER_SUBSANACION, tramite(solicitante_id=99, estado="En Subsanacion"))

    @pytest.mark.parametrize("rol", ["operador_infraestructura", "operador_identidades", "operador_catalogo", "operador_seguridad", "custodio_secretos", "auditor"])
    def test_un_rol_de_plataforma_no_responde_subsanaciones_ni_siendo_el_solicitante(self, rol):
        s = operador(rol, id=5, nivel_aseguramiento=3)
        d = decidir(s, Accion.RESPONDER_SUBSANACION, tramite(solicitante_id=5, estado="En Subsanacion"), entorno())
        assert not d.permitido and d.politica == "plataforma_sin_acceso_a_tramites"

    def test_una_cuenta_bloqueada_no_responde(self):
        assert not permite(persona(id=5, estado_cuenta="bloqueada"), Accion.RESPONDER_SUBSANACION, tramite(solicitante_id=5, estado="En Subsanacion"))

    def test_no_cambia_estados(self):
        assert not permite(persona(id=5), Accion.CAMBIAR_ESTADO, tramite(solicitante_id=5, estado_destino="Aprobado"))

    def test_sin_mfa_se_niega_si_el_diseno_lo_exige(self):
        sin_mfa = persona(id=5, mfa_verificado_en=None)
        assert not permite(sin_mfa, Accion.CREAR_TRAMITE, tramite(solicitante_id=5))

    def test_sin_mfa_se_permite_si_el_ciudadano_es_opcional(self):
        sin_mfa = persona(id=5, mfa_verificado_en=None)
        assert permite(sin_mfa, Accion.CREAR_TRAMITE, tramite(solicitante_id=5), entorno(mfa_ciudadano_obligatorio=False))


# --------------------------------------------------------------------------- funcionario

class TestFuncionario:
    def test_ve_tramites_de_su_institucion(self):
        assert permite(funcionario(), Accion.VER_TRAMITE, tramite())

    def test_no_ve_tramites_de_otra_institucion(self):
        assert not permite(funcionario(MOP), Accion.VER_TRAMITE, tramite(MINSA))

    def test_cambia_estado_valido_de_su_cola(self):
        assert permite(funcionario(), Accion.CAMBIAR_ESTADO, tramite(estado="Pendiente", estado_destino="En Tramitacion"))

    def test_cambia_estado_si_esta_asignado_a_el(self):
        assert permite(funcionario(), Accion.CAMBIAR_ESTADO,
                       tramite(funcionario_asignado_id=10, estado_destino="Aprobado"))

    def test_no_cambia_estado_si_esta_asignado_a_otro(self):
        assert not permite(funcionario(), Accion.CAMBIAR_ESTADO,
                           tramite(funcionario_asignado_id=77, estado_destino="Aprobado"))

    @pytest.mark.parametrize("minutos", [16, 120])
    def test_mfa_vencido_se_niega(self, minutos):
        s = funcionario(mfa_verificado_en=mfa(minutos))
        assert not permite(s, Accion.CAMBIAR_ESTADO, tramite(estado_destino="Aprobado"))

    def test_mfa_en_el_limite_se_permite(self):
        s = funcionario(mfa_verificado_en=mfa(15))
        assert permite(s, Accion.CAMBIAR_ESTADO, tramite(estado_destino="Aprobado"))

    def test_sin_mfa_se_niega(self):
        s = funcionario(mfa_verificado_en=None)
        assert not permite(s, Accion.CAMBIAR_ESTADO, tramite(estado_destino="Aprobado"))

    @pytest.mark.parametrize("estado,destino", [
        ("Pendiente", "Aprobado"), ("En Tramitacion", "Pendiente"), ("Aprobado", "Rechazado"),
        ("Rechazado", "En Tramitacion"), ("En Subsanacion", "Aprobado"),
    ])
    def test_transiciones_invalidas_se_niegan(self, estado, destino):
        assert not permite(funcionario(), Accion.CAMBIAR_ESTADO, tramite(estado=estado, estado_destino=destino))

    def test_sin_estado_destino_se_niega(self):
        assert not permite(funcionario(), Accion.CAMBIAR_ESTADO, tramite())

    def test_conflicto_de_interes(self):
        s = funcionario(id=10)
        assert not permite(s, Accion.CAMBIAR_ESTADO, tramite(solicitante_id=10, estado_destino="Aprobado"))

    @pytest.mark.parametrize("estado_cuenta", ["bloqueada", "suspendida"])
    def test_cuenta_no_activa_se_niega_todo(self, estado_cuenta):
        s = funcionario(estado_cuenta=estado_cuenta)
        assert not permite(s, Accion.VER_TRAMITE, tramite())

    def test_no_reasigna(self):
        assert not permite(funcionario(), Accion.REASIGNAR_TRAMITE, tramite())


# --------------------------------------------------------------------------- supervisor

class TestSupervisor:
    def test_cambia_estado_aunque_este_asignado_a_otro(self):
        assert permite(supervisor(), Accion.CAMBIAR_ESTADO,
                       tramite(funcionario_asignado_id=77, estado_destino="Aprobado"))

    def test_reasigna_y_atiende_escalados(self):
        assert permite(supervisor(), Accion.REASIGNAR_TRAMITE, tramite())
        assert permite(supervisor(), Accion.ESCALAR_TRAMITE, tramite())

    def test_reasignar_exige_mfa_reciente(self):
        assert not permite(supervisor(mfa_verificado_en=mfa(40)), Accion.REASIGNAR_TRAMITE, tramite())

    def test_solo_en_su_institucion(self):
        assert not permite(supervisor(MOP), Accion.REASIGNAR_TRAMITE, tramite(MINSA))

    def test_no_gestiona_un_tramite_propio(self):
        assert not permite(supervisor(id=10), Accion.REASIGNAR_TRAMITE, tramite(solicitante_id=10))


# --------------------------------------------------------------------------- coordinador institucional

class TestCoordinador:
    @pytest.mark.parametrize("accion", [Accion.GESTIONAR_USUARIOS_INSTITUCION, Accion.GESTIONAR_CATALOGO_INSTITUCION])
    def test_gestiona_su_institucion(self, accion):
        assert permite(coordinador(), accion, Recurso(tipo="usuario", institucion_id=MOP))

    def test_no_gestiona_otra_institucion(self):
        assert not permite(coordinador(MOP), Accion.GESTIONAR_USUARIOS_INSTITUCION, Recurso(tipo="usuario", institucion_id=MINSA))

    def test_exige_mfa_reciente(self):
        assert not permite(coordinador(mfa_verificado_en=mfa(60)), Accion.GESTIONAR_CATALOGO_INSTITUCION,
                           Recurso(tipo="tipo_tramite", institucion_id=MOP))

    def test_no_cambia_estados(self):
        assert not permite(coordinador(), Accion.CAMBIAR_ESTADO, tramite(estado_destino="Aprobado"))

    def test_no_lee_documentos_ni_tramites(self):
        assert not permite(coordinador(), Accion.VER_DOCUMENTO, Recurso(tipo="documento", institucion_id=MOP, solicitante_id=99))
        assert not permite(coordinador(), Accion.VER_TRAMITE, tramite())


# --------------------------------------------------------------------------- roles de plataforma

def operador(rol, **kw):
    return persona(rol_plataforma=rol, **kw)


ALTA_COORD = Recurso(tipo="alta_coordinador", propuesto_por=1)
ALTA_INST = Recurso(tipo="alta_institucion", propuesto_por=1)

PERMITIDO_POR_ROL = [
    ("operador_infraestructura", Accion.ADMINISTRAR_INFRAESTRUCTURA, Recurso(tipo="servidor")),
    ("operador_identidades", Accion.PROPONER_ALTA, ALTA_COORD),
    ("operador_identidades", Accion.APROBAR_ALTA, ALTA_COORD),
    ("operador_identidades", Accion.RESTABLECER_MFA, Recurso(tipo="usuario")),
    ("operador_catalogo", Accion.PROPONER_ALTA, ALTA_INST),
    ("operador_catalogo", Accion.APROBAR_ALTA, ALTA_INST),
    ("operador_seguridad", Accion.BLOQUEAR_CUENTA, Recurso(tipo="usuario")),
    ("operador_seguridad", Accion.REVOCAR_SESION, Recurso(tipo="usuario")),
    ("custodio_secretos", Accion.ROTAR_SECRETOS, Recurso(tipo="secreto")),
]


class TestPlataforma:
    @pytest.mark.parametrize("rol,accion,recurso", PERMITIDO_POR_ROL)
    def test_cada_operador_hace_su_funcion(self, rol, accion, recurso):
        assert permite(operador(rol, id=50), accion, recurso)

    @pytest.mark.parametrize("rol,accion,recurso", PERMITIDO_POR_ROL)
    def test_exigen_mfa_reciente(self, rol, accion, recurso):
        assert not permite(operador(rol, id=50, mfa_verificado_en=mfa(30)), accion, recurso)

    @pytest.mark.parametrize("rol", sorted({r for r, _, _ in PERMITIDO_POR_ROL}))
    def test_ningun_operador_accede_a_tramites_ni_documentos(self, rol):
        s = operador(rol, id=50)
        for accion in (Accion.VER_TRAMITE, Accion.CAMBIAR_ESTADO, Accion.VER_DOCUMENTO):
            assert not permite(s, accion, tramite(solicitante_id=50, estado_destino="Aprobado"))
            assert not permite(s, accion, Recurso(tipo="documento", institucion_id=MOP, solicitante_id=50))

    def test_un_operador_no_hace_la_funcion_de_otro(self):
        assert not permite(operador("operador_infraestructura", id=50), Accion.PROPONER_ALTA, ALTA_COORD)
        assert not permite(operador("operador_seguridad", id=50), Accion.ROTAR_SECRETOS, Recurso(tipo="secreto"))
        assert not permite(operador("custodio_secretos", id=50), Accion.BLOQUEAR_CUENTA, Recurso(tipo="usuario"))
        assert not permite(operador("operador_identidades", id=50), Accion.ADMINISTRAR_INFRAESTRUCTURA, Recurso(tipo="servidor"))

    def test_cada_operador_solo_gestiona_su_tipo_de_alta(self):
        assert not permite(operador("operador_identidades", id=50), Accion.PROPONER_ALTA, ALTA_INST)
        assert not permite(operador("operador_catalogo", id=50), Accion.PROPONER_ALTA, ALTA_COORD)

    def test_control_dual_quien_propone_no_aprueba(self):
        propia = Recurso(tipo="alta_coordinador", propuesto_por=50)
        assert not permite(operador("operador_identidades", id=50), Accion.APROBAR_ALTA, propia)

    def test_control_dual_otra_persona_si_aprueba(self):
        assert permite(operador("operador_identidades", id=51), Accion.APROBAR_ALTA, Recurso(tipo="alta_coordinador", propuesto_por=50))

    def test_un_operador_no_es_ciudadano(self):
        s = operador("operador_infraestructura", id=50)
        assert not permite(s, Accion.CREAR_TRAMITE, tramite(solicitante_id=50))


# --------------------------------------------------------------------------- auditor

class TestAuditor:
    @pytest.mark.parametrize("accion", [Accion.CONSULTAR_AUDITORIA, Accion.CONSULTAR_DECISIONES])
    def test_consulta_con_nivel_alto_y_mfa(self, accion):
        assert permite(operador("auditor", nivel_aseguramiento=3), accion, Recurso(tipo="evento_auditoria"))

    @pytest.mark.parametrize("nivel", [1, 2])
    def test_nivel_insuficiente_se_niega(self, nivel):
        assert not permite(operador("auditor", nivel_aseguramiento=nivel), Accion.CONSULTAR_AUDITORIA, Recurso(tipo="evento_auditoria"))

    def test_mfa_vencido_se_niega(self):
        s = operador("auditor", nivel_aseguramiento=3, mfa_verificado_en=mfa(20))
        assert not permite(s, Accion.CONSULTAR_AUDITORIA, Recurso(tipo="evento_auditoria"))

    def test_no_lee_tramites_ni_modifica_nada(self):
        s = operador("auditor", nivel_aseguramiento=3)
        assert not permite(s, Accion.VER_TRAMITE, tramite())
        assert not permite(s, Accion.REASIGNAR_TRAMITE, tramite())
        assert not permite(s, Accion.CAMBIAR_ESTADO, tramite(estado_destino="Aprobado"))


# --------------------------------------------------------------------------- denegar por defecto y fail closed

class TestDenegarPorDefecto:
    def test_sin_membresias_ni_roles_no_puede_nada_ajeno(self):
        s = persona(id=5)
        for accion in Accion:
            if accion in {Accion.CREAR_TRAMITE, Accion.VER_TRAMITE, Accion.ADJUNTAR_DOCUMENTO, Accion.VER_DOCUMENTO, Accion.RESPONDER_SUBSANACION}:
                continue
            assert not permite(s, accion, Recurso(tipo="tramite", institucion_id=MOP, solicitante_id=99, estado="Pendiente", estado_destino="En Tramitacion"))

    def test_el_motivo_queda_registrado(self):
        d = decidir(persona(id=5), Accion.ROTAR_SECRETOS, Recurso(tipo="secreto"), entorno())
        assert d.permitido is False and d.politica == "sin_regla_que_permita"

    def test_toda_decision_denegada_o_permitida_trae_politica(self):
        d = decidir(funcionario(), Accion.VER_TRAMITE, tramite(), entorno())
        assert d.permitido and d.politica

    def test_fallo_interno_deniega(self):
        d = decidir(None, Accion.VER_TRAMITE, tramite(), entorno())
        assert d.permitido is False and d.politica == "fallo_del_pdp"

    def test_una_denegacion_anula_un_permiso(self):
        # funcionario con permiso sobre su institucion, pero cuenta suspendida
        assert not permite(funcionario(estado_cuenta="suspendida"), Accion.VER_TRAMITE, tramite())


# --------------------------------------------------------------------------- iniciar trámites entre instituciones

class TestIniciarTramites:
    def test_el_personal_no_inicia_en_su_propia_institucion(self):
        for rol in (funcionario, supervisor, coordinador):
            s = rol(MOP, id=5)
            d = decidir(s, Accion.CREAR_TRAMITE, tramite(MOP, solicitante_id=5, audiencia="institucion"), entorno())
            assert not d.permitido and d.politica == "personal_no_inicia_en_su_institucion"

    def test_el_personal_inicia_una_solicitud_interinstitucional_en_otra_institucion(self):
        assert permite(funcionario(MOP, id=5), Accion.CREAR_TRAMITE, tramite(MINSA, solicitante_id=5, audiencia="institucion"))
        assert permite(supervisor(MOP, id=5), Accion.CREAR_TRAMITE, tramite(MINSA, solicitante_id=5, audiencia="ambas"))

    def test_el_personal_no_inicia_tramites_de_la_ciudadania_en_otra_institucion(self):
        d = decidir(funcionario(MOP, id=5), Accion.CREAR_TRAMITE, tramite(MINSA, solicitante_id=5, audiencia="ciudadania"), entorno())
        assert not d.permitido and d.politica == "audiencia_no_corresponde"

    def test_la_ciudadania_no_inicia_solicitudes_interinstitucionales(self):
        d = decidir(persona(id=5), Accion.CREAR_TRAMITE, tramite(MINSA, solicitante_id=5, audiencia="institucion"), entorno())
        assert not d.permitido and d.politica == "audiencia_no_corresponde"
        assert permite(persona(id=5), Accion.CREAR_TRAMITE, tramite(MINSA, solicitante_id=5, audiencia="ciudadania"))
        assert permite(persona(id=5), Accion.CREAR_TRAMITE, tramite(MINSA, solicitante_id=5, audiencia="ambas"))

    def test_el_personal_sigue_sin_poder_iniciar_a_nombre_de_otra_persona(self):
        assert not permite(funcionario(MOP, id=5), Accion.CREAR_TRAMITE, tramite(MINSA, solicitante_id=6, audiencia="institucion"))

    def test_ser_personal_de_otra_institucion_no_da_acceso_al_tramite_iniciado(self):
        assert not permite(funcionario(MOP, id=5), Accion.VER_TRAMITE, tramite(MINSA, solicitante_id=6))


# --------------------------------------------------------------------------- desistir (migración 021)

class TestDesistir:
    def test_la_persona_solicitante_desiste_de_su_tramite_con_segundo_factor_reciente(self):
        r = tramite(solicitante_id=5, estado="En Tramitacion", estado_destino="Desistido")
        d = decidir(persona(id=5), Accion.DESISTIR_TRAMITE, r, entorno())
        assert d.permitido and d.politica == "solicitante_desiste"

    def test_sin_segundo_factor_reciente_no_desiste_porque_no_se_deshace(self):
        r = tramite(solicitante_id=5, estado_destino="Desistido")
        assert not permite(persona(id=5, mfa_verificado_en=mfa(600)), Accion.DESISTIR_TRAMITE, r)
        assert not permite(persona(id=5, mfa_verificado_en=None), Accion.DESISTIR_TRAMITE, r)
        assert permite(persona(id=5, mfa_verificado_en=mfa(14)), Accion.DESISTIR_TRAMITE, r)  # dentro de la ventana de 15 minutos

    def test_no_desiste_del_tramite_de_otra_persona(self):
        assert not permite(persona(id=5), Accion.DESISTIR_TRAMITE, tramite(solicitante_id=6, estado_destino="Desistido"))

    @pytest.mark.parametrize("quien", [funcionario, supervisor, coordinador])
    def test_el_personal_de_la_institucion_no_desiste_del_tramite_ajeno(self, quien):
        assert not permite(quien(), Accion.DESISTIR_TRAMITE, tramite(solicitante_id=99, estado_destino="Desistido"))

    @pytest.mark.parametrize("quien", [funcionario, supervisor])
    def test_el_personal_no_pone_desistido_por_cambiar_estado(self, quien):
        for estado in ("Pendiente", "En Tramitacion", "En Subsanacion"):
            assert not permite(quien(), Accion.CAMBIAR_ESTADO, tramite(estado=estado, estado_destino="Desistido")), estado

    def test_el_personal_sigue_haciendo_las_demas_transiciones(self):
        assert permite(funcionario(), Accion.CAMBIAR_ESTADO, tramite(estado="Pendiente", estado_destino="En Tramitacion"))
        assert permite(supervisor(), Accion.CAMBIAR_ESTADO, tramite(estado="En Tramitacion", estado_destino="Rechazado"))

    def test_la_cuenta_bloqueada_no_desiste(self):
        assert not permite(persona(id=5, estado_cuenta="bloqueada"), Accion.DESISTIR_TRAMITE, tramite(solicitante_id=5, estado_destino="Desistido"))

    @pytest.mark.parametrize("rol", ["operador_infraestructura", "operador_identidades", "operador_catalogo", "operador_seguridad", "custodio_secretos", "auditor"])
    def test_ningun_rol_de_plataforma_desiste(self, rol):
        assert not permite(operador(rol, nivel_aseguramiento=3), Accion.DESISTIR_TRAMITE, tramite(solicitante_id=10, estado_destino="Desistido"))

    def test_quien_es_personal_pero_pidio_el_tramite_en_otra_institucion_si_desiste_del_suyo(self):
        s = funcionario(institucion=MINSA, id=7)
        assert permite(s, Accion.DESISTIR_TRAMITE, tramite(institucion=MOP, solicitante_id=7, estado_destino="Desistido"))

    def test_desistido_es_final_como_aprobado_y_rechazado(self):
        from apps.autorizacion.pdp import TRANSICIONES
        assert TRANSICIONES["Desistido"] == set() and TRANSICIONES["Aprobado"] == set() and TRANSICIONES["Rechazado"] == set()
        assert all("Desistido" in TRANSICIONES[e] for e in ("Pendiente", "En Tramitacion", "En Subsanacion"))
        assert not any("Desistido" in TRANSICIONES[e] for e in ("Aprobado", "Rechazado", "Desistido"))

    def test_la_accion_nueva_es_la_numero_32_y_se_llama_desistir_tramite(self):
        assert Accion.DESISTIR_TRAMITE.value == "desistir_tramite" and len(Accion) == 32
# --------------------------------------------------------------------------- indicadores de la institución

def indicadores(institucion=MOP):
    return Recurso(tipo="indicadores", institucion_id=institucion)


class TestIndicadoresDeLaInstitucion:
    def test_la_supervision_y_la_coordinacion_de_esa_institucion_los_ven(self):
        for s in (supervisor(), coordinador()):
            d = decidir(s, Accion.VER_INDICADORES_INSTITUCION, indicadores(), entorno())
            assert d.permitido and d.politica == "supervision_o_coordinacion_ve_indicadores"

    def test_no_piden_segundo_factor_reciente(self):
        for hace in (None, 600):
            for rol in (supervisor, coordinador):
                s = rol(mfa_verificado_en=None if hace is None else mfa(hace))
                assert permite(s, Accion.VER_INDICADORES_INSTITUCION, indicadores())

    def test_no_los_ve_el_funcionario_ni_la_ciudadania(self):
        assert not permite(funcionario(), Accion.VER_INDICADORES_INSTITUCION, indicadores())
        assert not permite(persona(), Accion.VER_INDICADORES_INSTITUCION, indicadores())

    def test_no_los_ve_la_supervision_o_la_coordinacion_de_otra_institucion(self):
        for rol in (supervisor, coordinador):
            assert not permite(rol(MINSA), Accion.VER_INDICADORES_INSTITUCION, indicadores(MOP))
            assert not permite(rol(), Accion.VER_INDICADORES_INSTITUCION, Recurso(tipo="indicadores"))  # sin institución no hay nada que ver

    def test_un_rol_de_plataforma_no_los_ve(self):
        for rol in sorted(ROLES_PLATAFORMA):
            assert not permite(persona(rol_plataforma=rol, nivel_aseguramiento=3), Accion.VER_INDICADORES_INSTITUCION, indicadores())

    def test_una_cuenta_no_activa_no_los_ve(self):
        for estado in ("bloqueada", "suspendida"):
            d = decidir(supervisor(estado_cuenta=estado), Accion.VER_INDICADORES_INSTITUCION, indicadores(), entorno())
            assert not d.permitido and d.politica == "cuenta_no_activa"

    def test_otro_tipo_de_recurso_no_sirve(self):
        for tipo in ("tramite", "documento", "usuario", "perfil"):
            assert not permite(supervisor(), Accion.VER_INDICADORES_INSTITUCION, Recurso(tipo=tipo, institucion_id=MOP))

    def test_la_regla_no_da_nada_mas_que_ver_los_indicadores(self):
        for accion in Accion:
            if accion != Accion.VER_INDICADORES_INSTITUCION:
                assert decidir(supervisor(), accion, indicadores(), entorno()).politica != "supervision_o_coordinacion_ve_indicadores", accion


class TestMisDocumentos:
    """«Mis documentos» usa `ver_documento` sobre un recurso propio: no hay acción nueva."""

    def propio(self, de=5):
        return Recurso(tipo="documento", solicitante_id=de)

    def test_cualquier_cuenta_sin_rol_de_plataforma_ve_los_suyos(self):
        for s in (persona(id=5), funcionario(id=5), supervisor(id=5), coordinador(id=5)):
            assert permite(s, Accion.VER_DOCUMENTO, self.propio()), s

    def test_no_los_de_otra_persona(self):
        for s in (persona(id=5), funcionario(id=5)):
            assert not permite(s, Accion.VER_DOCUMENTO, self.propio(de=6))

    def test_un_rol_de_plataforma_no_accede_a_documentos(self):
        for rol in sorted(ROLES_PLATAFORMA):
            d = decidir(operador(rol, id=5, nivel_aseguramiento=3), Accion.VER_DOCUMENTO, self.propio(), entorno())
            assert not d.permitido and d.politica == "plataforma_sin_acceso_a_tramites"
