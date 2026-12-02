# Abrir SIGET a internet

**Estado: hecho el 2 de diciembre de 2026.** La plataforma está abierta para la evaluación en **https://siget-app-backend.tail2b0d88.ts.net** con Tailscale Funnel. Lo aplicado, las pruebas y la operación están en el [runbook, sección 50](./runbook.md). Este documento conserva el análisis y las alternativas. El acceso por la red de VMware (`192.168.159.137`) y por la tailnet (`100.104.206.118`) sigue funcionando; ver [`como-abrir-la-plataforma.md`](./como-abrir-la-plataforma.md).

**Objetivo (cumplido):** que cualquier computador con internet pueda abrir un enlace `https://…` y usar SIGET, sin instalar la CA del proyecto ni estar en la tailnet.

## 1. Opciones

| Opción | Cómo funciona | A favor | En contra |
|---|---|---|---|
| **Tailscale Funnel (recomendada)** | Publica un servicio de VM1 en `https://app-backend.<tailnet>.ts.net`. Ya usamos Tailscale | Certificado válido (nadie instala la CA). **El TLS lo termina la propia VM**: los relays de Tailscale no descifran el tráfico. Se apaga al instante. Sin tocar el router ni exponer la IP doméstica | Solo los puertos públicos 443, 8443 y 10000 y solo dominios `*.ts.net`. Límites de ancho de banda no configurables. Requiere habilitar HTTPS y Funnel en la consola de Tailscale. Una cabecera de IP real por confirmar (ver 2.1) |
| **Cloudflare Tunnel** | `cloudflared` abre un túnel saliente hacia Cloudflare | Protección contra DDoS y WAF; permite una puerta de acceso previa (Cloudflare Access) | Un enlace estable requiere un dominio (~US$10 al año); el «quick tunnel» sin dominio cambia de URL en cada reinicio y no admite Access. **El TLS se descifra en Cloudflare** (un tercero ve el tráfico) |
| Reenvío de puertos + DDNS + Let's Encrypt | Se abre un puerto del router hacia el PC | Sin intermediarios | Expone la IP doméstica, probable choque con CGNAT, y las VMs están detrás del NAT de VMware. **No recomendada** |

Requisitos de Funnel según la documentación de Tailscale: cliente 1.38.3 o superior, MagicDNS y HTTPS habilitados, y el atributo `funnel` en la política de la tailnet (la consola ofrece «Add Funnel to policy»; también se aprueba al ejecutar `tailscale funnel`). Un mismo puerto no puede servirse a la vez en modo privado (`serve`) y público (`funnel`).

## 2. Lo que hay que resolver antes de abrirla

Abrir SIGET a internet cambia el modelo de amenazas. Estos puntos son específicos de nuestro sistema:

1. **La IP real del cliente.** Los límites de tasa de nginx y el bloqueo por intentos de la autenticación se calculan por IP, y nginx hoy usa la dirección del par (`$remote_addr`). Detrás de un proxy, todos los visitantes llegarían con la misma IP: **un solo atacante podría provocar errores 429 a todos**. Hay que configurar nginx para leer la IP real (`set_real_ip_from` + `real_ip_header`) y confiar solo en el proxy conocido. Confirmar qué cabecera reenvía Funnel (la documentación consultada no lo dice) o la de Cloudflare (`CF-Connecting-IP`).
2. **Las cuentas de demostración.** Sus contraseñas (3 palabras y 4 dígitos) sirven para un laboratorio, no para internet. El segundo factor impide el robo de cuenta, pero **el bloqueo tras 3 intentos permitiría a cualquiera bloquear a propósito a `fabio.mop` o a `aldo.auditor`**. Rotarlas por contraseñas largas o suspenderlas y crear cuentas nuevas para el público.
3. **El registro abierto.** Cualquiera podría crear cuentas, y la auditoría es inalterable: esos registros quedarían para siempre. Cerrar el registro o exigir un código de invitación (configuración, no código fijo).
4. **Ajustes menores:** agregar el nuevo nombre a `SIGET_ALLOWED_HOSTS`; un aviso visible de «demostración académica»; no pedir ni aceptar datos reales (cédula, etc.).
5. **Disponibilidad:** todo corre en un PC con VMware; el enlace vive solo mientras el PC y las VMs estén encendidos.
6. **Parches:** ambas VMs tienen actualizaciones pendientes; con exposición pública conviene aplicarlas antes (con respaldo previo, ver runbook 32.2).
7. **Vigilancia:** la consola de auditoría ya muestra los inicios de sesión fallidos; durante la ventana pública conviene revisarla. Una alerta automática ante ráfagas sigue pendiente (ZT-8).
8. **Ventana acotada:** abierta solo durante la presentación y apagada después.

