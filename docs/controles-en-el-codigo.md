# Controles de seguridad en el código

Índice de los controles de seguridad del backend de SIGET. Cada control está marcado en el código con una etiqueta que se puede buscar, por ejemplo `CONTROL: AUTORIZACIÓN (PDP)`.
Para encontrarlos todos: buscar `CONTROL` en GitHub o `grep -rn "CONTROL" backend/apps backend/config`.

Generado el 14 de diciembre de 2026 a partir del código; los números de línea corresponden a esa fecha.

| Control | Qué protege | Apariciones | Archivos |
|---|---|---|---|
| [CONTROL DE INTENTOS FALLIDOS](#control-de-intentos-fallidos) | Bloqueo progresivo de la cuenta tras 3 fallos (5, 15 y 60 minutos). Archivo central: `backend/apps/autenticacion/bloqueo.py`. | 19 | 7 |
| [CONTROL: AUTENTICACIÓN](#control-autenticación) | Contraseñas con Argon2, política de contraseñas y verificación en tiempo constante. | 53 | 14 |
| [CONTROL: SEGUNDO FACTOR](#control-segundo-factor) | TOTP obligatorio, enrolamiento y código de un solo uso (anti-repetición). | 44 | 13 |
| [CONTROL: SESIONES Y TOKENS](#control-sesiones-y-tokens) | JWT de corta vida, refresco opaco de un solo uso con detección de reuso, revocación e inactividad. | 44 | 14 |
| [CONTROL: AUTORIZACIÓN (PDP)](#control-autorización-pdp) | Motor ABAC que decide cada acción, deniega por defecto y registra la decisión. | 133 | 30 |
| [CONTROL: SEGURIDAD POR FILAS (RLS)](#control-seguridad-por-filas-rls) | PostgreSQL solo devuelve las filas que el usuario puede ver; la aplicación fija el contexto. | 62 | 23 |
| [CONTROL: AUDITORÍA INALTERABLE](#control-auditoría-inalterable) | Bitácoras de solo inserción: eventos de seguridad, de trámites y decisiones del PDP. | 99 | 31 |
| [CONTROL: SEPARACIÓN DE FUNCIONES](#control-separación-de-funciones) | Nadie reúne permisos incompatibles (coordinación, roles de plataforma, códigos y segundo factor). | 35 | 10 |
| [CONTROL: CONTROL DUAL](#control-control-dual) | Las altas sensibles las propone una persona y las aprueba otra. | 6 | 2 |
| [CONTROL: CIFRADO](#control-cifrado) | Documentos con AES-256-GCM y secretos TOTP cifrados en la base. | 29 | 12 |
| [CONTROL: VALIDACIÓN DE ARCHIVOS](#control-validación-de-archivos) | Tipo verificado por el contenido, tamaño, nombre saneado y cantidad por trámite. | 12 | 2 |
| [CONTROL: VALIDACIÓN DE ENTRADAS](#control-validación-de-entradas) | Formularios, filtros e identificadores validados antes de tocar la base. | 124 | 35 |
| [CONTROL: LÍMITES DE TASA](#control-límites-de-tasa) | Límites por IP y por persona contra la fuerza bruta y el abuso. | 27 | 12 |
| [CONTROL: PRIVACIDAD](#control-privacidad) | Minimización de datos y derechos de la Ley 81 (acceso, rectificación, exportación). | 59 | 14 |
| [CONTROL: SECRETOS](#control-secretos) | Claves leídas desde secretos montados; credenciales que nunca se escriben en el repositorio. | 35 | 17 |
| [CONTROL: CABECERAS Y TLS](#control-cabeceras-y-tls) | HSTS, hosts permitidos, redirección a HTTPS y Cache-Control: no-store. | 8 | 3 |
| [CONTROL: MANEJO DE ERRORES](#control-manejo-de-errores) | Mensajes de error genéricos, sin detalles internos. | 4 | 3 |
| [CONTROL: DETECCIÓN Y RESPUESTA](#control-detección-y-respuesta) | Detector de anomalías con alertas y escalamiento de trámites vencidos. | 6 | 3 |

## CONTROL DE INTENTOS FALLIDOS

Bloqueo progresivo de la cuenta tras 3 fallos (5, 15 y 60 minutos). Archivo central: `backend/apps/autenticacion/bloqueo.py`.

- [`backend/apps/autenticacion/bloqueo.py`](../backend/apps/autenticacion/bloqueo.py): líneas 1, 3
- [`backend/apps/autenticacion/servicio.py`](../backend/apps/autenticacion/servicio.py): líneas 108, 121, 233, 242, 260, 262, 360, 560
- [`backend/apps/autenticacion/vistas.py`](../backend/apps/autenticacion/vistas.py): líneas 38, 171
- [`backend/apps/identidad/models.py`](../backend/apps/identidad/models.py): líneas 45
- [`backend/apps/nucleo/management/commands/verificar_autenticacion.py`](../backend/apps/nucleo/management/commands/verificar_autenticacion.py): líneas 10, 259, 273, 358
- [`backend/apps/plataforma/servicio.py`](../backend/apps/plataforma/servicio.py): líneas 303
- [`backend/config/settings.py`](../backend/config/settings.py): líneas 203

## CONTROL: AUTENTICACIÓN

Contraseñas con Argon2, política de contraseñas y verificación en tiempo constante.

- [`backend/apps/autenticacion/contrasenas.py`](../backend/apps/autenticacion/contrasenas.py): líneas 4, 10, 46, 69, 80, 87
- [`backend/apps/autenticacion/models.py`](../backend/apps/autenticacion/models.py): líneas 9, 61, 79
- [`backend/apps/autenticacion/restablecimiento.py`](../backend/apps/autenticacion/restablecimiento.py): líneas 13, 20, 38, 45
- [`backend/apps/autenticacion/servicio.py`](../backend/apps/autenticacion/servicio.py): líneas 8, 166, 194, 228, 239, 440, 466, 496, 511, 517, 525, 557, 571
- [`backend/apps/autenticacion/vistas.py`](../backend/apps/autenticacion/vistas.py): líneas 162, 192, 363
- [`backend/apps/nucleo/credenciales_demo.py`](../backend/apps/nucleo/credenciales_demo.py): líneas 29
- [`backend/apps/nucleo/management/commands/rotar_cuentas_demo.py`](../backend/apps/nucleo/management/commands/rotar_cuentas_demo.py): líneas 14, 104, 110
- [`backend/apps/nucleo/management/commands/sembrar_demo.py`](../backend/apps/nucleo/management/commands/sembrar_demo.py): líneas 12, 87
- [`backend/apps/nucleo/management/commands/sembrar_evaluacion.py`](../backend/apps/nucleo/management/commands/sembrar_evaluacion.py): líneas 20, 161, 187
- [`backend/apps/nucleo/management/commands/verificar_auditoria.py`](../backend/apps/nucleo/management/commands/verificar_auditoria.py): líneas 163
- [`backend/apps/nucleo/management/commands/verificar_autenticacion.py`](../backend/apps/nucleo/management/commands/verificar_autenticacion.py): líneas 8, 141, 204, 220, 239, 348, 417
- [`backend/apps/nucleo/management/commands/verificar_plataforma.py`](../backend/apps/nucleo/management/commands/verificar_plataforma.py): líneas 9, 138, 180
- [`backend/apps/nucleo/management/commands/verificar_politicas.py`](../backend/apps/nucleo/management/commands/verificar_politicas.py): líneas 13, 136, 187
- [`backend/apps/nucleo/management/commands/verificar_tramites.py`](../backend/apps/nucleo/management/commands/verificar_tramites.py): líneas 976

## CONTROL: SEGUNDO FACTOR

TOTP obligatorio, enrolamiento y código de un solo uso (anti-repetición).

- [`backend/apps/autenticacion/autenticacion.py`](../backend/apps/autenticacion/autenticacion.py): líneas 9, 90
- [`backend/apps/autenticacion/mfa.py`](../backend/apps/autenticacion/mfa.py): líneas 4, 14, 25, 53
- [`backend/apps/autenticacion/servicio.py`](../backend/apps/autenticacion/servicio.py): líneas 10, 38, 69, 79, 249, 257, 263, 344, 377, 386, 397, 420
- [`backend/apps/autenticacion/vistas.py`](../backend/apps/autenticacion/vistas.py): líneas 11, 184, 284, 292, 304, 318
- [`backend/apps/autenticacion/vistas_derechos.py`](../backend/apps/autenticacion/vistas_derechos.py): líneas 69
- [`backend/apps/nucleo/management/commands/rotar_cuentas_demo.py`](../backend/apps/nucleo/management/commands/rotar_cuentas_demo.py): líneas 15
- [`backend/apps/nucleo/management/commands/sembrar_demo.py`](../backend/apps/nucleo/management/commands/sembrar_demo.py): líneas 12
- [`backend/apps/nucleo/management/commands/sembrar_evaluacion.py`](../backend/apps/nucleo/management/commands/sembrar_evaluacion.py): líneas 20
- [`backend/apps/nucleo/management/commands/verificar_auditoria.py`](../backend/apps/nucleo/management/commands/verificar_auditoria.py): líneas 14, 172
- [`backend/apps/nucleo/management/commands/verificar_autenticacion.py`](../backend/apps/nucleo/management/commands/verificar_autenticacion.py): líneas 11, 152, 185, 196, 597, 637
- [`backend/apps/nucleo/management/commands/verificar_equipo.py`](../backend/apps/nucleo/management/commands/verificar_equipo.py): líneas 10, 164, 327
- [`backend/apps/nucleo/management/commands/verificar_plataforma.py`](../backend/apps/nucleo/management/commands/verificar_plataforma.py): líneas 11, 235
- [`backend/apps/nucleo/management/commands/verificar_tramites.py`](../backend/apps/nucleo/management/commands/verificar_tramites.py): líneas 12, 793, 1117

## CONTROL: SESIONES Y TOKENS

JWT de corta vida, refresco opaco de un solo uso con detección de reuso, revocación e inactividad.

- [`backend/apps/auditoria/vistas.py`](../backend/apps/auditoria/vistas.py): líneas 33
- [`backend/apps/autenticacion/autenticacion.py`](../backend/apps/autenticacion/autenticacion.py): líneas 7, 53, 67
- [`backend/apps/autenticacion/models.py`](../backend/apps/autenticacion/models.py): líneas 7, 18, 25, 34
- [`backend/apps/autenticacion/politica_sesion.py`](../backend/apps/autenticacion/politica_sesion.py): líneas 13, 20
- [`backend/apps/autenticacion/servicio.py`](../backend/apps/autenticacion/servicio.py): líneas 11, 89, 278, 285, 299, 307, 318, 325, 334, 413, 573
- [`backend/apps/autenticacion/tokens.py`](../backend/apps/autenticacion/tokens.py): líneas 7, 17, 43, 58, 87, 93
- [`backend/apps/autenticacion/vistas.py`](../backend/apps/autenticacion/vistas.py): líneas 10, 33, 36, 56, 204, 236, 355
- [`backend/apps/autorizacion/pdp.py`](../backend/apps/autorizacion/pdp.py): líneas 145
- [`backend/apps/autorizacion/permisos.py`](../backend/apps/autorizacion/permisos.py): líneas 95, 129
- [`backend/apps/identidad/models.py`](../backend/apps/identidad/models.py): líneas 39
- [`backend/apps/identidad/vistas.py`](../backend/apps/identidad/vistas.py): líneas 5
- [`backend/apps/identidad/vistas_indicadores.py`](../backend/apps/identidad/vistas_indicadores.py): líneas 8
- [`backend/apps/notificaciones/vistas.py`](../backend/apps/notificaciones/vistas.py): líneas 34
- [`backend/config/settings.py`](../backend/config/settings.py): líneas 59, 68, 193

## CONTROL: AUTORIZACIÓN (PDP)

Motor ABAC que decide cada acción, deniega por defecto y registra la decisión.

- [`backend/apps/auditoria/models.py`](../backend/apps/auditoria/models.py): líneas 35
- [`backend/apps/auditoria/vistas.py`](../backend/apps/auditoria/vistas.py): líneas 3, 52, 104
- [`backend/apps/autenticacion/vistas.py`](../backend/apps/autenticacion/vistas.py): líneas 12, 343
- [`backend/apps/autenticacion/vistas_derechos.py`](../backend/apps/autenticacion/vistas_derechos.py): líneas 12, 77, 84, 87, 102, 125, 152, 182
- [`backend/apps/autorizacion/modulos.py`](../backend/apps/autorizacion/modulos.py): líneas 6
- [`backend/apps/autorizacion/pdp.py`](../backend/apps/autorizacion/pdp.py): líneas 11, 34, 72, 175, 213, 223, 233, 256, 366, 375, 386, 389
- [`backend/apps/autorizacion/permisos.py`](../backend/apps/autorizacion/permisos.py): líneas 6, 27, 39, 56, 73, 89, 108, 127
- [`backend/apps/catalogo/vistas_institucion.py`](../backend/apps/catalogo/vistas_institucion.py): líneas 98, 108, 117, 141, 182
- [`backend/apps/identidad/models.py`](../backend/apps/identidad/models.py): líneas 19, 60
- [`backend/apps/identidad/sujeto.py`](../backend/apps/identidad/sujeto.py): líneas 3
- [`backend/apps/identidad/vistas.py`](../backend/apps/identidad/vistas.py): líneas 4, 36, 88
- [`backend/apps/identidad/vistas_indicadores.py`](../backend/apps/identidad/vistas_indicadores.py): líneas 10, 31, 65
- [`backend/apps/notificaciones/models.py`](../backend/apps/notificaciones/models.py): líneas 38
- [`backend/apps/notificaciones/vistas.py`](../backend/apps/notificaciones/vistas.py): líneas 5, 52
- [`backend/apps/nucleo/errores.py`](../backend/apps/nucleo/errores.py): líneas 31
- [`backend/apps/nucleo/management/commands/sembrar_demo.py`](../backend/apps/nucleo/management/commands/sembrar_demo.py): líneas 13, 108
- [`backend/apps/nucleo/management/commands/sembrar_evaluacion.py`](../backend/apps/nucleo/management/commands/sembrar_evaluacion.py): líneas 21
- [`backend/apps/nucleo/management/commands/verificar_auditoria.py`](../backend/apps/nucleo/management/commands/verificar_auditoria.py): líneas 14, 152, 166
- [`backend/apps/nucleo/management/commands/verificar_autenticacion.py`](../backend/apps/nucleo/management/commands/verificar_autenticacion.py): líneas 15, 306, 685
- [`backend/apps/nucleo/management/commands/verificar_equipo.py`](../backend/apps/nucleo/management/commands/verificar_equipo.py): líneas 8, 151, 163, 175, 245, 289, 360, 439, 498, 554
- [`backend/apps/nucleo/management/commands/verificar_integracion.py`](../backend/apps/nucleo/management/commands/verificar_integracion.py): líneas 10, 156
- [`backend/apps/nucleo/management/commands/verificar_plataforma.py`](../backend/apps/nucleo/management/commands/verificar_plataforma.py): líneas 7, 116, 249, 280, 352, 497, 527
- [`backend/apps/nucleo/management/commands/verificar_politicas.py`](../backend/apps/nucleo/management/commands/verificar_politicas.py): líneas 11, 169, 180
- [`backend/apps/nucleo/management/commands/verificar_tramites.py`](../backend/apps/nucleo/management/commands/verificar_tramites.py): líneas 10, 115, 285, 381, 532, 602, 643, 677, 715, 793, 993, 1117, 1155
- [`backend/apps/nucleo/views.py`](../backend/apps/nucleo/views.py): líneas 12
- [`backend/apps/plataforma/vistas.py`](../backend/apps/plataforma/vistas.py): líneas 92, 103, 117, 122, 135, 143, 151, 159, 167, 179, 209, 230, 247, 264, 271, 282, 294, 308
- [`backend/apps/tramites/vistas.py`](../backend/apps/tramites/vistas.py): líneas 156, 187, 223, 236, 275, 310, 343, 362, 385, 433, 442, 494
- [`backend/apps/tramites/vistas_mis_documentos.py`](../backend/apps/tramites/vistas_mis_documentos.py): líneas 56
- [`backend/config/settings.py`](../backend/config/settings.py): líneas 124, 195, 210
- [`backend/config/urls.py`](../backend/config/urls.py): líneas 3

## CONTROL: SEGURIDAD POR FILAS (RLS)

PostgreSQL solo devuelve las filas que el usuario puede ver; la aplicación fija el contexto.

- [`backend/apps/catalogo/vistas_institucion.py`](../backend/apps/catalogo/vistas_institucion.py): líneas 189
- [`backend/apps/identidad/equipo.py`](../backend/apps/identidad/equipo.py): líneas 55
- [`backend/apps/identidad/vistas_indicadores.py`](../backend/apps/identidad/vistas_indicadores.py): líneas 9, 60
- [`backend/apps/notificaciones/models.py`](../backend/apps/notificaciones/models.py): líneas 3
- [`backend/apps/notificaciones/serializacion.py`](../backend/apps/notificaciones/serializacion.py): líneas 12
- [`backend/apps/notificaciones/vistas.py`](../backend/apps/notificaciones/vistas.py): líneas 3, 6, 46, 60
- [`backend/apps/nucleo/contexto.py`](../backend/apps/nucleo/contexto.py): líneas 3, 33
- [`backend/apps/nucleo/management/commands/escalar_vencidos.py`](../backend/apps/nucleo/management/commands/escalar_vencidos.py): líneas 10
- [`backend/apps/nucleo/management/commands/sembrar_demo.py`](../backend/apps/nucleo/management/commands/sembrar_demo.py): líneas 13
- [`backend/apps/nucleo/management/commands/verificar_auditoria.py`](../backend/apps/nucleo/management/commands/verificar_auditoria.py): líneas 13, 116
- [`backend/apps/nucleo/management/commands/verificar_autenticacion.py`](../backend/apps/nucleo/management/commands/verificar_autenticacion.py): líneas 15, 555, 579
- [`backend/apps/nucleo/management/commands/verificar_equipo.py`](../backend/apps/nucleo/management/commands/verificar_equipo.py): líneas 11, 151, 211, 305, 439, 486, 544
- [`backend/apps/nucleo/management/commands/verificar_esquema.py`](../backend/apps/nucleo/management/commands/verificar_esquema.py): líneas 3
- [`backend/apps/nucleo/management/commands/verificar_integracion.py`](../backend/apps/nucleo/management/commands/verificar_integracion.py): líneas 7, 56, 95, 102, 109, 138
- [`backend/apps/nucleo/management/commands/verificar_plataforma.py`](../backend/apps/nucleo/management/commands/verificar_plataforma.py): líneas 14, 352, 538
- [`backend/apps/nucleo/management/commands/verificar_politicas.py`](../backend/apps/nucleo/management/commands/verificar_politicas.py): líneas 9, 149
- [`backend/apps/nucleo/management/commands/verificar_tramites.py`](../backend/apps/nucleo/management/commands/verificar_tramites.py): líneas 9, 232, 321, 416, 532, 561, 677, 755, 1035, 1229
- [`backend/apps/plataforma/servicio.py`](../backend/apps/plataforma/servicio.py): líneas 355
- [`backend/apps/plataforma/vistas.py`](../backend/apps/plataforma/vistas.py): líneas 191, 215
- [`backend/apps/tramites/models.py`](../backend/apps/tramites/models.py): líneas 28
- [`backend/apps/tramites/vistas.py`](../backend/apps/tramites/vistas.py): líneas 108, 119, 158, 293, 327
- [`backend/apps/tramites/vistas_mis_documentos.py`](../backend/apps/tramites/vistas_mis_documentos.py): líneas 50
- [`backend/config/settings.py`](../backend/config/settings.py): líneas 96, 109, 136, 143

## CONTROL: AUDITORÍA INALTERABLE

Bitácoras de solo inserción: eventos de seguridad, de trámites y decisiones del PDP.

- [`backend/apps/auditoria/models.py`](../backend/apps/auditoria/models.py): líneas 3, 16, 34
- [`backend/apps/auditoria/vistas.py`](../backend/apps/auditoria/vistas.py): líneas 4, 5, 26, 60
- [`backend/apps/autenticacion/models.py`](../backend/apps/autenticacion/models.py): líneas 8, 44
- [`backend/apps/autenticacion/servicio.py`](../backend/apps/autenticacion/servicio.py): líneas 14, 56, 103, 133, 211, 461, 481, 529, 580
- [`backend/apps/autenticacion/servicio_derechos.py`](../backend/apps/autenticacion/servicio_derechos.py): líneas 14, 91, 130
- [`backend/apps/autenticacion/vistas_derechos.py`](../backend/apps/autenticacion/vistas_derechos.py): líneas 15, 157
- [`backend/apps/autorizacion/pdp.py`](../backend/apps/autorizacion/pdp.py): líneas 360
- [`backend/apps/autorizacion/permisos.py`](../backend/apps/autorizacion/permisos.py): líneas 8, 54, 83
- [`backend/apps/catalogo/models.py`](../backend/apps/catalogo/models.py): líneas 69, 74
- [`backend/apps/catalogo/vistas_institucion.py`](../backend/apps/catalogo/vistas_institucion.py): líneas 57, 128
- [`backend/apps/identidad/equipo.py`](../backend/apps/identidad/equipo.py): líneas 4, 96, 119, 144
- [`backend/apps/identidad/models.py`](../backend/apps/identidad/models.py): líneas 72
- [`backend/apps/identidad/vistas_indicadores.py`](../backend/apps/identidad/vistas_indicadores.py): líneas 12, 75
- [`backend/apps/notificaciones/vistas.py`](../backend/apps/notificaciones/vistas.py): líneas 7
- [`backend/apps/nucleo/management/commands/escalar_vencidos.py`](../backend/apps/nucleo/management/commands/escalar_vencidos.py): líneas 9
- [`backend/apps/nucleo/management/commands/rotar_cuentas_demo.py`](../backend/apps/nucleo/management/commands/rotar_cuentas_demo.py): líneas 16, 113
- [`backend/apps/nucleo/management/commands/sembrar_demo.py`](../backend/apps/nucleo/management/commands/sembrar_demo.py): líneas 15
- [`backend/apps/nucleo/management/commands/sembrar_evaluacion.py`](../backend/apps/nucleo/management/commands/sembrar_evaluacion.py): líneas 23, 172, 189
- [`backend/apps/nucleo/management/commands/verificar_auditoria.py`](../backend/apps/nucleo/management/commands/verificar_auditoria.py): líneas 12, 116, 132, 177
- [`backend/apps/nucleo/management/commands/verificar_autenticacion.py`](../backend/apps/nucleo/management/commands/verificar_autenticacion.py): líneas 13, 368, 685
- [`backend/apps/nucleo/management/commands/verificar_equipo.py`](../backend/apps/nucleo/management/commands/verificar_equipo.py): líneas 13, 196, 245, 275, 414
- [`backend/apps/nucleo/management/commands/verificar_integracion.py`](../backend/apps/nucleo/management/commands/verificar_integracion.py): líneas 8, 122, 143
- [`backend/apps/nucleo/management/commands/verificar_plataforma.py`](../backend/apps/nucleo/management/commands/verificar_plataforma.py): líneas 13, 181, 322, 443, 568
- [`backend/apps/nucleo/management/commands/verificar_politicas.py`](../backend/apps/nucleo/management/commands/verificar_politicas.py): líneas 10, 160
- [`backend/apps/nucleo/management/commands/verificar_tramites.py`](../backend/apps/nucleo/management/commands/verificar_tramites.py): líneas 15, 270, 355, 505, 634, 1175, 1211
- [`backend/apps/nucleo/modelos.py`](../backend/apps/nucleo/modelos.py): líneas 7, 32, 39
- [`backend/apps/plataforma/models.py`](../backend/apps/plataforma/models.py): líneas 58, 62
- [`backend/apps/plataforma/servicio.py`](../backend/apps/plataforma/servicio.py): líneas 130, 189, 228, 260, 298, 316, 398, 432
- [`backend/apps/tramites/models.py`](../backend/apps/tramites/models.py): líneas 35
- [`backend/apps/tramites/vistas.py`](../backend/apps/tramites/vistas.py): líneas 87, 211, 257, 292, 328, 375, 480, 510
- [`backend/config/settings.py`](../backend/config/settings.py): líneas 123, 129

## CONTROL: SEPARACIÓN DE FUNCIONES

Nadie reúne permisos incompatibles (coordinación, roles de plataforma, códigos y segundo factor).

- [`backend/apps/auditoria/vistas.py`](../backend/apps/auditoria/vistas.py): líneas 7
- [`backend/apps/autorizacion/modulos.py`](../backend/apps/autorizacion/modulos.py): líneas 35
- [`backend/apps/autorizacion/pdp.py`](../backend/apps/autorizacion/pdp.py): líneas 16, 85, 182, 190, 205, 285, 340, 348
- [`backend/apps/catalogo/vistas_institucion.py`](../backend/apps/catalogo/vistas_institucion.py): líneas 90
- [`backend/apps/identidad/equipo.py`](../backend/apps/identidad/equipo.py): líneas 3, 28, 71, 84, 104, 112, 127, 134
- [`backend/apps/identidad/models.py`](../backend/apps/identidad/models.py): líneas 6, 37, 71
- [`backend/apps/identidad/vistas.py`](../backend/apps/identidad/vistas.py): líneas 3
- [`backend/apps/plataforma/servicio.py`](../backend/apps/plataforma/servicio.py): líneas 36, 110, 119, 124, 173, 211, 285, 311
- [`backend/apps/plataforma/vistas.py`](../backend/apps/plataforma/vistas.py): líneas 40, 105
- [`backend/apps/tramites/vistas.py`](../backend/apps/tramites/vistas.py): líneas 238, 369

## CONTROL: CONTROL DUAL

Las altas sensibles las propone una persona y las aprueba otra.

- [`backend/apps/plataforma/servicio.py`](../backend/apps/plataforma/servicio.py): líneas 226, 252, 258
- [`backend/apps/plataforma/vistas.py`](../backend/apps/plataforma/vistas.py): líneas 33, 269, 281

## CONTROL: CIFRADO

Documentos con AES-256-GCM y secretos TOTP cifrados en la base.

- [`backend/apps/autenticacion/mfa.py`](../backend/apps/autenticacion/mfa.py): líneas 6, 36
- [`backend/apps/autenticacion/perfil.py`](../backend/apps/autenticacion/perfil.py): líneas 8, 172, 180, 214
- [`backend/apps/autenticacion/servicio.py`](../backend/apps/autenticacion/servicio.py): líneas 16, 198, 255, 353, 384
- [`backend/apps/autenticacion/servicio_derechos.py`](../backend/apps/autenticacion/servicio_derechos.py): líneas 13, 48
- [`backend/apps/nucleo/management/commands/verificar_autenticacion.py`](../backend/apps/nucleo/management/commands/verificar_autenticacion.py): líneas 12, 109
- [`backend/apps/nucleo/management/commands/verificar_integracion.py`](../backend/apps/nucleo/management/commands/verificar_integracion.py): líneas 9, 69
- [`backend/apps/nucleo/management/commands/verificar_plataforma.py`](../backend/apps/nucleo/management/commands/verificar_plataforma.py): líneas 15, 343
- [`backend/apps/nucleo/management/commands/verificar_tramites.py`](../backend/apps/nucleo/management/commands/verificar_tramites.py): líneas 14, 1069
- [`backend/apps/tramites/almacen.py`](../backend/apps/tramites/almacen.py): líneas 28
- [`backend/apps/tramites/documentos.py`](../backend/apps/tramites/documentos.py): líneas 106, 114, 124
- [`backend/apps/tramites/models.py`](../backend/apps/tramites/models.py): líneas 60
- [`backend/apps/tramites/vistas.py`](../backend/apps/tramites/vistas.py): líneas 444, 469, 505

## CONTROL: VALIDACIÓN DE ARCHIVOS

Tipo verificado por el contenido, tamaño, nombre saneado y cantidad por trámite.

- [`backend/apps/tramites/documentos.py`](../backend/apps/tramites/documentos.py): líneas 22, 28, 49, 76, 134
- [`backend/apps/tramites/vistas.py`](../backend/apps/tramites/vistas.py): líneas 422, 450, 454, 459, 464, 476, 516

## CONTROL: VALIDACIÓN DE ENTRADAS

Formularios, filtros e identificadores validados antes de tocar la base.

- [`backend/apps/auditoria/serializacion.py`](../backend/apps/auditoria/serializacion.py): líneas 3, 9, 24
- [`backend/apps/auditoria/vistas.py`](../backend/apps/auditoria/vistas.py): líneas 54
- [`backend/apps/autenticacion/autenticacion.py`](../backend/apps/autenticacion/autenticacion.py): líneas 47
- [`backend/apps/autenticacion/canales.py`](../backend/apps/autenticacion/canales.py): líneas 36, 45
- [`backend/apps/autenticacion/contrasenas.py`](../backend/apps/autenticacion/contrasenas.py): líneas 51
- [`backend/apps/autenticacion/derechos.py`](../backend/apps/autenticacion/derechos.py): líneas 16, 25, 30, 53, 67
- [`backend/apps/autenticacion/mfa.py`](../backend/apps/autenticacion/mfa.py): líneas 60
- [`backend/apps/autenticacion/perfil.py`](../backend/apps/autenticacion/perfil.py): líneas 7, 21, 31, 44, 60, 97, 122
- [`backend/apps/autenticacion/restablecimiento.py`](../backend/apps/autenticacion/restablecimiento.py): líneas 28
- [`backend/apps/autenticacion/servicio.py`](../backend/apps/autenticacion/servicio.py): líneas 34, 160, 168, 295, 472, 502
- [`backend/apps/autenticacion/servicio_derechos.py`](../backend/apps/autenticacion/servicio_derechos.py): líneas 31
- [`backend/apps/autenticacion/vistas.py`](../backend/apps/autenticacion/vistas.py): líneas 13, 51, 130, 175, 346
- [`backend/apps/autenticacion/vistas_derechos.py`](../backend/apps/autenticacion/vistas_derechos.py): líneas 128, 184
- [`backend/apps/catalogo/gestion.py`](../backend/apps/catalogo/gestion.py): líneas 17, 63, 68, 160, 216, 254
- [`backend/apps/catalogo/vistas.py`](../backend/apps/catalogo/vistas.py): líneas 37
- [`backend/apps/catalogo/vistas_institucion.py`](../backend/apps/catalogo/vistas_institucion.py): líneas 75, 119, 143, 151, 184
- [`backend/apps/identidad/equipo.py`](../backend/apps/identidad/equipo.py): líneas 26, 70
- [`backend/apps/identidad/vistas.py`](../backend/apps/identidad/vistas.py): líneas 93
- [`backend/apps/notificaciones/vistas.py`](../backend/apps/notificaciones/vistas.py): líneas 82, 102
- [`backend/apps/nucleo/contexto.py`](../backend/apps/nucleo/contexto.py): líneas 16, 29
- [`backend/apps/nucleo/management/commands/rotar_cuentas_demo.py`](../backend/apps/nucleo/management/commands/rotar_cuentas_demo.py): líneas 73
- [`backend/apps/nucleo/management/commands/sembrar_evaluacion.py`](../backend/apps/nucleo/management/commands/sembrar_evaluacion.py): líneas 22, 108, 126
- [`backend/apps/nucleo/management/commands/verificar_auditoria.py`](../backend/apps/nucleo/management/commands/verificar_auditoria.py): líneas 15, 208
- [`backend/apps/nucleo/management/commands/verificar_autenticacion.py`](../backend/apps/nucleo/management/commands/verificar_autenticacion.py): líneas 14, 108, 557, 598, 659
- [`backend/apps/nucleo/management/commands/verificar_equipo.py`](../backend/apps/nucleo/management/commands/verificar_equipo.py): líneas 12, 176, 326
- [`backend/apps/nucleo/management/commands/verificar_tramites.py`](../backend/apps/nucleo/management/commands/verificar_tramites.py): líneas 13, 115, 162, 210, 342, 366, 511, 715, 1069
- [`backend/apps/plataforma/servicio.py`](../backend/apps/plataforma/servicio.py): líneas 33, 50, 153, 178, 199, 289, 367, 427
- [`backend/apps/plataforma/vistas.py`](../backend/apps/plataforma/vistas.py): líneas 94, 181, 185, 211, 232, 284
- [`backend/apps/tramites/almacen.py`](../backend/apps/tramites/almacen.py): líneas 17
- [`backend/apps/tramites/formulario.py`](../backend/apps/tramites/formulario.py): líneas 19, 24, 90, 116, 161, 178, 217, 242
- [`backend/apps/tramites/serializacion.py`](../backend/apps/tramites/serializacion.py): líneas 22, 39
- [`backend/apps/tramites/urls.py`](../backend/apps/tramites/urls.py): líneas 11
- [`backend/apps/tramites/vistas.py`](../backend/apps/tramites/vistas.py): líneas 47, 75, 84, 116, 160, 165, 180, 232, 241, 279, 284, 315, 358, 496
- [`backend/apps/tramites/vistas_mis_documentos.py`](../backend/apps/tramites/vistas_mis_documentos.py): líneas 29, 58, 67
- [`backend/config/settings.py`](../backend/config/settings.py): líneas 160, 198, 217

## CONTROL: LÍMITES DE TASA

Límites por IP y por persona contra la fuerza bruta y el abuso.

- [`backend/apps/auditoria/vistas.py`](../backend/apps/auditoria/vistas.py): líneas 34
- [`backend/apps/autenticacion/servicio_derechos.py`](../backend/apps/autenticacion/servicio_derechos.py): líneas 125
- [`backend/apps/autenticacion/vistas.py`](../backend/apps/autenticacion/vistas.py): líneas 8, 91, 117, 125, 153, 200, 221, 326
- [`backend/apps/autenticacion/vistas_derechos.py`](../backend/apps/autenticacion/vistas_derechos.py): líneas 14, 53, 61, 71, 96, 148
- [`backend/apps/catalogo/vistas.py`](../backend/apps/catalogo/vistas.py): líneas 20
- [`backend/apps/catalogo/vistas_institucion.py`](../backend/apps/catalogo/vistas_institucion.py): líneas 85
- [`backend/apps/identidad/vistas.py`](../backend/apps/identidad/vistas.py): líneas 5
- [`backend/apps/notificaciones/vistas.py`](../backend/apps/notificaciones/vistas.py): líneas 34
- [`backend/apps/plataforma/vistas.py`](../backend/apps/plataforma/vistas.py): líneas 74
- [`backend/apps/tramites/vistas.py`](../backend/apps/tramites/vistas.py): líneas 99, 134, 141
- [`backend/apps/tramites/vistas_mis_documentos.py`](../backend/apps/tramites/vistas_mis_documentos.py): líneas 45
- [`backend/config/settings.py`](../backend/config/settings.py): líneas 173, 201

## CONTROL: PRIVACIDAD

Minimización de datos y derechos de la Ley 81 (acceso, rectificación, exportación).

- [`backend/apps/autenticacion/derechos.py`](../backend/apps/autenticacion/derechos.py): líneas 15, 21, 35, 41, 87, 92, 130
- [`backend/apps/autenticacion/models.py`](../backend/apps/autenticacion/models.py): líneas 52
- [`backend/apps/autenticacion/perfil.py`](../backend/apps/autenticacion/perfil.py): líneas 9, 97, 197
- [`backend/apps/autenticacion/servicio.py`](../backend/apps/autenticacion/servicio.py): líneas 16, 62, 171, 200, 208, 489
- [`backend/apps/autenticacion/servicio_derechos.py`](../backend/apps/autenticacion/servicio_derechos.py): líneas 11, 45, 50, 58, 66, 75, 119, 144, 160
- [`backend/apps/autenticacion/vistas.py`](../backend/apps/autenticacion/vistas.py): líneas 133, 145, 274
- [`backend/apps/autenticacion/vistas_derechos.py`](../backend/apps/autenticacion/vistas_derechos.py): líneas 13, 35, 47, 108, 136, 160
- [`backend/apps/catalogo/gestion.py`](../backend/apps/catalogo/gestion.py): líneas 313
- [`backend/apps/catalogo/vistas_institucion.py`](../backend/apps/catalogo/vistas_institucion.py): líneas 65
- [`backend/apps/plataforma/servicio.py`](../backend/apps/plataforma/servicio.py): líneas 92, 141, 326, 463
- [`backend/apps/plataforma/vistas.py`](../backend/apps/plataforma/vistas.py): líneas 37, 96, 108, 127, 199, 201, 239
- [`backend/apps/tramites/serializacion.py`](../backend/apps/tramites/serializacion.py): líneas 101, 107, 150, 165
- [`backend/apps/tramites/vistas.py`](../backend/apps/tramites/vistas.py): líneas 174, 347, 389, 403, 437, 521
- [`backend/apps/tramites/vistas_mis_documentos.py`](../backend/apps/tramites/vistas_mis_documentos.py): líneas 83

## CONTROL: SECRETOS

Claves leídas desde secretos montados; credenciales que nunca se escriben en el repositorio.

- [`backend/apps/autenticacion/servicio.py`](../backend/apps/autenticacion/servicio.py): líneas 177
- [`backend/apps/nucleo/credenciales_demo.py`](../backend/apps/nucleo/credenciales_demo.py): líneas 7
- [`backend/apps/nucleo/management/commands/rotar_cuentas_demo.py`](../backend/apps/nucleo/management/commands/rotar_cuentas_demo.py): líneas 13, 64
- [`backend/apps/nucleo/management/commands/sembrar_demo.py`](../backend/apps/nucleo/management/commands/sembrar_demo.py): líneas 11, 93
- [`backend/apps/nucleo/management/commands/sembrar_evaluacion.py`](../backend/apps/nucleo/management/commands/sembrar_evaluacion.py): líneas 19, 165
- [`backend/apps/nucleo/management/commands/verificar_auditoria.py`](../backend/apps/nucleo/management/commands/verificar_auditoria.py): líneas 16, 217
- [`backend/apps/nucleo/management/commands/verificar_autenticacion.py`](../backend/apps/nucleo/management/commands/verificar_autenticacion.py): líneas 369
- [`backend/apps/nucleo/management/commands/verificar_plataforma.py`](../backend/apps/nucleo/management/commands/verificar_plataforma.py): líneas 12, 117, 321
- [`backend/apps/nucleo/management/commands/verificar_politicas.py`](../backend/apps/nucleo/management/commands/verificar_politicas.py): líneas 12, 169
- [`backend/apps/plataforma/models.py`](../backend/apps/plataforma/models.py): líneas 15
- [`backend/apps/plataforma/secretos.py`](../backend/apps/plataforma/secretos.py): líneas 9, 21
- [`backend/apps/plataforma/servicio.py`](../backend/apps/plataforma/servicio.py): líneas 409, 423, 430
- [`backend/apps/plataforma/vistas.py`](../backend/apps/plataforma/vistas.py): líneas 299
- [`backend/config/settings.py`](../backend/config/settings.py): líneas 27, 45, 52, 56, 103, 129, 150
- [`backend/config/settings_detector.py`](../backend/config/settings_detector.py): líneas 7, 14
- [`backend/config/settings_escalador.py`](../backend/config/settings_escalador.py): líneas 7, 14
- [`backend/config/settings_test.py`](../backend/config/settings_test.py): líneas 3

## CONTROL: CABECERAS Y TLS

HSTS, hosts permitidos, redirección a HTTPS y Cache-Control: no-store.

- [`backend/apps/nucleo/management/commands/verificar_tramites.py`](../backend/apps/nucleo/management/commands/verificar_tramites.py): líneas 756
- [`backend/apps/nucleo/middleware.py`](../backend/apps/nucleo/middleware.py): líneas 7, 20
- [`backend/config/settings.py`](../backend/config/settings.py): líneas 43, 47, 112, 228, 237

## CONTROL: MANEJO DE ERRORES

Mensajes de error genéricos, sin detalles internos.

- [`backend/apps/nucleo/errores.py`](../backend/apps/nucleo/errores.py): líneas 7, 34
- [`backend/apps/nucleo/management/commands/detectar_anomalias.py`](../backend/apps/nucleo/management/commands/detectar_anomalias.py): líneas 26
- [`backend/apps/nucleo/management/commands/escalar_vencidos.py`](../backend/apps/nucleo/management/commands/escalar_vencidos.py): líneas 27

## CONTROL: DETECCIÓN Y RESPUESTA

Detector de anomalías con alertas y escalamiento de trámites vencidos.

- [`backend/apps/nucleo/management/commands/detectar_anomalias.py`](../backend/apps/nucleo/management/commands/detectar_anomalias.py): líneas 7, 21
- [`backend/apps/nucleo/management/commands/escalar_vencidos.py`](../backend/apps/nucleo/management/commands/escalar_vencidos.py): líneas 8
- [`backend/apps/nucleo/management/commands/verificar_plataforma.py`](../backend/apps/nucleo/management/commands/verificar_plataforma.py): líneas 16, 295, 478
