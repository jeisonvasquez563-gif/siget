# Capturas de las VMs (13 de diciembre de 2026)

Estado y configuración de las dos máquinas virtuales de producción, tomados desde la terminal para el informe final.
VM1 (`app-backend`, 192.168.159.137) ejecuta nginx y el backend en un pod de Podman sin privilegios. VM2 (`db-server`, 192.168.100.20) ejecuta PostgreSQL 16 en un contenedor.

Cada captura tiene su `.txt` con la salida completa. Las imágenes largas están partidas en `_01`, `_02`, etc.

**Secretos:** antes de capturar, la salida pasó por un filtro que tapa contraseñas, claves, tokens y hashes, y después se revisó a mano.
Se ven los nombres de los secretos de Podman (`Secret=`) y la ruta donde se montan (`/run/secrets/...`), nunca su valor.

| Captura | VM | Qué muestra |
|---|---|---|
| [`vm1_01_sistema.png`](./vm1_01_sistema.png) | VM1 | Rocky 9.9, kernel, CPU, memoria, discos y SELinux |
| [`vm1_02_red.png`](./vm1_02_red.png) | VM1 | Interfaces, rutas, puertos en escucha, firewalld, Tailscale y Funnel |
| [`vm1_03_ssh_usuarios.png`](./vm1_03_ssh_usuarios.png) | VM1 | SSH endurecido, cuentas con shell, sudo y parches pendientes |
| [`vm1_04_contenedores.png`](./vm1_04_contenedores.png) | VM1 | Podman rootless: pod, contenedores, imágenes, volúmenes y nombres de los secretos |
| [`vm1_05_quadlet_01.png`](./vm1_05_quadlet_01.png), [`vm1_05_quadlet_02.png`](./vm1_05_quadlet_02.png) | VM1 | Unidades Quadlet del pod, del backend, de nginx y del volumen de documentos |
| [`vm1_06_servicios.png`](./vm1_06_servicios.png) | VM1 | Servicios y temporizadores, configuración del backend sin secretos y plan B apagado |
| [`vm1_07_nginx_01.png`](./vm1_07_nginx_01.png), [`vm1_07_nginx_02.png`](./vm1_07_nginx_02.png), [`vm1_07_nginx_03.png`](./vm1_07_nginx_03.png) | VM1 | nginx.conf de producción completo |
| [`vm1_08_tls_interfaz.png`](./vm1_08_tls_interfaz.png) | VM1 | Certificado TLS, protocolo negociado, cabeceras de seguridad e interfaz servida |
| [`vm2_01_sistema.png`](./vm2_01_sistema.png) | VM2 | Rocky 9.9, kernel, CPU, memoria, discos y SELinux |
| [`vm2_02_red.png`](./vm2_02_red.png) | VM2 | Interfaces, rutas, puertos en escucha y firewalld |
| [`vm2_03_ssh_usuarios.png`](./vm2_03_ssh_usuarios.png) | VM2 | SSH endurecido, cuentas con shell, sudo y parches pendientes |
| [`vm2_04_postgres.png`](./vm2_04_postgres.png) | VM2 | Contenedor de PostgreSQL 16, unidad Quadlet y parámetros de seguridad |
| [`vm2_05_pg_hba.png`](./vm2_05_pg_hba.png) | VM2 | pg_hba.conf: acceso por rol, solo hostssl desde VM1 y scram-sha-256 |
| [`vm2_06_base.png`](./vm2_06_base.png) | VM2 | Tablas con RLS y roles de la base (ninguno de la aplicación es superusuario ni salta la RLS) |
| [`vm2_07_politicas_01.png`](./vm2_07_politicas_01.png), [`vm2_07_politicas_02.png`](./vm2_07_politicas_02.png) | VM2 | Políticas de seguridad por filas y disparadores de integridad |
| [`vm2_08_permisos.png`](./vm2_08_permisos.png) | VM2 | Privilegios de tabla por rol (mínimo privilegio) |
| [`vm2_09_respaldos.png`](./vm2_09_respaldos.png) | VM2 | Respaldo diario con prueba de restauración: unidades, últimas corridas y carpeta |