## 3. Plan y pasos hechos (Funnel)

| # | Paso | Quién | Estado |
|---|---|---|---|
| 1 | Decidir las preguntas de la sección 4 | Jeison | Hecho (sección 4) |
| 2 | Respaldo de la base (runbook 32.2) y, si se decide, actualizar y reiniciar las VMs | Operador de las VMs | Hecho el 30-nov (respaldo verificado antes de la 021) |
| 3 | nginx: leer la IP real del cliente desde el proxy; límites de tasa por esa IP. `set_real_ip_from 192.168.159.137/32` y `X-Forwarded-For` (runbook 50.3) | Backend / infraestructura | **Hecho** (activo en producción y en `nginx.conf`) |
| 4 | Variable `SIGET_REGISTRO` (cerrado / con invitación / abierto) y pruebas del registro. **Hecho** (PT-2, migración 014) | Backend | **Hecho** |
| 5 | Nuevo nombre en `SIGET_ALLOWED_HOSTS` (y en el `map` de nombres permitidos de `nginx.conf`) y aviso de «demostración académica» en la interfaz. **El aviso está hecho** (`SIGET_AVISO_DEMOSTRACION=true`) | Backend y frontend | **Hecho** |
| 6 | Rotar o suspender las cuentas de demostración y crear las del público | Operador de las VMs | **Hecho** (rotadas, runbook 49.6) |
| 7 | Habilitar MagicDNS, HTTPS y Funnel en la consola de Tailscale (requiere sesión de la persona dueña de la tailnet) | Jeison | **Hecho** |
| 8 | En VM1, publicar con Funnel hacia nginx (`https+insecure://127.0.0.1:8443`, por el certificado de la CA interna) y **confirmar la sintaxis con la documentación vigente** | Operador de las VMs | **Hecho** (`sudo tailscale funnel --bg https+insecure://127.0.0.1:8443`) |
| 9 | Probar desde un celular con datos móviles: abre, TLS válido, login con segundo factor, límites de tasa por IP real, bloqueo de una cuenta que no afecte a otras | Equipo | Hecho desde internet con curl (certificado, cabeceras, IP real, 401) y login con TOTP; falta repetirlo desde un celular con datos móviles |
| 10 | Documentar en el runbook y apagar al terminar (`tailscale funnel` en modo apagado) | Operador de las VMs | Documentado en el runbook 50; falta apagarlo al terminar la evaluación (`sudo tailscale funnel --https=443 off`) |

**Criterios de «listo»:** desde internet se abre sin advertencias; un intento de fuerza bruta desde una IP no bloquea a las demás; con el registro cerrado no se crean cuentas; el ensayo (`demo/ensayo.py`) sigue en el número vigente (137 de 137 al 2-dic-2026); y se puede apagar en un solo comando.

## 4. Decisiones tomadas

1. **Tailscale Funnel** (no Cloudflare Tunnel). Jeison aprobó Funnel y HTTPS en la consola de la tailnet `tail2b0d88.ts.net`.
2. **Abierta para la evaluación** (no permanente): se apaga al terminar.
3. **Registro con invitación** (`SIGET_REGISTRO=invitacion`). Se emitió una invitación para el profesor, con vencimiento a 7 días; el código está solo en `demo-local/`.
4. **Credenciales rotadas, no suspendidas:** las 15 cuentas de demostración tienen contraseña y TOTP nuevos (runbook 49.6).

Quedó resuelto el punto 2.1: nginx confía solo en `192.168.159.137/32` (la propia VM, desde donde llega tailscaled) y toma la última entrada de `X-Forwarded-For`, la que agrega tailscaled (runbook 50.3). Y se confirmó la vigilancia que se esperaba: a los segundos de publicarse llegaron escáneres de internet.

## 5. Fuentes

- Tailscale, [Tailscale Funnel](https://tailscale.com/kb/1223/funnel): requisitos, puertos públicos (443, 8443, 10000), terminación del TLS en el dispositivo y límites.
- Cloudflare, documentación de [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/): túneles con nombre (requieren una zona en Cloudflare) y túneles rápidos (sin cuenta, URL efímera).
