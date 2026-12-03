# Runbook — SIGET (Sistema de Gestión y Trazabilidad)

**Aprovisionamiento de infraestructura y checkpoint de Base de Datos + Apache (login y gestión de usuarios)**
Ciberseguridad 5, UTP — Elaborado por: Jeison Vásquez — Grupo Ciber5

## 0. Alcance de este documento

Este runbook documenta, paso a paso y en el orden real en que se ejecutaron, todas las acciones realizadas sobre las dos máquinas virtuales del proyecto SIGET (VM1 = `app-backend` y VM2 = `db-server`) desde su creación en VMware Workstation Pro hasta dejar funcionando un checkpoint de PostgreSQL + Apache/pgAdmin solicitado como avance de entrega. No cubre la arquitectura final del proyecto (Podman rootless, Django, nginx), que corresponde a una fase posterior aún no ejecutada.

> **Nota:** los comandos marcados con el símbolo de consola (`$`) se ejecutaron por SSH desde la máquina Windows del desarrollador hacia las VMs, salvo que se indique explícitamente "consola de VMware" o "terminal del host Windows".

## 1. Infraestructura base: creación de las VMs

Se crearon dos máquinas virtuales en VMware Workstation Pro, ambas con Rocky Linux 9:

| VM  | Rol         | SO                          |
|-----|-------------|------------------------------|
| VM1 | app-backend | Rocky Linux 9.7 (Blue Onyx) |
| VM2 | db-server   | Rocky Linux 9.7 (Blue Onyx) |

> **Nota:** durante la instalación (Anaconda) de ambas VMs se detectó un problema crítico: si al crear el usuario administrador (`jeison_vasquez`) no se marca la casilla "Make this user administrator", el usuario no queda en el grupo `wheel` y `sudo` falla con el error `user is not in the sudoers file. This incident will be reported`. Como no se contaba con la contraseña de root para revertirlo, se optó por reinstalar ambas VMs marcando correctamente esa casilla. Ver sección 7 para el detalle de este incidente.

## 2. Acceso remoto por SSH con clave pública

### 2.1 Generación de claves dedicadas

Se generó un par de claves ED25519 independiente por cada VM (aislamiento: si se compromete una VM, la otra no se ve afectada), en la máquina Windows del desarrollador:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/ciber5_vm1 -N "" -C "equipo-siget-vm1"
ssh-keygen -t ed25519 -f ~/.ssh/ciber5_vm2 -N "" -C "equipo-siget-vm2"
```

### 2.2 Copia de la clave pública a cada VM

El portapapeles de VMware Tools no funciona en consolas de texto sin entorno gráfico, así que copiar y pegar el comando directamente en la consola de VMware no fue posible. La solución fue usar `ssh-copy-id` desde la propia terminal del desarrollador (Git Bash en Windows), que solicita la contraseña una única vez:

```bash
ssh-copy-id -i ~/.ssh/ciber5_vm1.pub jeison_vasquez@<IP_NAT_VM1>
ssh-copy-id -i ~/.ssh/ciber5_vm2.pub jeison_vasquez@<IP_NAT_VM2>
```

> **Nota:** regla de seguridad seguida durante todo el proceso: ninguna contraseña personal del usuario se tipeó ni se manejó dentro de los scripts de configuración automatizados. Todo comando que requería una contraseña interactiva se ejecutó por el propio desarrollador en su terminal.

### 2.3 Verificación de conexión

```bash
ssh -i ~/.ssh/ciber5_vm1 jeison_vasquez@<IP_NAT_VM1> "whoami && hostname"
```

Resultado esperado: conexión sin solicitud de contraseña.

### 2.4 Gotcha: cambio de host key al reinstalar una VM

Al reutilizar una IP que antes perteneció a otra instalación, SSH advierte "REMOTE HOST IDENTIFICATION HAS CHANGED" por seguridad (posible MITM). En un laboratorio local esto es benigno si se confirma que la IP corresponde a una VM propia recién creada. Se resolvió con:

```bash
ssh-keygen -R <IP_DE_LA_VM>
```

## 3. Configuración de sudo sin contraseña

Para poder ejecutar tareas administrativas de forma no interactiva se configuró sudo NOPASSWD para el usuario `jeison_vasquez`, una vez confirmado que pertenecía al grupo `wheel`:

```bash
echo "jeison_vasquez ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/90-jeison-nopasswd
sudo chmod 440 /etc/sudoers.d/90-jeison-nopasswd
```

Ejecutado en la consola de cada VM (requiere la contraseña del propio usuario una última vez). Verificación:

```bash
sudo -n whoami   # debe devolver "root" sin pedir contraseña
```

## 4. Red interna dedicada VM1 ↔ VM2

### 4.1 Creación de la red virtual en VMware

En VMware Workstation Pro: **Edit → Virtual Network Editor → Change Settings** (requiere permisos de administrador de Windows):

1. Add Network → se asignó el identificador `VMnet2`.
2. Tipo de red: "Solo para hosts" (host-only) — red privada, sin salida a internet.
3. IP de subred: `192.168.100.0` — Máscara de subred: `255.255.255.0`
4. Se desmarcó "Usar el servicio DHCP local" — las IPs se asignan a mano.
5. Aplicar → Aceptar.

### 4.2 Adaptador de red adicional en cada VM

Con las VMs apagadas, en VM Settings → Add → Network Adapter → "Custom: Specific virtual network" → `VMnet2`, repetido en VM1 y VM2.

### 4.3 Asignación de IP estática dentro de cada VM

Al encender las VMs apareció una segunda interfaz (`ens224`) sin configurar. Se le asignó IP fija por `nmcli`, sin tocar la conexión NAT autogenerada:

```bash
# En VM1:
sudo nmcli con add type ethernet ifname ens224 con-name red-interna \
  ipv4.method manual ipv4.addresses 192.168.100.10/24 ipv6.method disabled
sudo nmcli con up red-interna

# En VM2:
sudo nmcli con add type ethernet ifname ens224 con-name red-interna \
  ipv4.method manual ipv4.addresses 192.168.100.20/24 ipv6.method disabled
sudo nmcli con up red-interna
```

### 4.4 Verificación de conectividad

```bash
ping -c 4 192.168.100.20   # ejecutado desde VM1
```

Resultado: 0% de pérdida de paquetes, confirmando la comunicación por la red interna.

## 5. Hostnames y resolución de nombres

```bash
# VM1:
sudo hostnamectl set-hostname app-backend
# VM2:
sudo hostnamectl set-hostname db-server
```

Se agregó además resolución cruzada en `/etc/hosts` de cada VM, para poder referirse a la otra máquina por nombre en vez de IP:

```bash
# En VM1 (/etc/hosts):
192.168.100.20 db-server
# En VM2 (/etc/hosts):
192.168.100.10 app-backend
```

## 6. Firewall (firewalld)

Ambas interfaces de red de cada VM (NAT e interna) conviven en la misma zona firewalld `public`. Para restringir el acceso a PostgreSQL exclusivamente desde VM1 sin abrir el puerto también hacia la red NAT, se usó una rich rule con IP de origen explícita, en vez de un simple `--add-port`:

```bash
# En VM2 (db-server):
sudo firewall-cmd --permanent --zone=public --add-rich-rule=\
  'rule family="ipv4" source address="192.168.100.10/32" port protocol="tcp" port="5432" accept'
sudo firewall-cmd --reload
```

Verificación:

```bash
sudo firewall-cmd --list-all
```

## 7. Incidente: reinstalación de las VMs por falta de sudo

Durante la configuración inicial se detectó que `jeison_vasquez` no tenía privilegios de sudo en ninguna de las dos VMs. El diagnóstico paso a paso fue:

1. `sudo -n true` devolvía "a password is required" — ambiguo, no distingue entre "está en sudoers pero pide contraseña" y "no está en sudoers".
2. Al forzar el prompt interactivo, apareció el mensaje real: `jeison_vasquez is not in the sudoers file. This incident will be reported.`
3. Se verificó que no existía ningún otro usuario administrable con UID 0 ni con shell de login (solo cuentas de sistema como `sync`, `shutdown`, `halt`, `operator`, todas con `/sbin/nologin`).
4. Sin contraseña de root conocida, la única salida sin reinstalar era resetear la contraseña de root vía GRUB (parámetro de arranque `rd.break`, montaje del sistema de archivos en modo lectura-escritura, `chroot`, `passwd root`, y — crítico por tratarse de un sistema con SELinux enforcing — tocar `/.autorelabel` para forzar un reetiquetado completo antes del siguiente arranque, evitando que el sistema quede bloqueado por contextos SELinux incorrectos).
5. Se decidió junto con el responsable del proyecto reinstalar ambas VMs desde cero, esta vez marcando correctamente la casilla "Make this user administrator" en el instalador, en lugar de ejecutar el procedimiento de recuperación por GRUB.

> **Nota:** consecuencia práctica: las direcciones IP NAT de las VMs cambiaron entre la primera y la segunda instalación. Se limpiaron las entradas antiguas de `known_hosts` en la máquina del desarrollador con `ssh-keygen -R` antes de reconectar.

## 8. Checkpoint solicitado por el profesor: primer intento (PostgreSQL + Apache/pgAdmin)

Como avance de entrega intermedio, separado de la arquitectura final del proyecto (que usará contenedores Podman), se armó una primera demostración funcional de base de datos con panel de administración web accesible por navegador (pgAdmin4).

> **Nota:** este primer intento quedó funcionando e instalado, pero tras aclarar el pedido directamente con el profesor se determinó que no era exactamente lo solicitado: se pedía una aplicación propia con pantalla de login y gestión de usuarios (crear/eliminar), no un panel de administración de base de datos genérico. pgAdmin se dejó instalado como capacidad adicional (ver sección 9), y se construyó la aplicación real en la sección 10.

### 8.1 Instalación de PostgreSQL 16 en VM2

```bash
sudo dnf module enable -y postgresql:16
sudo dnf install -y postgresql-server postgresql-contrib
sudo /usr/bin/postgresql-setup --initdb
sudo systemctl enable --now postgresql
```

### 8.2 Configuración de acceso remoto (solo desde VM1)

Se editó `postgresql.conf` para escuchar en todas las interfaces (el firewall ya limita quién puede llegar) y se agregó una regla de autenticación en `pg_hba.conf` restringida a la IP interna de VM1:

```bash
sudo sed -i "s/^#listen_addresses = 'localhost'/listen_addresses = '*'/" \
  /var/lib/pgsql/data/postgresql.conf

echo 'host  all  all  192.168.100.10/32  scram-sha-256' | \
  sudo tee -a /var/lib/pgsql/data/pg_hba.conf

sudo systemctl restart postgresql
```

### 8.3 Contraseña y datos de ejemplo

```bash
sudo -u postgres psql -c "ALTER USER postgres PASSWORD '<PASSWORD_NO_PUBLICADA>';"
sudo -u postgres psql -c "CREATE DATABASE tramites_demo;"
sudo -u postgres psql -d tramites_demo -c \
  "CREATE TABLE demo_tramite (id SERIAL PRIMARY KEY, descripcion TEXT,
   estado VARCHAR(30) DEFAULT 'Pendiente', creado_en TIMESTAMP DEFAULT now());"
sudo -u postgres psql -d tramites_demo -c \
  "INSERT INTO demo_tramite (descripcion, estado) VALUES
   ('Permiso de Construccion Municipal - prueba', 'Pendiente');"
```

### 8.4 Instalación de Apache en VM1

```bash
sudo dnf install -y httpd
```

### 8.5 Instalación de pgAdmin4 en modo web

pgAdmin4 requiere su propio repositorio RPM, distinto del repositorio oficial de PostgreSQL (PGDG):

```bash
sudo dnf install -y https://download.postgresql.org/pub/repos/yum/reporpms/EL-9-x86_64/pgdg-redhat-repo-latest.noarch.rpm
sudo dnf install -y https://ftp.postgresql.org/pub/pgadmin/pgadmin4/yum/pgadmin4-redhat-repo-2-1.noarch.rpm
sudo dnf install -y pgadmin4-web
```

Configuración de la integración con Apache, en modo no interactivo:

```bash
sudo PGADMIN_SETUP_EMAIL=admin@ciber5.com \
     PGADMIN_SETUP_PASSWORD='<PASSWORD_NO_PUBLICADA>' \
     /usr/pgadmin4/bin/setup-web.sh --yes
```

> **Nota:** gotcha detectado: pgAdmin4 rechaza en su formulario de login (validación del lado del cliente, en React) cualquier correo cuyo dominio termine en `.local`, con el mensaje "Email/Username is not valid", sin siquiera llegar a golpear el servidor. Se resolvió usando un dominio con TLD convencional (`.com`) para el usuario administrador.

## 9. Habilitación final y verificación de pgAdmin

### 9.1 Apertura de puerto HTTP y verificación de SELinux

```bash
sudo firewall-cmd --permanent --add-service=http
sudo firewall-cmd --reload
getenforce   # debe devolver "Enforcing"
getsebool httpd_can_network_connect_db httpd_can_network_connect
```

Ambos booleans de SELinux quedaron en "on" automáticamente, configurados por el propio script `setup-web.sh` de pgAdmin — no fue necesario relajar la política manualmente ni desactivar SELinux.

### 9.2 Verificación end-to-end

1. Se accedió desde el navegador a `http://<IP_NAT_VM1>/pgadmin4/`
2. Login con `admin@ciber5.com` / *(contraseña no publicada en el repo)*
3. Se registró el servidor "db-server (VM2)" apuntando a `192.168.100.20:5432`, usuario `postgres`.
4. Se abrió el Query Tool sobre la base `tramites_demo` y se ejecutó `SELECT * FROM demo_tramite;` obteniendo la fila de ejemplo cargada previamente.

Resultado: conexión exitosa de punta a punta — navegador → Apache → pgAdmin4 → red interna `192.168.100.0/24` → PostgreSQL en VM2 — respetando el firewall y SELinux enforcing configurados en las secciones anteriores.

## 10. Checkpoint solicitado por el profesor: aplicación real de login y gestión de usuarios

Tras recibir la aclaración exacta del pedido por parte del profesor — una máquina con Apache corriendo, otra con la base de datos, y una interfaz propia con pantalla de login y otra pantalla para crear/eliminar usuarios reflejando los cambios en la base de datos — se construyó una aplicación propia en PHP sobre el Apache ya instalado en VM1.

### 10.1 Instalación de PHP 8.3 con soporte PostgreSQL en VM1

> **Nota:** el repositorio de pgAdmin4 (agregado en el checkpoint anterior) presentó un error de verificación de firma GPG al ejecutar cualquier comando dnf en VM1. Se resolvió sin desinstalar nada, simplemente ignorando ese repositorio puntualmente con `--disablerepo=pgAdmin4` en los comandos de instalación de PHP.

```bash
sudo dnf module enable -y php:8.3 --disablerepo=pgAdmin4
sudo dnf install -y php php-pgsql php-pdo php-session --disablerepo=pgAdmin4
sudo systemctl enable --now php-fpm
sudo systemctl restart httpd
```

> **Nota:** en Rocky Linux 9 ya no existe `mod_php` para PHP 8.x — Apache sirve PHP exclusivamente vía PHP-FPM (FastCGI). El paquete `php` instala automáticamente la configuración de integración en `/etc/httpd/conf.d/php.conf`; solo hizo falta habilitar y arrancar el servicio `php-fpm`.

### 10.2 Tabla de usuarios de la aplicación en PostgreSQL (VM2)

```bash
sudo -u postgres psql -d tramites_demo -c \
  "CREATE TABLE app_usuarios (id SERIAL PRIMARY KEY, username VARCHAR(50) UNIQUE NOT NULL,
   password_hash TEXT NOT NULL, creado_en TIMESTAMP DEFAULT now());"
```

Se generó un usuario administrador semilla, con el hash de contraseña calculado con la misma función que usa la aplicación (bcrypt vía `password_hash` de PHP), para garantizar compatibilidad con `password_verify`:

```bash
php -r "echo password_hash('<PASSWORD_NO_PUBLICADA>', PASSWORD_BCRYPT), PHP_EOL;"
# Con el hash resultante:
sudo -u postgres psql -d tramites_demo -c \
  "INSERT INTO app_usuarios (username, password_hash) VALUES ('admin', '<hash_generado>');"
```

### 10.3 Estructura de la aplicación en VM1

Archivos PHP ubicados en `/var/www/html/gestion/`, propiedad de `apache:apache` y con contexto SELinux `httpd_sys_content_t` (aplicado con `restorecon`):

```
db.php         → conexión PDO a PostgreSQL (host 192.168.100.20, dbname tramites_demo)
login.php      → pantalla de login: valida usuario/contraseña con password_verify()
                  contra la tabla app_usuarios, usa sesiones PHP
dashboard.php  → pantalla protegida (requiere sesión activa): formulario para crear
                  usuario (INSERT + password_hash) y tabla con botón Eliminar por fila
                  (DELETE), protegido con token CSRF por sesión
logout.php     → destruye la sesión y redirige al login
index.php      → redirige a login o dashboard según haya sesión activa
```

> **Nota:** medidas de seguridad aplicadas en la aplicación: contraseñas siempre hasheadas con bcrypt (nunca en texto plano), consultas SQL parametrizadas con PDO (sin concatenación de strings, previene inyección SQL), token CSRF por sesión en los formularios de creación y borrado, y el propio usuario logueado no puede eliminarse a sí mismo.

### 10.4 Despliegue

```bash
sudo mkdir -p /var/www/html/gestion
# transferencia de los 5 archivos .php por scp
sudo chown -R apache:apache /var/www/html/gestion
sudo chmod -R 644 /var/www/html/gestion/*.php
sudo restorecon -Rv /var/www/html/gestion
```

### 10.5 Verificación end-to-end

1. Login en `http://<IP_NAT_VM1>/gestion/` con `admin` / *(contraseña no publicada en el repo)* → acceso concedido al dashboard.
2. Se creó el usuario "funcionario1" desde el formulario del dashboard → mensaje de éxito en pantalla.
3. Se verificó por SELECT directo en `psql` (VM2) que el registro nuevo efectivamente llegó a la tabla `app_usuarios` — no solo el mensaje de la aplicación.
4. Se eliminó "funcionario1" desde el botón de la tabla → mensaje de éxito en pantalla.
5. Se verificó por SELECT directo en `psql` (VM2) que el registro fue efectivamente borrado de la base.

Resultado: flujo completo de autenticación y gestión de usuarios (crear/eliminar) funcionando de punta a punta, con persistencia real verificada en PostgreSQL — no solo mensajes de interfaz.

### 10.6 Ajuste de nombre en pantalla

El nombre en las pantallas de login y dashboard de esta aplicación de checkpoint pasó por dos ajustes: primero se retiró la referencia al nombre de trabajo original ("Panamá Conecta") por uno neutro ("Sistema de Gestión de Usuarios"), y luego se reemplazó por el nombre definitivo del proyecto: **SIGET — Sistema de Gestión y Trazabilidad**.

## 10.7 Crear cuenta y restablecer contraseña

Pedido explícito para que la pantalla de login tenga, además del ingreso con el usuario semilla, las opciones de autorregistro y recuperación de contraseña visibles — el profesor también va a interactuar con esto.

Dos archivos nuevos en `/var/www/html/gestion/`:

```
register.php        → formulario de alta de cuenta: usuario + contraseña + confirmación.
                       Valida longitud mínima, usuario único, hashea con bcrypt.
reset-password.php   → restablecimiento directo: usuario + contraseña nueva + confirmación.
```

`login.php` se actualizó con dos enlaces ("Crear cuenta" / "Olvidé mi contraseña") y mensajes de confirmación después de cada acción (`?registrado=1`, `?reset_ok=1`).

> **Nota — limitación deliberada, documentada en la propia pantalla**: `reset-password.php` NO envía un correo con un enlace de un solo uso, porque el entorno de laboratorio no tiene servidor de correo (SMTP) configurado. El restablecimiento es directo: se pide el usuario y la contraseña nueva en el mismo formulario. La página lo aclara explícitamente al usuario. En la arquitectura final (Django + email transaccional) esto se reemplaza por un token de un solo uso enviado por correo, con expiración.

> **Nota — mitigación de enumeración de usuarios**: `reset-password.php` redirige al mismo mensaje de éxito exista o no el usuario ingresado, para que el formulario no sirva para averiguar qué nombres de usuario están registrados.

Despliegue:

```bash
sudo cp login.php register.php reset-password.php /var/www/html/gestion/
sudo chown apache:apache /var/www/html/gestion/{login,register,reset-password}.php
sudo restorecon /var/www/html/gestion/{login,register,reset-password}.php
```

Verificación end-to-end:

1. Se creó una cuenta de prueba desde `register.php` → verificado con SELECT directo en `psql` (VM2) que el usuario quedó en `app_usuarios`.
2. Login exitoso con esa cuenta recién creada.
3. Se restableció la contraseña de esa cuenta desde `reset-password.php`.
4. Login con la contraseña **nueva** → éxito. Login con la contraseña **vieja** → rechazado.
5. Cuenta de prueba eliminada al terminar la verificación (dato de testing, no de producto).

## 10.8 Control de acceso: mensaje de "Acceso denegado" y rate limiting (3 intentos)

Pedido explícito: cuando la contraseña es incorrecta, el sistema debe decirlo claramente ("Acceso denegado") y bloquear la cuenta temporalmente tras varios intentos fallidos — protección básica contra fuerza bruta.

### Cambios en la base de datos (VM2)

```bash
sudo -u postgres psql -d tramites_demo -c "ALTER TABLE app_usuarios ADD COLUMN IF NOT EXISTS intentos_fallidos INT NOT NULL DEFAULT 0;"
sudo -u postgres psql -d tramites_demo -c "ALTER TABLE app_usuarios ADD COLUMN IF NOT EXISTS bloqueado_hasta TIMESTAMP NULL;"
```

### Lógica en `login.php`

- Máximo **3 intentos** fallidos (`MAX_INTENTOS`), bloqueo de **5 minutos** (`MINUTOS_BLOQUEO`).
- Cada intento fallido con un usuario que existe suma 1 a `intentos_fallidos` y muestra cuántos intentos quedan.
- Al llegar a 3, se guarda `bloqueado_hasta = now() + 5 minutos` y el mensaje pasa a "Acceso denegado: superaste el máximo de intentos...".
- Mientras `bloqueado_hasta` siga en el futuro, **ni siquiera la contraseña correcta funciona** — se rechaza con el mensaje de bloqueo.
- Al vencer el bloqueo, un login exitoso resetea `intentos_fallidos` a 0 y `bloqueado_hasta` a `NULL`.
- Usuario inexistente: mismo mensaje genérico de "Acceso denegado", sin distinguir si el usuario existe o no (evita enumeración de cuentas).

### Gotcha — dos bugs encontrados y corregidos antes de dar el fix por bueno

1. **Comparación de fechas hecha en PHP en vez de en la base**: la primera versión traía `bloqueado_hasta` a PHP y comparaba con `strtotime(...) > time()`. Esto rompía porque `strtotime()` interpreta el string del timestamp con la zona horaria por defecto de PHP, que no necesariamente coincide con la del servidor de PostgreSQL — el bloqueo parecía "ya vencido" apenas se guardaba. **Fix**: la comparación se mueve a la propia consulta SQL (`bloqueado_hasta > now()`), evitando el desajuste de zona horaria por completo.
2. **Tipo de dato incorrecto al leer el booleano de Postgres**: se esperaba que PDO devolviera el `BOOLEAN` de Postgres como el string `'t'`/`'f'`, pero en este entorno (PHP 8.3 + PDO_PGSQL) lo devuelve como `bool` nativo de PHP. La comparación `=== 't'` era siempre falsa. Se detectó con un script de debug corriendo en el mismo contexto de Apache (`var_dump()` del resultado real). **Fix**: comparar contra `true` en vez de `'t'`.

### Verificación end-to-end (tras corregir ambos bugs)

1. 3 intentos con contraseña incorrecta → mensajes "Te queda(n) 2 / 1 intento(s)" y luego "Cuenta bloqueada por 5 minutos".
2. Intento con la contraseña **correcta** mientras el bloqueo sigue activo → rechazado con el mensaje de bloqueo (no entra).
3. Se simuló el vencimiento del bloqueo (`bloqueado_hasta` movido al pasado directamente en la BD, para no esperar 5 minutos reales) → login con contraseña correcta funciona y resetea `intentos_fallidos`/`bloqueado_hasta`.

## 10.9 Acceso desde otras máquinas de la red del aula

Pedido explícito: que compañeros y el profesor puedan entrar a la app desde sus propias computadoras, no solo desde la laptop donde corren las VMs.

Las VMs solo tienen IP en redes virtuales de VMware (NAT `192.168.159.0/24` e interna `192.168.100.0/24`), no directamente alcanzables desde la red WiFi del aula. Se evaluaron dos opciones:

| Opción | Descripción | Elegida |
|---|---|---|
| Adaptador puenteado (bridged) | VM1 obtiene IP propia en la red del aula, como una PC más de esa red | No — mayor superficie expuesta, y depende de que la red del aula permita DHCP a dispositivos nuevos (muchas redes institucionales lo bloquean) |
| Port forwarding por NAT | La laptop reenvía un puerto propio hacia VM1, sin exponer la VM directamente a la red | **Sí** |

### Configuración aplicada

1. **VMware Workstation Pro** → `Edit → Virtual Network Editor → Change Settings` → seleccionar la red **NAT** → **NAT Settings...** → **Add** un reenvío: puerto de host `8080` (TCP) → `192.168.159.137:80` (VM1). Esto se guarda en `C:\ProgramData\VMware\vmnetnat.conf`, sección `[incomingtcp]`:
   ```
   8080 = 192.168.159.137:80
   ```
   (Este archivo solo lo puede editar una cuenta con permisos de administrador de Windows — por eso el cambio se hizo desde la UI de VMware, no por edición directa.)

2. **Firewall de Windows**, regla de entrada restringida a la subred del aula (no abierta a cualquier IP de internet):
   ```powershell
   New-NetFirewallRule -DisplayName "SIGET app (VM1 port forward)" -Direction Inbound -Protocol TCP -LocalPort 8080 -RemoteAddress 172.29.16.0/20 -Action Allow
   ```

### Verificación

```bash
curl http://172.29.31.48:8080/gestion/login.php   # IP de la laptop en la red WiFi del aula
```

Devolvió `200 OK` con el `<title>Ingresar - SIGET</title>` esperado — confirma que el reenvío llega hasta Apache en VM1 pasando por NAT.

> **Acceso para compañeros/profesor**: `http://172.29.31.48:8080/gestion/` (la IP puede cambiar si la laptop se reconecta a la WiFi y le asignan otra por DHCP — verificar con `ipconfig` antes de compartir el link si pasó tiempo).

### Intento descartado: túnel público (cloudflared)

Se evaluó exponer la app directamente a internet con un túnel rápido de Cloudflare (`cloudflared tunnel --url http://localhost:80`, sin necesidad de cuenta) para no depender de la red del aula. **Se descartó esta opción por política de seguridad del equipo** antes de completarla — no llegó a levantarse ningún túnel, ya que exponer la aplicación a cualquiera en internet no era aceptable solo para resolver un problema de acceso local. Se optó por Tailscale (sección 10.9.1), que da acceso privado en vez de exposición pública.

## 10.9.1 Acceso por Tailscale (solución definitiva de red)

El port forwarding por NAT (arriba) no funcionó para los compañeros — la hipótesis, no confirmada de forma concluyente pero consistente con la evidencia, es **aislamiento de clientes (AP/client isolation)** en la red WiFi del aula (`Hw_Estudiantes 2`, perfil `Public` en Windows), común en redes institucionales para evitar que los dispositivos conectados se vean entre sí. Ni el firewall de Windows ni el de la VM estaban bloqueando nada — ambos ya permitían el tráfico correctamente.

**Solución adoptada**: red privada mesh con [Tailscale](https://tailscale.com), que no depende del enrutamiento de la red del aula — cada máquina se conecta directo a las demás por un túnel cifrado, sin importar detrás de qué NAT/firewall/aislamiento esté cada una.

> **Importante**: la laptop del desarrollador ya tenía Tailscale instalado, pero conectado a una tailnet compartida con otras cuentas y dispositivos ajenos al proyecto (`kw-piopio-*`, otra cuenta de usuario). **Se decidió explícitamente NO sumar las VMs a esa tailnet** y crear una cuenta de Tailscale nueva y dedicada solo al proyecto SIGET, para no mezclar el acceso del grupo con infraestructura ajena.

### Instalación en VM1 y VM2

```bash
# En cada VM:
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --auth-key=<AUTH_KEY> --hostname=<nombre-descriptivo>
```

Se usó una **auth key** (generada desde el panel de la tailnet nueva) para automatizar el alta sin necesitar abrir un navegador dentro de la VM. `--hostname` se usó para que cada VM aparezca identificada claramente en la tailnet (`siget-app-backend`, `siget-db-server`) en vez del hostname genérico.

> **Nota de seguridad sobre las auth keys**: las auth keys usadas acá se compartieron por chat durante la sesión de trabajo — quedaron registradas en el historial de la conversación (no en el repositorio de git, eso es distinto). Se recomienda **revocarlas/regenerarlas desde el panel de Tailscale** después del alta inicial, igual criterio que con cualquier secreto que pasó por texto plano en algún momento.

### Verificación de firewall

`firewalld` en ambas VMs asigna la interfaz `tailscale0` a la **zona por defecto** (no aparece en la lista explícita de interfaces de la zona `public`, pero cae ahí por ser la zona default):

```bash
sudo firewall-cmd --get-default-zone        # public
sudo firewall-cmd --get-zone-of-interface=tailscale0   # "no zone" -> cae en la default
```

Como la zona `public` ya tenía `http` habilitado sin restricción de origen (de la sección 9.1), el tráfico por Tailscale hacia el puerto 80 de VM1 quedó permitido automáticamente, sin tocar reglas nuevas. **El firewall de VM2 no se modificó** — PostgreSQL sigue aceptando conexiones solo desde `192.168.100.10` (VM1), Tailscale ahí solo habilita SSH/gestión, no expone la base de datos directamente a la tailnet.

### Verificación end-to-end

```bash
curl http://100.104.206.118/gestion/login.php   # IP Tailscale de VM1 (siget-app-backend)
```

`200 OK` con el `<title>` correcto, probado desde la laptop del desarrollador (que también está en la misma tailnet).

> **Acceso definitivo para compañeros/profesor**: cada uno instala el cliente de Tailscale, se une a la tailnet del proyecto (invitación desde el panel de administración), y entra a `http://100.104.206.118/gestion/` — esta IP no cambia aunque cambien de red física, a diferencia de la IP de WiFi del port forwarding.

## 11. Estado final de acceso (referencia rápida)

| Recurso | Valor |
|---|---|
| VM1 (app-backend) IP NAT | 192.168.159.137 |
| VM1 (app-backend) IP interna | 192.168.100.10 |
| VM2 (db-server) IP NAT | 192.168.159.138 |
| VM2 (db-server) IP interna | 192.168.100.20 |
| Usuario Linux administrador (ambas VMs) | jeison_vasquez |
| Usuarios Linux del equipo (ambas VMs) | `nombre_apellido`, ver sección 13 |
| Acceso del equipo (recomendado) | Tailscale: VM1 `100.104.206.118`, VM2 `100.120.115.100` (las IP NAT solo sirven desde la máquina del anfitrión) |
| App de gestión de usuarios (entrega real) | http://192.168.159.137/gestion/ |
| Usuario de la app (semilla) | admin |
| pgAdmin4 URL (capacidad adicional) | http://192.168.159.137/pgadmin4/ |
| pgAdmin4 usuario | admin@ciber5.com |
| PostgreSQL usuario | postgres |
| Base de datos demo | tramites_demo |
| Tabla de usuarios de la app | app_usuarios |

> **Nota:** las contraseñas de servicio (PostgreSQL, pgAdmin) no se incluyen en este documento por buena práctica documental; están registradas en el informe interno del proyecto y deben rotarse antes de cualquier entrega pública o despliegue fuera del laboratorio.

## 12. Podman rootless + Quadlet en VM1 (primer bloque de la Fase 2)

Fecha de ejecución: 10 de octubre de 2026. Ejecutado por Andy Martínez (usuario `andy_martinez`) en VM1 (`app-backend`), con la aprobación explícita de Jeison. El plan completo, con los riesgos y las decisiones pendientes, está en [`infra/podman/plan-podman-quadlet.md`](../infra/podman/plan-podman-quadlet.md).

### 12.1 Estado previo

Comprobado por SSH (por la IP de Tailscale de VM1) con comandos de solo lectura:

- Rocky Linux 9.7 (Blue Onyx).
- `podman` y `git` no instalados (`orden no encontrada`).
- El usuario `andy_martinez` pertenece al grupo `ciber5` y requiere contraseña para usar `sudo`.

### 12.2 Instalación de Podman

```bash
sudo dnf install podman
```

Instaló `podman 5.8.2` y sus dependencias (`container-selinux`, `crun`, `netavark`, `aardvark-dns`, `passt`, `fuse-overlayfs`, entre otras) y actualizó `selinux-policy` y `selinux-policy-targeted`, necesarios para `container-selinux`. La sesión SSH se cortó durante la instalación (`client_loop: send disconnect: Connection reset`); al reconectar se verificó que Podman quedó instalado:

```bash
podman --version      # podman version 5.8.2
getenforce            # Enforcing
```

SELinux se mantuvo en `Enforcing` en todo momento.

### 12.3 Verificación del modo rootless

```bash
grep andy_martinez /etc/subuid /etc/subgid
# /etc/subuid:andy_martinez:296608:65536
# /etc/subgid:andy_martinez:296608:65536
podman info --format '{{.Host.Security.Rootless}}'    # true
```

El usuario ya tenía un rango de 65536 UIDs/GIDs asignado, por lo que no hizo falta modificar `/etc/subuid` ni `/etc/subgid`.

### 12.4 Contenedor de prueba

```bash
podman run --rm quay.io/podman/hello
podman ps -a        # vacío (--rm eliminó el contenedor)
podman images       # quay.io/podman/hello  latest
```

Descargó la imagen y mostró el mensaje "Hello Podman World". Quedó solo la imagen descargada, en `~/.local/share/containers` del usuario.

### 12.5 Verificación de SELinux

```bash
sudo ausearch -m avc -ts today
# <no matches>
```

Sin denegaciones de SELinux durante la instalación ni las pruebas.

### 12.6 Primera unidad Quadlet

Archivo `~/.config/containers/systemd/siget-prueba.container` (copia en `infra/podman/vm1-app-backend/siget-prueba.container`):

```ini
[Unit]
Description=Contenedor de prueba SIGET (Quadlet)

[Container]
Image=registry.access.redhat.com/ubi9/ubi-minimal:latest
ContainerName=siget-prueba
Exec=sleep infinity
```

Es un contenedor de prueba que solo espera: no abre puertos y no toca Apache ni la app del checkpoint.

```bash
systemctl --user daemon-reload
systemctl --user list-unit-files | grep siget-prueba     # siget-prueba.service  generated
systemctl --user start siget-prueba.service
systemctl --user status siget-prueba.service --no-pager  # active (running)
podman ps                                                # siget-prueba, Up
systemctl --user restart siget-prueba.service
podman ps                                                # nuevo ID de contenedor: se recreó
```

Resultado: Quadlet generó `siget-prueba.service` a partir del archivo; el servicio corre bajo `user-1003.slice`, es decir, sin root. Tras el `restart`, el ID del contenedor cambió (`f6b70addf2d0` → `41c2ef63c58e`), lo que confirma que systemd lo detuvo y lo volvió a crear.

```bash
loginctl show-user andy_martinez | grep Linger     # Linger=no
```

Con `Linger=no`, los contenedores del usuario se detienen al cerrar su última sesión. Activar el linger queda pendiente (ver 12.8).

### 12.7 Gotcha: bloques multilínea pegados en la terminal SSH

Pegar de una vez un bloque con `cat > archivo << 'EOF' ... EOF` en la terminal SSH aplastó todo en una sola línea y no se pudo ejecutar. Solución: crear el archivo con un `echo "..." > archivo` para la primera línea y `echo "..." >> archivo` para cada línea siguiente, y comprobar el resultado con `cat`.

### 12.8 Pendiente de este bloque

- ~~Instalar Podman en VM2 (`db-server`) y repetir las verificaciones.~~ Hecho el 15-oct, ver 12.9.
- Decidir qué usuario corre los contenedores del proyecto (usuario de servicio dedicado o el de cada integrante) y activar el linger en ese usuario: `sudo loginctl enable-linger <usuario>`.
- Resolver los puertos 80 y 443 en VM1 (Apache los ocupa y los contenedores rootless no pueden usar puertos menores a 1024 por defecto).
- Decidir qué se hace con el contenedor de prueba `siget-prueba`. Con `Linger=no` solo corre mientras `andy_martinez` tiene una sesión abierta; al cerrarla systemd lo detiene. No se elimina sin aprobación de Jeison.
- Git no está instalado en las VMs; no es necesario, porque el código se trabaja desde la PC de cada integrante.

### 12.9 Podman rootless en VM2 (`db-server`)

Fecha: 15 de octubre de 2026, tarea 1.2 del plan de las semanas 1 y 2. Ejecutado por Jeison desde su cuenta con sudo (decisión D3: no se dio sudo adicional a nadie).

```bash
sudo nohup bash -c "dnf install -y podman > /tmp/dnf-podman.log 2>&1; echo EXIT=\$? >> /tmp/dnf-podman.log" &
```

Se lanzó con `nohup` dentro de la VM porque en VM1 la sesión SSH se cortó durante la instalación (se actualiza `selinux-policy`). Resultado: `EXIT=0`, sin cortes.

Verificación:

- `podman --version` informa 5.8.2, con `container-selinux`, `crun`, `netavark`, `aardvark-dns` y `passt` instalados. Es la misma versión que en VM1.
- SELinux sigue en `Enforcing` y `ausearch -m avc` no registra denegaciones.
- Como `siget`: `podman info` informa `rootless=true`, driver `overlay` y red `netavark`; `podman run --rm quay.io/podman/hello` funciona.
- El firewall no cambió (`dhcpv6-client ssh` y la regla del 5432 solo desde `192.168.100.10`) y el PostgreSQL nativo sigue activo, así que el checkpoint no se tocó.

Gotcha: el servicio de PostgreSQL se llama `postgresql`, no `postgresql-16`; `systemctl is-active postgresql-16` responde `inactive` aunque la base esté funcionando.

## 13. Cuentas de Linux del equipo y sudo

Fecha: 10 y 15 de octubre de 2026. Ejecutado por Jeison, en VM1 y VM2. Detalle y guía de uso en [`acceso-equipo.md`](./acceso-equipo.md).

### 13.1 Creación de las cuentas

Se creó una cuenta por integrante con formato `nombre_apellido` (`simna_degracia`, `gabriel_gonzalez`, `andy_martinez`, `joel_medina`, `jorge_medina`, `bradley_morales`, `anyurie_sanchez`, `walter_sanjur`), todas en el grupo `ciber5`, sin contraseña utilizable y con el directorio `~/.ssh` preparado:

```bash
sudo groupadd ciber5
sudo useradd -m -s /bin/bash -c "Nombre Apellido" -G ciber5 nombre_apellido
sudo passwd -l nombre_apellido
sudo install -d -m 700 -o nombre_apellido -g nombre_apellido /home/nombre_apellido/.ssh
sudo install -m 600 -o nombre_apellido -g nombre_apellido /dev/null /home/nombre_apellido/.ssh/authorized_keys
sudo restorecon -R /home/nombre_apellido/.ssh
```

Verificación: `getent group ciber5` lista las 8 cuentas en ambas VMs y `sudo -l -U joel_medina` responde "not allowed to run sudo".

### 13.2 Carga de claves públicas

Cada integrante genera su clave con `ssh-keygen -t ed25519` y entrega **solo la pública**. Antes de cargarla se valida su formato y huella con `ssh-keygen -l -f`, y se agrega a `authorized_keys` en ambas VMs con propietario y permisos correctos (`.ssh` en 700, `authorized_keys` en 600) y el contexto SELinux `ssh_home_t` (`restorecon`). Estado al 15-oct: solo `andy_martinez` tiene su clave cargada; faltan los otros siete integrantes.

### 13.3 Sudo de `andy_martinez`

Autorizado por Jeison el 10-oct para poder instalar Podman. Como su cuenta no tiene contraseña, la regla es `NOPASSWD`, solo en VM1:

```bash
echo "andy_martinez ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/andy_martinez
sudo chmod 440 /etc/sudoers.d/andy_martinez
sudo visudo -cf /etc/sudoers.d/andy_martinez    # parsed OK
```

Es sudo completo. Para revocarlo: `sudo rm /etc/sudoers.d/andy_martinez`. No tiene sudo en VM2.

### 13.4 Gotcha: el sudo de Andy no dejó registro consultable

El journal de las VMs no conservó los comandos `sudo` ejecutados por Andy el 10-oct (no hay persistencia o se perdió tras un reinicio). La instalación de Podman se verificó por `dnf history` y `rpm -q`. Resuelto el 15-oct con el journal persistente (ver 14.6); `auditd` queda como mejora opcional.

## 14. Endurecimiento de SSH y firewall

Fecha: 15 de octubre de 2026, con aprobación explícita de Jeison. Detalle completo en [`endurecimiento-vms.md`](./endurecimiento-vms.md).

### 14.1 Origen

La auditoría de los cambios de Podman contra los estándares del proyecto encontró desvíos preexistentes: SSH aceptaba contraseña en ambas VMs, `cockpit` estaba permitido en firewalld y PostgreSQL escucha en `0.0.0.0:5432`.

### 14.2 SSH solo por clave (VM1 y VM2)

```bash
printf 'PasswordAuthentication no
KbdInteractiveAuthentication no
' | sudo tee /etc/ssh/sshd_config.d/40-siget-hardening.conf
sudo sshd -t && sudo systemctl reload sshd
sudo sshd -T | grep -iE '^(passwordauthentication|kbdinteractiveauthentication)'
```

Se aplicó con la sesión abierta, validando con `sshd -t` y probando una conexión nueva por clave antes de cerrar. Verificación: sesión por clave correcta y el intento por contraseña responde `Permission denied (publickey,gssapi-keyex,gssapi-with-mic)`.

### 14.3 Cockpit fuera del firewall

```bash
sudo firewall-cmd --permanent --remove-service=cockpit && sudo firewall-cmd --reload
```

Resultado: VM1 expone `dhcpv6-client http ssh`; VM2 `dhcpv6-client ssh`, más la regla del 5432 solo desde `192.168.100.10`, que sigue intacta.

### 14.4 Reversión

Borrar `/etc/ssh/sshd_config.d/40-siget-hardening.conf` y recargar sshd. Para Cockpit: `sudo firewall-cmd --permanent --add-service=cockpit && sudo firewall-cmd --reload`.

### 14.5 Pendiente

- PostgreSQL escucha en `0.0.0.0:5432` (contenido por el firewall). El spec pide bind solo a la IP interna; se corrige al migrar a contenedor.
- Las cuentas sin clave cargada ya no tienen ninguna vía de acceso por SSH.

### 14.6 Journal persistente (trazabilidad del uso de sudo)

Antes, el journal de las VMs era volátil (no existía `/var/log/journal`) y se perdía al reiniciar, por eso no había registro de los `sudo` de Andy (13.4). El 15 de octubre se activó el almacenamiento persistente en VM1 y VM2:

```bash
sudo mkdir -p /var/log/journal
printf '[Journal]
Storage=persistent
SystemMaxUse=200M
' | sudo tee /etc/systemd/journald.conf.d/40-siget-persistente.conf
sudo systemd-tmpfiles --create --prefix /var/log/journal
sudo systemctl restart systemd-journald && sudo journalctl --flush
```

Verificación: `/var/log/journal` existe con contexto SELinux `var_log_t`, `systemd-journald` activo y `journalctl --disk-usage` informa 16 MB en ambas VMs. Desde ahora `sudo journalctl _COMM=sudo` conserva el historial entre reinicios. El tope de 200 MB evita que el journal crezca sin control.

**Gotcha:** el primer script se colgó al final (la sesión SSH no volvió) aunque la configuración ya estaba aplicada. Se repitió con `timeout` en los comandos de recarga y funcionó. Conviene usar siempre `timeout` al reiniciar servicios de logging por SSH.

## 15. Usuario de servicio `siget` para los contenedores

Fecha: 15 de octubre de 2026. Decisión D1 del [plan de las semanas 1 y 2](./architecture/plan-semanas-1-2.md), tomada por Jeison: los contenedores del proyecto corren bajo un usuario de servicio dedicado y no bajo la cuenta de un integrante, para que el sistema no dependa de una persona. Tarea 1.1 del plan.

### 15.1 Creación (VM1 y VM2)

```bash
sudo useradd -m -s /bin/bash -c "Usuario de servicio SIGET (contenedores)" siget
sudo passwd -l siget
sudo chmod 750 /home/siget
sudo loginctl enable-linger siget
```

Resultado en ambas VMs: `uid=1009(siget)`, rango subuid/subgid `689824:65536` asignado automáticamente por `useradd`, contraseña bloqueada, sin directorio `~/.ssh` y sin sudo.

### 15.2 Verificación

- `loginctl show-user siget` informa `Linger=yes` y `State=lingering`, y existe `/run/user/1009`: el gestor de usuario de systemd arranca con el sistema, así que sus contenedores sobreviven al cierre de cualquier sesión.
- En VM1, `podman info` como `siget` informa `rootless=true` y `systemctl --user is-system-running` responde `running`.
- En VM2 el usuario existe y tiene linger, pero Podman aún no está instalado (tarea 1.2).

### 15.3 Cómo se usa

`siget` **no admite acceso por SSH** (sin contraseña ni claves). Se opera desde una cuenta con sudo:

```bash
sudo -H -u siget bash -c 'cd ~ && XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user status'
```

Las unidades Quadlet del proyecto van en `/home/siget/.config/containers/systemd/`.

### 15.4 Gotchas

- Ejecutar `sudo -u siget podman …` desde un directorio que `siget` no puede leer (por ejemplo el home de otro usuario) falla con `Error: setting up the process`. Hay que hacer `cd ~` antes, como en el comando de arriba.
- Hay que fijar `XDG_RUNTIME_DIR=/run/user/<uid>` para que `systemctl --user` y Podman encuentren el bus del usuario.
- El script de creación se colgó en VM2 pasados los 90 segundos aunque todo ya estaba aplicado; conviene usar `timeout` y verificar el estado por separado.

### 15.5 Pendiente

- Retirar el contenedor de prueba de `andy_martinez` y recrearlo bajo `siget` (decisión D4, requiere aprobación de Jeison).
- Instalar Podman en VM2 (tarea 1.2).
- El acceso a los puertos 80/443 en VM1 sigue pendiente de la decisión D2.

## 16. Respaldo de la base de datos antes de la migración a contenedor

Fecha: 15 de octubre de 2026, tarea 2.1 del plan de las semanas 1 y 2. Ejecutado por Jeison en VM2 (`db-server`), PostgreSQL 16.15 nativo. Es de solo lectura: no modifica la base.

### 16.1 Contenido respaldado

| Base | Tamaño | Datos |
|---|---|---|
| `tramites_demo` | 7,9 MB | `app_usuarios` (8 filas) y `demo_tramite` (1 fila) |
| `postgres` | 7,7 MB | Sin datos del proyecto (no se respalda) |

### 16.2 Comandos

```bash
sudo install -d -m 700 -o postgres -g postgres /var/backups/siget
sudo -u postgres pg_dump -Fc -d tramites_demo -f /var/backups/siget/tramites_demo-AAAAMMDD-HHMM.dump
sudo -u postgres pg_dump -Fp --no-owner -d tramites_demo -f /var/backups/siget/tramites_demo-AAAAMMDD-HHMM.sql
sudo -u postgres pg_dumpall --globals-only -f /var/backups/siget/globals-AAAAMMDD-HHMM.sql
```

Se generaron tres archivos con permisos 600 en un directorio 700: el volcado en formato personalizado (`.dump`, 6 KB), el mismo contenido en SQL plano (4,6 KB) y los roles de PostgreSQL (`globals`, 671 bytes). El sello de este respaldo es `20261015-1608`.

### 16.3 Verificación

- `pg_restore --list` muestra los datos de `app_usuarios` y `demo_tramite`.
- **Prueba de restauración:** se restauró el `.dump` en una base temporal `restore_test`, que devolvió `app_usuarios=8` y `demo_tramite=1` (los mismos conteos que el original). Después se eliminó y se comprobó que no quedó rastro.
- La base original quedó intacta.

### 16.4 Copia fuera de la VM

Los archivos `.dump` y `.sql` de `tramites_demo` se copiaron al equipo de Jeison, **fuera del repositorio** (`Desktop/respaldos-siget/`), y sus hashes SHA-256 coinciden con los de la VM:

| Archivo | SHA-256 |
|---|---|
| `tramites_demo-20261015-1608.dump` | `eaed2ed5732c0871bf3025f13fbc2a10440484640958918c933d72fdb2c6e065` |
| `tramites_demo-20261015-1608.sql` | `16e31a9ac000c3c033d4234bb11b259d4557ea7da0882328580c3d1e2b541a9b` |

El archivo de roles (`globals`) **no se copió** fuera de la VM: contiene los hashes de contraseña de los roles de PostgreSQL.

### 16.5 Seguridad: estos archivos no van al repositorio

Los respaldos contienen los hashes bcrypt de las cuentas de la app, así que nunca se commitean. Se agregó `*.dump` y `globals-*.sql` a `.gitignore` como protección. `database/schema.sql` sigue versionado, porque es el esquema sin datos.

### 16.6 Cómo restaurar

```bash
sudo -u postgres createdb tramites_demo
sudo -u postgres pg_restore -d tramites_demo /var/backups/siget/tramites_demo-AAAAMMDD-HHMM.dump
```

### 16.7 Gotchas

- Un comodín como `chmod 600 /var/backups/siget/*` falla si el directorio es 700 y no pertenece a quien lo ejecuta, porque el shell lo expande antes de `sudo`. Hay que usar `sudo bash -c "chmod 600 …/*"`.
- Las VMs no tienen `rg`: los scripts remotos deben usar `grep`.
- `pg_stat_user_tables.n_live_tup` mostró 0 filas aunque había datos (las estadísticas no estaban actualizadas); para contar hay que usar `select count(*)`.

### 16.8 Pendiente

- Mantener este respaldo hasta verificar la migración (tarea 2.3). El PostgreSQL nativo **no se apaga** hasta entonces.
- Definir una retención y un respaldo periódico (por ejemplo, con un systemd timer) cuando la base esté en contenedor.

## 17. Roles de base de datos en marcha y cierre de la brecha del superusuario

Fecha: 15 de octubre de 2026, parte de la tarea 2.4 del plan de las semanas 1 y 2. Ejecutado por Jeison en VM2 y VM1, con su aprobación explícita. Se aplicó sobre la base nativa actual; la migración a contenedor (tareas 2.2 y 2.3) queda pendiente. Detalle del diseño en [`roles-permisos-bd.md`](./roles-permisos-bd.md).

### 17.1 Antes

La base tenía un único rol (`postgres`, superusuario), dueño de todo, y la app PHP del checkpoint se conectaba con él. Contradecía el principio Zero Trust de no operar con superusuario.

### 17.2 Respaldo previo

`pg_dump` (`pre-roles-AAAAMMDD-HHMM.dump`) y copia de `pg_hba.conf` en `/var/backups/siget/` de VM2, antes de tocar nada. La contraseña de `postgres` no se modificó hasta verificar el login.

### 17.3 Qué se aplicó (una sola transacción)

Ejecutado por `postgres` como arranque inicial, a partir de [`database/diseno-roles-permisos.sql`](../database/diseno-roles-permisos.sql):

- Esquema `siget` (8 tablas, 6 políticas RLS, 5 triggers) y roles `siget_owner`, `app_role` y `auditor_role` (los tres `NOLOGIN` por ahora: `app_role` se activará con su secret cuando exista Django).
- `checkpoint_app`: rol `LOGIN` de la app PHP, con `SELECT, INSERT, UPDATE, DELETE` **solo** sobre `app_usuarios` y `USAGE` de su secuencia. No puede leer `demo_tramite`, borrar tablas, crear objetos ni roles.
- `pgadmin_lectura`: rol `LOGIN` de solo lectura (`pg_read_all_data`, `pg_monitor`) para pgAdmin. No puede escribir y RLS le oculta los trámites.
- La base y las tablas del checkpoint pasaron a ser propiedad de `siget_owner`. `REVOKE ALL … FROM PUBLIC` sobre la base y las tablas.

### 17.4 Cambio en la app (VM1)

Se cambió `DB_USER` y `DB_PASSWORD` en `/var/www/html/gestion/config.php` por los de `checkpoint_app` (archivo local, fuera de git, `apache:apache` 640, contexto `httpd_sys_content_t`). La contraseña se generó al vuelo (28 caracteres aleatorios) y se escribió sin mostrarse. El respaldo del `config.php` anterior se movió a `/root/siget-backups/` (700), fuera del directorio web.

### 17.5 Cierre de la brecha: `postgres` ya no se usa

En `pg_hba.conf`, la regla `host all all 192.168.100.10/32` se reemplazó por:

```
host    all             postgres        192.168.100.10/32       reject
host    tramites_demo   checkpoint_app  192.168.100.10/32       scram-sha-256
host    all             pgadmin_lectura 192.168.100.10/32       scram-sha-256
```

`pg_hba_file_rules` no informa errores. Además se anuló la contraseña de `postgres` (`ALTER ROLE postgres PASSWORD NULL`): solo se entra con el usuario del sistema por socket local.

### 17.6 Verificación

- Registro, login (302 al dashboard, dashboard 200) y "Acceso denegado" con el contador de intentos funcionan igual que antes, ya con `checkpoint_app`. El bloqueo tras 3 intentos también (el `UPDATE` funciona con el rol nuevo).
- `checkpoint_app`: puede leer `app_usuarios`, pero `demo_tramite` y `siget.*` responden permiso denegado; no puede borrar ni crear tablas ni crear roles.
- Las 19 pruebas de `diseno-pruebas.sql` pasan contra el esquema real (`bash ~/siget-diseno/demo.sh`), con `ROLLBACK` de los datos de prueba.
- Los 8 usuarios del checkpoint siguen intactos. Se crearon y se borraron 3 usuarios de prueba (`zz_*`).
- El único rol superusuario es `postgres`, sin contraseña y rechazado por red.

### 17.7 pgAdmin: cambio de conexión

pgAdmin se conectaba como `postgres`; ya no puede. Hay que cambiar la conexión del servidor a **usuario `pgadmin_lectura`**. Su contraseña se guardó **solo en el equipo de Jeison**, fuera del repositorio (`Desktop/respaldos-siget/credencial-pgadmin-lectura.txt`). Es de solo lectura: no sirve para escribir en la base.

### 17.8 Incidente: contraseña expuesta en una salida

Al inspeccionar `config.php`, el filtro que enmascaraba contraseñas no coincidió con la línea `DB_PASSWORD` y la contraseña **anterior** de `postgres` quedó impresa en el registro de la sesión de trabajo. Está anulada (17.5), así que no es utilizable. Lección: para mostrar un archivo de configuración se filtra por el nombre exacto de la constante o no se muestra su contenido.

### 17.9 Gotchas

- Un `tee /dev/stderr` dentro de una sustitución de comandos se traga la salida: no usarlo para mostrar resultados.
- Los campos del formulario de registro son `username`, `password` y `password2`; una prueba con otro nombre devuelve 200 sin crear nada.
- `pg_hba_file_rules` devuelve arreglos en `database` y `user_name`: hay que usar `array_to_string`.

### 17.10 Pendiente

- Activar `LOGIN` de `app_role` con `podman secret` cuando exista el backend.
- Repetir esta configuración en el PostgreSQL en contenedor (tarea 2.2) y aplicar allí el esquema con el mismo script.
- Retirar la app PHP cuando Django la reemplace.

## 18. TLS entre la aplicación y la base de datos

Fecha: 15 de octubre de 2026, tarea ZT-2 de la [matriz de cobertura de Zero Trust](./zero-trust-cobertura.md) (principio 2: toda la comunicación se asegura sin importar la ubicación de red). Ejecutado por Jeison en VM2 y VM1, con su aprobación. Se aplicó al PostgreSQL nativo; se repetirá en el contenedor (tarea 2.2).

### 18.1 Antes

La conexión entre la app y la base viajaba sin cifrar por la red interna. Se comprobó con una prueba desde VM1: `sslmode=disable` conectaba con `ssl=false`.

### 18.2 Autoridad certificadora y certificado del servidor (VM2)

CA interna propia (`SIGET CA interna`, ECDSA P-256, 5 años) y certificado del servidor (1 año) con `subjectAltName` de la IP `192.168.100.20` y `db-server`. La **clave privada de la CA queda solo en `/root/siget-ca/` (700) de VM2**, para emitir futuros certificados; la clave del servidor está en `/var/lib/pgsql/data/tls/` (600, `postgres`, contexto `postgresql_db_t`).

```bash
openssl ecparam -name prime256v1 -genkey -noout -out ca.key
openssl req -x509 -new -key ca.key -sha256 -days 1825 -subj '/O=SIGET/OU=Ciberseguridad 5 UTP/CN=SIGET CA interna' -out ca.crt
# servidor: clave, CSR y firma con la CA, con SAN IP:192.168.100.20,DNS:db-server
```

PostgreSQL (`ALTER SYSTEM`, recarga sin reinicio): `ssl = on`, `ssl_cert_file`, `ssl_key_file` y `ssl_min_protocol_version = 'TLSv1.3'`.

### 18.3 Cliente (VM1)

La CA **pública** se instaló en `/etc/pki/siget/ca.crt` (contexto `cert_t`). El `db.php` del checkpoint pasó a `sslmode=verify-full;sslrootcert=/etc/pki/siget/ca.crt`, así que el PHP verifica que el servidor es quien dice ser, no solo cifra. El `db.php` anterior se guardó en `/root/siget-backups/`.

### 18.4 Exigir TLS en la base

En `pg_hba.conf`, las reglas de `checkpoint_app` y `pgadmin_lectura` pasaron de `host` a `hostssl`:

```
host     all             postgres        192.168.100.10/32       reject
hostssl  tramites_demo   checkpoint_app  192.168.100.10/32       scram-sha-256
hostssl  all             pgadmin_lectura 192.168.100.10/32       scram-sha-256
```

Una conexión sin TLS ya no encuentra ninguna regla y es rechazada. Respaldo de la regla anterior en `/var/backups/siget/pg_hba.conf.antes-hostssl`.

### 18.5 Verificación

Prueba desde VM1 con el rol de la app (consulta `pg_stat_ssl` dentro de la propia sesión):

| Intento | Antes de `hostssl` | Después de `hostssl` |
|---|---|---|
| `verify-full` con la CA de SIGET | Conecta: `ssl=true`, TLSv1.3, `TLS_AES_256_GCM_SHA384` | Conecta: igual |
| `verify-full` sin confiar en la CA | Rechazada (certificado no verificable) | Rechazada |
| `sslmode=disable` (sin TLS) | **Conectaba** (`ssl=false`) | **Rechazada**: no hay línea en `pg_hba.conf` |

El login real de la app (registro, login, dashboard) siguió funcionando con la base exigiendo TLS. Usuario de prueba creado y borrado; los 8 usuarios reales intactos.

### 18.6 pgAdmin

La conexión de `pgadmin_lectura` ahora **debe usar SSL**: en pgAdmin, pestaña *SSL*, modo `require` (o `verify-full` con el certificado de la CA).

### 18.7 Gotchas

- `ssl` se activa con recarga (`pg_reload_conf()`), sin reiniciar PostgreSQL.
- Con `verify-full` el nombre del servidor debe estar en el `subjectAltName`; por eso el certificado incluye la IP, porque la app se conecta por IP.
- `hostssl` no rechaza explícitamente lo que no es TLS: simplemente no hay regla que lo acepte, y el error es "no hay una línea en pg_hba.conf".

### 18.8 Pendiente

- Renovar el certificado del servidor antes de su vencimiento (octubre de 2027) y definir la rotación.
- Repetir esta configuración en el PostgreSQL en contenedor y guardar la clave del servidor con `podman secret`.
- Cifrado del login HTTP (nginx con TLS): ZT-3, semana 5.

## 19. División del rol de plataforma en cinco roles y control dual

Fecha: 15 de octubre de 2026. Decisión de Jeison: un único "operador de plataforma" era un rol todopoderoso, contrario a Zero Trust (separación de funciones). Se aplicó sobre el esquema `siget` de la base nativa con la migración [`database/migraciones/002-dividir-rol-plataforma.sql`](../database/migraciones/002-dividir-rol-plataforma.sql), ejecutada como `siget_owner` y no como superusuario.

### 19.1 Los cinco roles

| Rol | Hace | No puede |
|---|---|---|
| `operador_infraestructura` | Servidores, contenedores, despliegues y parches | Ver datos de la aplicación; crear usuarios; tocar secretos |
| `operador_identidades` | Altas de coordinadores y restablecer el segundo factor | Tocar infraestructura; ver trámites; crear instituciones |
| `operador_catalogo` | Alta de instituciones y de los tipos de trámite base | Crear usuarios; tocar infraestructura |
| `operador_seguridad` | Bloquear cuentas y revocar sesiones ante incidentes | Crear cuentas; leer trámites; modificar la auditoría |
| `custodio_secretos` | Rotar contraseñas, claves y certificados | Desplegar; crear usuarios; leer datos |

El `auditor` sigue aparte. `operador_plataforma` se renombró a `operador_infraestructura`.

### 19.2 Reglas impuestas en la base

- **Un solo rol de plataforma por persona** (columna única `usuario.rol_plataforma`).
- **Quien tiene un rol de plataforma no puede tener membresías de institución, ni al revés**: dos triggers (`membresia_valida_rol_plataforma` y `usuario_valida_membresias`).
- **Control dual:** nueva tabla `siget.aprobacion` con `CHECK (aprobado_por <> propuesto_por)`: quien propone un alta (institución o coordinador) no puede aprobarla. `app_role` solo puede completar `aprobado_por`, `estado` y `resuelto_en`; no puede cambiar quién propuso.

### 19.3 Procedimiento

1. Respaldo previo (`pre-002-AAAAMMDD-HHMM.dump` en `/var/backups/siget/` de VM2).
2. Ensayo: la migración completa dentro de `BEGIN … ROLLBACK`, que confirmó que no falla y no deja cambios.
3. Aplicación con `COMMIT`.
4. Verificación: `rol_plataforma` tiene los 7 valores (ninguno, los 5 nuevos y auditor), el esquema pasó a 9 tablas y 7 triggers.

### 19.4 Verificación

Las pruebas pasaron de 19 a **24, todas contra el esquema real** (`bash ~/siget-diseno/demo.sh`). Las nuevas: 20 y 21 (un operador no recibe membresías y un funcionario no recibe rol de plataforma), 22 y 23 (nadie aprueba su propia solicitud; una segunda persona sí puede) y 24 (no se puede cambiar quién propuso). Los 8 usuarios del checkpoint siguen intactos y no quedan datos de prueba.

### 19.5 Gotcha

`ALTER TYPE … ADD VALUE` permite agregar valores a una enumeración dentro de una transacción (PostgreSQL 12 o posterior), pero **no se pueden usar en esa misma transacción**; por eso la migración no los usa y las pruebas corren en una transacción posterior.

### 19.6 Pendiente

- El control dual se aplica hoy a nivel de datos; falta que el backend lo exija en el flujo de altas.
- Definir cómo se otorga el primer rol de cada operador (arranque inicial) sin romper la separación de funciones.

## 20. Sudo de mínimo privilegio para `andy_martinez` (ZT-4)

Fecha: 15 de octubre de 2026. Aprobado por Jeison. Principio 3 de Zero Trust (acceso con el mínimo privilegio): el `NOPASSWD: ALL` de Andy en VM1 era el desvío que la [matriz de cobertura](./zero-trust-cobertura.md) tenía marcado. Podman ya estaba instalado, así que ya no necesitaba root completo.

### 20.1 Regla nueva (`/etc/sudoers.d/andy_martinez`, VM1)

```
andy_martinez ALL=(siget) NOPASSWD: ALL
andy_martinez ALL=(root) NOPASSWD: /usr/bin/journalctl --no-pager *,     /usr/bin/systemctl --no-pager status *, /usr/sbin/ausearch -m avc *,     /usr/sbin/ss -tlnp, /usr/bin/dnf check-update, /usr/bin/dnf --quiet check-update, /usr/bin/dnf info *
```

Se validó con `visudo -cf` antes de instalarla (permisos 440, root). La regla anterior se guardó en `/root/siget-backups/sudoers-andy_martinez.antes-ZT4`.

### 20.2 Verificación

- `sudo -l -U andy_martinez` lista solo esas reglas.
- Como Andy: `sudo -u siget id` funciona; `sudo whoami` y `sudo dnf install` piden contraseña (que no tiene), es decir, quedan denegados.

### 20.3 Decisiones de diseño

- Los comandos de lectura llevan `--no-pager` fijado como primer argumento: sin eso, `journalctl` y `systemctl status` abren un paginador desde el que se puede obtener una shell de root.
- Operar como `siget` es suficiente para trabajar con los contenedores del proyecto sin tocar el sistema.
- Si Andy necesita algo más, se agrega a la lista y queda en el `CHANGELOG.md`; no se vuelve a dar `ALL`.

### 20.4 Pendiente

- Aplicar el mismo criterio a cualquier compañero que reciba sudo en el futuro.
- Jeison conserva `NOPASSWD: ALL`; es la única cuenta con sudo completo, y el journal persistente registra su uso.

## 21. PostgreSQL en contenedor rootless (Podman + Quadlet)

Fecha: 20 de octubre de 2026, tareas 2.2 y 2.3 del [plan de las semanas 1 y 2](./architecture/plan-semanas-1-2.md) y parte de 2.5. Ejecutado por Jeison en VM2, con su aprobación (puerto 5433 mientras conviven las dos bases, imagen oficial fijada a 16.15). La base nativa **no se apagó**: sigue encendida, pero ya sin uso.

### 21.1 Resultado

PostgreSQL 16.15 corre en un contenedor rootless del usuario de servicio `siget`, gestionado por una unidad Quadlet, con TLS 1.3, el esquema `siget` y los datos migrados. La app PHP del checkpoint ya trabaja contra él.

| Elemento | Valor |
|---|---|
| Imagen | `docker.io/library/postgres:16.15` (oficial, 160 MB comprimida) |
| Usuario | `siget` (sin sudo, sin contraseña, sin SSH) |
| Puerto | `192.168.100.20:5433` → 5432 del contenedor; solo en la IP interna |
| Datos | Volumen `siget-pgdata` (etiqueta SELinux `container_file_t`) |
| Cifrado | TLS 1.3 mínimo; certificado y clave como `podman secret` |
| Configuración de acceso | `pg_hba.conf` propio: `local peer`, `postgres` rechazado por red, `hostssl` solo para `checkpoint_app` y `pgadmin_lectura` desde `192.168.100.10` |
| Archivos versionados | [`infra/podman/vm2-db-server/`](../infra/podman/vm2-db-server/) |

### 21.2 Procedimiento

1. **Preparar:** carpetas de `siget`, `pg_hba.conf`, unidad `siget-postgres.container` y volumen `siget-pgdata.volume` (Quadlet).
2. **Secretos con `podman secret`:** certificado y clave TLS del servidor (los mismos de la sección 18) y una contraseña de arranque aleatoria que no se mostró. Los valores nunca pasaron por argumentos ni por un archivo.
3. **Descargar la imagen y arrancar** con `systemctl --user start siget-postgres.service`.
4. **Firewall:** regla rica para `5433` solo desde `192.168.100.10`.
5. **Migrar:** volcado fresco de la base nativa (`pg_dump -Fc` y `pg_dumpall --globals-only`); los roles entraron con sus hashes (la contraseña de `checkpoint_app` no cambió), se creó la base con dueño `siget_owner` y se restauró con `pg_restore`.
6. **Verificar, cambiar la app y limpiar** (ver 21.3 y 21.4).

### 21.3 Verificación

- Dentro del contenedor: 9 tablas del esquema `siget`, 6 políticas RLS, 7 triggers, `app_usuarios` = 8, los 7 valores de `rol_plataforma` y `siget_owner` como dueño. Idéntico a la base nativa.
- Desde VM1 con el rol de la app: conecta con TLS 1.3 y `verify-full`; **el servidor ve la IP real `192.168.100.10`**, así que la regla `hostssl … 192.168.100.10/32` funciona con el modo de red del contenedor (pasta); sin TLS se rechaza.
- Login real de la app contra el contenedor: registro, login (302 al dashboard) y dashboard 200. El usuario de prueba apareció en el contenedor y no en la base nativa; se borró.
- Las **24 pruebas** de roles y permisos pasan contra el contenedor (`bash ~/siget-diseno/demo.sh`, que ahora apunta al contenedor por defecto).
- El contenedor reinició con `systemctl --user restart` y conservó los datos.

### 21.4 Zero Trust en el contenedor

- Sin contraseña para el superusuario: `ALTER ROLE postgres PASSWORD NULL`, y el secreto de arranque se quitó de la unidad y del almacén (`podman secret rm`). El superusuario solo entra por el socket local con `podman exec -u postgres` (script [`database/psql-contenedor.sh`](../database/psql-contenedor.sh)).
- No privilegiado, `no-new-privileges` activo, rootless y con SELinux de contenedor.
- El único superusuario del contenedor es `postgres`, rechazado por red.

### 21.5 Cambios en la app (VM1)

`DB_PORT` de `config.php` pasó de `5432` a `5433` (la contraseña y el rol no cambian). Se guardó una copia previa en `/root/siget-backups/`.

### 21.6 Gotchas

- `podman exec` no pasa la entrada estándar si no se usa `-i`: un volcado de roles enviado sin `-i` se pierde en silencio y la creación de la base falla con "role does not exist".
- El comodín `chmod 600 /var/backups/siget/*` falla si el directorio es 700; hay que usar `sudo bash -c "chmod 600 …/*"` (mismo gotcha de la sección 16).
- Un archivo de respaldo en `/root/siget-backups/` solo existe en VM1; en VM2 esa carpeta no existe y `cp` falla sin avisar si no se verifica.
- Con `Secret=…,type=mount` y `target=` absoluto, `uid`, `gid` y `mode` permiten que el usuario `postgres` del contenedor (999) lea la clave TLS con permisos 0600.
- `DropCapability=ALL` no se aplicó: el entrypoint de la imagen necesita `chown` y cambiar de usuario al arrancar.

### 21.7 Pendiente

- ~~Apagar la base nativa~~: hecho el 20-oct, ver 21.8.
- **pgAdmin debe apuntar al puerto 5433** (con SSL); el 5432 ya no escucha.
- Quitar del firewall la regla del puerto 5432 (hoy sin servicio detrás) y decidir si el contenedor pasa al 5432.
- `app_role` con `LOGIN` y su contraseña como `podman secret`, cuando exista el backend.
- La contraseña de `checkpoint_app` sigue en el `config.php` del PHP, no en un secreto; desaparece con el retiro del checkpoint (semana 6) *(retirado el 17-nov-2026, sección 38; el rol quedó `NOLOGIN`)*.
- Respaldo periódico del contenedor (`pg_dump` por un timer de systemd) y rotación del certificado (octubre de 2027).

### 21.8 Apagado de la base nativa

Fecha: 20 de octubre de 2026, con aprobación de Jeison. Cierra la tarea 2.3: la base viva es solo el contenedor.

```bash
sudo systemctl stop postgresql
sudo systemctl disable postgresql
```

Antes de apagar se comprobó que **no había ninguna conexión de clientes** a la nativa (0). Después:

- `postgresql` queda `inactive` y `disabled`: no arranca con el sistema. El puerto 5432 ya no escucha y el 5433 sí.
- Desde VM1, la app conecta al contenedor (`app_usuarios = 8`) y el puerto 5432 es **inalcanzable**.
- El login web responde 200. El contenedor sigue activo.
- **No se borró nada:** los datos nativos siguen en `/var/lib/pgsql/data` (64 MB), junto con los respaldos de `/var/backups/siget/`.

**Volver atrás** (solo en caso de emergencia, y los datos nuevos del contenedor no estarían en la nativa): `sudo systemctl enable --now postgresql`, y devolver `DB_PORT` a `5432` en el `config.php` de VM1.

**Gotcha:** `systemctl --user` como `siget` desde una sesión sin entorno de usuario responde "Failed to connect to bus"; hay que fijar `XDG_RUNTIME_DIR=/run/user/<uid>`, como en la sección 15.

**Pendiente de este paso:** decidir cuándo se desinstala el paquete y se borran los datos nativos (requiere aprobación explícita; hoy se conservan).

## 22. Corrección de la hora de las VMs

Fecha: 20 de octubre de 2026, con aprobación de Jeison. Hallazgo hecho al construir la imagen del backend: `tar` avisó de archivos con fecha "en el futuro".

### 22.1 Hallazgo

Los relojes de VM1 y VM2 iban **1 h 45 min atrasados** (21:26 UTC cuando eran las 23:11 UTC), aunque `timedatectl` decía "System clock synchronized: yes". No era un problema de tu equipo ni de VMware: se contrastó con **cuatro sitios independientes** (GitHub, Cloudflare, Google y Red Hat), consultados desde el PC y desde la propia VM, y todos coincidían con el PC.

**Causa:** la red del laboratorio bloquea casi todo el NTP público (UDP 123 a Cloudflare y TCP 4460 de NTS agotaron el tiempo, y todas las fuentes `pool` figuraban sin respuesta). La única que contestaba, `154.6.3.7` (estrato 4), tenía la hora equivocada, y `chrony` se fiaba de ella.

**Por qué importa:** los sellos de la auditoría, los vencimientos de los plazos (SLA), la vigencia del MFA (15 minutos), los tokens JWT y la validez de los certificados dependen del reloj. Una auditoría con la hora mal pone en duda justo la promesa del sistema: la evidencia confiable.

### 22.2 Corrección

La fuente de hora fiable disponible es el anfitrión (el PC de Jeison) a través de VMware:

```bash
sudo dnf install -y open-vm-tools
sudo systemctl enable --now vmtoolsd
sudo vmware-toolbox-cmd timesync enable
sudo systemctl disable --now chronyd      # se fiaba de la fuente con hora mala
```

### 22.3 Verificación

- La hora de ambas VMs saltó +1 h 45 min y quedó a **1 o 2 segundos** del PC y de GitHub.
- Tras el salto: PostgreSQL responde con la hora correcta, el contenedor sigue activo (sin reiniciarse), `sshd`, `firewalld`, `tailscaled`, `httpd` y `php-fpm` activos y el login web responde 200.
- Un salto **hacia adelante** es el seguro: los certificados siguen vigentes y no se repiten marcas de tiempo.

### 22.4 Limitación (declarada)

Las VMs dependen ahora de que el **PC anfitrión tenga la hora correcta**. Si el PC se desfasa, las VMs lo siguen. Con una red que permita NTP público, lo correcto sería volver a `chrony` con NTS (`time.cloudflare.com`).

### 22.5 Gotchas

- `timedatectl` dice "synchronized: yes" aunque la fuente esté mal: significa que sigue a su fuente, no que la fuente sea correcta. Hay que contrastarla con una referencia externa.
- Un solo servidor de hora alcanzable es un punto único de fallo de confianza: no se puede detectar que miente.
- Contrastar la hora con la cabecera HTTP `Date` de varios sitios HTTPS es un método rápido y sin NTP: `curl -sI https://github.com | grep -i ^date`.

### 22.6 Pendiente

- Los registros anteriores al 20-oct (auditoría de prueba, journal, `dnf history`) llevan la hora atrasada: no hay datos reales de trámites afectados.
- Decidir una fuente de hora definitiva cuando el servidor se despliegue fuera de este laboratorio.

## 23. Backend en contenedor y prueba contra la base real

Fecha: 20 de octubre de 2026, parte de las tareas 1.6 y 2.5 del [plan](./architecture/plan-semanas-1-2.md) y ZT-6 de la [matriz de Zero Trust](./zero-trust-cobertura.md).

### 23.1 Qué se hizo

- **Modelos** de las 9 tablas del esquema `siget` (`managed = False`: la base es la autoridad; Django no crea ni migra nada).
- **Contexto RLS** (`apps/nucleo/contexto.py`): tras permitir el PDP, se fija `app.usuario_id` y `app.instituciones` solo para la transacción (`set_config(..., true)`); con `ATOMIC_REQUESTS` el contexto muere al terminar la petición.
- **Imagen** del backend (`backend/Containerfile`, UBI 9 con Python 3.12, usuario sin privilegios, 1,16 GB), construida por `siget` en VM1. No contiene secretos.
- **`app_role` con LOGIN** (migración [`003-login-app-role.sql`](../database/migraciones/003-login-app-role.sql)): sin superusuario, sin `BYPASSRLS`, límite de 20 conexiones y contraseña aleatoria. Regla `hostssl` propia en `pg_hba.conf`.
- **Secretos como `podman secret`** en VM1: `siget-db-app-password`, `siget-django-key` y `siget-ca`. Ningún valor pasó por argumentos ni quedó en un archivo.

### 23.2 Verificación contra la base real

Desde un contenedor de VM1, como `app_role`, por TLS 1.3 con `verify-full`:

- **`verificar_esquema`:** los 9 modelos coinciden con las tablas reales (columnas incluidas).
- **`verificar_integracion`:** 15 de 15 pasos a través del ORM, en una transacción que se revierte: conexión sin superusuario y por TLS; RLS por institución (el funcionario del MOP ve solo lo del MOP, la ciudadana solo lo propio, otra institución no ve la auditoría); la base escribe la auditoría en la misma transacción; transición inválida rechazada; ni el ORM ni la base dejan modificar la auditoría ni borrar trámites; `app_role` no se sube a un rol de plataforma; y el contexto no sobrevive a la transacción. Después de la prueba no quedó ningún dato.

```bash
sudo -H -u siget bash -lc 'cd /tmp && export XDG_RUNTIME_DIR=/run/user/$(id -u) && podman run --rm \
  --secret siget-db-app-password,mode=0444 --secret siget-django-key,mode=0444 --secret siget-ca,mode=0444 \
  -e SIGET_DB_PASSWORD_FILE=/run/secrets/siget-db-app-password \
  -e SIGET_SECRET_KEY_FILE=/run/secrets/siget-django-key \
  -e SIGET_DB_SSLROOTCERT=/run/secrets/siget-ca \
  localhost/siget-backend:dev python manage.py verificar_integracion'
```

### 23.3 Incidente: el login del checkpoint cayó unos minutos

La migración 003 hizo `REVOKE ALL ON DATABASE … FROM PUBLIC`. Los permisos de conexión **no viajaron con `pg_restore`** al migrar al contenedor: hasta entonces la app del checkpoint funcionaba solo porque `PUBLIC` tenía acceso. Al quitarlo, `checkpoint_app` quedó sin `CONNECT` y el login respondió **HTTP 500** ("permission denied for database"). Se detectó con la prueba de login, se devolvió `CONNECT` a `checkpoint_app`, `pgadmin_lectura` y `siget_owner`, y se verificó el flujo completo (302 al dashboard, 8 usuarios intactos). La migración 003 ahora concede `CONNECT` a los cinco roles. Lección: al quitar `PUBLIC`, conceder primero y verificar después con un login real.

### 23.4 Gotchas

- Una vista "que no toca la base" **sí abre una conexión** con `ATOMIC_REQUESTS = True`. `/salud/` se exentó con `@transaction.non_atomic_requests`; así responde aunque la base esté caída.
- Los permisos a nivel de base de datos (`GRANT CONNECT`) no se restauran con `pg_restore` si la base se crea con `createdb`.
- Con `psql -f` por ruta de archivo, un `cat` que falla por permisos no detiene el script: se envió por la entrada estándar y se comprobó el estado real, no el mensaje del script.
- Las comillas dobles en SQL son identificadores: las cadenas llevan comillas simples.

### 23.5 Pendiente

- Servicio permanente del backend: unidad Quadlet con `gunicorn` y `nginx` en el mismo pod, con TLS en el borde (ZT-3).
- Autenticación (Argon2, JWT corto, MFA TOTP) y vistas con el motor de acceso conectado.
- Cargar el catálogo inicial de instituciones y trámites.

## 24. nginx con TLS 1.3 y el backend como servicio permanente (pod `siget`)

Fecha: 20 de octubre de 2026, tarea ZT-3 de la [matriz de Zero Trust](./zero-trust-cobertura.md) (principio 2: toda la comunicación se asegura) y parte de la decisión D2 del plan (puertos altos para los contenedores rootless). Ejecutado por Jeison en VM1, con su aprobación.

### 24.1 Resultado

Un pod rootless `siget` del usuario de servicio `siget`, gestionado por Quadlet, con dos contenedores. **Solo `nginx` está expuesto**; el backend escucha únicamente dentro del pod.

| Pieza | Detalle |
|---|---|
| Pod `siget` | Publica `8443` (HTTPS) y `8080` (redirige a HTTPS). Archivos en [`infra/podman/vm1-app-backend/`](../infra/podman/vm1-app-backend/) |
| `siget-nginx` | `registry.access.redhat.com/ubi9/nginx-126:1-1777855212` (UBI 9, 116 MB comprimida), TLS 1.3, sin root, sistema de archivos de solo lectura, `DropCapability=ALL` |
| `siget-backend` | `localhost/siget-backend:dev` con `gunicorn` en `127.0.0.1:8000` **dentro del pod**, solo lectura, `DropCapability=ALL` |
| Secretos | `siget-nginx-crt` y `siget-nginx-key` (nginx); `siget-db-app-password`, `siget-django-key` y `siget-ca` (backend). Nada en el repositorio ni en las imágenes |
| Firewall | `8443/tcp` y `8080/tcp` abiertos en VM1 |
| Acceso | `https://192.168.159.137:8443` (red del anfitrión) o `https://100.104.206.118:8443` (Tailscale) |

El checkpoint PHP estuvo en Apache (puerto 80) hasta su retiro el 17-nov-2026 (sección 38): por eso nginx usa los puertos altos 8443 y 8080.

### 24.2 Certificado de nginx

La clave privada se generó **en VM1 y pasó directo a un `podman secret`**: el archivo se destruyó con `shred` y nunca salió de la VM. Solo viajó la solicitud de firma (pública) a la CA de VM2, que emitió un certificado de 1 año con `subjectAltName` de `192.168.159.137`, `192.168.100.10`, `100.104.206.118`, `127.0.0.1`, `app-backend` y `localhost`. La CA pública está en [`infra/pki/siget-ca.crt`](../infra/pki/siget-ca.crt).

**Huella SHA-256 de la CA** (para verificarla antes de instalarla en un equipo; instrucciones en [`infra/pki/README.md`](../infra/pki/README.md)):

```
F4:F4:15:F6:E5:4F:93:A7:77:7B:83:16:E3:97:87:17:31:AB:3B:08:6B:88:B9:C4:AD:77:C7:78:AD:8A:CC:E0
```

### 24.3 Configuración de seguridad de nginx

- **TLS 1.3 únicamente** (TLS 1.2 recibe el aviso "protocol version"), sin tickets de sesión.
- **Cabeceras:** `Strict-Transport-Security` (1 año), `Content-Security-Policy` (`default-src 'self'; frame-ancestors 'none'`), `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy` y `Cross-Origin-Opener-Policy`. nginx es la **única fuente**: descarta las que repite Django.
- **Solo los métodos que usa la API** (el resto responde 405) y `server_tokens off`.
- **Límite de tasa** de 20 peticiones por segundo por origen, con ráfaga de 40.
- **HTTP (`8080`)** no sirve contenido: responde 301 a HTTPS.
- `client_max_body_size` de 10 MB y plazos cortos de cabecera y cuerpo.

### 24.4 Verificación (desde el PC contra `https://192.168.159.137:8443`)

| Prueba | Resultado |
|---|---|
| Certificado con la CA interna | HTTP 200 `{"estado":"ok"}`, verificación correcta |
| Cliente sin confiar en la CA | Rechazado (curl 60) |
| TLS 1.3 / TLS 1.2 | Negocia TLS 1.3 con `TLS_AES_256_GCM_SHA384`; TLS 1.2 rechazado |
| Cabeceras de seguridad | Las siete presentes, **una sola vez cada una** |
| `http://…:8080/salud/` | 301 a `https://…:8443/salud/` |
| `Host` falso (`evil.example.com`) | HTTP 400 (rechazado por Django) |
| `/api/tramites/`, `/admin/`, `/.env`, `/salud/../etc/passwd` | HTTP 404, sin revelar nada |
| `TRACE` y `DELETE` | HTTP 405 |
| Ráfaga de 150 peticiones simultáneas | 132 con 200 y **18 con 429** |
| Puerto 8000 desde fuera | Sin conexión (el backend solo escucha dentro del pod) |
| Denegaciones de SELinux | Ninguna |
| Checkpoint PHP (Apache :80) | Sigue en 200 *(retirado el 17-nov-2026, sección 38)* |
| `podman kill siget-backend` | El servicio vuelve solo en segundos (`Restart=always`) |

### 24.5 Gotchas

- **`curl` en Windows (Schannel) falla con una CA privada** con "the revocation status is unknown" (código 60): hay que usar `--ssl-no-revoke`. Es un problema del cliente, no del servidor; los navegadores no lo sufren una vez instalada la CA.
- Con el sistema de archivos de solo lectura hay que dar escritura explícita donde hace falta: `Tmpfs=/tmp` para ambos, `Tmpfs=/var/log/nginx` para nginx y `HOME=/tmp` para `gunicorn`, que escribe un socket de control en su carpeta personal.
- Si Django y nginx agregan la misma cabecera, sale duplicada. Se resolvió con `proxy_hide_header` en nginx.
- Un archivo montado por `Volume=` (como `nginx.conf`) se debe actualizar escribiendo sobre el mismo archivo (`tee`), no reemplazándolo (`sed -i` crea otro archivo y el contenedor sigue viendo el antiguo).
- Un pod rootless publica los puertos a través de `pasta`: el proceso que escucha en el host es `pasta`, no `nginx`.

### 24.6 Pendiente

- **Todavía no hay interfaz ni API de trámites detrás de nginx**: solo `/salud/`. Cuando existan las vistas, nginx servirá también el frontend (React).
- El login del checkpoint PHP sigue por HTTP (Apache, puerto 80) hasta su retiro en la semana 6 *(se retiró el 17-nov-2026, sección 38; el puerto 80 está cerrado)*.
- Pasar a los puertos 80 y 443 cuando se retire Apache (por ejemplo, con `net.ipv4.ip_unprivileged_port_start` o una redirección de firewalld).
- Renovar el certificado de nginx antes de octubre de 2027.
- La imagen del backend se llama `:dev` y se construye a mano en VM1; falta fijarla por versión o resumen y automatizar la construcción.

## 25. Autenticación del backend (login, MFA y sesiones)

Fecha: 20 de octubre de 2026, parte de la tarea ZT-5 de la [matriz de Zero Trust](./zero-trust-cobertura.md) (principio 6). Diseño en [`2026-10-20-autenticacion-design.md`](./superpowers/specs/2026-10-20-autenticacion-design.md). Ejecutado por Jeison en VM2 y VM1.

### 25.1 Qué se hizo

- **Migración 004** ([`database/migraciones/004-autenticacion.sql`](../database/migraciones/004-autenticacion.sql)) aplicada en la base real, con respaldo previo: columnas del segundo factor y del bloqueo en `usuario`, tabla `sesion` (el refresco solo como hash) y tabla `evento_seguridad` de solo inserción (dos triggers). `app_role` recibió solo lo necesario: no puede borrar eventos ni tocar `rol_plataforma`.
- **Módulo `apps/autenticacion/`:** registro, login con Argon2, TOTP con el secreto cifrado, tokens de acceso de 10 minutos y de refresco de un solo uso, reautenticación escalonada, bloqueo por intentos y registro de eventos de seguridad.
- **Secretos nuevos** en VM1 como `podman secret`: `siget-jwt-key` y `siget-mfa-key` (clave Fernet), generados al vuelo sin mostrarse. La unidad `siget-backend.container` los monta.
- **Imagen reconstruida** y pod reiniciado con el código nuevo.

### 25.2 Verificación

Desde un contenedor de VM1, como `app_role`, por TLS 1.3, contra la base real:

- `verificar_esquema`: **11 de 11** tablas coinciden con los modelos.
- `verificar_integracion`: **15 de 15** pasos (RLS, triggers, auditoría, permisos).
- `verificar_autenticacion`: **47 de 47** pasos, en una transacción que se revierte y con el reloj controlado. No quedó ningún dato.
- Además, **188 pruebas unitarias** en el PC.

A través de `nginx` con TLS: `/salud/` 200; `/auth/yo/` sin token 401 con `WWW-Authenticate`; `GET` sobre el login 405; login con un usuario inexistente, respuesta genérica 401; cuerpo que no es JSON 415; refresco sin la cabecera anti-CSRF 403; contraseña débil 400.

### 25.3 Errores encontrados y corregidos en el camino

1. **Dígitos Unicode en el código MFA.** `"１２３４５６"` (ancho completo) pasa `isdigit()` y hace fallar a `hmac.compare_digest` con `TypeError`: cualquiera podía provocar un error 500 en el login, sin que se contara el intento. Ahora se exige `isascii()`. Lo detectó una prueba unitaria.
2. **Contraseñas débiles que la política dejaba pasar:** `passwordpassword` y `qwertyuiopasdf`. La lista de Django solo compara contraseñas exactas; ahora se detectan repeticiones de una palabra común y secuencias de teclado o alfabeto. Lo detectaron las pruebas.
3. **Tokens "del futuro".** La librería de JWT comparaba `iat` con el reloj real, lo que rechaza tokens válidos si el reloj se ajusta (como pasó con las VMs). Ahora se valida con el reloj inyectado y una tolerancia de 120 segundos.
4. **La prueba de integración se rompía a mitad del recorrido** ("an error occurred in the current transaction"). Causa: DRF marca la transacción para revertirla (`set_rollback`) al lanzar una excepción de API, y mi arnés corre todo dentro de una transacción exterior. No era un fallo del código de producción, pero confirmó dos decisiones de diseño: las vistas de autenticación son `non_atomic_requests` y las decisiones del PDP se guardan por una conexión aparte.

### 25.4 Gotchas

- `str.isdigit()` acepta dígitos de otros alfabetos; para códigos numéricos hay que comprobar también `isascii()`.
- Con `ATOMIC_REQUESTS = True`, DRF revierte la transacción de la petición ante cualquier excepción de API (401, 403, 429): todo lo que deba sobrevivir a un rechazo (contadores, eventos, decisiones) necesita otra transacción u otra conexión.
- Los registros de seguridad son inalterables: **las pruebas de integración no deben escribir datos reales** (por eso corren en una transacción que se revierte); un evento escrito de verdad ya no se puede borrar.
- El `tail` de un registro largo oculta el principio del error: para depurar, guardar la salida completa y leer desde la primera traza.
- Un `with transaction.atomic()` dentro de otro es un punto de guardado: un error dentro revierte solo el interior, siempre que la excepción se capture **fuera** del bloque.

### 25.5 Pendiente

- Recuperación de contraseña (no hay servidor de correo en el laboratorio) y procedimiento del primer rol de cada operador.
- Pantallas del frontend: login, enrolamiento del segundo factor (código QR a partir de la URI) y reautenticación.
- Decisión de Jeison sobre el MFA obligatorio u opcional del ciudadano.
- Rotación de las claves JWT y Fernet.
- Conectar `PermisoPDP` a las vistas de trámites y de auditoría.

## 26. API de trámites y catálogo

Fecha: 20 de octubre de 2026. Primera API de negocio del backend; conecta el PDP (ABAC) con las vistas y con la base (RLS). Ejecutado por Jeison en el PC, VM1 y VM2.

### 26.1 Qué se hizo

- **Migraciones aplicadas** ([`005-catalogo-inicial.sql`](../database/migraciones/005-catalogo-inicial.sql), [`006-historial-solicitante.sql`](../database/migraciones/006-historial-solicitante.sql)): 6 instituciones y 6 tipos de trámite con su plazo (SLA); política RLS para que el solicitante vea el historial de sus propios trámites.
- **Endpoints** (todos exigen token con scope completo): `GET/POST /tramites/`, `GET /tramites/<id>/`, `POST /tramites/<id>/estado/`, `POST /tramites/<id>/reasignar/`, `GET /tramites/<id>/historial/`, `GET /catalogo/instituciones/`, `GET /catalogo/tipos-tramite/?institucion=`.
- **Defensa en capas por petición:** autenticación y sesión vigente → contexto RLS fijado (`app.usuario_id`, `app.instituciones`) → decisión del PDP (también las negadas quedan registradas, por una conexión aparte) → la base valida de nuevo las transiciones y escribe la auditoría en la misma transacción.
- **Lo ajeno no existe:** un trámite que la persona no puede ver responde 404, igual que uno inexistente.
- **Qué se muestra depende de quién mira:** la ciudadanía ve institución, estado y fechas; el personal además los identificadores y el detalle interno.
- **Auditoría de rutas** (prueba unitaria): falla si alguna vista es pública fuera de `salud`, `registro`, `login` y `refresh`.
- Módulo nuevo `apps/nucleo/errores.py`: el cuerpo de un acceso denegado conserva los tipos reales.

### 26.2 Verificación

Desde un contenedor de VM1, como `app_role`, contra la base real, en una transacción que se revierte:

- `verificar_esquema`: **11 de 11**.
- `verificar_tramites`: **47 de 47** pasos (visibilidad por rol e institución, conflicto de interés, segundo factor vencido, saltos de estado, reasignación, historial, decisiones registradas, sin superusuario). No quedó ningún dato.
- **239 pruebas unitarias** en el PC.
- Por nginx con TLS: `/tramites/` y `/catalogo/instituciones/` sin token responden 401.

### 26.3 Errores encontrados y corregidos

1. **Booleanos convertidos en texto.** DRF convierte a texto los valores del `detail` de una excepción: `reautenticacion_sugerida` llegaba como `"True"` (y `"False"` sería verdadero para una interfaz). Se creó `AccesoDenegado` y un manejador de excepciones que devuelve el cuerpo con sus tipos reales.
2. **Historial desordenado.** Los eventos de una misma transacción comparten `now()`, así que `creado_en` no ordena; se ordena por `id`.
3. **Prueba que no veía las denegaciones.** El arnés escribía las decisiones en la conexión principal, que DRF revierte al responder 403. Ahora se capturan en memoria y se verifica que producción use una conexión distinta en autocommit.
4. **Importación circular** al poner el manejador: DRF carga los permisos por defecto al importar `rest_framework.views`; la importación en `errores.py` es diferida.

### 26.4 Pendiente

- Plazos en días hábiles (hoy días calendario), vencimiento y escalamiento automático (temporizador de systemd).
- Documentos adjuntos y notificaciones.
- Frontend (React): lista, detalle e historial.

## 27. Interfaz web (React), módulos por rol y cuentas de demostración

Fecha: 21 de octubre de 2026. Guion de la demostración en [`demo-guion.md`](./demo-guion.md).

### 27.1 Qué se hizo

- **Interfaz (`frontend/`)**: React 18 + Vite, JavaScript y CSS propios (sin estilos en línea, porque la CSP de nginx es `default-src 'self'`). Pantallas: inicio de sesión con código del segundo factor, creación de cuenta, enrolamiento del segundo factor con código QR, inicio con los módulos del rol, mis trámites, iniciar un trámite, bandeja y supervisión con filtros, detalle con historial y acciones, equipo, «Mi seguridad» y «Acceso a trámites». El token de acceso vive solo en memoria; el de refresco, en la cookie HttpOnly.
- **Servida por nginx** desde una carpeta de solo lectura (`/home/siget/frontend`, montada en el contenedor). Solo `/`, `/index.html` y `/assets/` entregan archivos; las rutas `auth|tramites|catalogo|equipo|salud` van al backend y **todo lo demás responde 404**.
- **Módulos por rol** (`apps/autorizacion/modulos.py`): `/auth/yo/` devuelve el menú de cada persona. Es solo ayuda visual: el PDP y la base siguen decidiendo en cada petición.
- **`/equipo/`**: personal de las instituciones que la persona coordina o supervisa (PDP + segundo factor reciente para el coordinador).
- **`sembrar_demo`**: 13 cuentas, una por rol, con segundo factor ya enrolado, y 5 trámites de ejemplo creados y movidos **por la API real** (PDP, RLS y auditoría reales). Es idempotente y tiene un modo `--ensayo` que se revierte. Las credenciales salen una sola vez por la salida del comando y se guardan solo en `demo-local/` (ignorado por git).

### 27.2 Verificación

- `verificar_tramites`: **51 de 51** contra la base real; **252 pruebas unitarias** en el PC.
- Recorrido por HTTPS a través de nginx con las 13 cuentas (login con TOTP, módulos, listas): cada rol ve exactamente los suyos; los 6 roles de plataforma reciben 403 en trámites.

### 27.3 Hallazgo corregido: el coordinador veía trámites

El recorrido mostró que la coordinadora de una institución listaba sus trámites. La causa: el contexto de la RLS (`app.instituciones`) se armaba con **todas** las membresías y la política deja ver las filas de esas instituciones; el PDP la dejaba pasar por ser también ciudadana (la lista se evalúa sobre «lo propio»). Ahora solo cuentan las instituciones donde la persona es funcionaria o supervisora. `verificar_tramites` incluye el caso (el coordinador ve 0 trámites y recibe 404 en uno concreto).

### 27.4 Gotchas

- Un `add_header` dentro de un `location` de nginx **anula** las cabeceras de seguridad definidas en el `server`; para el caché se usa `expires`.
- Reiniciar `siget-backend` y `siget-nginx` a la vez detiene el pod (`BindsTo`): se detienen todos y se levantan en orden (pod, backend, nginx).
- Python 3.14 verifica de forma estricta la CA interna y la rechaza porque no trae `keyUsage`: hay que reemitirla (pendiente); los navegadores no lo exigen.
- El refresco de sesión es de un solo uso: el cliente serializa las renovaciones y la interfaz no usa `StrictMode` (duplicaría el efecto de arranque y revocaría la sesión).
- El navegador integrado del entorno de desarrollo no llega a las VMs: la interfaz se probó por API y con el modo de ejemplo (`?mock`); el recorrido visual con las cuentas reales lo hace una persona.

### 27.5 Pendiente

- Consolas de los operadores de plataforma y del auditor; registro de decisiones del PDP visible para el auditor. *(Actualización 24-nov-2026: las cinco consolas de plataforma y la del auditor ya existen, secciones 28 y 34.)*
- Recuperación de contraseña, rotación de claves, reemisión de la CA, plazos en días hábiles y escalamiento automático.
- Suspender las cuentas de demostración tras la presentación.

### 27.6 Cómo desplegar la interfaz

```bash
cd frontend && npm install && npm run build          # en el PC
tar -czf /tmp/fe.tgz -C frontend dist                # copiar a VM1 y, como root, reemplazar /home/siget/frontend
```
Después copiar `nginx.conf` y `siget-nginx.container` si cambiaron, `systemctl --user daemon-reload` y arrancar el pod (ver 27.4).

## 28. Consola de auditoría (lectura con un rol propio de la base de datos)

Fecha: 21 de octubre de 2026. Es el módulo «Auditoría» del rol `auditor`.

### 28.1 Qué se hizo

- **Migración 007** ([`007-auditor-login.sql`](../database/migraciones/007-auditor-login.sql)): `auditor_role` pasa a poder conectarse (límite de 5 conexiones) y recibe `SELECT` **solo** sobre `id`, `username` y `rol_plataforma` de las personas. Sigue sin ser superusuario ni BYPASSRLS. Su contraseña se generó al vuelo (nunca se mostró), se fijó con `ALTER ROLE` y vive como `podman secret` `siget-db-auditor-password` en VM1. `pg_hba.conf` de VM2 recibió su línea (`hostssl`, solo desde la red interna, `scram-sha-256`).
- **Conexión propia** `DATABASES["auditoria"]` en Django: la consola lee como `auditor_role`, no como `app_role`. Aunque el backend tuviera un error o se comprometiera por otra vía, esta vía **no puede escribir, alterar ni borrar** nada.
- **API** (`/auditoria/…`, solo lectura): `resumen/`, `decisiones/` (filtros: resultado, política, acción, persona), `seguridad/` y `tramites/`, todas paginadas. El PDP exige rol `auditor`, nivel de aseguramiento 3 y segundo factor reciente. Solo se piden columnas concretas: ni siquiera es posible leer hashes ni secretos.
- **Quién audita al auditor:** cada consulta pasa por el PDP y queda registrada como una decisión más (`consultar_decisiones`).
- **Interfaz:** resumen con gráfico de decisiones por política (permitidas y negadas), personas con más denegaciones, y listados con filtros y paginación.

### 28.2 Verificación

- `verificar_auditoria`: **34 de 34** contra la base real. Incluye lo que importa: la conexión de auditoría **es negada** al insertar o alterar decisiones, borrar eventos, alterar o leer trámites, leer hashes, secretos TOTP y sesiones, crear personas y borrar tablas (cada intento corre en una transacción que siempre se revierte).
- API: 401 sin token; 403 para ciudadanía, funcionarios, operadores, un auditor con nivel 2 y uno con segundo factor vencido (con la sugerencia de reautenticar); filtros inválidos o con inyección, 400; ninguna respuesta contiene hashes ni secretos.
- **274 pruebas unitarias** en el PC.

### 28.3 Gotchas

- Un `DROP TABLE` de quien no es dueño falla con «must be owner», no con «permission denied»: las pruebas de rechazo deben aceptar ambos mensajes.
- Al pedir filas por `select_related` Django lee **todas** las columnas de la tabla unida; como `auditor_role` solo ve tres columnas de `usuario`, la consola usa `values()` con columnas explícitas.
- El orden del contenedor sigue siendo detener todo y levantar pod, backend y nginx en ese orden.

### 28.4 Pendiente

- Exportar el registro (CSV firmado) y búsquedas por rango de fechas.
- Alertas sobre patrones (muchas denegaciones de una persona, reuso de tokens).
- Que `siget-postgres` registre también las conexiones de `auditor_role` (log del servidor).

## 29. Rediseño de la interfaz: «el Canal»

Fecha: 21 de octubre de 2026. Primer paso del frente de frontend (ver [`organizacion-backend-frontend.md`](./organizacion-backend-frontend.md)).

### 29.1 Qué se hizo

- **Sistema de diseño propio** (`frontend/src/estilos/`): tokens de color, tipografía, forma y sombra; modo claro y oscuro; componentes (botones, campos, insignias, tablas, plazo, esqueletos, estados vacíos, avisos, modal, pestañas, indicadores, tablero) y estructura (acceso en dos paneles, menú lateral agrupado, barra superior con ruta). Tipografía autohospedada (Archivo, Public Sans, IBM Plex Mono; OFL).
- **Pieza firma: el recorrido por esclusas** en el detalle del trámite y en la pantalla de acceso.
- **Pantallas renovadas:** acceso y alta del segundo factor; inicio con «Requiere tu atención»; mis trámites con indicadores y búsqueda; nuevo trámite en dos pasos con resumen; bandeja y supervisión con filtros, búsqueda y **tablero kanban**; detalle con línea de tiempo, confirmación de estados finales y reasignación con nombres; equipo; «Mi seguridad» como credencial con la **ventana del segundo factor**; acceso a trámites como respuesta HTTP real; auditoría con gráfico por política.
- **Calidad de uso:** esqueletos de carga, estados vacíos con mensaje útil, avisos, diálogos de confirmación, enlace «Saltar al contenido», foco visible, `prefers-reduced-motion`, responsive hasta móvil.
- **Modo de ejemplo para desarrollo** (`?mock`, `src/mock.js`): permite ver cada pantalla por rol sin VM ni credenciales; **no entra en el build de producción** (se comprueba con `grep` en `dist/`).

### 29.2 Verificación

- `npm run build` limpio; sin estilos ni scripts en línea; sin el modo de ejemplo en `dist/`.
- Recorrido visual por rol con el modo de ejemplo en escritorio (claro y oscuro) y en móvil.
- En VM1: la SPA, el CSS y las fuentes se sirven con el tipo MIME correcto (`font/woff2`) y el recorrido por API de todas las cuentas sigue igual.

### 29.3 Hallazgo corregido

El resumen de auditoría se quedaba en esqueleto para siempre cuando el segundo factor del auditor estaba vencido: retornaba antes de pintar el modal de reautenticación. Lo encontró el modo de ejemplo; ahora el modal se pinta también durante la espera.

### 29.4 Gotchas

- Con la CSP `default-src 'self'` no hay `style=`: el progreso del plazo usa `<progress>`, los anillos y gráficos usan atributos SVG, y las posiciones animadas de la boya son clases CSS.
- Las fuentes caen un instante al respaldo (`font-display: swap`): no es un fallo.
- El servidor de desarrollo de Vite debe reiniciarse después de instalar paquetes.

### 29.5 Pendiente

- Pruebas del frontend (ESLint, Vitest, Playwright) y revisión de contraste AA con herramienta.
- Ilustraciones propias para cada estado vacío, atajos de teclado, impresión del trámite, internacionalización.
- Repetir el recorrido visual con las cuentas reales (esta pasada fue con datos de ejemplo).

## 30. Pruebas automáticas del frontend, roles y permisos, y segundo factor

Fecha: 21 de octubre de 2026.

### 30.1 Pruebas automáticas del frontend

- **Vitest + Testing Library + jest-axe + ESLint** (`npm run verificar` = lint + pruebas + build). **113 pruebas** en 6 archivos (128 con el simulador, ver sección 31) (`frontend/src/pruebas/`):
  - `api`: el token vive solo en memoria; el refresco lleva la cabecera anti-CSRF y es único aunque fallen varias peticiones a la vez; un 401 se renueva y se repite; `pideReautenticar` solo acepta un booleano verdadero.
  - `comun`: plazos, estados (las transiciones de ayuda coinciden con el contrato) y agrupación del menú.
  - `ui`: las esclusas describen cada estado a los lectores de pantalla; avisos, confirmaciones, tema.
  - `pantallas`: **qué ve y qué puede hacer cada rol** (menús, trámites visibles, reautenticación, estados finales con confirmación, conflicto de interés, reasignar solo para el supervisor, auditoría, login y alta del segundo factor) más **accesibilidad con axe** en las pantallas clave.
  - `permisos`: matriz, base de datos y MFA, apoyadas en una **captura real** de la política y de PostgreSQL (`src/mock-datos/`).
  - `seguridad`: lee el código fuente y falla si alguien usa `style=`, `dangerouslySetInnerHTML`, `eval`, recursos de otros orígenes, guarda el token en el navegador, deja claves escritas o importa el simulador fuera de desarrollo.
- **Mutaciones:** se rompieron a propósito 9 cosas críticas (cabecera CSRF, refresco único, booleano de reautenticación, confirmación de estados finales, selector de reasignar, conflicto de interés, descripción de las esclusas, módulos desconocidos, estilo en línea): **las 9 se detectan**. La primera pasada dejó una viva (la prueba del conflicto de interés miraba un botón que nunca aparece en estado «Pendiente») y se corrigió.
- **CI** (`frontend-ci.yml`): lint, pruebas, build, y que el simulador no llegue a `dist/`.
- Lo que las pruebas destaparon: un `<aside>` sin nombre duplicado (accesibilidad), nombre de hook incorrecto (`usarConsulta`) y el estado del simulador compartido entre pruebas.

### 30.2 Roles, permisos y módulos (transparencia)

- **`/politicas/matriz/`** (`apps/autorizacion/matriz.py`): la matriz rol × acción **sale de evaluar el PDP real** con una persona y un recurso de ejemplo por cada caso; marca qué acciones exigen segundo factor reciente (la misma persona con el factor vencido se niega) y comprueba que **ningún rol puede todo** (no existe un superusuario: el que más puede, el supervisor, hace 6 de 18 acciones). 20 pruebas, incluida una que demuestra que se detectaría un rol «todopoderoso».
- **`/politicas/base-de-datos/`**: los privilegios reales de cada rol de PostgreSQL por tabla (`has_table_privilege`), con RLS, disparadores y atributos del rol (ninguno es superusuario ni omite la seguridad por filas).
- **Pantalla «Roles y permisos»**: roles y módulos (con «tu rol» marcado), matriz interactiva (cada celda explica la política que decidió; alterna entre «en su ámbito» y «fuera de su ámbito»), base de datos por rol, y las cinco capas de defensa.
- **Módulos nuevos para todas las personas:** «Segundo factor (MFA)» y «Roles y permisos» (junto a «Mi seguridad», en el grupo «Seguridad y permisos»).
- `verificar_politicas` contra la base real: **30 de 30** (los privilegios mostrados coinciden con PostgreSQL).
- **Hallazgo honesto:** `siget_owner` (dueño de las tablas) tiene `UPDATE/DELETE` sobre el registro **por ser dueño**; lo que lo vuelve inalterable es que no puede iniciar sesión y que los disparadores de solo inserción rechazan el cambio incluso para él. La pantalla lo explica en lugar de esconderlo.

### 30.3 Segundo factor (MFA) para demostrar

- **Pantalla «Segundo factor (MFA)»:** estado y ventana de 15 minutos, cómo funciona en 6 pasos (secreto cifrado, TOTP, verificación, anti-repetición, bloqueo, reautenticación escalonada), quién lo exige, y **una prueba en vivo**: verificar el código real de la cuenta y **reenviar el mismo código**, que el servidor rechaza (no se puede reutilizar). Incluye la **actividad de seguridad propia** (`/auth/actividad/`: inicios de sesión, verificaciones, fallos).
- Advertencia en pantalla: tres códigos incorrectos bloquean la cuenta 5 minutos.

### 30.4 Gotchas

- `has_any_column_privilege` no admite `DELETE` (solo SELECT, INSERT, UPDATE y REFERENCES): lo encontró `verificar_politicas`.
- Una prueba que busca un texto en un componente debe mirar algo que **realmente aparezca** en ese estado (si no, la prueba pasa en vacío y la mutación sobrevive).
- El `mock.js` y sus datos solo deben existir en desarrollo: el CI busca marcas exclusivas del simulador en `dist/`.

### 30.5 Pendiente

- Playwright (recorrido real contra las VMs) y revisión de contraste AA con herramienta.
- Simulador de decisiones («¿qué pasaría si…?») sobre la matriz y exportación de la matriz a PDF/CSV para el informe.

## 31. Simulador de «qué pasaría si…»

Fecha: 21 de octubre de 2026. Pestaña «¿Qué pasaría si…?» dentro de «Roles y permisos».

### 31.1 Qué es

Se arma una situación (rol, acción y solo las circunstancias que importan para esa acción) y **el PDP real** responde qué pasaría, por qué y qué lo cambiaría. No es una copia de las reglas: la decisión sale de `decidir()`, el mismo motor que usa la plataforma.

- **Veredicto** con la política que decidió y su explicación.
- **Cómo se evaluó:** la traza regla por regla (primero las que anulan, luego las que permiten; se detiene en la primera que decide).
- **Qué lo cambiaría:** los cambios de una sola variable que invertirían el resultado («se permitiría si tuviera un segundo factor reciente», «se negaría si la cuenta estuviera bloqueada»), con un botón «Probarlo».
- **12 escenarios** que enseñan cada protección: aprobar con normalidad, otra institución, conflicto de interés, segundo factor vencido, trámite asignado a un compañero, saltarse un paso, un rol de plataforma que quiere ver un trámite, cuenta bloqueada, control dual, coordinación que quiere ver un trámite, auditor sin nivel 3 y una ciudadana que mira lo ajeno.

### 31.2 Seguridad

- Endpoint `POST /politicas/simular/` (`apps/autorizacion/simulador.py`): **puro** (no consulta la base) y **no registra decisiones**: es hipotético y no debe ensuciar la auditoría inalterable (comprobado contra la base real: `decision_pdp` 74 → 74).
- Entrada **estrictamente validada** con listas cerradas; un rol que llega como lista o un booleano como nivel se rechazan con 400, no con un error del servidor.
- Solo autenticación (scope completo) y límite de tasa: es información de las reglas, no datos de nadie.

### 31.3 Verificación

- **53 pruebas** del simulador (348 en el backend), incluida una **propiedad**: en un barrido de más de 3 000 combinaciones de rol, acción y circunstancias, **la traza siempre termina con la misma decisión y la misma política que `decidir()`**; si alguien tocara el motor y la traza se desfasara, la prueba falla. También: validación, cada protección, alternativas y que un fallo del PDP se traduce en denegación.
- `verificar_politicas` contra la base real: **38 de 38** (incluye 401 sin token, 400/415 ante entradas inválidas y que no registra decisiones).
- **15 pruebas** de la pantalla (128 en el frontend), apoyadas en **respuestas reales capturadas** de producción (`src/mock-datos/simulador.json`), con accesibilidad (axe).

### 31.4 Hallazgos corregidos

1. Un `rol` enviado como lista hacía fallar la validación con `TypeError` (un 500 en la API): ahora se comprueba el tipo antes de buscar en el conjunto.
2. Al cambiar de rol, el simulador arrastraba circunstancias que nadie había elegido (por ejemplo, «otra persona» como solicitante para la ciudadanía): ahora solo se conserva lo que la persona **tocó**.
3. Una expectativa equivocada de prueba aclaró una regla: ver el propio trámite SÍ se permite (como ciudadano); el conflicto de interés aplica al **gestionarlo**.

### 31.5 Pendiente

- Exportar la traza de un escenario (para el informe) y guardar escenarios propios.
- Comparar dos roles lado a lado sobre la misma situación.

## 32. Ensayo de la demostración

Fecha: 21 de octubre de 2026. Herramientas en [`demo/`](../demo/README.md); guion en [`demo-guion.md`](./demo-guion.md).

### 32.1 Qué se hizo

- **Ensayo automático** (`demo/ensayo.py`): recorre por HTTPS (nginx, TLS 1.3) los pasos del guion con las cuentas reales y su código TOTP. Comprueba la preparación (hora de VM1 frente al PC, certificado y su vencimiento, TLS 1.3, cabeceras, rutas que deben dar 404 y 401, archivos de la interfaz), el recorrido de Ana, Fabio, Saúl, Félix, Carla, Ines y Aldo, el segundo factor con su anti-repetición, la matriz, la base de datos, el simulador y el cierre de sesión. Las escrituras las hace sobre trámites nuevos.
- **Resultado: 55 de 55 comprobaciones correctas**, antes y después de los ajustes de abajo.
- **Estado de la infraestructura** al ensayar: ambas VMs sanas (pods y servicios activos, disco 5–9 %, memoria holgada), hora sincronizada (0,1 s de diferencia), certificado vigente hasta el 20-10-2027, y las VMs arrancaron solas tras el encendido (autoarranque verificado). **El CI de GitHub corrió y pasó** (backend y frontend, en push y en PR); el PR 6 (`develop → main`) es fusionable.

### 32.2 Hallazgos

1. **El guion decía algo que no ocurre.** Prometía que al cambiar el estado de un trámite aparecía «Confirma que eres tú», pero el código con el que se inicia sesión ya cuenta como segundo factor reciente (15 minutos), así que no aparece justo después de entrar. El guion ahora lo explica y ofrece tres formas de mostrarlo (simulador, esperar o acortar la ventana con `SIGET_MFA_RECIENTE_MINUTOS`).
2. **El «15 minutos» estaba escrito a mano** en la matriz, el simulador y la interfaz, mientras el PDP real lee la configuración: si alguien cambiaba la ventana, **la pantalla habría mentido**. Ahora la ventana viaja desde el servidor (`mfa_ventana_minutos` en `/auth/yo/`, `ventana_minutos` en la matriz y el simulador) y `verificar_politicas` comprueba que coincidan (39 de 39). 6 pruebas nuevas del backend (354) y 2 del frontend (130).
3. **Un código TOTP no se acepta dos veces:** un segundo script con la misma cuenta en el mismo intervalo recibe 401 (la protección que se muestra en la demo). Los scripts esperan al siguiente intervalo.
4. **Pendientes de la VM:** ambas tienen un reinicio por actualizaciones pendiente; se hace después de la presentación.
5. **No hay respaldos automáticos** de la base en contenedor: el último volcado era del 20-oct 18:39, anterior a las cuentas de demostración, y la base viva ya tenía 14 personas, 11 trámites, 129 decisiones y 114 eventos de seguridad (8,8 MB). Perderla obligaría a resembrar con **contraseñas y códigos nuevos**. Se hizo un respaldo manual verificado el 21-oct 22:42 (`demo-20261021-2242.dump` y `demo-globals-…sql` en `/var/backups/siget/`, 38 objetos legibles con `pg_restore --list`, copia en el PC fuera del repositorio con el mismo SHA-256):
   ```bash
   # en VM2, como jeison_vasquez
   SELLO=$(date +%Y%m%d-%H%M)
   sudo bash -c "cd /tmp; sudo -H -u siget env XDG_RUNTIME_DIR=/run/user/1009 podman exec -u postgres siget-postgres pg_dump -Fc -d tramites_demo > /var/backups/siget/demo-$SELLO.dump"
   sudo bash -c "cd /tmp; sudo -H -u siget env XDG_RUNTIME_DIR=/run/user/1009 podman exec -u postgres siget-postgres pg_dumpall --globals-only > /var/backups/siget/demo-globals-$SELLO.sql"
   sudo chown postgres:postgres /var/backups/siget/demo-*$SELLO*; sudo chmod 600 /var/backups/siget/demo-*$SELLO*
   ```
   **Pendiente:** un `systemd timer` diario con retención y copia fuera de la VM, y una **prueba de restauración** (hoy el respaldo se verifica por lectura, no restaurándolo).

### 32.3 Gotchas

- El segundo script de despliegue no encuentra los archivos de configuración porque el primero los borra al terminar: no sobrescribe nada (el shell aborta la redirección antes de ejecutar `tee`), pero conviene copiarlos de nuevo.
- Antes de culpar al servidor por un 401 en el login, comprobar si el código del segundo factor ya se usó en ese intervalo.

## 33. Sesiones, registro completo, bloqueo progresivo, respaldos y endurecimiento (22 de octubre de 2026)

Fecha: 22 de octubre de 2026, el día de la demostración. Cada cambio de las VM se aprobó antes y se aplicó con respaldo previo; el detalle de cada hallazgo está en [`revision-seguridad-2026-10-22.md`](./revision-seguridad-2026-10-22.md) y el estado de la base en [`estado-base-de-datos.md`](./estado-base-de-datos.md).

### 33.1 Cierre de sesión por inactividad y duración máxima

- La interfaz avisa a los 9 minutos («¿Sigues ahí?») y cierra a los 10, revocando la sesión en el servidor. Durante el aviso el movimiento no cancela el cierre.
- El servidor no confía en el navegador: rechaza renovar un refresco con más de 15 minutos (`SIGET_REFRESH_MAX_EDAD_SEGUNDOS`, evento `sesion_cerrada_por_inactividad`) y **cada renovación hereda el vencimiento** de la sesión original (antes sumaba 8 horas más: una sesión podía prolongarse sin límite). Sin migración. Política pura en `backend/apps/autenticacion/politica_sesion.py`.
- Recargar la página devuelve siempre al Inicio (la vista solo vive en memoria).
- Los límites de tasa usan una caché en archivos compartida entre los 3 procesos de gunicorn (hallazgo H-4).
- Despliegue: `git archive` del backend → `ejecutar-comando.sh verificar_autenticacion` (reconstruye la imagen y prueba contra la base real) → `desplegar.sh` (interfaz y reinicio ordenado del pod).

### 33.2 Acceso en dos pasos y registro completo

- Pantalla de acceso: usuario y contraseña; solo si el servidor acepta la contraseña pide el código (la respuesta `mfa_requerido` se da únicamente con contraseña válida, así que no delata quién tiene segundo factor).
- **Migración 008** (`perfil`): nombre, apellidos, cédula, fecha de nacimiento, provincia, ciudad y correo. Cédula cifrada (Fernet) y con huella HMAC, con claves derivadas por HKDF; solo `app_role` lee e inserta; sin `UPDATE` ni `DELETE`; el auditor no la ve. Cuenta y perfil en una sola transacción; duplicados responden 409 genérico.
- **Migración 009**: `pgadmin_lectura` era miembro de `pg_read_all_data` (leía hashes de contraseñas y de tokens); ahora tiene `SELECT` explícito solo sobre lo no sensible.
- Aplicadas como superusuario del contenedor por el socket local, con respaldo previo: `cat 00X.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1`.

### 33.3 Bloqueo progresivo

3 fallos (contraseña o código) bloquean 5 minutos; el siguiente bloqueo, 15; los demás, 60. El escalón se calcula con los eventos `cuenta_bloqueada` desde el último `login_ok` (memoria de 24 h), sin columnas nuevas. Un inicio de sesión correcto reinicia la escalera. `verificar_autenticacion` lo prueba con el reloj controlado.

### 33.4 Respaldos automáticos con prueba de restauración

`infra/podman/vm2-db-server/respaldo/` → `siget-respaldo.timer` (02:30 diario, `Persistent=true`) y `siget-respaldo.sh`: `pg_dump` + roles, comprueba las tablas, **restaura en una base desechable y compara con la viva**, huella SHA-256, retención de 14 días (mínimo 3; los manuales `pre-*` no se tocan), archivos 600 en carpeta 700. Estado: `systemctl list-timers siget-respaldo.timer`; si el último falló, `systemctl is-failed siget-respaldo.service` dice `failed`. Pendiente: copia fuera de VM2.

### 33.5 Endurecimiento aplicado

SSH en las dos VM (`/etc/ssh/sshd_config.d/00-siget-endurecimiento.conf`: sin root, sin X11, 3 intentos; validado con `sshd -t`, recarga sin cortar sesiones y reconexión probada). PostgreSQL con `log_connections` y `log_disconnections` activos (`ALTER SYSTEM` + `pg_reload_conf()`).

### 33.6 Verificación

`verificar_autenticacion` 71 de 71 contra la base real; `verificar_politicas` 39 de 39; ensayo 59 de 59 contra producción; 415 pruebas del backend y 141 del frontend; `pip-audit` y `npm audit` sin vulnerabilidades.

### 33.7 Gotchas

- Los archivos del repositorio mezclan finales de línea (CRLF/LF): al editar con scripts hay que respetar el existente, o los reemplazos multilínea no coinciden.
- Un `dnf updateinfo` sin `--assumeno` por SSH pide confirmación y se traga el resto del script.
- `tar` en Git Bash interpreta `C:` como un host remoto: usar `--force-local`.
- Ver la plataforma nueva en `https://…:8443`; el puerto 80 sigue siendo el checkpoint PHP antiguo *(retirado el 17-nov-2026, sección 38)*.


## 34. Consolas de plataforma, control dual y recuperación de contraseña (22 de octubre de 2026)

### 34.1 Qué se construyó

Backend en `backend/apps/plataforma/` (modelos, `servicio.py`, `vistas.py`, `secretos.py`), recuperación pública en `backend/apps/autenticacion/restablecimiento.py` y `servicio.py`, interfaz en `frontend/src/Plataforma.jsx`. Detalle de las rutas en [`api.md`](./api.md). Las consolas reutilizan las acciones del PDP (`proponer_alta`, `aprobar_alta`, `restablecer_mfa`, `bloquear_cuenta`, `revocar_sesion`, `rotar_secretos`, `administrar_infraestructura`): no cambió la matriz de permisos.

### 34.2 Migración 010 y despliegue

Respaldo previo (`systemctl start siget-respaldo.service`), después `cat database/migraciones/010-plataforma-y-restablecimiento.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1` en VM2. En VM1: `ejecutar-comando.sh` con `verificar_plataforma`, `verificar_autenticacion` y `verificar_politicas` (79, 71 y 39 pasos), y `desplegar.sh`. **`nginx.conf` ahora incluye `plataforma`** en la lista de prefijos que llegan al backend. Ojo: `desplegar.sh` copia la unidad del repositorio y devuelve la inactividad a 10 minutos; para la demo se vuelve a poner `SIGET_INACTIVIDAD_MINUTOS=2`.

### 34.3 Operadores adicionales

El control dual necesita dos personas por rol: `sembrar_demo` creó `irene.identidades` y `camilo.catalogo` (sus credenciales viven solo en `demo-local/`).

### 34.4 Verificación

`verificar_plataforma` recorre contra la base real (en una transacción que se revierte): quién entra a cada consola, el ciclo completo del código (emisión, hash en la base, uso, reuso, vencimiento a los 16 minutos, mensajes idénticos), la separación de funciones, el control dual en el motor y en la base, bloqueos, secretos de solo inserción, infraestructura con TLS 1.3, privilegios de la base por rol y los eventos de seguridad. El ensayo de la demo (`demo/ensayo.py`, sección 10) repite lo no destructivo contra producción: **86 de 86**.

### 34.4b Gestión del equipo (migración 011)

Respaldo previo y `cat database/migraciones/011-equipo-institucion.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1`. Backend: `apps/identidad/equipo.py` y las vistas de `/equipo/<institucion>/miembros/…`. Verificación: `verificar_equipo` (51 pasos) más regresión de todas las demás. El manager `Membresia.objects` filtra las revocadas: **todo código nuevo que decida accesos debe usarlo** (no `Membresia.todas`).

### 34.5 Gotchas

- Una anotación de Django no puede llamarse igual que una relación inversa del modelo (`sesiones`): daba un 500.
- El límite de inicios de sesión (10 por minuto por IP) corta un ensayo con muchas cuentas: el script espera un minuto antes de la sección 10.
- Una corrida interrumpida del ensayo deja una propuesta pendiente; el script la rechaza al empezar.

## 35. Plazos en días hábiles y escalamiento automático (PT-3)

**Qué cambia.** Los trámites nuevos vencen en días hábiles de Panamá (sin fines de semana ni los feriados de `siget.feriado`, ver [`feriados-panama.md`](./feriados-panama.md)). Cada hora, un temporizador de systemd en VM1 ejecuta `manage.py escalar_vencidos`. Ese comando marca `escalado_en` en los trámites abiertos que superaron su fecha límite y escribe un evento `escalamiento` en la auditoría. La supervisión los ve con el filtro «Escalados».

**Mínimo privilegio.** El temporizador se conecta como `escalador_role`, que solo puede `EXECUTE` sobre `siget.escalar_vencidos()`: no lee ni escribe ninguna tabla, no es superusuario y no salta la seguridad por filas. Su contenedor recibe solo dos secretos (`siget-db-escalador-password` y `siget-ca`) y usa `config.settings_escalador`, que se niega a arrancar si le llegan las claves reales de Django, JWT o el segundo factor. `app_role` no puede ejecutar el escalamiento ni escribir `escalado_en`.

### 35.1 Aplicar (Jeison)

1. **Respaldo** de la base (sección 32.2) y migración 012 aplicada.
2. VM2: `database/psql-contenedor.sh < database/migraciones/013-plazos-y-escalamiento.sql`.
3. VM2: fijar la contraseña de `escalador_role` sin mostrarla (`\password escalador_role` en psql) y agregar a `pg_hba.conf` la línea de `escalador_role` desde VM1 con `hostssl` y `scram-sha-256`, igual que `auditor_role`. Después, `SELECT pg_reload_conf();`.
4. VM2: correr las pruebas, que terminan en `ROLLBACK`: `database/psql-contenedor.sh < database/pruebas-escalamiento.sql`. Todas deben decir `PASA`.
5. VM1, como `siget`: crear el secreto `siget-db-escalador-password` con la misma contraseña (`podman secret create … -`, leyendo de la entrada estándar).
6. VM1: reconstruir la imagen del backend, copiar `siget-escalar.service` y `siget-escalar.timer` a `~/.config/systemd/user/` y luego `systemctl --user daemon-reload && systemctl --user enable --now siget-escalar.timer`.
7. Comprobar: `systemctl --user start siget-escalar.service && journalctl --user -u siget-escalar -n 5` muestra `escalar_vencidos: N trámite(s) escalado(s)`. Después correr `verificar_tramites` y el ensayo.

### 35.2 Volver atrás

`systemctl --user disable --now siget-escalar.timer` detiene el escalamiento sin tocar datos. La columna y la tabla pueden quedarse; los eventos `escalamiento` ya escritos son inalterables, como toda la auditoría.

### 35.3 Registro de la aplicación (12 de noviembre de 2026)

1. VM2: respaldo con `systemctl start siget-respaldo.service`, restauración verificada (`tramites_demo-20261112-165343.dump`). Las migraciones 011 y 012 ya estaban aplicadas.
2. VM2: ensayo de la migración 013 junto con sus pruebas, en una sola transacción terminada en `ROLLBACK` (10 de 10, sin dejar nada). Después se aplicó de verdad y se repitieron las pruebas: 10 de 10.
3. VM2: línea de `escalador_role` en `/home/siget/config/pg_hba.conf` (respaldo: `pg_hba.conf.respaldo-2026-11-12`). **Ojo:** el archivo está montado en el contenedor por inodo. Si se reemplaza el archivo, por ejemplo con `install`, el contenedor sigue viendo el viejo y `pg_reload_conf()` no alcanza: hay que reiniciar `siget-postgres.service`, que reaplica la etiqueta `:Z`. El archivo debe quedar en `644` para que lo lea el usuario `postgres` del contenedor.
4. Contraseña de `escalador_role`: se generó en VM2 (`openssl rand`), se fijó con `ALTER ROLE` por la entrada estándar de psql (con `log_statement = none`) y se pasó por una tubería SSH a `podman secret create siget-db-escalador-password -` en VM1. Nunca se mostró ni se guardó en un archivo.
5. VM1: imagen del backend reconstruida con las correcciones del análisis (PR #7) y PT-3 combinadas (respaldo: `siget-backend:respaldo-2026-11-12`). Antes de construir se normalizaron los finales de línea a LF. Se crearon `~/.config/systemd/user/siget-escalar.{service,timer}` y se activó el temporizador. La primera corrida escaló 41 trámites vencidos.
6. `verificar_tramites` 63 de 63 y `verificar_autenticacion` 84 de 84 contra la base real.
7. VM1: interfaz desplegada (compilada con el PR #7 y PT-3 combinados, 194 de 194 pruebas). Se respaldó `/home/siget/frontend` en `frontend.respaldo-2026-11-12` y se reemplazó **solo el contenido** (`find -mindepth 1 -delete` y copiar). El directorio conserva su inodo, así que nginx no necesita reiniciarse, y `chcon -R --reference=/home/siget/frontend` aplica a los archivos nuevos la etiqueta `container_file_t` del contenedor. Se comprobó que el bundle servido contiene la marca y el filtro «Escalados».

## 36. Registro configurable e invitaciones (PT-2)

**Qué cambia.** `SIGET_REGISTRO` (en `siget-backend.container`) decide cómo se crean las cuentas: `abierto` (por defecto), `invitacion` o `cerrado`. Con invitación, el operador de identidades emite códigos desde su consola («Invitaciones para crear cuenta») y los entrega por un canal externo. `SIGET_AVISO_DEMOSTRACION=true` muestra el aviso de «demostración académica» en todas las pantallas. `SIGET_INVITACION_DIAS` (1 a 30, 7 por defecto) fija la vigencia de cada invitación.

### 36.1 Aplicar

1. VM2: respaldo (sección 32.2) y migración 014 (`database/psql-contenedor.sh < database/migraciones/014-invitaciones.sql`).
2. VM1: reconstruir la imagen del backend y la interfaz y desplegarlas. Si se cambia el modo, agregar `Environment=SIGET_REGISTRO=invitacion` (y, si corresponde, `Environment=SIGET_AVISO_DEMOSTRACION=true`) a `siget-backend.container`, `systemctl --user daemon-reload` y reiniciar el backend.
3. Comprobar: `curl https://…:8443/auth/configuracion/` devuelve el modo, y `verificar_plataforma` pasa con los pasos de invitaciones.

**Volver atrás:** quitar la variable (vuelve a `abierto`) y reiniciar el backend. La tabla `invitacion` puede quedarse.

### 36.2 Registro de la aplicación (12 de noviembre de 2026)

1. VM2: respaldo verificado (`tramites_demo-20261112-171700.dump`, 15 tablas), ensayo de la migración 014 con 4 comprobaciones en una transacción que terminó en `ROLLBACK`, y después la migración real.
2. VM1: backend e interfaz construidos con el PR #7, PT-3 y PT-2 combinados (respaldos `siget-backend:respaldo-2026-11-12b` y `frontend.respaldo-2026-11-12b`). Modo `abierto`: `GET /auth/configuracion/` devuelve `{"registro":"abierto","aviso_demostracion":false}`.
3. Verificación contra la base real: `verificar_plataforma` 91 de 91 (incluye los 12 pasos de invitaciones), `verificar_tramites` 63 de 63 y `verificar_autenticacion` 84 de 84.
4. **Para usar `ejecutar-comando.sh` desde Windows:** el paquete del código debe llevar finales de línea LF (`.py`, `Containerfile`, `requirements*.txt`); conviene armarlo con `git archive` o normalizándolo antes de subirlo. Si no, la imagen se construye con CRLF.

## 37. Documentos adjuntos (PT-8)

**Qué cambia.** Las personas adjuntan PDF, PNG o JPEG a sus trámites. Los archivos se guardan **cifrados con AES-256-GCM** en el volumen `siget-documentos` de VM1, montado en `/datos` dentro del backend; el resto del contenedor sigue siendo de solo lectura. La base solo tiene los metadatos (migración 015).

### 37.1 Aplicar

1. VM2: respaldo y migración 015 (`database/psql-contenedor.sh < database/migraciones/015-documentos.sql`).
2. VM1, como `siget`: crear la clave de documentos **sin mostrarla**: `head -c 32 /dev/urandom | base64 | podman secret create siget-docs-key -`.
3. VM1: copiar `siget-documentos.volume` y `siget-backend.container` a `~/.config/containers/systemd/`, reconstruir la imagen del backend y la interfaz, `systemctl --user daemon-reload` y reiniciar el backend.
4. Comprobar con `verificar_tramites` (sección de documentos) y adjuntar un PDF desde la interfaz.

**Importante:** sin `siget-docs-key` los archivos no se pueden descifrar. La clave se respalda **aparte** de los archivos (nunca en el mismo lugar) y su rotación se registra en la consola de secretos. El respaldo de VM1 debe incluir el volumen `siget-documentos`.

**Volver atrás:** volver al `siget-backend.container` anterior y reiniciar. La carga responde `503` mientras no haya clave. La tabla y el volumen pueden quedarse.

### 37.2 Registro de la aplicación (12 de noviembre de 2026)

1. VM2: respaldo verificado (`tramites_demo-20261112-174700.dump`, 16 tablas), ensayo de la migración 015 con 4 comprobaciones terminado en `ROLLBACK`, y después la migración real.
2. VM1: la clave `siget-docs-key` se generó con `head -c 32 /dev/urandom | base64 -w0 | podman secret create siget-docs-key -` (nunca se mostró). **Pendiente: respaldarla fuera de VM1**, separada de los archivos.
3. **La unidad del backend en producción tenía `Environment=SIGET_INACTIVIDAD_MINUTOS=2`, que no está en el repositorio** (ajuste de la demo, rama `chore/inactividad-demo`). La unidad nueva se armó sobre la de producción agregando solo las líneas de PT-8; la anterior quedó en `/home/siget/siget-backend.container.respaldo-2026-11-12c`. Antes de copiar cualquier unidad del repositorio, compararla con la de producción.
4. Backend e interfaz con el PR #7, PT-3, PT-2 y PT-8 combinados (respaldos `siget-backend:respaldo-2026-11-12c` y `frontend.respaldo-2026-11-12c`). Dentro del contenedor: el volumen `/datos` pertenece al usuario 1001 (opción `U`) y se puede escribir; el resto sigue de solo lectura; la clave está montada. Se probó un cifrado y descifrado real con la clave y el volumen de producción, sin dejar rastro.
5. `verificar_tramites` 77 de 77, `verificar_plataforma` 91 de 91, `verificar_autenticacion` 84 de 84 y ensayo 101 de 101.

## 38. Retiro del checkpoint PHP, pgAdmin web y puerto 80 (PT-13, 17 de noviembre de 2026)



El checkpoint PHP (`/gestion/`) y pgAdmin 4 web (`/pgadmin4/`, primer intento de checkpoint) los servía Apache en el puerto 80 de VM1, **por HTTP sin cifrar** y abiertos a toda la red. SIGET no usa ninguno de los dos (nginx en 8443 y 8080) y el registro de accesos de Apache estaba vacío desde el 16-nov. Aprobado por Jeison.

### 38.1 Qué se hizo

1. **Estado previo** (`docs/sdlc/evidencia/13_puerto80_antes`): Apache escuchando en `*:80`, `httpd` y `php-fpm` activos y habilitados, servicio `http` en el cortafuegos; `/gestion/login.php` respondía 200 y `/pgadmin4/` 302.
2. **Respaldo** en `/root/respaldo-pt13-2026-11-17/` (700, archivos 600): `checkpoint-apache-php-pgadmin.tar.gz` con `/var/www/html/gestion`, `/etc/httpd`, `/etc/php.ini`, `/etc/php.d`, `/etc/php-fpm.conf`, `/etc/php-fpm.d` y `/var/lib/pgadmin` (80 entradas; SHA-256 `78af6703…30cdef`), y `cortafuegos-antes.txt`.
3. `sudo systemctl disable --now httpd php-fpm`.
4. `sudo firewall-cmd --permanent --remove-service=http && sudo firewall-cmd --reload`. Quedan `ssh`, `dhcpv6-client`, 8080/tcp y 8443/tcp.
5. **VM2:** `ALTER ROLE checkpoint_app NOLOGIN` (no tenía sesiones abiertas). La contraseña que guardaba `config.php` ya no sirve para entrar a la base. El rol y sus permisos se conservan (el diseño de roles y `verificar_equipo` lo nombran).
6. **Verificación** (`13_puerto80_despues`): el 80 no responde, `https://…:8443/salud/` 200, `verificar_tramites` 77/77, `verificar_plataforma` 91/91, `verificar_autenticacion` 84/84 y ensayo 101/101.

Los paquetes (`httpd`, `php-fpm`, `pgadmin4-*`, `python3-mod_wsgi`) **no se desinstalaron**: quedan apagados. Desinstalarlos es un paso aparte, después de la entrega.

### 38.2 Volver atrás (solo si hiciera falta)

```bash
sudo systemctl enable --now php-fpm httpd
sudo firewall-cmd --permanent --add-service=http && sudo firewall-cmd --reload
# VM2, con database/psql-contenedor.sh:
psql-contenedor.sh -d tramites_demo -c "ALTER ROLE checkpoint_app LOGIN"
```

Si faltara algún archivo: `sudo tar xzf /root/respaldo-pt13-2026-11-17/checkpoint-apache-php-pgadmin.tar.gz -C /` y `sudo restorecon -R /var/www/html /etc/httpd`.

### 38.3 Copia de `siget-docs-key` fuera de VM1

El mismo día se sacó una copia de la clave de documentos al equipo anfitrión, en una carpeta fuera de todo repositorio y con permisos solo para el administrador. El valor viajó de `podman secret inspect --showsecret` directo al archivo, sin mostrarse, y se comprobó con la huella SHA-256 que la copia es idéntica (45 bytes). **Pendiente:** una segunda copia fuera del PC anfitrión (memoria USB cifrada o gestor de contraseñas), porque las VMs corren en ese mismo equipo. Para restaurarla: `podman secret create siget-docs-key <archivo>` como `siget` (ver la sección de documentos, rama `feature/backend-documentos`).

## 39. Derechos sobre los datos personales y aviso de privacidad: aplicar la migración 016 (PT-15)

**Estado: aplicado en producción el 24 de noviembre de 2026** (registro en 39.10).

### 39.1 Qué cambia y en qué orden hay que aplicarlo

La migración [`016-derechos-datos.sql`](../database/migraciones/016-derechos-datos.sql) agrega tres columnas a `perfil` (`actualizado_en`, `aviso_version`, `aviso_leido_en`), un trigger que sella `actualizado_en`, el permiso `UPDATE (correo, provincia, ciudad)` de `app_role` sobre `perfil` y la tabla `solicitud_derecho` (con su trigger, sus grants mínimos y `REVOKE` para `pgadmin_lectura`, `auditor_role` y `checkpoint_app`). Los números 013 a 015 existen en otras ramas: **no** se renumera la 016 salvo que dos migraciones choquen.

**La base va primero, el código después.** El backend nuevo lee las columnas nuevas de `perfil`: sin la migración, el backend nuevo falla; en cambio el backend viejo sigue funcionando con la base ya migrada (las columnas nuevas admiten `NULL` y la tabla nueva no la toca nadie). Por eso: migrar, verificar y recién entonces reconstruir y desplegar.

### 39.2 Respaldo previo, verificado

En VM2: `systemctl start siget-respaldo.service` (hace `pg_dump` + roles, **restaura en una base desechable y compara con la viva**, ver 33.4) y comprobar que terminó bien (`systemctl is-failed siget-respaldo.service` no debe decir `failed`; mirar el último archivo en `/var/backups/siget/` y su huella SHA-256). Además, un respaldo manual con sello `pre-016`, que la retención de 14 días no borra:

```bash
sudo -u postgres pg_dump -Fc -d tramites_demo -f /var/backups/siget/pre-016-tramites_demo-AAAAMMDD-HHMM.dump
```

No seguir si el respaldo no se pudo restaurar. Los archivos tienen permisos 600 y **no van al repositorio** (llevan hashes de contraseña y datos personales).

### 39.3 Ensayo con `ROLLBACK`

Se ejecuta la migración completa dentro de una transacción que se revierte, para comprobar que no falla y no deja cambios. La migración trae su propio `COMMIT;`, así que el ensayo la envuelve sin él:

```bash
sed '$d' database/migraciones/016-derechos-datos.sql > /tmp/016-ensayo.sql   # sin el COMMIT; final
echo 'ROLLBACK;' >> /tmp/016-ensayo.sql
cat /tmp/016-ensayo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
```

Debe terminar en `ROLLBACK` sin errores. Después, confirmar que no quedó nada: `\d siget.solicitud_derecho` debe responder que la relación no existe y `\d siget.perfil` no debe mostrar las columnas nuevas.

### 39.4 Migración real

```bash
cat database/migraciones/016-derechos-datos.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
```

Es una sola transacción: o queda todo o nada. Comprobar de inmediato, **con un login real de `app_role`** (regla del README de migraciones) y no solo como superusuario:

- `\dp siget.perfil`: el permiso `UPDATE` de `app_role` aparece solo para `correo`, `provincia` y `ciudad`.
- `\dp siget.solicitud_derecho`: `app_role` con `r` (SELECT), `a` (INSERT) y `w` solo por columnas; ningún permiso para `pgadmin_lectura`, `auditor_role` ni `checkpoint_app`; ningún `d` (DELETE) para nadie.
- `select count(*) from siget.perfil where aviso_version is not null;` debe dar `0`: los perfiles existentes quedan sin constancia del aviso (no se inventa).
- El login de `app_role` sigue funcionando (el checkpoint PHP y su rol `checkpoint_app` están retirados desde el 17-nov-2026, sección 38: no hay que comprobarlos).

Marcar la migración como aplicada (fecha) en `database/migraciones/README.md`.

### 39.5 Reconstrucción y verificaciones (VM1)

Con la base ya migrada, en VM1: `ejecutar-comando.sh` reconstruye la imagen con el código nuevo y corre cada comando contra la base real (todos se revierten y no dejan datos):

1. `verificar_esquema`: el modelo `SolicitudDerecho` y las columnas nuevas de `Perfil` coinciden con la base.
2. `verificar_autenticacion`: incluye el registro con aviso, la corrección con segundo factor, la exportación, las solicitudes, el trigger y los grants por columna (el paso que antes decía que el perfil «no se puede modificar» ahora comprueba que **solo** correo, provincia y ciudad se pueden modificar).
3. `verificar_plataforma`: la consola de solicitudes del operador de identidades.
4. `verificar_politicas` (el simulador ahora lista 25 acciones) y el resto (`verificar_tramites`, `verificar_equipo`, `verificar_auditoria`, `verificar_integracion`) como regresión.

Si algún paso falla, **no desplegar**: revisar primero si es un problema del paso o del permiso en la base. Después, `desplegar.sh` (interfaz y reinicio ordenado del pod; ojo: devuelve la inactividad a 10 minutos, ver 34.2).

### 39.6 Qué hacer si algo sale mal

- **La migración falla:** al ser una transacción no queda nada a medias; se corrige el motivo y se repite el ensayo.
- **Ya se aplicó pero hay que volver atrás:** el backend viejo funciona con la base nueva, así que basta con no desplegar el código nuevo (o volver a la imagen anterior). Revertir la base es la última opción y se hace restaurando el respaldo `pre-016`, **perdiendo todo lo posterior**: avisar antes. No se hace `DROP` a mano en producción.
- **Una solicitud queda sin responder más de 10 días hábiles:** aparece como vencida en la consola de identidades; es un incumplimiento de plazo de la ley, no un fallo técnico. Responderla cuanto antes y anotarlo.

### 39.7 Cómo se atiende una cancelación (lo que NO se borra)

La consola solo registra la respuesta: **no borra ni modifica nada**. Los trámites y su historial son expediente público con conservación obligatoria y **no se borran**, tampoco a pedido de la persona; el registro de seguridad y el de auditoría son inalterables por diseño y no llevan cédula, correo ni nombre. Lo que sí puede suprimirse o anonimizarse es lo que no tiene esa obligación (por ejemplo, los datos de contacto del perfil cuando no queden trámites en curso). Si corresponde hacerlo, lo ejecuta una persona autorizada con un procedimiento aparte y con respaldo previo, y la respuesta a la solicitud dice exactamente qué se hizo y qué no, y por qué.

### 39.8 Gotchas

- Actualizar un perfil con `Perfil.save()` falla en producción (`permission denied`): `save()` escribe todas las columnas y solo hay `UPDATE` sobre tres. Hay que usar `Perfil.objects.filter(...).update(correo=..., provincia=..., ciudad=...)`.
- `actualizado_en` lo sella la base con la hora de **inicio de la transacción** (`now()`), no la de la aplicación.
- El plazo de 10 días hábiles usa `sumar_dias_habiles` de PT-3: salta fines de semana y los feriados de la tabla `feriado`, en hora de Panamá. Si la tabla no tiene los feriados del año siguiente, el plazo sale más corto que el legal: mantener `docs/feriados-panama.md` al día.
- `GET /auth/mis-datos/` devuelve la cédula **enmascarada** (últimos 3 caracteres); la completa solo sale en `/auth/mis-datos/exportar/`, que exige segundo factor reciente. Ambas respuestas son `no-store` y nunca deben ir a un registro (log) ni a una herramienta de monitoreo.
- La 016 pone triggers `BEFORE INSERT`: una solicitud nace siempre `recibida`, sin respuesta y con `vence_en` entre 10 y 30 días; un perfil nace con `actualizado_en` NULL y con `aviso_leido_en` de la hora de la base. Si una inserción manual falla con «El plazo de respuesta debe vencer entre 10 y 30 dias», es esa regla. Solo un operador de identidades puede ser `respondida_por`, y `respondida_en` lo fija la base (no hay `UPDATE` sobre esa columna).

### 39.9 Riesgos aceptados

- **Sin seguridad por filas (RLS) en `perfil` ni en `solicitud_derecho`**: la separación entre personas la impone la aplicación (PDP y consultas siempre sobre la propia cuenta) y los `GRANT` por columna, no la base. Si `app_role` tuviera un fallo (una consulta sin filtrar), la base no lo frenaría. Defensa en profundidad pendiente; se acepta porque ninguna ruta recibe el identificador de otra persona y las vistas pasan por el PDP.

### 39.10 Registro de la aplicación (24 de noviembre de 2026)

Evidencia completa en `docs/sdlc/evidencia/14_pt15_*` (salida en texto y captura de cada paso).

1. **VM2, respaldo verificado:** `siget-respaldo.service` terminó en OK (`tramites_demo-20261124-112843.dump`, 17 tablas, restauración probada y comparada con la base viva) y se copió como `pre-016-tramites_demo-20261124-112843.dump`, fuera de la rotación de 14 días.
2. **Ensayo de la 016** dentro de una transacción terminada en `ROLLBACK`, con 7 comprobaciones de permisos y triggers: 7/7. Después se confirmó que no quedó nada (la tabla no existe y `perfil` no tiene columnas nuevas).
3. **Migración real** y las mismas 7 comprobaciones sobre la base migrada: 7/7. Los perfiles existentes quedaron sin constancia del aviso (no se inventa).
4. **VM1, imagen candidata** con el código de `develop` (`siget-backend:pt15-candidata`) y las 8 verificaciones contra la base real **antes de reiniciar nada**. La primera corrida dio 2 fallas en `verificar_autenticacion`, las dos de la propia verificación y no de la plataforma: (a) el plazo esperaba 12 a 14 días corridos, pero el martes 8 de diciembre (Día de las Madres) es feriado y la solicitud del 24-nov vence correctamente el 9-dic; ahora el paso compara contra `sumar_dias_habiles` con la tabla de feriados; (b) la comprobación de permisos cortaba mal la tupla (`[7:]` en lugar de `[7:10]`). Corregidas, la segunda corrida: `verificar_esquema` OK, `verificar_autenticacion` 169/169, `verificar_plataforma` 125/125, `verificar_politicas` 41/41, `verificar_tramites` 77/77, `verificar_equipo` 51/51, `verificar_auditoria` 34/34 y `verificar_integracion` 15/15.
5. **Despliegue:** la candidata pasó a `siget-backend:dev` y se reinició el backend; la unidad no cambió (conserva `SIGET_INACTIVIDAD_MINUTOS=2` de la demo). Interfaz nueva con respaldo en `/home/siget/frontend.respaldo-2026-11-24`. Servicios activos, salud 200 y `GET /auth/aviso-privacidad/` 200; sin sesión, `/auth/mis-datos/` y la consola de solicitudes responden 401.
6. **Ensayo completo contra producción: 101/101.** Se actualizó su expectativa del menú de la ciudadanía (ahora incluye «Mis datos») y se le agregó salida UTF-8 para que el resumen no se corte en la consola de Windows.

**Volver atrás:** `podman tag localhost/siget-backend:respaldo-2026-11-24 localhost/siget-backend:dev` y `systemctl --user restart siget-backend.service` (como `siget`), y restaurar la interfaz desde `frontend.respaldo-2026-11-24`. El backend anterior funciona con la base ya migrada. Revertir la base solo restaurando `pre-016-…dump`, perdiendo lo posterior (39.6).

**Gotchas de esta aplicación:**
- En un script que se ejecuta por SSH, `$(id -u)` dentro de comillas dobles se resuelve en la máquina local: la primera vez no se guardó la etiqueta de respaldo y se tuvo que rehacer a partir de la imagen del contenedor en ejecución (`podman inspect siget-backend --format {{.Image}}`). La parte remota va en un archivo aparte o entre comillas simples.
- `ejecutar-comando.sh` reconstruye la imagen con la **misma etiqueta** que usa el backend en ejecución: el servicio no cambia hasta reiniciarlo, pero hay que guardar antes la imagen anterior y devolver la etiqueta si algo falla.
- Correr el ensayo varias veces seguidas choca con el límite de 10 inicios de sesión por minuto (429): esperar un minuto entre corridas.
- El ensayo lee las credenciales de la siembra de `demo-local/siembra.local.txt`, que está fuera de git: se corre desde la carpeta que lo tiene.

## 40. Contenido del trámite: aplicar la migración 017 (formulario, motivo y respuesta a la subsanación)

**Estado: aplicado en producción el 24 de noviembre de 2026** (registro en 40.9).

### 40.1 Qué cambia y en qué orden hay que aplicarlo

La migración [`017-contenido-tramite.sql`](../database/migraciones/017-contenido-tramite.sql) agrega `tipo_tramite.formulario` (cargada para los cinco trámites del catálogo) y `tramite.datos` (con `CHECK` de objeto y de 16 KB), el `UPDATE (datos)` de `app_role`, los triggers del motivo (`validar_transicion` y `registrar_cambio_estado` reemplazados, más `limpiar_motivo`), el trigger de `datos` (`validar_cambio_de_datos`), la política RLS `tramite_responder_subsanacion` y el trigger `validar_respuesta_solicitante`. No toca a `escalador_role`, `auditor_role`, `pgadmin_lectura` ni `checkpoint_app`.

**La base va primero, el código después**, con una salvedad que hay que conocer. El backend nuevo lee columnas nuevas (`datos`, `formulario`): sin la migración, falla. El backend **viejo** sigue funcionando con la base ya migrada para crear y atender trámites, **pero** la base ahora exige un motivo al rechazar, pedir subsanación o cerrarla y el backend viejo no lo manda: esas operaciones darían `409 transicion_rechazada` hasta desplegar el código nuevo. Por eso: migrar, verificar y desplegar sin demora en la misma ventana. Los números 013 a 016 existen en otras ramas: no se renumera la 017 salvo que dos migraciones choquen.

### 40.2 Respaldo previo, verificado

En VM2: `systemctl start siget-respaldo.service` (hace `pg_dump` + roles, restaura en una base desechable y compara con la viva, ver 33.4) y comprobar que terminó bien (`systemctl is-failed siget-respaldo.service` no debe decir `failed`; mirar el último archivo en `/var/backups/siget/` y su huella SHA-256). Además, un respaldo manual con sello `pre-017`, que la retención de 14 días no borra:

```bash
sudo -u postgres pg_dump -Fc -d tramites_demo -f /var/backups/siget/pre-017-tramites_demo-AAAAMMDD-HHMM.dump
```

No seguir si el respaldo no se pudo restaurar. Los archivos tienen permisos 600 y **no van al repositorio**.

### 40.3 Ensayo con `ROLLBACK`

Se ejecuta la migración completa dentro de una transacción que se revierte. La migración trae su propio `COMMIT;`, así que el ensayo la envuelve sin él:

```bash
sed '$d' database/migraciones/017-contenido-tramite.sql > /tmp/017-ensayo.sql   # sin el COMMIT; final
echo 'ROLLBACK;' >> /tmp/017-ensayo.sql
cat /tmp/017-ensayo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
```

Debe terminar en `ROLLBACK` sin errores. Después, confirmar que no quedó nada: `\d siget.tramite` no debe mostrar `datos` ni `\d siget.tipo_tramite` la columna `formulario`, y `\df siget.limpiar_motivo` debe decir que no hay función.

### 40.4 Migración real

```bash
cat database/migraciones/017-contenido-tramite.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
```

Es una sola transacción: o queda todo o nada. Comprobar de inmediato, **con un login real de `app_role`** (regla del README de migraciones) y no solo como superusuario:

- `select nombre from siget.tipo_tramite where formulario = '[]'::jsonb;` debe devolver **0 filas**. Si devuelve alguna, su nombre no coincidió con la carga (la migración busca el nombre exacto): corregir antes de seguir, porque ese trámite aceptaría solo `{}`.
- `select count(*) from siget.tramite where datos <> '{}'::jsonb;` debe dar `0`: los trámites existentes quedan sin contenido (no se inventa).
- `\dp siget.tramite`: `app_role` con `UPDATE` por columna que ahora incluye `datos`; ningún permiso nuevo para `pgadmin_lectura`, `auditor_role`, `escalador_role` ni `checkpoint_app`.
- `\d siget.tramite`: triggers `tramite_valida_datos`, `tramite_valida_solicitante`, `tramite_limpia_motivo` (además de los de antes) y la política `tramite_responder_subsanacion` en `\dp`/`pg_policies`.
- Con `app_role` en una transacción que se revierte: un `UPDATE` de estado a `Rechazado` **sin** `siget.motivo` debe fallar con «exige un motivo», y con `select set_config('siget.motivo', 'motivo de prueba largo', true)` antes, pasar.
- El login de `app_role` sigue funcionando (el checkpoint PHP y su rol `checkpoint_app` están retirados desde el 17-nov-2026, sección 38: no hay que comprobarlos).

Marcar la migración como aplicada (fecha) en `database/migraciones/README.md`.

### 40.5 Imagen candidata y verificaciones (VM1)

Con la base ya migrada, en VM1: `ejecutar-comando.sh` reconstruye la imagen con el código nuevo y corre cada comando contra la base real (todos se revierten y no dejan datos). **Antes**, guardar la imagen en uso: `podman tag localhost/siget-backend:dev localhost/siget-backend:respaldo-AAAA-MM-DD` (ver los gotchas de 39.10).

1. `verificar_esquema`: los modelos `Tramite` (con `datos`) y `TipoTramite` (con `formulario`) coinciden con la base.
2. `verificar_tramites`: es la verificación principal de esta migración (contenido, motivo por la API y por UPDATE directo, `datos` fuera de subsanación, respuesta de la persona, otra persona 404, cierre por el personal).
3. `verificar_politicas` (el simulador ahora lista 26 acciones), `verificar_autenticacion`, `verificar_equipo`, `verificar_plataforma`, `verificar_auditoria` e `verificar_integracion` como regresión.

Si algún paso falla, **no desplegar**: revisar primero si es de la verificación o de un permiso en la base.

### 40.6 Despliegue y ensayo

`desplegar.sh` (interfaz y reinicio ordenado del pod; ojo: devuelve la inactividad a 10 minutos, ver 34.2). La interfaz actual todavía **no** manda `datos` ni `motivo`: hasta que se despliegue el frontend nuevo, crear un trámite desde la pantalla fallará con 400 y rechazar, pedir subsanación o cerrarla también. Si el frontend nuevo no va en la misma ventana, **no desplegar el backend**. Después, el ensayo (`demo/ensayo.py`), que ya recorre crear con datos, pedir subsanación con motivo, responder y aprobar.

### 40.7 Qué hacer si algo sale mal

- **La migración falla:** al ser una transacción no queda nada a medias; se corrige el motivo y se repite el ensayo.
- **Ya se aplicó pero hay que volver atrás:** el backend viejo funciona con la base nueva salvo rechazar y pedir subsanación (40.1), así que lo razonable es corregir hacia adelante. Revertir la base es la última opción y se hace restaurando el respaldo `pre-017`, **perdiendo todo lo posterior**: avisar antes. No se hace `DROP` a mano en producción.

### 40.8 Gotchas

- **`siget.motivo` es local a la transacción** (`set_config(..., true)`) y lo limpia un trigger **por sentencia** al terminar **cualquier** `UPDATE` de `tramite` (sin lista de columnas: una reasignación que no toca `estado` tampoco deja el motivo puesto para el cambio de estado siguiente de la transacción). Un `UPDATE` a mano en `psql` que pase a Rechazado o a En Subsanación necesita fijarlo antes **en la misma transacción** (de 10 a 2000 caracteres, con al menos un carácter alfanumérico y sin caracteres de control C0/C1: se admiten el salto de línea y la tabulación porque el texto es libre y de varias líneas; diez espacios duros U+00A0, U+3000 o U+200B no valen) (`BEGIN; select set_config('siget.motivo', '…', true); UPDATE …; COMMIT;`). Con `psql` en modo autocommit cada sentencia es su propia transacción y falla con «exige un motivo». Así debe ser: lo contrario sería saltarse la auditoría.
- **La RLS no avisa cuando una fila no se ve.** Si la persona solicitante intenta cambiar el estado de un trámite que **no** está en subsanación, el `UPDATE` afecta 0 filas **sin error** (la política `USING` no se la muestra). El backend ya filtra por estado y trata 0 filas como conflicto (409); quien pruebe a mano no debe esperar un error.
- **Quien pidió un trámite solo puede responder su subsanación, tenga o no membresía en la institución.** La 012 impide que el personal inicie trámites en su propia institución, pero no que alguien con un trámite abierto reciba membresía después; el trigger `validar_respuesta_solicitante` aplica las reglas del solicitante (solo `En Subsanacion` → `En Tramitacion`, sin cambiar `funcionario_asignado_id`) siempre que `OLD.solicitante_id = siget.ctx_usuario()`, y el PDP ya niega `conflicto_de_interes` en la API. Para el resto del personal nada cambia (reasignar y el escalamiento de la 013, que solo toca `escalado_en`, no pasan por ese trigger).
- **`datos` lo escribe solo la persona solicitante** y solo al responder una subsanación; el trigger compara con `siget.ctx_usuario()`. Un `UPDATE ... SET datos` como `siget_owner`, `postgres` o desde `psql` sin contexto falla; para una corrección de datos de mantenimiento hay que deshabilitar el trigger `tramite_valida_datos` dentro de una transacción, con respaldo y registro, y volver a habilitarlo.
- Pedir una subsanación y responderla no cambia el plazo (`fecha_limite`): la reanudación sigue corriendo el reloj del trámite. Es una decisión pendiente, no un olvido.
- Hay **dos validaciones del contenido** a propósito: la fina está en el backend (`apps/tramites/formulario.py`: tipos, largos, rangos, fechas, opciones) y la base solo impone la forma (objeto) y el tope de 16 KB. Si se edita un formulario en la base, probarlo con `apps/tramites/formulario.py` (`definicion_valida`): una definición incoherente hace que crear trámites de ese tipo responda `503 formulario_no_disponible` (y deja un evento de seguridad con el mismo nombre, solo con el id del tipo): ya no es un 500, pero el tipo queda sin poder usarse hasta corregirlo. Python acepta hasta 15 000 bytes de contenido para dejar margen bajo el CHECK de 16 KB de la base (jsonb pesa distinto que el JSON de texto); si aun así el CHECK salta, la API responde `400 datos_invalidos`.
- `evento_auditoria.atributos` ahora puede llevar texto libre (el motivo). `auditor_role` lo puede leer en la base, pero la API de auditoría no lo expone; `pgadmin_lectura` no ve ninguna fila de `tramite` ni de `evento_auditoria` (la seguridad por filas solo abre filas a `app_role` y al auditor).
- Los formularios no se versionan: si se cambia un formulario, los trámites ya creados conservan los datos con el formato anterior y, al responder una subsanación con `datos`, se validan contra el formulario **vigente**.

**Riesgos aceptados de la migración 017**

- **`auditor_role` puede leer `evento_auditoria.atributos->>'motivo'`.** Es texto libre escrito por el personal y puede llevar datos personales (de la persona o de terceros). El rol del auditor lee la tabla completa por diseño (control de supervisión) y la API de auditoría no expone `atributos`, así que el riesgo queda en quien tenga acceso a la base con ese rol: tratarlo como dato personal en los respaldos y en cualquier extracción de auditoría. La interfaz avisa al personal que la persona lee los motivos de rechazo y de subsanación y que el resto de los comentarios son internos.
- **La ciudadanía solo lee los motivos que le conciernen** (rechazo, petición de subsanación y su cierre, sea su respuesta o el cierre del personal). Los comentarios de otras transiciones quedan visibles solo para el personal de la institución.

### 40.9 Registro de la aplicación

Aplicado el **24 de noviembre de 2026**. Evidencia completa en `docs/sdlc/evidencia/15_contenido_*`.

1. **VM2, respaldo verificado:** `tramites_demo-20261124-125326.dump` (18 tablas, restauración probada y comparada con la base viva), copiado como `pre-017-tramites_demo-20261124-125326.dump` (SHA-256 `db5d53171ab9e1da…`), fuera de la rotación.
2. **Ensayo de la 017** dentro de una transacción terminada en `ROLLBACK`, con 8 comprobaciones: 8/8. Entre ellas, la base rechazó un rechazo sin motivo y un motivo de solo espacios. Después: sin rastro (`datos`, `formulario` y `limpiar_motivo` no existían).
3. **Todo preparado antes de migrar** (backend empaquetado, interfaz compilada, archivos ya en VM1), para acortar la ventana en la que el backend viejo no puede rechazar ni pedir subsanación.
4. **Migración real** a las 12:54:32 y las mismas 8 comprobaciones dentro de una transacción revertida: 8/8.
5. **VM1, imagen candidata** y verificaciones contra la base migrada, antes de reiniciar. Primera corrida: `verificar_tramites` se cayó con `Key (username)=(int_t_super_mop) already exists`. El commit de correcciones de la revisión había reemplazado las 6 apariciones de `func2_mop` por `super_mop` en pasos que ya existían, así que la cuenta de prueba se creaba dos veces. **No se desplegó** (la etiqueta volvió a la imagen en uso) y se restauraron esas 6 líneas a como estaban en `develop`. Segunda corrida: `verificar_esquema` OK, `verificar_tramites` **152/152**, `verificar_autenticacion` 169/169, `verificar_plataforma` 125/125, `verificar_politicas` 41/41, `verificar_equipo` 51/51, `verificar_auditoria` 34/34 y `verificar_integracion` 15/15.
6. **Despliegue** a las 12:56:20: imagen `contenido-candidata` como `siget-backend:dev`, backend reiniciado (la unidad no cambió), interfaz nueva con respaldo en `/home/siget/frontend.respaldo-2026-11-24b`. Servicios activos y salud 200. **La ventana entre migración y despliegue duró unos 2 minutos.**
7. **Ensayo completo contra producción: 112/112**, con el recorrido nuevo (crear con datos, pedir subsanación con motivo, la persona responde, aprobar).

**Volver atrás:** `podman tag localhost/siget-backend:respaldo-2026-11-24b localhost/siget-backend:dev` y reiniciar el backend (como `siget`), y restaurar la interfaz desde `frontend.respaldo-2026-11-24b`. Con la 017 aplicada, el backend anterior no puede rechazar ni pedir subsanación: lo razonable es corregir hacia adelante (40.7).

**Lección de esta aplicación:** un reemplazo de texto en un archivo de verificación puede romper pasos que ya existían sin que ninguna prueba unitaria lo note, porque los `verificar_*` solo corren contra la base real. Por eso la imagen se verifica **antes** de reiniciar: el error quedó atrapado sin tocar producción.


## 41. Cuenta y pulido: cambio de contraseña, pantalla de error y paginación (sin migración)

**Estado: desplegado en producción el 24 de noviembre de 2026** (registro en 41.6). No hay migración: no toca la base (el cambio de contraseña usa el `UPDATE (password_hash, …)` que `app_role` ya tenía).

### 41.1 Qué cambia

- **Backend:** `POST /auth/contrasena/` (`{actual, nueva}`), con la acción nueva `cambiar_contrasena` del PDP (27 acciones en la matriz y en el simulador), límite de **5 por hora** por persona (`contrasena` en `DEFAULT_THROTTLE_RATES`) y `total` en `GET /tramites/`. Contrato en `docs/api.md`.
- **Interfaz:** «Cambiar la contraseña» en «Mi seguridad», pantalla de error global y por pantalla, y paginación de 20 en «Mis trámites», la bandeja y la supervisión.
- **Compatibilidad:** el backend nuevo con la interfaz vieja y viceversa funcionan: `total` es un campo agregado y la interfaz vieja lo ignora; la interfaz nueva sin `total` (backend viejo) trae solo los primeros 100, como antes.

### 41.2 Imagen candidata y verificaciones (VM1)

Igual que 40.5: guardar la imagen en uso (`podman tag localhost/siget-backend:dev localhost/siget-backend:respaldo-AAAA-MM-DD`), reconstruir con el código nuevo y correr **antes de reiniciar**, contra la base real (todas se revierten y no dejan datos):

1. `verificar_autenticacion`: trae los pasos nuevos de `/auth/contrasena/` (sin sesión 401, token de enrolamiento 403, segundo factor vencido 403 con `reautenticacion_sugerida`, política y «igual a la actual» 400, cambio correcto que cierra las otras sesiones, **revoca también la actual y entrega tokens nuevos** (el acceso viejo da 401, el nuevo sirve, el refresco nuevo sirve y el viejo se rechaza), evento `contrasena_cambiada` sin contraseñas, topes de 128 caracteres, contraseña actual incorrecta como intento fallido (`cambio_contrasena_fallido`, medido por diferencia de eventos) hasta el bloqueo, cuenta de plataforma y 429 al sexto intento).
2. `verificar_politicas`: el simulador ahora lista **27** acciones.
3. `verificar_tramites`: pasos nuevos con `total` en el listado de tres personas distintas.
4. `verificar_esquema`, `verificar_equipo`, `verificar_plataforma`, `verificar_auditoria` e `verificar_integracion` como regresión.

Si algún paso falla, **no desplegar**. Los pasos nuevos de `verificar_autenticacion` y `verificar_tramites` se escribieron sin poder correrlos contra la base real (lección de 40.9): es la primera vez que corren.

### 41.3 Despliegue y ensayo

`desplegar.sh` (backend e interfaz; devuelve la inactividad a 10 minutos, ver 34.2). Después, el ensayo (`demo/ensayo.py`). **El ensayo no cambia ninguna contraseña**: las cuentas de demostración conservan la suya. El cambio de contraseña se prueba a mano con una cuenta creada para ello, no con las de la demostración.

### 41.4 Si algo sale mal

Sin migración, volver atrás es solo el código: `podman tag localhost/siget-backend:respaldo-AAAA-MM-DD localhost/siget-backend:dev`, reiniciar el backend (como `siget`) y restaurar la interfaz desde su respaldo. Una contraseña ya cambiada sigue siendo válida con el backend viejo (es el mismo hash Argon2).

### 41.5 Riesgos aceptados

**Límite conocido de la paginación.** La interfaz trae la lista completa de trámites del servidor (de a 100, con tope de 5000) y la pagina en el navegador, porque el backend todavía no filtra ni busca. Los indicadores y los contadores del tablero se calculan sobre la lista completa (con los filtros activos); solo las filas y las fichas se reparten de a 20. Si el volumen crece, el paso siguiente es filtrar, buscar y paginar en el servidor.

**El «segundo factor reciente» es de la cuenta, no de la sesión.** `mfa_verificado_en` vive en `usuario`: si la persona verifica su código en su sesión legítima, una sesión robada de la misma cuenta también queda con el segundo factor reciente durante la ventana (15 minutos) y el PDP la deja intentar el cambio de contraseña. Se acepta porque el cambio exige además la **contraseña actual** (con su bloqueo progresivo y su límite de 5 por hora), y porque cambiarla revoca todas las sesiones, la robada incluida. Mejora pendiente: guardar la verificación del segundo factor en `Sesion` (columna nueva, **requiere migración**).

### 41.6 Registro de la aplicación (24 de noviembre de 2026)

Evidencia en `docs/sdlc/evidencia/16_pulido_*`. Sin migración, así que no hubo ventana con funciones caídas.

1. **Imagen en uso guardada** como `siget-backend:respaldo-2026-11-24c`.
2. **Imagen candidata** (`pulido-candidata`) con el código de `develop` y las 8 verificaciones contra la base real **antes** de reiniciar, todas a la primera: `verificar_esquema` OK, `verificar_tramites` 155/155, `verificar_autenticacion` **200/200** (incluye los pasos nuevos del cambio de contraseña que la revisión de seguridad había corregido antes de llegar acá), `verificar_plataforma` 125/125, `verificar_politicas` 41/41, `verificar_equipo` 51/51, `verificar_auditoria` 34/34 y `verificar_integracion` 15/15.
3. **Despliegue** del backend (la unidad no cambió) y de la interfaz con respaldo en `/home/siget/frontend.respaldo-2026-11-24c`. Servicios activos y salud 200.
4. **Ensayo completo contra producción: 112/112.** Sin sesión, `POST /auth/contrasena/` responde 401.

**Volver atrás:** `podman tag localhost/siget-backend:respaldo-2026-11-24c localhost/siget-backend:dev` y reiniciar el backend (como `siget`), y restaurar la interfaz desde `frontend.respaldo-2026-11-24c`.

**Gitleaks en el PR:** marcó un falso positivo en `frontend/src/pruebas/errores.prueba.jsx` (un dato personal inventado en una constante llamada `SECRETO`). Se renombró la constante y el hallazgo quedó en `.gitleaksignore` con su justificación, acotado a ese commit y esa línea.


## 42. Notificaciones dentro de la plataforma: aplicar la migración 018 (PT-9)

**Estado: aplicado en producción el 24 de noviembre de 2026** (registro en 42.9).

### 42.1 Qué cambia y en qué orden hay que aplicarlo

La migración [`018-notificaciones.sql`](../database/migraciones/018-notificaciones.sql) crea la tabla `siget.notificacion` (tipo de una lista cerrada, trámite y fechas; **sin texto libre ni datos personales**), el disparador `tramite_genera_notificaciones` (`AFTER UPDATE OF estado, escalado_en` sobre `tramite`, función `SECURITY DEFINER` con ruta de búsqueda fija), el disparador `notificacion_valida_lectura` (solo se marca como leída, una vez, con la hora de la base) y la seguridad por filas (`app_role` ve y marca solo las suyas: `SELECT` y `UPDATE (leida_en)`, **sin `INSERT` ni `DELETE`**). No se concede nada a `auditor_role`, `pgadmin_lectura`, `checkpoint_app` ni `escalador_role`.

**La base va primero, el código después.** El backend nuevo lee la tabla nueva (`/notificaciones/`): sin la migración, esas rutas darían error 500 (el resto sigue igual). El backend **viejo** funciona con la base ya migrada: nada lo obliga a leer la tabla nueva y el disparador inserta como dueño de la tabla (`SECURITY DEFINER`), así que no necesita ningún permiso ni cambio; los `UPDATE` de estado que hace siguen funcionando igual (solo se suman filas en `notificacion`). El `escalar_vencidos()` de la 013 también: corre como `escalador_role` sin contexto de usuario y el disparador, que corre como dueño, avisa a la supervisión sin que `escalador_role` toque la tabla. **Esto se razonó leyendo las migraciones 013, 015 y 017; no se ejecutó**: se comprueba en 42.4 y 42.5.

### 42.2 Respaldo previo, verificado

Igual que 40.2: `systemctl start siget-respaldo.service` en VM2 y comprobar que terminó bien, más un respaldo manual con sello `pre-018` que la retención de 14 días no borra:

```bash
sudo -u postgres pg_dump -Fc -d tramites_demo -f /var/backups/siget/pre-018-tramites_demo-AAAAMMDD-HHMM.dump
```

No seguir si el respaldo no se pudo restaurar. Los archivos tienen permisos 600 y **no van al repositorio**.

### 42.3 Ensayo con `ROLLBACK`

```bash
sed '$d' database/migraciones/018-notificaciones.sql > /tmp/018-ensayo.sql   # sin el COMMIT; final
echo 'ROLLBACK;' >> /tmp/018-ensayo.sql
cat /tmp/018-ensayo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
```

Debe terminar en `ROLLBACK` sin errores. Después, confirmar que no quedó nada: `\d siget.notificacion` debe decir que no existe la relación y `\df siget.generar_notificaciones` que no hay función.

### 42.4 Migración real y pruebas de la base

```bash
cat database/migraciones/018-notificaciones.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
cat database/pruebas-notificaciones.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
```

La migración es una sola transacción. El segundo archivo se ejecuta **después** y termina en `ROLLBACK` (no deja nada): cada prueba imprime `PASA` o `FALLA`; **todas deben decir `PASA`**. Prueba, entre otras cosas, cada transición con el destinatario correcto, que no se avise al actor, que no se avise a un asignado con la membresía revocada ni a personal con la cuenta suspendida (pruebas 26 a 30), que `siget.escalar_vencidos()` corrida **como `escalador_role`** (sin contexto de usuario) avise a la supervisión vigente y no a la revocada, y que `app_role` no inserte, borre, desmarque ni cambie otra columna. **Es la primera vez que corre contra la base real** (se escribió sin poder ejecutarla): si algo falla, revisar primero si es un error de la prueba y no de la migración. Comprobar además, **con un login real de `app_role`** (regla del README de migraciones):

- `\dp siget.notificacion`: `app_role` con `r` (SELECT) y `w` solo en la columna `leida_en`; **ningún** permiso para los demás roles.
- `select count(*) from siget.notificacion;` como `app_role` **sin contexto** debe dar `0` (la seguridad por filas no muestra nada sin `app.usuario_id`).
- Las pruebas de la base que ya existían siguen en verde (`database/pruebas-escalamiento.sql`: 10 de 10).

Marcar la migración como aplicada (fecha) en `database/migraciones/README.md`.

**Advertencias del script de pruebas** (están también en su encabezado): `escalar_vencidos()` corre sobre **toda** la base, así que mientras dura el script escala (y bloquea) también los trámites vencidos **reales**; el `ROLLBACK` final lo deshace. Conviene correrlo **fuera de la hora en punto**: el temporizador del escalador corre cada hora y, si coincide, uno espera al otro o escala primero. No se usa `psql -1` (el archivo ya trae su `BEGIN` y su `ROLLBACK`).

### 42.5 Imagen candidata y verificaciones (VM1)

Con la base ya migrada, en VM1: guardar la imagen en uso (`podman tag localhost/siget-backend:dev localhost/siget-backend:respaldo-AAAA-MM-DD`, ver 39.10), reconstruir con el código nuevo y correr cada comando contra la base real (todos se revierten) **antes de reiniciar**:

1. `verificar_esquema`: el modelo `Notificacion` coincide con la tabla.
2. `verificar_tramites`: trae el método nuevo `_notificaciones` (recorre cada transición por la API, el aislamiento entre personas, los permisos de `app_role` y la lectura). **Es la primera vez que corre contra la base real** (lección de 40.9): si falla, revisar primero si es un error del paso y no de la base. También trae pasos nuevos de acceso revocado y cuentas no activas, de la consulta de fondo sin decisiones permitidas y el método `_reasignacion_a_revocado` (reasignar a personal con la membresía revocada se rechaza). No prueba `escalar_vencidos()` ni el aviso de escalamiento a una supervisión suspendida (`app_role` no puede escribir `escalado_en`): eso lo cubre `pruebas-notificaciones.sql` (42.4).
3. `verificar_politicas` (el simulador ahora lista **28** acciones), `verificar_autenticacion`, `verificar_equipo`, `verificar_plataforma`, `verificar_auditoria` e `verificar_integracion` como regresión.

Si algún paso falla, **no desplegar**.

### 42.6 Despliegue y ensayo

`desplegar.sh` (backend e interfaz; devuelve la inactividad a 10 minutos, ver 34.2). Backend e interfaz pueden ir juntos o separados: la interfaz nueva sin el backend nuevo mostraría la campana sin número (las rutas no existen y la interfaz lo tolera); el backend nuevo con la interfaz vieja no se nota. Después, el ensayo (`demo/ensayo.py`).

### 42.7 Qué hacer si algo sale mal

- **La migración falla:** al ser una transacción no queda nada a medias; se corrige y se repite el ensayo.
- **Hay que volver atrás el código:** `podman tag localhost/siget-backend:respaldo-AAAA-MM-DD localhost/siget-backend:dev`, reiniciar el backend (como `siget`) y restaurar la interfaz desde su respaldo. La base migrada funciona con el backend anterior (42.1).
- **Si el disparador diera problemas** (no debería: solo inserta una fila), se corrige hacia adelante; revertir la base es la última opción (restaurar `pre-018`, **perdiendo todo lo posterior**: avisar antes). No se hace `DROP` a mano en producción.

### 42.8 Gotchas y riesgos aceptados

- **Las genera la base, no la aplicación.** Cualquier camino que cambie un trámite (la API, el escalador o un `UPDATE` a mano en `psql`) genera notificaciones. Un `UPDATE` de mantenimiento masivo de estados avisaría a todos los solicitantes: hacerlo con el disparador deshabilitado (`ALTER TABLE siget.tramite DISABLE TRIGGER tramite_genera_notificaciones`, dentro de una transacción, con respaldo y registro, y habilitarlo de nuevo).
- **El actor sale de `siget.ctx_usuario()`**, el mismo contexto que fija la aplicación en cada transacción. Un `UPDATE` desde `psql` sin contexto (como `escalar_vencidos()`) no tiene actor: avisa a todos los destinatarios. Para el estado, el solicitante nunca es el actor salvo al responder una subsanación (el trigger de la 017 lo limita a ese paso), y ese paso no le genera aviso a él.
- **`subsanacion_respondida` solo va al funcionario asignado.** Si el trámite no tiene a nadie asignado (está «en cola»), no se avisa a nadie del personal: lo verán al revisar la bandeja. Si el personal cierra la subsanación, tampoco se avisa al solicitante (no está en el diseño).
- **`creada_en` es `now()` de la transacción:** varias notificaciones de una misma transacción tienen la misma hora; la API ordena por `creada_en` y luego por `id`.
- **Quien pierde la membresía conserva sus notificaciones, pero no ve el trámite.** La API devuelve `tramite: null` para esas filas (el trámite se pide aparte de la lista justamente para no esconderlas) y la interfaz no ofrece abrirlo. No hay retención: `app_role` no puede borrar; una depuración se haría como dueño, con respaldo.
- **Decisión (revisión de seguridad): la consulta de fondo de la campana NO registra decisiones permitidas.** Toda ruta autoriza y registra, pero `GET /notificaciones/` (una consulta por minuto por pestaña, solo con la pestaña visible) dejaría una fila «permitida» por minuto por persona en `decision_pdp`, sin valor de auditoría. Por eso `autorizar()` y `evaluar()` tienen un parámetro **explícito** `registrar_permitidas` (por omisión `True`; la lectura de notificaciones lo pone en `False`). Las **denegaciones se registran siempre** y las escrituras (marcar leída, leer todas) también. No es una excepción oculta: cualquier otra ruta que lo quiera usar debe justificarlo igual.
- **Decisión: avisar al personal solo con cuenta activa y acceso vigente.** `subsanacion_respondida` solo llega al asignado si sigue con membresía vigente de funcionario o supervisor en la institución y su cuenta está `activa`; `tramite_escalado`, solo a la supervisión con cuenta `activa`. **Al solicitante se le avisa siempre**: una cuenta bloqueada por intentos fallidos (o suspendida) no puede ver nada mientras tanto (el PDP lo niega) y al volver debe encontrar lo que pasó con su trámite; la notificación no lleva datos.
- **Reasignar un trámite exige membresía vigente** (endurecido junto con esta revisión): `POST /tramites/<id>/reasignar/` rechaza (`400 destinatario_invalido`) a quien tenga la membresía revocada. El manager `Membresia.objects` ya las excluía; ahora la vista además filtra `revocada_en IS NULL` de forma explícita y hay pruebas que lo fijan.
- **Mejora pendiente: no hay política de retención de notificaciones.** La tabla solo crece (`app_role` no puede borrar). Habrá que definir cuánto se conservan (p. ej. borrar las leídas con más de N meses, como dueño y con respaldo) antes de que pese.
- **Índices:** `notificacion (tramite_id)` (clave foránea) y `membresia (institucion_id) WHERE revocada_en IS NULL` (la supervisión se busca por institución; la clave primaria es `usuario, institucion, rol`).
- **Una notificación no lleva el motivo ni datos.** Quien quiera el motivo lo lee en el detalle del trámite, con los controles de siempre; por eso una notificación nunca puede filtrar más que el trámite.

### 42.9 Registro de la aplicación

Aplicado el **24 de noviembre de 2026**, a las 15:17, lejos de la hora en punto del escalador. Evidencia en `docs/sdlc/evidencia/17_notificaciones_*`.

1. **VM2, respaldo verificado:** `tramites_demo-20261124-151721.dump` (18 tablas, restauración probada), copiado como `pre-018-…` (SHA-256 `e49754db796d0b95…`).
2. **Ensayo en una sola transacción revertida:** la migración 018 completa **y**, en la misma transacción, todo `pruebas-notificaciones.sql`, incluido `escalar_vencidos()` corriendo como `escalador_role`: **36 de 36 comprobaciones**. Después: la tabla `notificacion` no existía. (El control de «no quedó nada» encontró una función con «notific» en el nombre: era `pg_catalog.pg_notification_queue_usage`, propia de PostgreSQL, no de la migración.)
3. **Migración real** y `pruebas-notificaciones.sql` otra vez sobre la base migrada: 36/36.
4. **VM1, imagen candidata** (`notificaciones-candidata`) y las 8 verificaciones **antes** de reiniciar, todas a la primera: `verificar_tramites` **214/214** (notificaciones y reasignación), `verificar_autenticacion` 200/200, `verificar_plataforma` 125/125, `verificar_politicas` 41/41, `verificar_equipo` 51/51, `verificar_auditoria` 34/34, `verificar_integracion` 15/15 y `verificar_esquema` OK. Despliegue con respaldo (`respaldo-2026-11-24d`, `frontend.respaldo-2026-11-24d`).
5. **El ensayo dio 112/112, pero desde afuera `/notificaciones/` respondía 404.** nginx solo pasa al backend una lista fija de rutas (`location ~ ^/(auth|tramites|…|plataforma|salud)`) y `notificaciones` no estaba. Ninguna prueba lo podía ver: las unitarias y las `verificar_*` hablan directo con Django, sin pasar por nginx. Se corrigió en producción con respaldo (`nginx.conf.respaldo-2026-11-24`), **escribiendo en el mismo inodo** (el archivo está montado en el contenedor; ver 35.3), `nginx -t` dentro del contenedor y `nginx -s reload` sin cortar conexiones. Después: `/notificaciones/` responde 401 sin sesión.
6. **Ensayo con una comprobación nueva que atraviesa nginx** (`/notificaciones/` con la sesión de la persona → 200): **113/113**.

**Volver atrás:** imagen `respaldo-2026-11-24d` como `dev` y reiniciar el backend; interfaz desde `frontend.respaldo-2026-11-24d`; nginx con `sudo sh -c 'cat /home/siget/config/nginx.conf.respaldo-2026-11-24 > /home/siget/config/nginx.conf'` y `nginx -s reload`. El backend anterior funciona con la base migrada.

**Lección:** toda ruta nueva de primer nivel (`/algo/`) necesita tres cambios: la vista en Django, la lista de `location` de `infra/podman/vm1-app-backend/nginx.conf` y la lista `rutas` de `frontend/vite.config.js`. El ensayo ahora pide `/notificaciones/` con sesión real; las rutas nuevas futuras deberían sumar una comprobación igual.

## 43. Alertas ante patrones sospechosos: aplicar la migración 019 y el temporizador del detector (PT-10)

**Estado: aplicado en producción el 26 de noviembre de 2026** (registro en 43.10).

### 43.1 Qué cambia y en qué orden hay que aplicarlo

La migración [`019-alertas-seguridad.sql`](../database/migraciones/019-alertas-seguridad.sql) crea la tabla `siget.alerta_seguridad`, dos índices nuevos para los filtros por tiempo (`evento_seguridad (evento, creado_en)` y `decision_pdp (creado_en) WHERE NOT permitido`), la función `siget.detectar_anomalias()` (`SECURITY DEFINER`, ruta de búsqueda fija, sin `EXECUTE` para `PUBLIC`), el auxiliar `siget.es_operador_seguridad()`, el disparador de revisión, la seguridad por filas y el rol `detector_role` (`LOGIN`, **solo `EXECUTE` sobre esa función**). La contraseña del rol **no** va en la migración (43.5). El temporizador es el mismo modelo que el del escalamiento (sección 35): un contenedor desechable con la imagen del backend, solo dos secretos (`siget-db-detector-password` y `siget-ca`) y `config.settings_detector`, que se niega a arrancar si le llegan las claves reales de Django, JWT o el segundo factor.

**La base va primero, el código después.** El backend nuevo lee la tabla nueva (`GET /plataforma/alertas/`): sin la migración, esas rutas darían error 500 (el resto sigue igual). El backend **viejo** funciona con la base ya migrada: la migración solo agrega una tabla, índices, funciones y un rol, y nada de lo que ya existía cambia. **Esto se razonó leyendo las migraciones; no se ejecutó**: se comprueba en 43.4 y 43.6. El temporizador va **al final**, después de desplegar la imagen que trae `manage.py detectar_anomalias` (43.7): antes, la unidad fallaría.

**No hay ruta de primer nivel nueva:** las alertas viven bajo `/plataforma/`, que ya está en la lista de `location` de `infra/podman/vm1-app-backend/nginx.conf` y en `frontend/vite.config.js`. De todos modos, el ensayo (`demo/ensayo.py`) pide `/plataforma/alertas/` con la sesión del operador de seguridad para comprobar que atraviesa nginx (lección de 42.9).

### 43.2 Respaldo previo, verificado

Igual que 42.2: `systemctl start siget-respaldo.service` en VM2, comprobar que terminó bien, y un respaldo manual con sello `pre-019` que la retención de 14 días no borra:

```bash
sudo -u postgres pg_dump -Fc -d tramites_demo -f /var/backups/siget/pre-019-tramites_demo-AAAAMMDD-HHMM.dump
```

No seguir si el respaldo no se pudo restaurar. Los archivos tienen permisos 600 y **no van al repositorio**.

### 43.3 Ensayo con `ROLLBACK`, junto con las pruebas

La migración tiene **dos** transacciones (la tabla y las funciones, y después el rol, porque crear un rol requiere el superusuario y no el dueño). Para ensayarla entera en una sola transacción hay que cambiar el primer `COMMIT;` por `RESET ROLE;` (el rol se crea como superusuario), quitar el segundo `COMMIT;` y el segundo `BEGIN;`, y pegar las pruebas sin su propio `BEGIN;` (ya terminan en `ROLLBACK;`):

```bash
{ sed -e '0,/^COMMIT;$/s//RESET ROLE;/' -e '/^COMMIT;$/d' -e '0,/^BEGIN;$/!{/^BEGIN;$/d}' database/migraciones/019-alertas-seguridad.sql
  sed '1,/^BEGIN;$/d' database/pruebas-alertas.sql; } > /tmp/019-ensayo.sql
cat /tmp/019-ensayo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Debe terminar en `ROLLBACK` sin errores y con `RESUMEN: N de N comprobaciones PASAN, 0 FALLAN`. Después, confirmar que no quedó nada: `\d siget.alerta_seguridad` debe decir que no existe la relación, `\du detector_role` que no hay ese rol y `\df siget.detectar_anomalias` que no hay función.

Las pruebas **corren `detectar_anomalias()` sobre toda la base** (como `detector_role`), así que también procesan los eventos reales de la última hora y del último día; las alertas que cree por ellos se revierten con el `ROLLBACK`. Sus comprobaciones filtran por personas `p019_*` y por IP de documentación (`192.0.2.0/24`), de modo que no dependen de que haya o no eventos reales. Conviene correrlas **lejos de los minutos múltiplos de 5** si el temporizador ya estuviera instalado: si coinciden, uno espera al otro por el índice único. No se usa `psql -1`.

**Es la primera vez que el script corre contra PostgreSQL** (se escribió sin poder ejecutarlo): si algo falla, revisar primero si es un error de la prueba y no de la migración. Dos puntos en los que más conviene mirar: la sintaxis de la consulta del detector (`WINDOW` con `RANGE BETWEEN interval … PRECEDING`) y que `ON CONFLICT (…) WHERE estado = 'abierta'` reconozca el índice parcial de expresiones.

### 43.4 Migración real y pruebas de la base

**Aplicarla fuera de la hora de mayor uso.** Los dos `CREATE INDEX` de la migración (sobre `evento_seguridad` y `decision_pdp`, tablas de auditoría) **bloquean las escrituras de esa tabla mientras se construyen** (no usan `CONCURRENTLY`, que no corre dentro de la transacción de la migración); en la demo son tablas chicas y dura un instante, pero con más volumen conviene una ventana tranquila.

```bash
cat database/migraciones/019-alertas-seguridad.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
cat database/pruebas-alertas.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Todas deben decir `PASA`. Comprobar además, **con un login real de `app_role`** (regla del README de migraciones) y no solo como superusuario:

- `\dp siget.alerta_seguridad`: `app_role` con `r` (`SELECT`) y `w` solo en `estado`, `revisada_por`, `revisada_en` y `nota`; `auditor_role` solo `r`; **ningún** permiso para `pgadmin_lectura`, `escalador_role`, `checkpoint_app` ni `detector_role`.
- `select count(*) from siget.alerta_seguridad;` como `app_role` **sin contexto** debe dar `0` (la seguridad por filas no muestra nada sin un operador de seguridad en `app.usuario_id`).
- `\du detector_role`: sin superusuario, sin `Create role`, sin `Create DB`, sin `Bypass RLS`, límite de 2 conexiones. Todavía **sin contraseña** (se fija en 43.5), así que no puede entrar.
- Las pruebas de la base que ya existían siguen en verde (`database/pruebas-escalamiento.sql` y `database/pruebas-notificaciones.sql`).

Marcar la migración como aplicada (fecha) en `database/migraciones/README.md`.

### 43.5 Contraseña de `detector_role`, `pg_hba.conf` y secreto en VM1

Igual que 35.3, y con el mismo cuidado: **la contraseña no se muestra ni se guarda en un archivo**.

1. **VM2, `pg_hba.conf`: editar en el mismo inodo.** El archivo está montado en el contenedor por inodo. Si se reemplaza (con `install`, `mv` o un editor que escribe un archivo nuevo), el contenedor sigue viendo el viejo y `pg_reload_conf()` no alcanza. Por eso se **agrega al final con `tee -a`**, que escribe en el archivo existente, tras un respaldo:

   ```bash
   sudo cp -p /home/siget/config/pg_hba.conf /home/siget/config/pg_hba.conf.respaldo-AAAA-MM-DD
   echo 'hostssl  tramites_demo  detector_role  <IP_INTERNA_VM1>/32  scram-sha-256' | sudo tee -a /home/siget/config/pg_hba.conf >/dev/null
   ls -li /home/siget/config/pg_hba.conf        # el número de inodo debe ser el mismo que antes
   psql-contenedor.sh -d tramites_demo -c "SELECT pg_reload_conf();"
   psql-contenedor.sh -d tramites_demo -c "SELECT line_number, type, user_name, error FROM pg_hba_file_rules WHERE array_to_string(user_name, ',') LIKE '%detector_role%';"
   ```

   La línea debe aparecer sin error (usa la misma IP interna de VM1 que las de `auditor_role` y `escalador_role`). El archivo debe seguir en `644`. Si la recarga no la toma, reiniciar `siget-postgres.service` (reaplica la etiqueta `:Z`).
2. **VM2, contraseña:** comprobar primero que el registro de sentencias está apagado (`SHOW log_statement;` debe decir `none`), generarla y fijarla por la entrada estándar de psql, y pasarla por una tubería SSH a VM1, **sin imprimirla**:

   ```bash
   PW=$(openssl rand -base64 33 | tr -d '/+=\n' | cut -c1-40)
   printf "ALTER ROLE detector_role PASSWORD '%s';\n" "$PW" | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
   printf %s "$PW" | ssh siget@<VM1> 'podman secret create siget-db-detector-password -'
   unset PW
   ```
3. **VM1, comprobar** (como `siget`): `podman secret ls` lista `siget-db-detector-password` y `siget-ca`. No se lee su valor.

### 43.6 Imagen candidata y verificaciones (VM1)

Con la base ya migrada, en VM1: guardar la imagen en uso (`podman tag localhost/siget-backend:dev localhost/siget-backend:respaldo-AAAA-MM-DD`, ver 39.10), reconstruir con el código nuevo y correr cada comando contra la base real (todos se revierten) **antes de reiniciar**:

1. `verificar_esquema`: el modelo `AlertaSeguridad` coincide con la tabla.
2. `verificar_plataforma`: trae el método nuevo `_alertas` (la API lista y revisa, la ciudadanía y los demás operadores reciben 403, el auditor lee por su conexión, `app_role` no inserta ni borra ni reabre, y la revisión exige nota). **Es la primera vez que corre contra la base real** (lección de 40.9): si falla, revisar primero si es un error del paso y no de la base. **Limitación conocida:** `app_role` no puede crear alertas (solo las inserta la función del detector, que corre como `detector_role`), así que la revisión de punta a punta usa una alerta real **abierta** si existe (todo se revierte) y, si no hay ninguna, el paso lo dice y esa parte queda cubierta por `pruebas-alertas.sql`.
3. `verificar_politicas` (el simulador ahora lista **30** acciones), `verificar_autenticacion`, `verificar_tramites`, `verificar_equipo`, `verificar_auditoria` e `verificar_integracion` como regresión.
4. El propio detector, con la imagen candidata y el rol de verdad (esta corrida **sí deja alertas** reales, y es lo que se quiere: ver 43.9):

   ```bash
   podman run --rm --secret siget-db-detector-password,mode=0444 --secret siget-ca,mode=0444 \
     -e DJANGO_SETTINGS_MODULE=config.settings_detector -e SIGET_DB_DETECTOR_PASSWORD_FILE=/run/secrets/siget-db-detector-password \
     -e SIGET_DB_SSLROOTCERT=/run/secrets/siget-ca -e SIGET_CACHE_DIR=/tmp/siget-cache-detector \
     --read-only --tmpfs /tmp --cap-drop=ALL --security-opt=no-new-privileges \
     localhost/siget-backend:<etiqueta-candidata> python manage.py detectar_anomalias
   ```

   Debe imprimir `detectar_anomalias: N alerta(s) creada(s) o actualizada(s)`. Repetirlo enseguida debe dar `0` (idempotente).

Si algún paso falla, **no desplegar**.

### 43.7 Despliegue, temporizador y ensayo

1. `desplegar.sh` (backend e interfaz; devuelve la inactividad a 10 minutos, ver 34.2). Backend e interfaz pueden ir juntos o separados: la interfaz nueva sin el backend nuevo muestra el panel con un error (las rutas no existen); el backend nuevo con la interfaz vieja no se nota.
2. VM1, como `siget`: copiar `siget-detectar.service` y `siget-detectar.timer` (de `infra/podman/vm1-app-backend/`) a `~/.config/systemd/user/` y activar el temporizador:

   ```bash
   systemctl --user daemon-reload && systemctl --user enable --now siget-detectar.timer
   systemctl --user start siget-detectar.service && journalctl --user -u siget-detectar -n 5
   systemctl --user list-timers siget-detectar.timer
   ```

   La unidad usa la imagen `localhost/siget-backend:dev`, así que el temporizador debe activarse **después** de desplegar la imagen nueva. Con `Persistent=true`, si la VM estaba apagada corre al encender.
3. El ensayo (`demo/ensayo.py`): trae tres comprobaciones nuevas sobre la consola de alertas (responde al operador de seguridad **atravesando nginx**, sin sesión da 401 y identidades recibe 403). **No revisa alertas reales.**

### 43.8 Qué hacer si algo sale mal

- **La migración falla:** al ser transacciones, no queda nada a medias en cada una (si fallara solo la segunda, queda la tabla sin el rol: se crea el rol a mano con el mismo bloque y se sigue); se corrige y se repite el ensayo.
- **Hay que detener la detección:** `systemctl --user disable --now siget-detectar.timer` no toca datos. Las alertas ya creadas quedan (son evidencia y nadie las borra).
- **Hay que volver atrás el código:** `podman tag localhost/siget-backend:respaldo-AAAA-MM-DD localhost/siget-backend:dev`, reiniciar el backend (como `siget`) y restaurar la interfaz desde su respaldo. La base migrada funciona con el backend anterior (43.1).
- **Se sospecha del rol:** `ALTER ROLE detector_role NOLOGIN` lo deja sin entrar y no toca nada más.
- **Si la función diera problemas**, se corrige hacia adelante; revertir la base es la última opción (restaurar `pre-019`, **perdiendo todo lo posterior**: avisar antes). No se hace `DROP` a mano en producción.

### 43.9 Gotchas y riesgos aceptados

- **Las crea la base, no la aplicación.** `app_role` no puede insertar alertas: solo `detector_role`, ejecutando la función. Cualquier `INSERT` a mano en `psql` como superusuario también valdría, pero nada lo hace.
- **Una alerta abierta por (regla, persona, IP).** Si el patrón sigue, se actualizan `conteo` y `ultima_vez`; no se crean más. `conteo` es el **máximo de eventos en una ventana** (10 minutos o 24 horas según la regla), no el total desde la primera vez.
- **Lo revisado no se repite con los mismos eventos.** Una alerta revisada o descartada se acuerda hasta su `ultima_vez`; si el patrón continúa, los eventos **posteriores** abren una alerta nueva. Es lo que se quiere: una ráfaga que sigue después de revisarla merece otra alerta.
- **Ventana de lo que se mira.** Las reglas de 10 minutos revisan la **última hora** y las de 24 horas, el último día. Si el temporizador estuvo detenido más de eso, una ráfaga vieja ya no se detecta. Los eventos solo son visibles al confirmarse la transacción que los escribió, pero como cada corrida mira toda la ventana, uno que se confirma tarde se ve en la corrida siguiente.
- **Las primeras corridas pueden crear alertas por eventos de los ensayos del último día** (cierres de sesión por reúso, bloqueos de las pruebas). Es normal: se revisan o descartan con nota.
- **La IP es la que pone nginx** (`X-Real-IP`). Varias personas detrás de una misma salida a internet suman sus fallos en una sola ráfaga; quien rota de IP no la dispara (la regla `denegaciones_persona` y los bloqueos por cuenta lo cubren en parte). Una IP con formato inválido en un evento se ignora (no rompe al detector).
- **Solo lo ve quien entra a la consola.** No hay otro canal (correo, mensajería): el operador de seguridad ve el contador de abiertas al abrir su consola. Una notificación activa sería una mejora futura.
- **Sin política de retención.** La tabla solo crece (nadie borra); definirla antes de que pese.
- **La nota de la revisión queda en la alerta, no en los eventos de seguridad** (ahí solo van el identificador, la regla y el resultado). Pedir a quien revise que no escriba contraseñas ni datos personales en ella (la ventana lo recuerda).
- **Quien revisa es quien tiene la sesión.** El disparador rechaza una revisión a nombre de otro operador y la seguridad por filas solo deja ver y revisar a un operador de seguridad con la cuenta activa: aunque la API tuviera un error, un usuario sin ese rol no ve ni toca nada.
- **`detalle.por_nombre` cuenta todo el tramo, no solo la ventana del `conteo`.** Es el total de eventos de cada nombre entre `primera_vez` y `ultima_vez`: puede sumar más que `conteo`, que es el máximo de **una** ventana (10 minutos o 24 horas).
- **El detector toma `SHARE ROW EXCLUSIVE` sobre `alerta_seguridad` al empezar.** Así una revisión simultánea no se cruza con su `UPDATE` y dos detectores no corren a la vez; la revisión espera lo que dure la corrida (un instante). Lo hace como `siget_owner`, dueño de la tabla (`SECURITY DEFINER`): `detector_role` no necesita más permisos. Una transacción larga que haya actualizado alertas (por ejemplo `verificar_plataforma` revisando una alerta real) retiene su bloqueo hasta terminar y el detector espera.
- **Una persona que no existe no genera alerta.** `decision_pdp.actor_id` no tiene clave foránea y podría traer un id huérfano: `denegaciones_persona` lo descarta (`JOIN` con `usuario`), porque su `INSERT` fallaría por la clave foránea de `alerta_seguridad.usuario_id` y abortaría **todas** las reglas de la corrida. Las otras reglas leen `evento_seguridad.actor_id`, que sí tiene la clave foránea.
- **El ensayo (`demo/ensayo.py`) no debe provocar alertas reales.** Corre contra producción y cada negación del PDP queda en `decision_pdp`: ninguna cuenta del ensayo debe llegar a 5 negaciones en 10 minutos (umbral de `denegaciones_persona`). Si tras un ensayo aparece una alerta abierta de una cuenta `*.mop`, `*.identidades` o similar, es de esto: descartarla con nota.

- **El ensayo dispara alertas a propósito (decisión aceptada).** Prueba que fabio, ana e ivan **no** pueden hacer lo que no les corresponde, y cada uno junta 5 o 6 denegaciones del PDP en pocos minutos: la regla `denegaciones_persona` crea o actualiza su alerta en cada ensayo. Es el detector funcionando, no un falso positivo. **No** se excluyen cuentas del detector (una cuenta de demostración comprometida pasaría sin alertas) ni se sube el umbral (bajaría la sensibilidad para todos). Después de cada ensayo, el operador de seguridad las descarta con la nota «ensayo de la demostración».

### 43.10 Registro de la aplicación

Aplicado el **26 de noviembre de 2026**, a las 11:41. Evidencia en `docs/sdlc/evidencia/18_alertas_*`.

1. **VM2, respaldo verificado:** `tramites_demo-20261126-114113.dump` (19 tablas, restauración probada), copiado como `pre-019-…` (SHA-256 `caec24b7a3b417f5…`).
2. **Ensayo de la 019 junto con `pruebas-alertas.sql`** en una sola transacción revertida (armado como dice 43.3): **57 de 57 a la primera**. Después no quedaba ni la tabla, ni el rol, ni la función. Las ventanas deslizantes y el `ON CONFLICT` contra el índice parcial, que eran los puntos de riesgo, funcionaron sin cambios.
3. **Migración real** y las mismas pruebas sobre la base migrada: 57/57. Regresión de las pruebas de la base anteriores: escalamiento 10/10 y notificaciones 36/36.
4. **`pg_hba.conf`:** línea de `detector_role` (desde `192.168.100.10/32`, como `escalador_role`) agregada con `tee -a` sobre el **mismo inodo** (50628156 antes y después), permisos 644, respaldo `pg_hba.conf.respaldo-2026-11-26`; `pg_reload_conf()` la tomó sin error (`pg_hba_file_rules`, línea 9). `log_statement` estaba en `none`.
5. **Contraseña de `detector_role`:** generada en VM2 (40 caracteres), fijada por la entrada estándar de psql y pasada por una tubería SSH directo a `podman secret create siget-db-detector-password -` en VM1. **Nunca se mostró ni se guardó en un archivo.**
6. **VM1, imagen candidata** (`alertas-candidata`) y las 8 verificaciones **antes** de reiniciar, todas a la primera: `verificar_plataforma` **147/147** (con las alertas), `verificar_tramites` 214/214, `verificar_autenticacion` 200/200, `verificar_politicas` 41/41, `verificar_equipo` 51/51, `verificar_auditoria` 34/34, `verificar_integracion` 15/15 y `verificar_esquema` OK. Despliegue de backend e interfaz con respaldo (`respaldo-2026-11-26`).
7. **Temporizador** `siget-detectar.timer` instalado y activo (la unidad es idéntica a la del escalador salvo los nombres). Primera corrida a mano: `0 alerta(s)` (sin actividad sospechosa reciente; las denegaciones de las personas de prueba ya revertidas se ignoraron sin romper nada, que era el hallazgo medio de la revisión).
8. **Ensayo completo: 116/116** (con la consola de alertas atravesando nginx, 401 sin sesión y 403 para custodia de secretos). La corrida del detector después del ensayo abrió **dos alertas** `denegaciones_persona`: `fabio.mop` (6) e `ivan.identidades` (5), con el desglose por política y nada sensible. Es lo que el ensayo provoca a propósito (43.9). Quedaron abiertas para mostrar en la defensa cómo las revisa el operador de seguridad.

**Volver atrás:** `systemctl --user disable --now siget-detectar.timer` (como `siget`) detiene la detección sin tocar datos; la imagen anterior es `respaldo-2026-11-26` y la interfaz `frontend.respaldo-2026-11-26`. El backend anterior funciona con la base migrada.

## 44. Catálogo de la institución: aplicar la migración 020 (gestión de trámites por la coordinación)

**Estado: aplicado en producción el 26 de noviembre de 2026** (registro en 44.9).

### 44.1 Qué cambia y en qué orden hay que aplicarlo

La migración [`020-catalogo-institucion.sql`](../database/migraciones/020-catalogo-institucion.sql) (una sola transacción, como `siget_owner`):

- agrega `tipo_tramite.activo` (`boolean NOT NULL DEFAULT true`), `tipo_tramite.version` (entero desde 1, control de concurrencia: lo sube solo el disparador) y tres `CHECK` (`sla_dias` de 1 a 365, `nombre` de 3 a 150 caracteres sin contar los espacios de los bordes y `formulario` de a lo sumo 16 KB con `pg_column_size`, como `tramite_datos_tamano` de la 017);
- agrega `tramite.formulario` (`jsonb NOT NULL`, lista): **la copia del formulario del tipo al crearse el trámite**. La pone la base (disparador `tramite_copia_formulario`, `BEFORE INSERT`, que ignora lo que mande la aplicación) y es inmutable (disparador `tramite_formulario_inmutable`, `BEFORE UPDATE … WHEN (OLD.formulario IS DISTINCT FROM NEW.formulario)`, que vale también para el dueño y el superusuario; `app_role` no tiene `UPDATE` sobre la columna). Los trámites que ya existen se rellenan en la propia migración con el formulario **actual** de su tipo: es exacto solo si nadie cambió formularios todavía (ver 44.8). Encaja con la 017 y la 018 sin tocarlas: `validar_cambio_de_datos` solo mira `datos`, `validar_respuesta_solicitante` se activa al cambiar estado, funcionario o datos, y las notificaciones se generan `AFTER UPDATE OF estado, escalado_en`;
- da a `app_role` `UPDATE (nombre, sla_dias, audiencia, formulario, activo)` sobre `tipo_tramite` (nunca `id` ni `institucion_id`; sigue sin `DELETE`);
- crea `siget.es_coordinador_vigente()` y `siget.formulario_invalido()`, el disparador `tipo_tramite_valida` (con contexto de usuario exige coordinación **vigente** de esa institución y cuenta activa; **sin contexto rechaza a `app_role`** —se mira `session_user`— y deja pasar al dueño y al superusuario; valida la estructura del formulario cuando se crea o cambia el tipo, con opciones de hasta 120 caracteres y ayuda de hasta 300; lleva la `version`; `id` e `institucion_id` no cambian jamás) y el disparador `tramite_valida_tipo_activo` (un tipo desactivado no admite trámites nuevos; lee el tipo con `FOR SHARE`, así nadie lo desactiva ni lo cambia mientras se crea el trámite);
- crea la tabla inalterable `siget.catalogo_cambio` (la escribe el disparador `tipo_tramite_registra`; ni `UPDATE`, ni `DELETE`, ni `TRUNCATE`, tampoco para el dueño) con seguridad por filas: `app_role` solo ve las filas de instituciones donde la persona del contexto es coordinadora vigente, `auditor_role` lee todo; nada para `pgadmin_lectura`, `escalador_role`, `detector_role` ni `checkpoint_app`.

**La base va primero, el código después.** El backend nuevo lee `activo` y la tabla nueva: sin la migración, `GET /catalogo/tipos-tramite/`, `POST /tramites/` y las rutas `/catalogo/institucion/…` darían error 500. El backend **viejo** funciona con la base ya migrada: la columna tiene valor por defecto, el disparador de `tramite` solo actúa sobre tipos desactivados (no hay ninguno hasta que alguien use la interfaz nueva), el viejo no escribe `tipo_tramite`, el `INSERT` de `tramite` del viejo no menciona `formulario` y la base pone la copia igual, y `catalogo_cambio` no le estorba. **Una excepción:** el `verificar_integracion` **anterior** crea tipos como `app_role` sin contexto y ahora la base lo rechaza (`42501`); el nuevo fija contexto de una coordinación de cada institución antes de crearlos, así que hay que correr el comando de la imagen nueva. **Esto se razonó leyendo las migraciones; no se ejecutó**: se comprueba en 44.4 y 44.6.

**No hay ruta de primer nivel nueva:** `/catalogo/` ya está en la lista de `location` de `infra/podman/vm1-app-backend/nginx.conf` y en `frontend/vite.config.js`. El ensayo (`demo/ensayo.py`) pide `/catalogo/institucion/<id>/tipos/` y `…/cambios/` con la sesión de la coordinadora para comprobar que atraviesan nginx (lección de 42.9). **El ensayo no crea ni cambia tipos reales:** la gestión completa la prueba `verificar_equipo`.

**El alta de una institución no se rompe:** la consola del operador de catálogo (`plataforma/servicio.py`, `_aplicar`) solo inserta en `siget.institucion`; no inserta tipos de trámite, así que no pasa por el disparador. (La «Solicitud interinstitucional de información» la sembró la migración 012 solo para las instituciones que existían entonces.) Se comprueba en `pruebas-catalogo.sql`.

### 44.2 Respaldo previo, verificado

Igual que 42.2 y 43.2: `systemctl start siget-respaldo.service` en VM2, comprobar que terminó bien, y un respaldo manual con sello `pre-020` que la retención de 14 días no borra:

```bash
sudo -u postgres pg_dump -Fc -d tramites_demo -f /var/backups/siget/pre-020-tramites_demo-AAAAMMDD-HHMM.dump
```

No seguir si el respaldo no se pudo restaurar. Los archivos tienen permisos 600 y **no van al repositorio**.

### 44.3 Ensayo con `ROLLBACK`, junto con las pruebas

La migración es **una sola** transacción: para ensayarla junto con sus pruebas basta cambiar su `COMMIT;` final por `RESET ROLE;` (las pruebas corren como superusuario y cambian de rol por su cuenta) y pegar las pruebas sin su propio `BEGIN;` (ya terminan en `ROLLBACK;`):

```bash
{ sed -e 's/^COMMIT;$/RESET ROLE;/' database/migraciones/020-catalogo-institucion.sql
  sed '1,/^BEGIN;$/d' database/pruebas-catalogo.sql; } > /tmp/020-ensayo.sql
cat /tmp/020-ensayo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Debe terminar en `ROLLBACK` sin errores y con `RESUMEN: N de N comprobaciones PASAN, 0 FALLAN`. Después, confirmar que no quedó nada: `\d siget.catalogo_cambio` debe decir que no existe la relación, `\d siget.tipo_tramite` no debe tener la columna `activo` y `\df siget.es_coordinador_vigente` que no hay función.

Las pruebas crean sus propias instituciones (`p020_inst_*`), personas (`p020_*`) y tipos, y comprueban **como `app_role` con el contexto de cada persona** (`set_config('app.usuario_id', …)`). Usan `SET LOCAL session_replication_role = replica` solo para sembrar un tipo anterior a las reglas, y por eso piden superusuario (el que da `psql-contenedor.sh`). Para probar que `app_role` **sin contexto** no escribe usan `SET LOCAL SESSION AUTHORIZATION app_role` y no `SET ROLE`: el disparador mira `session_user`, que `SET ROLE` no cambia (seguiría siendo el superusuario). No usar `psql -1`.

**Correr las pruebas consume secuencias aunque terminen en `ROLLBACK`** (ids de `tipo_tramite`, `tramite`, `usuario`, `catalogo_cambio`…): en producción quedarán huecos en los ids, sobre todo en `catalogo_cambio`. No son borrados ni alteraciones del registro: una secuencia no se revierte nunca. Conviene dejarlo anotado antes de que alguien los vea y se alarme.

**Es la primera vez que el script corre contra PostgreSQL**: si algo falla, revisar primero si es un error de la prueba y no de la migración. Los puntos donde más conviene mirar: la expresión regular de `formulario_invalido` (`~` con `{0,39}`), el `RETURNING … INTO` bajo `app_role` (necesita `SELECT`, que tiene), el orden en que PostgreSQL evalúa disparadores antes que los `CHECK` (las pruebas esperan `P0001` para el formulario y `23514` para plazo y nombre) y que `intenta()` reciba `42501` y no otro código cuando falta el permiso de columna.

### 44.4 Migración real y pruebas de la base

```bash
cat database/migraciones/020-catalogo-institucion.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
cat database/pruebas-catalogo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Todas deben decir `PASA`. Después, la **regresión de las pruebas de base anteriores**, que no deben cambiar (el disparador nuevo toca `tramite`, `tipo_tramite` y el contexto de sesión):

```bash
cat database/pruebas-escalamiento.sql   | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
cat database/pruebas-notificaciones.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
cat database/pruebas-alertas.sql        | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Esperado: escalamiento 10/10, notificaciones 36/36 y alertas 57/57 (los números de 42.9 y 43.9). `pruebas-escalamiento.sql` y `pruebas-notificaciones.sql` insertan `tipo_tramite` como dueño y sin contexto: el disparador nuevo debe dejarlos pasar.

Comprobar además, **con un login real de `app_role`** (regla del README de migraciones) y no solo como superusuario:

- `\dp siget.tipo_tramite`: `app_role` con `r`, `a` y `w` **solo** en `nombre`, `sla_dias`, `audiencia`, `formulario` y `activo`; sin `d`.
- `\dp siget.catalogo_cambio`: `app_role` y `auditor_role` solo `r`; ningún permiso para `pgadmin_lectura`, `escalador_role`, `detector_role` ni `checkpoint_app`.
- `select count(*) from siget.catalogo_cambio;` como `app_role` **sin contexto** debe dar `0`.
- `select count(*) from siget.tipo_tramite where activo;` debe coincidir con el total (todos los tipos existentes quedan activos), y `select min(version), max(version) from siget.tipo_tramite;` debe dar `1, 1`.
- La copia del formulario: `select count(*) from siget.tramite t join siget.tipo_tramite tt on tt.id = t.tipo_tramite_id where t.formulario is distinct from tt.formulario;` debe dar `0` **justo después de migrar** (antes de que nadie edite un tipo), y `\d siget.tramite` debe mostrar `formulario jsonb not null` con sus dos disparadores. Como `app_role`: `select has_column_privilege('app_role', 'siget.tramite', 'formulario', 'UPDATE');` debe dar `f`.

Marcar la migración como aplicada (fecha) en `database/migraciones/README.md`.

### 44.5 Imagen candidata y verificaciones (VM1)

Con la base ya migrada, en VM1: guardar la imagen en uso (`podman tag localhost/siget-backend:dev localhost/siget-backend:respaldo-AAAA-MM-DD`, ver 39.10), reconstruir con el código nuevo y correr cada comando contra la base real (todos se revierten) **antes de reiniciar**:

1. `verificar_esquema`: `TipoTramite.activo` y el modelo `CatalogoCambio` coinciden con la base.
2. `verificar_equipo`: trae el método nuevo `_catalogo` (la coordinación lista, crea, edita, desactiva y reactiva por la API; los demás reciben 403 o 404; los datos inválidos dan 400 por campo; el historial queda en orden y a nombre de quien lo hizo; las ediciones mandan la `version` y una versión vieja da 409; y sondeos directos como `app_role` comprueban los disparadores, la seguridad por filas, los permisos por columna y la inalterabilidad). Si la otra institución no tuviera ningún tipo, los pasos que dependen de él salen como «omitido» y no fallan. **Es la primera vez que corre contra la base real** (lección de 40.9): si falla, revisar primero si es un error del paso y no de la base. Sus decisiones del PDP se capturan en memoria, así que no deja ninguna negación real en `decision_pdp`.
3. `verificar_integracion` (crea una coordinación por institución y fija su contexto **antes** de crear los tipos, porque la base ya no deja escribir en el catálogo a `app_role` sin contexto), `verificar_tramites`, `verificar_politicas` (siguen siendo **30** acciones: no se agregó ninguna), `verificar_plataforma`, `verificar_autenticacion` y `verificar_auditoria` como regresión.

Si algún paso falla, **no desplegar**.

### 44.6 Despliegue y ensayo

1. `desplegar.sh` (backend e interfaz; devuelve la inactividad a 10 minutos, ver 34.2). Backend e interfaz pueden ir juntos o separados: la interfaz nueva sin el backend nuevo muestra el módulo con un error (las rutas no existen); el backend nuevo con la interfaz vieja no se nota. Hay un módulo nuevo en el menú de la coordinación (`catalogo_institucion`, también en `matriz.json` del mock).
2. El ensayo (`demo/ensayo.py`): trae **tres comprobaciones nuevas** sobre el catálogo (la coordinadora lista el catálogo de su institución y su historial **atravesando nginx**, y la supervisión recibe 403); la cuenta anterior era 116. La única negación nueva es de `saul.mop` (de 2 a 3 en 10 minutos, lejos del umbral de 5 de `denegaciones_persona`, migración 019): ninguna cuenta nueva llega a 5. **No crea ni cambia tipos reales.**
3. Probar a mano, con la coordinadora y su segundo factor: abrir «Catálogo de la institución», crear un trámite de prueba con un campo de cada tipo, ver la vista previa, desactivarlo y confirmar que desaparece de «Iniciar un trámite», reactivarlo y revisar el historial. Un tipo de prueba **no se puede borrar**: déjelo desactivado (o reutilícelo).

### 44.7 Qué hacer si algo sale mal

- **La migración falla:** al ser una transacción, no queda nada a medias; se corrige y se repite el ensayo.
- **Hay que volver atrás el código:** `podman tag localhost/siget-backend:respaldo-AAAA-MM-DD localhost/siget-backend:dev`, reiniciar el backend (como `siget`) y restaurar la interfaz desde su respaldo. La base migrada funciona con el backend anterior (44.1).
- **Alguien desactivó un tipo por error:** lo reactiva la propia coordinación con el botón «Activar». Si no se puede entrar, el dueño puede hacerlo sin contexto (el disparador lo deja pasar y el historial anota `actor` nulo): `UPDATE siget.tipo_tramite SET activo = true WHERE id = N;` ejecutado como `siget_owner` en la base.
- **Si algo de la base diera problemas**, se corrige hacia adelante; revertir la base es la última opción (restaurar `pre-020`, **perdiendo todo lo posterior**: avisar antes). No se hace `DROP` a mano en producción. `catalogo_cambio` es evidencia: nadie la edita ni la borra.

### 44.8 Gotchas y riesgos aceptados

1. **Sin contexto de usuario, el disparador rechaza a `app_role` y deja pasar a quien no lo es** (el dueño y el superusuario: las migraciones, los datos de arranque, el mantenimiento y las pruebas de base). Se mira `session_user` y no `current_user` porque dentro de la función `SECURITY DEFINER` el `current_user` es el dueño. Consecuencia práctica: un `SET ROLE app_role` hecho por un superusuario **no** cambia `session_user` y por tanto pasa; solo cuenta una conexión abierta como `app_role` (la de la API). Una consulta suelta con la credencial de la aplicación y sin contexto ya no puede tocar el catálogo. Los demás disparadores del esquema siguen dejando pasar sin contexto: este es más estricto a propósito.
2. **«Inalterable» vale contra DML.** `catalogo_cambio` (y, igual que en la 019, el resto de lo inalterable) está protegido contra `UPDATE`, `DELETE` y `TRUNCATE` por disparadores, incluso para el dueño. Pero el dueño puede deshabilitar los disparadores (`ALTER TABLE … DISABLE TRIGGER`) y el superusuario puede usar `session_replication_role = replica`: contra eso la base no tiene barrera. Lo cubren el control de quién tiene el rol dueño o superusuario, los respaldos y la auditoría del servidor. Lo mismo vale para la inmutabilidad de `tramite.formulario`.
3. **La copia del formulario del backfill es exacta solo si nadie cambió formularios antes de migrar.** Se rellena con el formulario actual de cada tipo; hasta la 020 solo se podía cambiar un formulario con una migración, y desde la 017 no se cambió ninguno, así que es exacta. Si antes de aplicar alguien hubiera editado a mano un `tipo_tramite.formulario`, los trámites anteriores quedarían con la versión nueva (no hay de dónde recuperar la vieja): comprobarlo antes mirando en el historial del servidor si se tocó `tipo_tramite.formulario` desde la 017.
4. **Una carrera mínima al crear un trámite:** la API valida `datos` con el formulario que leyó del tipo y la base copia el que ve al insertar (con `FOR SHARE`, así que un cambio concurrente espera o ya estaba hecho). Si la coordinación cambia el formulario justo entre la lectura y el `INSERT`, el trámite nace con el formulario nuevo y datos validados con el anterior. Es poco probable, no pierde ni expone datos y el trámite se ve con la copia real; no se cierra con un bloqueo en la API.
5. **Editar es optimista:** el `PATCH` exige la `version` y responde `409 version_desactualizada` si otra persona cambió el tipo antes. No hay bloqueo de edición: dos coordinadoras pueden abrir el editor a la vez y la segunda en guardar recibe el aviso de recargar (pierde lo que escribió, la interfaz no fusiona).
6. **Si la base niega el permiso (`42501`) la API responde `403`** y deja el evento de seguridad `catalogo_denegado_por_la_base` (quién, institución y método). Un evento aislado es esperable si a alguien le quitan la coordinación con la pantalla abierta; varios seguidos de la misma cuenta merecen mirarse.
7. **El nombre se compara sin importar mayúsculas con `__iexact`**, que usa `UPPER()` de la base: con una configuración regional `C`, las diferencias solo de mayúsculas en letras con tilde (`á` y `Á`) no se detectan. La unicidad de la base (`UNIQUE (institucion_id, nombre)`) es sensible a mayúsculas de todos modos.
8. **Desactivar no toca los trámites existentes:** siguen su curso y la bandeja los sigue mostrando con su copia del formulario.
9. **El formulario de un tipo se puede cambiar con trámites ya iniciados:** esos trámites **no** cambian: el detalle muestra la copia con la que nacieron y la subsanación valida contra esa copia, así que ningún dato queda sin campo ni se pierde al corregir. Lo nuevo solo vale para los trámites que se creen después.
10. **`matriz.json` del mock** se regeneró localmente con `matriz.construir()` (solo cambió el módulo nuevo y el listado de la coordinación); la próxima captura real con `capturar_fixtures.py` debe dar lo mismo.

### 44.9 Registro de la aplicación

Aplicado el **26 de noviembre de 2026**, a las 13:22. Evidencia en `docs/sdlc/evidencia/19_catalogo_*`.

1. **VM2, respaldo verificado:** `tramites_demo-20261126-132145.dump` (20 tablas, restauración probada), copiado como `pre-020-…` (SHA-256 `751b22dd5ea94dee…`).
2. **Ensayo de la 020 junto con `pruebas-catalogo.sql`** en una sola transacción revertida: **82 de 82 a la primera**, incluido `app_role` sin contexto rechazado por `session_user`. Después no quedaba ni la tabla `catalogo_cambio` ni las columnas nuevas.
3. **Migración real:** completó la copia del formulario en los **103 trámites** existentes (`UPDATE 103`, 103 de 103 con copia). Las pruebas de la base sobre la base migrada siguieron en verde: catálogo, escalamiento (10/10), notificaciones (36/36) y alertas (57/57).
4. **VM1, imagen candidata** (`catalogo-candidata`) y las 8 verificaciones **antes** de reiniciar, todas a la primera: `verificar_equipo` **133/133** (con la gestión del catálogo), `verificar_plataforma` 154/154, `verificar_tramites` 214/214, `verificar_autenticacion` 200/200, `verificar_politicas` 41/41, `verificar_auditoria` 34/34, `verificar_integracion` 15/15 (ya fija el contexto de una coordinación antes de crear tipos) y `verificar_esquema` OK. Despliegue de backend e interfaz con respaldo (`respaldo-2026-11-26b`).
5. **Ensayo completo: 119/119**, con la coordinación listando el catálogo y su historial a través de nginx y la supervisión recibiendo 403.

**Volver atrás:** imagen `respaldo-2026-11-26b` como `dev` y reiniciar el backend; interfaz desde `frontend.respaldo-2026-11-26b`. Revertir la base solo restaurando `pre-020-…` (perdiendo lo posterior).

---

## 45. Plataforma final: se retira «Roles y permisos» (sin migración)

**Estado: aplicado en producción el 30 de noviembre de 2026** (registro en 48.9, que cubre juntas las secciones 45 a 48).

Cambio de código, de nginx y de interfaz. **No hay migración**: la base no se toca (la pantalla solo leía el catálogo de PostgreSQL y el PDP).

### 45.1 Qué cambia

1. **Backend:** se eliminan `apps/autorizacion/{matriz,simulador,vistas,urls}.py` y la línea `path("politicas/", ...)` de `config/urls.py`. `/politicas/matriz/`, `/politicas/simular/` y `/politicas/base-de-datos/` pasan a **404** (no hay ruta). El módulo `roles_permisos` sale del catálogo de `modulos.py`: `/auth/yo/` ya no lo incluye para ningún rol. **`pdp.py` no cambia.**
2. **nginx:** `politicas` sale de la lista de `location` (`infra/podman/vm1-app-backend/nginx.conf`). Sin la ruta, `/politicas/` cae en `location / { return 404; }` y ni llega a Django (doble cierre).
3. **Interfaz:** se eliminan `Permisos.jsx`, `Simulador.jsx`, `escenarios.json`, los datos de ejemplo `matriz.json`, `simulador.json` y `base-de-datos.json`, sus pruebas y `simulador.css`. `politicas` sale del proxy de `vite.config.js`. La sección del menú «Seguridad y permisos» pasa a llamarse **«Seguridad»** (queda «Mi seguridad» y «Segundo factor (MFA)»).
4. **Textos de plataforma final:** el aviso de privacidad ya no dice «entorno de demostración académica» y el alta de instituciones ya no ofrece el tipo «Demostración» (ver 45.5).

### 45.2 Decisión sobre `matriz.py`, `simulador.py` y `verificar_politicas`

- **`matriz.py` y `simulador.py` se eliminaron.** Solo los usaban las rutas retiradas y sus pruebas. Pero varias pruebas del PDP se apoyaban en la matriz para garantizar «ningún rol puede todo», «cada acción la hace alguien», «cada rol tiene solo su área» y la coherencia de las acciones nuevas (alertas, notificaciones, cambio de contraseña, derechos). Esas garantías **se conservan** sobre el PDP directamente: `tests/ejemplos_pdp.py` (solo para pruebas; evalúa `decidir()` para los diez roles y todas las acciones) y `tests/test_pdp_garantias.py` (antes `test_matriz.py`). Se eliminaron las pruebas de lo que ya no existe (el simulador, las etiquetas y grupos de la matriz, la vista por módulo).
- **`verificar_politicas` se conserva con el mismo nombre** (lo llaman `ejecutar-comando.sh`, el runbook y las evidencias). Ahora: (a) comprueba que `/politicas/matriz/`, `/politicas/base-de-datos/`, `/politicas/simular/` y `/politicas/` responden 404 con y sin sesión; (b) mantiene todas las comprobaciones de la base real, que ahora leen el catálogo de PostgreSQL con su propia consulta (antes pasaban por la ruta); (c) comprueba una decisión del PDP evaluado directamente; (d) conserva la actividad de seguridad propia. Se retiran los pasos del simulador y de la matriz.

### 45.3 Despliegue (producción)

1. **Sin migración ni respaldo de base** (no hay cambio de esquema). Igualmente, respaldo de la imagen y de la interfaz de VM1 (`respaldo-AAAA-MM-DD`).
2. **Imagen candidata** del backend verificada **antes de reiniciar**: `verificar_politicas` (con los pasos nuevos de 404), `verificar_autenticacion`, `verificar_plataforma`, `verificar_tramites`, `verificar_equipo`, `verificar_auditoria`, `verificar_integracion` y `verificar_esquema`. Solo con todas en verde se etiqueta como `dev`.
3. **nginx de producción, editado en el mismo inodo** (el archivo está montado en el contenedor; ver 35.3 y 42.9). Respaldo primero (`nginx.conf.respaldo-AAAA-MM-DD`), después editar **sin reemplazar el archivo** (por ejemplo `sudo sh -c 'cat nuevo.conf > /home/siget/config/nginx.conf'`; nada de `mv` ni `sed -i`, que cambian el inodo y el contenedor seguiría viendo el viejo). Quitar `politicas|` de la lista del `location ~ ^/(auth|...)`. Luego `nginx -t` dentro del contenedor y `nginx -s reload` (no corta conexiones).
4. **Interfaz** (`desplegar.sh`). Backend e interfaz pueden ir juntos o separados: la interfaz vieja con el backend nuevo mostraría «Roles y permisos» con un error (la ruta ya no existe); la interfaz nueva con el backend viejo funciona (solo no pide esas rutas).
5. **Ensayo** (`demo/ensayo.py`): el menú de la ciudadanía ya no espera `roles_permisos`; hay una comprobación que confirma que `/politicas/matriz/` responde 404 **a través de nginx** y la sección 8 pasa a comprobar los 404 de `/politicas/base-de-datos/` y `/politicas/simular/`. Son **dos comprobaciones menos** que antes (de 119 a 117 esperadas; anotar la cifra real al desplegar). Los 404 no son denegaciones del PDP: no suman al umbral de 5 en 10 minutos de `denegaciones_persona`.

### 45.4 Qué hacer si algo sale mal

- **Volver atrás el código:** `podman tag localhost/siget-backend:respaldo-AAAA-MM-DD localhost/siget-backend:dev`, reiniciar el backend y restaurar la interfaz desde su respaldo. Como no hay migración, la base sirve con ambas versiones.
- **nginx no recarga o responde mal:** restaurar con `sudo sh -c 'cat /home/siget/config/nginx.conf.respaldo-AAAA-MM-DD > /home/siget/config/nginx.conf'` y `nginx -s reload`.

### 45.5 Rastros de la demostración (inventario)

- **Cambiados en código:** el aviso de privacidad (`derechos.py`) sin la frase «entorno de demostración académica» (la versión `AVISO_VERSION` **no** se subió: la frase no cambia ninguna obligación; si se quiere que quien ya aceptó lo vuelva a aceptar, hay que subirla); el formulario de alta de instituciones ya no ofrece el tipo «Demostración» (siempre «real»).
- **Se dejan como opción configurable:** `SIGET_AVISO_DEMOSTRACION` (el aviso «Demostración académica» de la pantalla de acceso; apagado en producción) y, solo en desarrollo, el modo de ejemplo `?mock=`.
- **Dato de la base (no tocado):** las instituciones MINSA, MOP y MiAmbiente tienen `tipo = 'demostracion'` (migración 005) y de ahí sale la etiqueta «Demostración» de «Iniciar un trámite» (`Tramites.jsx`, que no se toca en este cambio) y de la consola de catálogo; los trámites «Trámite de demostración (MINSA|MOP|MiAmbiente)» (migraciones 005 y 017). Actualización sugerida, como `siget_owner`, **en una migración numerada** (021) con respaldo previo: `UPDATE siget.institucion SET tipo = 'real' WHERE nombre IN ('MINSA','MOP','MiAmbiente');`. Renombrar los trámites exige además cambiar la clave del formulario en `apps/tramites/formulario.py` (`FORMULARIOS["Trámite de demostración (%)"]`, que enlaza por nombre) y la migración 017: hacerlo juntas, no solo con un `UPDATE`.

### 45.6 Registro de la aplicación

Aplicado el **30 de noviembre de 2026**, junto con las secciones 46, 47 y 48, en una sola ventana. El código, el nginx y la interfaz de esta sección se desplegaron en el segundo intento de VM1 (imagen candidata `c73aa6edf514`; nginx de producción sin `politicas`, editado en el mismo inodo, y `/politicas/matriz/` en 404). El registro completo, con la evidencia `docs/sdlc/evidencia/20_final_*`, está en **48.9**.

---

## 46. Trámites de la ciudadanía: aplicar la migración 021 (requisitos, constancia y desistir)

**Estado: aplicado en producción el 30 de noviembre de 2026** (registro en 48.9).

### 46.1 Qué cambia y en qué orden hay que aplicarlo

La migración [`021-tramites-ciudadania.sql`](../database/migraciones/021-tramites-ciudadania.sql) son **dos transacciones** (como `siget_owner`):

- **A:** `ALTER TYPE siget.estado_tramite ADD VALUE 'Desistido'`. PostgreSQL no deja usar un valor de enum agregado en la misma transacción y agregarlo **no se puede deshacer**: por eso va aparte y es inocuo (ninguna fila lo usa hasta que alguien desista).
- **B:** `tipo_tramite.requisitos` (jsonb `NOT NULL DEFAULT '{}'`, objeto) con `siget.requisitos_invalido()` (claves `descripcion`, `documentos` y `despues`; textos de hasta 1000, hasta 15 documentos de hasta 200) y `UPDATE (requisitos)` para `app_role`; reemplaza `tipo_tramite_valida` y `tipo_tramite_registra` (los requisitos entran en la validación, la versión y el historial); carga los requisitos de los 12 tipos sembrados (los 6 de la 005 y el interinstitucional de la 012 en cada una de las 6 instituciones; cada `UPDATE` filtra por nombre **y** por `institucion_id`) **por el dueño sin contexto** (suben a la versión 2 y `catalogo_cambio` guarda el cambio con actor nulo); transiciones `Pendiente`, `En Tramitacion` y `En Subsanacion` → `Desistido`; reemplaza `validar_transicion` (a `Desistido` solo pasa la persona solicitante, con motivo) y `validar_respuesta_solicitante` (la persona solicitante puede además desistir); política `tramite_desistir` y recrea el disparador `tramite_valida_solicitante` como `BEFORE UPDATE` **sin lista de columnas** (la 017 lo limitaba a `UPDATE OF estado, funcionario_asignado_id, datos`; con las políticas `tramite_desistir` y `tramite_responder_subsanacion` combinadas por `OR`, es la única barrera sobre lo que puede hacer la persona solicitante, y ahora vigila cualquier cambio suyo en su fila; la lógica de la función no cambia); rehace el índice `tramite_vencidos_sin_escalar` y reemplaza `escalar_vencidos`, `documento_valida`, `tramites_abiertos_de` y `generar_notificaciones` (tipo nuevo `tramite_desistido` en el `CHECK` de `notificacion`).

**La base va primero, el código después.** El backend nuevo lee `requisitos`: sin la migración, el catálogo daría `500`. **El backend viejo funciona con la base migrada** (se razonó leyendo el código, no se ejecutó): las columnas tienen valor por defecto, nadie desiste sin la API nueva y por eso no existe ningún trámite `Desistido` que el viejo no sepa dibujar (su interfaz fallaría en el detalle del personal con un estado desconocido). No hay ruta de primer nivel nueva: todo va bajo `/tramites/` y `/catalogo/`, que ya están en nginx y en `vite.config.js`.

### 46.2 Respaldo previo, verificado

Igual que 44.2 con sello `pre-021`: `systemctl start siget-respaldo.service` en VM2, comprobar que terminó bien y

```bash
sudo -u postgres pg_dump -Fc -d tramites_demo -f /var/backups/siget/pre-021-tramites_demo-AAAAMMDD-HHMM.dump
```

### 46.3 Ensayo con `ROLLBACK`, junto con las pruebas

El bloque A **no se puede ensayar con `ROLLBACK`** (ver 46.1): se aplica de verdad (es inocuo) y el bloque B sí se ensaya con sus pruebas en una transacción revertida:

```bash
sed -n '1,/^COMMIT;$/p' database/migraciones/021-tramites-ciudadania.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
{ sed '1,/^COMMIT;$/d' database/migraciones/021-tramites-ciudadania.sql | sed -e 's/^COMMIT;$/RESET ROLE;/'
  sed '1,/^BEGIN;$/d' database/pruebas-ciudadania.sql; } > /tmp/021-ensayo.sql
cat /tmp/021-ensayo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

**El ensayo toma bloqueos exclusivos sobre `tramite`, `tipo_tramite` y `notificacion` mientras dura** (la transacción queda abierta hasta el `ROLLBACK`): correrlo en una ventana sin tráfico y lejos de los minutos múltiplos de 5, cuando corre el detector. Debe terminar en `ROLLBACK` sin errores y con `RESUMEN: N de N comprobaciones PASAN, 0 FALLAN`. Después, `\d siget.tipo_tramite` no debe tener `requisitos` y `\df siget.requisitos_invalido` no debe existir. **Es la primera vez que corre contra PostgreSQL**: si algo falla, mirar primero si es un error de la prueba. Los puntos de más riesgo: el nombre del `CHECK` de `notificacion` (la migración lo busca por su contenido), `GET STACKED DIAGNOSTICS` en el ayudante `estado_de`, que `RLS` oculte la fila al desistir desde un estado final (`filas0`) y el orden en que se evalúan los disparadores. Las pruebas corren `escalar_vencidos()` sobre toda la base: correrlas fuera de la hora en punto (advertencias en el encabezado del script). **Consumen secuencias aunque se reviertan** (huecos en los ids).

### 46.4 Migración real y pruebas de la base

```bash
cat database/migraciones/021-tramites-ciudadania.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
cat database/pruebas-ciudadania.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Si el bloque A ya se aplicó en el ensayo, repetirlo es seguro (`ADD VALUE IF NOT EXISTS`). Después, la **regresión de todas las pruebas de la base anteriores**, que no deben cambiar (la 021 reemplaza funciones de la 011, 013, 015, 017 y 018):

```bash
for f in escalamiento notificaciones alertas catalogo; do
  cat database/pruebas-$f.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
done
```

Esperado: escalamiento 10/10, notificaciones 36/36, alertas 57/57 y catálogo 82/82 (los de 44.9). Excepción esperable: `select min(version), max(version) from siget.tipo_tramite` ya no da `1, 1`, porque los tipos sembrados subieron a 2. Comprobar con un login real de `app_role`: `has_column_privilege('app_role', 'siget.tipo_tramite', 'requisitos', 'UPDATE')` debe dar `t` y `select count(*) from siget.tipo_tramite where requisitos = '{}'` debe dar `0` para los sembrados. Marcar la migración como aplicada en `database/migraciones/README.md`.

### 46.5 Imagen candidata y verificaciones (VM1)

Con la base migrada: guardar la imagen en uso (`podman tag …:dev …:respaldo-AAAA-MM-DD`), reconstruir y correr cada comando contra la base real **antes de reiniciar**: `verificar_esquema` (el modelo `TipoTramite.requisitos` y los estados), `verificar_tramites` (trae el método nuevo `_ciudadania`: requisitos por la API y la base, constancia propia y ajena, desistir desde cada estado no final, el personal que no puede poner `Desistido`, avisos y documentos), `verificar_equipo`, `verificar_integracion`, `verificar_politicas`, `verificar_plataforma`, `verificar_autenticacion` y `verificar_auditoria`. **`verificar_tramites` no se pudo ejecutar al escribirlo**: si falla, revisar primero si es un error del paso. Si algún paso falla, **no desplegar**.

### 46.6 Despliegue y ensayo

1. `desplegar.sh` (backend e interfaz; devuelve la inactividad a 10 minutos). La interfaz nueva sin el backend nuevo muestra la tarjeta sin requisitos y falla al pedir la constancia.
2. `demo/ensayo.py`: trae la **sección 11** (numerada tras las de los demás frentes) con 12 comprobaciones nuevas (**132 esperadas** en total: 117 del 45, 12 de esta sección y 3 de la 47; anotar la cifra real al desplegar) (requisitos visibles en el catálogo, constancia de un trámite propio y de uno ajeno, desistir de un trámite creado por el propio ensayo). La única negación nueva del PDP es ninguna: lo ajeno da `404` por seguridad por filas y lo demás son `400` y `409` que pasan el PDP; **ninguna cuenta nueva se acerca a 5 negaciones en 10 minutos** (migración 019). El ensayo crea un trámite más (el desistido) y no desiste de ninguno real.
3. Probar a mano: iniciar un trámite y leer «Antes de empezar»; en «Catálogo de la institución», editar los requisitos de un tipo de prueba; pedir la constancia, imprimirla o guardarla como PDF desde el navegador y revisar que no salgan menú ni botones; desistir de un trámite de prueba con el segundo factor y comprobar el aviso al funcionario asignado.

### 46.7 Qué hacer si algo sale mal

- **La migración falla:** el bloque B es una transacción, no queda nada a medias; se corrige y se repite. El bloque A, si ya corrió, queda y no estorba.
- **Hay que volver atrás el código:** `podman tag …respaldo… …:dev`, reiniciar el backend y restaurar la interfaz. Con trámites `Desistido` ya creados, la interfaz vieja no los dibuja bien en el detalle del personal: avisar antes.
- **Un enum no se puede quitar:** revertir la base es restaurar `pre-021` (perdiendo todo lo posterior; última opción).

### 46.8 Gotchas y riesgos aceptados

1. **`Desistido` no se puede deshacer** y lo pone solo la persona solicitante; ni el personal ni el dueño sin contexto (`validar_transicion`). Quien necesite corregir un desistimiento hecho por error debe pedirle a la persona que inicie un trámite nuevo.
2. **El motivo del desistimiento lo leen la persona y el personal** (texto libre; riesgo aceptado como en 40.9).
3. **La constancia es un documento sin firma ni código de verificación:** acredita lo que SIGET muestra, no es un acto administrativo. Pide el estado vigente en la plataforma.
4. **Constancia y personal:** el personal de la institución recibe `403` (decisión del PDP registrada) y no `404`, porque la seguridad por filas sí le deja ver el trámite.
5. **Conteos del PDP, la matriz y el simulador:** el PDP queda en **32** acciones (`desistir_tramite` de esta migración y `ver_indicadores_institucion` de la 022); la matriz y el simulador ya no existen (runbook 45).
6. **Los requisitos se escriben a mano por la coordinación:** son texto de la institución, no un compromiso legal; se muestran como texto plano (nunca HTML).

### 46.9 Registro de la aplicación

Aplicada el **30 de noviembre de 2026**, a las 19:10. El registro completo (respaldo, ensayo, migración real, verificaciones, despliegue y ensayo) está en **48.9**, porque las migraciones 021, 022 y 023 se aplicaron seguidas. Lo propio de la 021: bloque A (valor `Desistido`, irreversible) y bloque B (`UPDATE` de los requisitos y `INSERT` de las transiciones), con **59/59** en el ensayo y en las pruebas de la base. Evidencia: `20_final_respaldo_y_ensayo_021.txt` y `20_final_migraciones.txt`.

## 47. Mis documentos, indicadores de la institución y ayuda: aplicar la migración 022

**Estado: aplicado en producción el 30 de noviembre de 2026** (registro en 48.9). La migración, `database/pruebas-indicadores.sql` y los pasos nuevos de `verificar_equipo` y `verificar_tramites` se escribieron **sin poder ejecutarlos contra PostgreSQL** (no había una base disponible): se prueban al aplicarla, siguiendo este orden. Si algo falla, revisar primero si es un error de la prueba y no de la base (lección de 40.9 y 44.3).

### 47.1 Qué cambia y en qué orden hay que aplicarlo

La migración [`022-indicadores-institucion.sql`](../database/migraciones/022-indicadores-institucion.sql) (una sola transacción, como `siget_owner`) **no cambia ninguna tabla**: crea `siget.indicadores_institucion(p_institucion int) RETURNS jsonb`, `SECURITY DEFINER`, con la ruta de búsqueda fija (`siget, pg_temp`), `EXECUTE` revocado a `PUBLIC` y concedido solo a `app_role`.

- **Solo agregados:** conteo por estado (los cinco de siempre, en 0 si no hay, y cualquier otro que exista, como «Desistido» de la 021), abiertos, vencidos, escalados abiertos, sin asignar, resueltos y tiempo promedio de resolución en días de los últimos 90 días (de la creación del trámite al evento de cambio a `Aprobado` o `Rechazado` en `evento_auditoria`) y trámites abiertos por funcionario (`usuario_id`, `usuario` y conteo, solo de **personal** de esa institución). Sin ids de trámites, sin personas solicitantes, sin contenido.
- **Quién pregunta se comprueba adentro:** `siget.ctx_usuario()` debe ser `supervisor` o `coordinador_institucional` de `p_institucion` con la membresía **no revocada** y la cuenta `activa`. Sin contexto, con una institución nula o inexistente, o sin ese rol: `42501` y ningún dato. Es la segunda defensa; la primera es el PDP (`ver_indicadores_institucion`, sin segundo factor reciente).
- **Por qué una función y no una consulta:** la coordinación no ve trámites (`ctx_instituciones` solo incluye los roles que atienden), igual que con `siget.tramites_abiertos_de()` (011, 44).
- «Abierto» es todo estado distinto de `Aprobado`, `Rechazado` y `Desistido`. La comparación es por texto (`estado` es `varchar`), así que **no depende de que la 021 ya esté aplicada**: antes de la 021 «Desistido» no existe y no cuenta nada.

**La base va primero, el código después.** El backend nuevo llama a la función: sin la migración, `GET /equipo/<id>/indicadores/` daría error 500. «Mis documentos» **no necesita migración** (usa la tabla `documento` y su seguridad por filas de la 015). La interfaz nueva sin el backend nuevo muestra «Mis documentos» e «Indicadores» con un error (las rutas no existen); la «Ayuda» es estática y funciona sola. El backend **viejo** funciona con la base ya migrada (no cambia ninguna tabla).

**No hay ruta de primer nivel nueva:** `/tramites/` y `/equipo/` ya están en la lista de `location` de `infra/podman/vm1-app-backend/nginx.conf` y en `frontend/vite.config.js`. El ensayo comprueba que atraviesan nginx (lección de 42.9).

**Acciones nuevas del PDP:** una, `ver_indicadores_institucion` (supervisión o coordinación de esa institución, sin segundo factor reciente). «Mis documentos» **no** agrega acción: usa `ver_documento` sobre un recurso propio. Con la nueva, el PDP con `desistir_tramite` (runbook 46) el PDP queda en **32** acciones; `tests/ejemplos_pdp.py` y las pruebas que cuentan acciones esperan 32.

### 47.2 Respaldo previo, verificado

Igual que 44.2: `systemctl start siget-respaldo.service` en VM2, comprobar que terminó bien, y un respaldo manual con sello `pre-022` que la retención de 14 días no borra:

```bash
sudo -u postgres pg_dump -Fc -d tramites_demo -f /var/backups/siget/pre-022-tramites_demo-AAAAMMDD-HHMM.dump
```

No seguir si el respaldo no se pudo restaurar. Los archivos tienen permisos 600 y **no van al repositorio**.

### 47.3 Ensayo con `ROLLBACK`, junto con las pruebas

La migración es una sola transacción: para ensayarla con sus pruebas se cambia su `COMMIT;` final por `RESET ROLE;` (las pruebas corren como superusuario y cambian de rol por su cuenta) y se pegan las pruebas sin su propio `BEGIN;` (ya terminan en `ROLLBACK;`):

```bash
{ sed -e 's/^COMMIT;$/RESET ROLE;/' database/migraciones/022-indicadores-institucion.sql
  sed '1,/^BEGIN;$/d' database/pruebas-indicadores.sql; } > /tmp/022-ensayo.sql
cat /tmp/022-ensayo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Debe terminar en `ROLLBACK` sin errores y con `RESUMEN: N de N comprobaciones PASAN, 0 FALLAN` (N es **30**: 10 de quién puede y quién no, 7 de cifras, 5 de «solo agregados» y 8 de permisos y definición). Después, confirmar que no quedó nada: `\df siget.indicadores_institucion` debe decir que no hay función.

Las pruebas crean sus propias instituciones (`p022_inst_*`), personas (`p022_*`) y trámites (insertados ya en su estado, así que no intervienen los disparadores de transición ni de notificaciones) y comprueban **como `app_role` con el contexto de cada persona** (`set_config('app.usuario_id', …)`). Cubren: la supervisión y la coordinación de la institución sí; el funcionario, la ciudadanía, la supervisión y la coordinación de otra institución, una coordinación revocada, una supervisión con la cuenta suspendida, un rol de plataforma, la falta de contexto y una institución nula o inexistente, no (`42501`); cifras exactas con datos propios de la prueba (incluido un tiempo promedio de 15,0 días con un resuelto hace más de 90 días que no cuenta y un trámite asignado por error a una persona de la ciudadanía que **no** sale en la carga por funcionario); que la respuesta no trae ninguna clave de más ni a las personas solicitantes; y los permisos (`EXECUTE` solo `app_role`, ninguno para `PUBLIC`, `SECURITY DEFINER`, dueño y ruta de búsqueda fija). **Correr las pruebas consume secuencias aunque terminen en `ROLLBACK`** (ids de usuario, trámite, evento…): quedan huecos, no borrados.

Puntos donde más conviene mirar si algo falla: el `UNION` de estados con `LEFT JOIN` (tipos `varchar` y `text`), `round(avg(extract(epoch …)))` con `numeric`, los `INSERT` directos de trámites en estado final y de `evento_auditoria` con `creado_en` antiguo (hechos como dueño: no hay `FORCE ROW LEVEL SECURITY`), y que `pg_temp.intenta` reciba `42501` y no otro código.

### 47.4 Migración real y pruebas de la base

```bash
cat database/migraciones/022-indicadores-institucion.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
cat database/pruebas-indicadores.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Todas deben decir `PASA`. Después, la **regresión de las pruebas de base anteriores**, que no deben cambiar (la 022 no toca ninguna tabla ni disparador, así que los números son los de siempre):

```bash
for p in catalogo escalamiento notificaciones alertas; do
  cat database/pruebas-$p.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'FALLA|RESUMEN|ERROR'
done
```

Esperado: catálogo 82/82, escalamiento 10/10, notificaciones 36/36 y alertas 57/57 (44.9). Comprobar además con un login real de `app_role` (regla del README de migraciones): `select has_function_privilege('app_role', 'siget.indicadores_institucion(int)', 'EXECUTE');` debe dar `t`, y para `auditor_role`, `pgadmin_lectura`, `escalador_role`, `detector_role` y `checkpoint_app`, `f`. Como `app_role` **sin contexto**, `select siget.indicadores_institucion(3);` debe fallar con `42501`.

Marcar la migración como aplicada (fecha) en `database/migraciones/README.md`.

### 47.5 Imagen candidata y verificaciones (VM1)

Con la base ya migrada, en VM1: guardar la imagen en uso (`podman tag localhost/siget-backend:dev localhost/siget-backend:respaldo-AAAA-MM-DD`, ver 39.10), reconstruir con el código nuevo y correr cada comando contra la base real (todos se revierten) **antes de reiniciar**:

1. `verificar_esquema`: sin cambios (no hay modelos nuevos).
2. `verificar_equipo`: trae el método nuevo `_indicadores`: la supervisión y la coordinación piden los indicadores (200); el funcionario, la ciudadanía, un operador de plataforma, la coordinación de otra institución y una supervisión revocada reciben 403, una cuenta suspendida 401, y una institución inexistente responde **igual** que una ajena; sin segundo factor reciente igual se ven; las cifras coinciden con lo que la supervisión ve en su bandeja (por estado, abiertos, vencidos, escalados, sin asignar y la carga de un funcionario); la coordinación recibe exactamente las mismas; la respuesta solo trae agregados y no nombra a la persona solicitante; y sondeos directos como `app_role` comprueban que la base responde a quien corresponde y da `42501` a los demás, y los permisos de la función. **Es la primera vez que corre contra la base real**: si falla, revisar primero si es un error del paso.
3. `verificar_tramites`: trae el método nuevo `_mis_documentos` (crea trámites y documentos propios con una clave y una carpeta temporales, como el bloque de documentos): cada persona recibe solo lo suyo; el personal ve en «Mis documentos» lo que adjuntó él y no lo de los trámites que atiende; paginación, búsqueda por nombre y por número, 400 por paginación o búsqueda inválida, descarga por la ruta del trámite, 401, token de enrolamiento y rol de plataforma (403), y la base (como `app_role` con el contexto de la ciudadana y sin instituciones) muestra exactamente lo que la API lista.
4. `verificar_politicas` (ahora **32** acciones), `verificar_plataforma`, `verificar_autenticacion`, `verificar_auditoria` y `verificar_integracion` como regresión.

Sus decisiones del PDP se capturan en memoria, así que no dejan ninguna negación real en `decision_pdp`. Si algún paso falla, **no desplegar**.

### 47.6 Despliegue y ensayo

1. `desplegar.sh` (backend e interfaz; devuelve la inactividad a 10 minutos, ver 34.2). Hay tres módulos nuevos en el menú: «Mis documentos» (todas las cuentas sin rol de plataforma), «Indicadores» (supervisión y coordinación) y «Ayuda» (todas).
2. El ensayo (`demo/ensayo.py`): trae **tres comprobaciones nuevas, todas de solo lectura y todas 200** (Ana pide `/tramites/mis-documentos/`; la coordinadora y el supervisor del MOP piden `/equipo/<id>/indicadores/`, ambas atravesando nginx); el total pasa de 117 (tras el runbook 45) a 120 con esta migración y a **132** con las 12 comprobaciones del runbook 46. **No suma ninguna negación del PDP a ninguna cuenta**, así que ninguna llega a 5 en 10 minutos (migración 019). No crea datos.
3. Probar a mano: con la supervisión y su segundo factor, abrir «Indicadores» y comparar un par de cifras con la bandeja; con la coordinadora, comprobar que ve las mismas cifras sin ver trámites; con una ciudadana con documentos, abrir «Mis documentos», buscar uno, descargarlo y volver al trámite; y recorrer la «Ayuda» con el teclado (Tab y Enter sobre las preguntas).

### 47.7 Qué hacer si algo sale mal

- **La migración falla:** al ser una transacción, no queda nada a medias; se corrige y se repite el ensayo.
- **Hay que volver atrás el código:** `podman tag localhost/siget-backend:respaldo-AAAA-MM-DD localhost/siget-backend:dev`, reiniciar el backend (como `siget`) y restaurar la interfaz desde su respaldo. La base migrada funciona con el backend anterior.
- **Si la función diera problemas**, se corrige hacia adelante (`CREATE OR REPLACE` en una migración nueva); revertir la base es la última opción (restaurar `pre-022`, perdiendo todo lo posterior: avisar antes). Como la 022 no cambia tablas, también se puede quitar sin riesgo con `DROP FUNCTION siget.indicadores_institucion(int);` como `siget_owner` (la pantalla de indicadores daría error, nada más).

### 47.8 Gotchas y riesgos aceptados

1. **Las cifras son una foto del momento** (`generado_en`): no se guardan ni hay histórico. «Actualizar» vuelve a pedirlas. No se cachean (`Cache-Control: no-store`).
2. **El tiempo de resolución sale de `evento_auditoria`,** no de `tramite` (que no guarda cuándo se resolvió). Un trámite resuelto cuenta una vez, por su cambio a `Aprobado` o `Rechazado`; los desistidos no cuentan como resueltos.
3. **La carga por funcionario ignora a quien no es personal** de esa institución (un trámite asignado por error a alguien de la ciudadanía no lo nombra; sí cuenta en «abiertos»). Exige membresía vigente: el personal con la membresía revocada que aún tenga trámites abiertos asignados no se nombra en la carga (esos trámites sí cuentan en «abiertos»).
4. **La institución nula o inexistente da `42501`,** como una ajena: la API responde 403 antes de llegar a la base, así que no se revela qué instituciones existen.
5. **El PDP no pide segundo factor reciente** para los indicadores (son agregados de lectura); sí lo piden las acciones que cambian cosas. Si se quisiera endurecer, bastaría agregarlo en `_indicadores_de_la_institucion` de `pdp.py`.
6. **«Mis documentos» no es un listado de la institución:** el personal solo ve lo que adjuntó él (en otras instituciones). Los documentos de los trámites que atiende siguen en el detalle de cada trámite. El filtro es doble, por el solicitante del trámite y por quien subió el archivo, además de la seguridad por filas.
7. **La búsqueda de «Mis documentos» usa `icontains`** (`UPPER()` de la base): con una configuración regional `C`, las diferencias solo de mayúsculas en letras con tilde no se detectan.
8. **La coordinación ve conteos agregados chicos** (por ejemplo, 1 trámite en un estado), sin ids, sin datos por trámite y sin datos de la ciudadanía. Con pocos trámites un conteo podría permitir inferir algo de un caso conocido por otras vías; se evaluó como riesgo bajo y se acepta sin umbral mínimo de agrupación.
9. **Los estados se comparan por texto** (`estado::text`) en toda la función: la migración 022 se aplica antes o después de la 021 (`Desistido`) sin errores de tipo. Las pruebas de la base omiten solo la comprobación con un trámite desistido si el enum aún no tiene ese valor.
10. **La «Ayuda» es texto fijo en la interfaz:** si cambia un flujo (por ejemplo, la recuperación del segundo factor), hay que actualizar `frontend/src/Ayuda.jsx` y su prueba.

### 47.9 Registro de la aplicación

Aplicada el **30 de noviembre de 2026**, a las 19:11. El registro completo está en **48.9**. Lo propio de la 022: el **primer ensayo se cortó** por un error de la prueba y no de la migración (`pruebas-indicadores.sql` dejaba el estado como `text` en un `VALUES`; ver 48.9, punto 3); corregido, el reintento dio **34/34** en el ensayo y **34/34** en las pruebas de la base ya migrada. Evidencia: `20_final_migraciones.txt` y `20_final_migraciones_022_023.txt`.

## 48. Directorio de instituciones: aplicar la migración 023 (instituciones panameñas reales y sus trámites)

**Estado: aplicado en producción el 30 de noviembre de 2026** (registro en 48.9).

### 48.1 Qué cambia y en qué orden hay que aplicarlo

La migración [`023-directorio-instituciones.sql`](../database/migraciones/023-directorio-instituciones.sql) es **solo datos**, **una sola transacción** como `siget_owner` y **va después de la 021** (usa `tipo_tramite.requisitos`; la 022 vive en otra rama y no se toca):

- `MINSA`, `MOP` y `MiAmbiente` pasan a `tipo = 'real'`: desaparece la etiqueta «Demostración» de «Iniciar un trámite».
- Los tres «Trámite de demostración (X)» se **desactivan** (`activo = false`); no se renombran ni se borran, porque en producción hay trámites reales de esos tipos y cada uno guarda la copia de su formulario. Los existentes siguen su curso (020); lo nuevo se rechaza. Efecto visible: suben una versión y `catalogo_cambio` anota `desactivado` con actor nulo.
- Seis instituciones nuevas: Registro Público de Panamá, Ministerio de Comercio e Industrias (Panamá Emprende), ATTT, MEDUCA, IDAAN y Municipio de San Miguelito, cada una con 1 o 2 trámites para la ciudadanía y su «Solicitud interinstitucional de información» (audiencia `institucion`, como la 012).
- Un trámite real en lugar del de demostración para MINSA (permiso sanitario de operación), MOP (permiso de uso de servidumbre vial) y MiAmbiente (evaluación de estudio de impacto ambiental categoría I). En total **14 trámites para la ciudadanía** y 12 instituciones.
- **El contenido es ilustrativo.** Los nombres son reales y públicos; los requisitos, formularios y plazos son genéricos y razonables, **no** la normativa vigente ni un compromiso de la institución. Antes de darlo por oficial, cada institución lo valida con su coordinación (que lo ajusta desde «Catálogo de la institución»; cada cambio sube la versión y queda en el historial).
- `institucion.tipo` **conserva `demostracion` en su `CHECK`**: el modelo, el alta de instituciones y las pruebas anteriores (013, 018, 020, 021, `verificar_*`) lo usan para sus datos de prueba. Quitarlo rompe esas pruebas sin ganar nada; lo que importa (ninguna institución del catálogo real con ese tipo) lo comprueba `database/pruebas-directorio.sql`.
- Ningún formulario pide cédula, nombre ni correo (minimización, Ley 81). **El formulario del MOP lleva `asunto` y `descripcion` como primeros campos** (los demás, opcionales): las verificaciones y el ensayo crean trámites del MOP con esos datos.

**La base va primero, el código después.** El backend nuevo no necesita columnas nuevas: sin la migración el «Directorio» solo mostraría las seis instituciones de antes, y `sembrar_demo`, `verificar_*` y el ensayo siguen funcionando con el tipo de demostración (piden el activo para la ciudadanía). Al revés (migración con el código viejo): el menú viejo no tiene «Directorio», «Iniciar un trámite» deja de ofrecer los de demostración y los scripts viejos que piden «el» tipo del MOP sin filtrar por `activo` se confundirían con dos; por eso se despliega el código nuevo enseguida.

**No hay ruta de primer nivel nueva ni acción nueva del PDP** (siguen 31): el directorio lee `GET /catalogo/instituciones/` y `GET /catalogo/tipos-tramite/`, que ya están en `location` de nginx y en `frontend/vite.config.js`.

### 48.2 Respaldo previo, verificado

Igual que 46.2 con sello `pre-023`: `systemctl start siget-respaldo.service` en VM2, comprobar que terminó bien y

```bash
sudo -u postgres pg_dump -Fc -d tramites_demo -f /var/backups/siget/pre-023-tramites_demo-AAAAMMDD-HHMM.dump
```

### 48.3 Ensayo con `ROLLBACK`, junto con las pruebas (después de la 021)

La 021 ya debe estar aplicada (46.3 y 46.4). La 023 es **una sola** transacción: para ensayarla con sus pruebas se cambia su `COMMIT;` final por `RESET ROLE;` y se pegan las pruebas sin su propio `BEGIN;` (ya terminan en `ROLLBACK;`):

```bash
{ sed -e 's/^COMMIT;$/RESET ROLE;/' database/migraciones/023-directorio-instituciones.sql
  sed '1,/^BEGIN;$/d' database/pruebas-directorio.sql; } > /tmp/023-ensayo.sql
cat /tmp/023-ensayo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Debe terminar en `ROLLBACK` sin errores y con `RESUMEN: 23 de 23 comprobaciones PASAN, 0 FALLAN`. Después, confirmar que no quedó nada: `select count(*) from siget.institucion;` debe seguir en 6 (o las que hubiera) y `select count(*) from siget.tipo_tramite where activo and nombre like 'Trámite de demostración%';` debe seguir en 3. **Es la primera vez que corre contra PostgreSQL**: si algo falla, mirar primero si es un error de la prueba. Los puntos de más riesgo: los literales con `$f$…$f$` y `$r$…$r$` dentro del `VALUES` (el tipo de la columna se resuelve con `::jsonb` en el `SELECT`), el `ON CONFLICT (institucion_id, nombre)` (existe desde la 005), el `INSERT … SELECT` del dueño bajo los disparadores `tipo_tramite_valida` y `tipo_tramite_registra`, y el `INSERT` de un trámite como `app_role` con contexto en la prueba de los tipos inactivos. Correr las pruebas consume secuencias (ids de `tipo_tramite`, `catalogo_cambio`, `usuario`): quedan huecos, no borrados.

### 48.4 Migración real y pruebas de la base

```bash
cat database/migraciones/023-directorio-instituciones.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1
cat database/pruebas-directorio.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
```

Todas deben decir `PASA` (23 de 23). Después, la **regresión de todas las pruebas de la base anteriores**, que no deben cambiar (la 023 solo agrega filas y desactiva tres tipos):

```bash
for f in escalamiento notificaciones alertas catalogo ciudadania; do
  cat database/pruebas-$f.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
done
```

Esperado: escalamiento 10/10, notificaciones 36/36, alertas 57/57, catálogo 82/82 y ciudadanía con los números de 46.4. Comprobar además con una consulta como `app_role` (login real): `select count(*) from siget.institucion;` debe dar 12, `select count(*) from siget.institucion where tipo = 'demostracion';` debe dar 0 y `select count(*) from siget.tipo_tramite where activo and audiencia = 'ciudadania';` debe dar **17** (los 14 nuevos más los de Alcaldía, Ministerio Público y AMPYME). Marcar la migración como aplicada (fecha) en `database/migraciones/README.md`.

### 48.5 Imagen candidata y verificaciones (VM1)

Con la base migrada: guardar la imagen en uso (`podman tag localhost/siget-backend:dev localhost/siget-backend:respaldo-AAAA-MM-DD`, ver 39.10), reconstruir con el código nuevo y correr cada comando contra la base real (todos se revierten) **antes de reiniciar**:

1. `verificar_esquema` (no cambia: no hay columnas nuevas).
2. `verificar_tramites`: trae el método nuevo `_directorio` (catálogo público con las seis instituciones nuevas y sus trámites con requisitos, ninguna institución de demostración, el catálogo sin «Trámite de demostración», y los tres inactivos que rechazan trámites con `400 tipo_tramite_inactivo` sin crear nada). Todos los pasos anteriores deben seguir en verde con el tipo real del MOP y del MINSA (piden el activo para la ciudadanía).
3. `verificar_equipo` (usa el tipo activo del MOP para crear un trámite de prueba), `verificar_autenticacion`, `verificar_politicas`, `verificar_auditoria` y `verificar_plataforma`: sin cambios.
4. `sembrar_demo --ensayo` (dentro de una transacción revertida): debe crear sus trámites con los tipos reales del MOP y del MINSA.

### 48.6 Despliegue y ensayo

1. `desplegar.sh` (backend e interfaz). La interfaz nueva con el backend viejo no muestra el «Directorio» (el menú lo calcula el servidor) y lo demás sigue igual.
2. `demo/ensayo.py`: las secciones 1 a 4 crean ahora sus trámites con el tipo real del MOP, y la 1 suma **4 comprobaciones livianas** (≥ 12 instituciones en el directorio, ninguna de demostración, el catálogo sin «Trámite de demostración» y documentos en cada trámite de la ciudadanía), sin crear datos. El menú de Ana incluye «Directorio». Esperadas: **137** en total (los frentes de los runbook 46, 47 y 48 sumados: 132 con las 117 del 45, las 12 de la 46 y las 3 de la 47, más las 4 de esta sección y una comprobación que se integró con el frente de «Mis documentos»; la cifra real al desplegar fue 137 de 137, ver 48.9). No agrega negaciones del PDP (el catálogo público no pasa por el PDP): ninguna cuenta se acerca a las 5 denegaciones en 10 minutos que disparan la alerta.
3. Probar a mano: abrir «Directorio», buscar «agua» o «licencia», abrir una institución, leer la ficha y pulsar «Iniciar este trámite»: debe abrir «Iniciar un trámite» con la institución y el trámite elegidos y la tarjeta «Antes de empezar». Con una cuenta del personal, comprobar que en su propia institución solo aparece la nota y no el botón.

### 48.7 Qué hacer si algo sale mal

- **La migración falla:** es una transacción, no queda nada a medias; se corrige y se repite (idempotente: `ON CONFLICT` y `UPDATE` con la misma condición).
- **Hay que volver atrás el código:** `podman tag …respaldo… …:dev`, reiniciar el backend y restaurar la interfaz; la base migrada funciona con el código anterior (ver 48.1).
- **Reactivar un «Trámite de demostración»:** la coordinación de la institución lo reactiva desde «Catálogo de la institución» (`{activo: true}`); no hace falta tocar la base.
- **Quitar un trámite agregado por error:** no se borra (el catálogo no admite `DELETE`): se desactiva. Una institución sin trámites para la persona aparece en el directorio como «Sin trámites para ti».

### 48.8 Gotchas y riesgos aceptados

1. **Contenido ilustrativo:** requisitos, formularios y plazos son genéricos; nadie debe tomarlos como la normativa de la institución hasta que su coordinación los valide. Las fichas lo dicen al pie («La información la publica cada institución y puede cambiar»).
2. **Las instituciones nuevas no tienen personal ni coordinación todavía:** los trámites de la ciudadanía se pueden iniciar y quedan `Pendiente` hasta que el operador de identidades dé de alta a su coordinación (control dual) y esta arme el equipo. Conviene dar de alta a la coordinación antes de anunciar el directorio.
3. **`demostracion` sigue siendo un valor válido** de `institucion.tipo` (ver 48.1); la consola del operador de catálogo no lo ofrece desde el runbook 45.
4. **Plazos:** `sla_dias` cuenta días hábiles con los feriados de la tabla `feriado` (013, 2026 y 2027); son parámetros de diseño, no plazos legales.
5. **MOP, MINSA y MiAmbiente tienen un solo trámite para la ciudadanía de partida:** `verificar_tramites` toma el primero (por `id`) de los tipos activos de la ciudadanía de MOP y MINSA, y no depende de cuántos haya: si la coordinación agrega otro, la verificación sigue usando el primero. Los trámites que crean las verificaciones y el ensayo van al primero.
6. **Los trámites ya iniciados de los tipos de demostración** conservan su copia del formulario y siguen su curso; en el directorio y en «Iniciar un trámite» ya no aparecen.
7. **El ensayo no es inocuo con la plataforma en marcha:** `demo/ensayo.py` crea trámites reales en el «Permiso de uso de servidumbre vial» del MOP (y una solicitud interinstitucional hacia el MINSA), que desde la 023 es un trámite real con personal que lo atiende. El ensayo completo no debe correrse contra producción salvo en una ventana acordada con las instituciones. Todo trámite que crea lleva el prefijo «[Ensayo] » en el asunto (o en el primer campo de texto del formulario): así se reconocen en la bandeja, en los indicadores y en el escalamiento, y se pueden ignorar o cerrar.
8. **Los `verificar_*` y el ensayo se escribieron sin una base real y fallaron al primer contacto** (48.9, puntos 3, 5 y 7). Un `verificar_*` que guarda objetos del ORM en memoria debe releerlos (`refresh_from_db`) si un paso anterior los cambia en la base; las pruebas SQL que arman filas con `VALUES` deben convertir el estado con un cast explícito al enum (`x.estado::siget.estado_tramite`); y una comprobación del ensayo debe ir después de que la cuenta que usa vuelva a iniciar sesión.

### 48.9 Registro de la aplicación (secciones 45 a 48)

Aplicado el **30 de noviembre de 2026**, entre las 19:10 y las 19:26, en una sola ventana: la 021, la 022 y la 023, el backend, nginx y la interfaz. Las secciones 45.6, 46.9 y 47.9 remiten a este registro. Evidencia en `docs/sdlc/evidencia/20_final_*`.

1. **VM2, respaldo verificado (19:10):** `tramites_demo-20261130-191030.dump` (21 tablas, restauración probada), copiado como `pre-021-…` (SHA-256 `d57b4016aa1f3821…`). Estado previo: sin `requisitos`, 6 instituciones y 3 tipos de demostración activos (`20_final_respaldo_y_ensayo_021.txt`).
2. **021:** bloque A aplicado (valor `Desistido` del enum, irreversible). Ensayo del bloque B con `pruebas-ciudadania.sql` en una transacción revertida: **59/59 a la primera**, sin dejar nada. Después, el bloque B real (`UPDATE` de los requisitos y `INSERT` de las transiciones) y las pruebas de la base: **59/59** (`20_final_respaldo_y_ensayo_021.txt` y `20_final_migraciones.txt`).
3. **022:** el **ensayo se cortó** con `column "estado" is of type siget.estado_tramite but expression is of type text` en `pruebas-indicadores.sql` (el `VALUES` deja el estado como `text`). Era un error de la prueba y no de la migración, y se revirtió solo. Se corrigió con `x.estado::siget.estado_tramite` (commit `f4944ca`). Reintento: ensayo **34/34**, 022 real y pruebas **34/34** (`20_final_migraciones.txt` y `20_final_migraciones_022_023.txt`).
4. **023:** ensayo **23/23**, migración real (`UPDATE 3`, `UPDATE 3`, `INSERT 0 6` instituciones, `INSERT 0 14` tipos y `INSERT 0 6` interinstitucionales) y pruebas **23/23**. **Regresión de la base:** escalamiento 10/10, notificaciones 36/36, alertas 57/57, catálogo 82/82, ciudadanía 59/59, indicadores 34/34 y directorio 23/23. Estado final: **12 instituciones, 0 tipos de demostración activos** y cada institución con 2 o 3 tipos activos.
5. **VM1, primer intento (19:11): no se desplegó.** La imagen en uso se guardó como `respaldo-2026-11-30` (`80b081c93383`). `verificar_tramites` falló **10 pasos**, así que `dev` volvió a la imagen anterior (el backend viejo siguió funcionando con la base ya migrada, como preveía 46.1). Los pasos se habían escrito sin una base real y fallaron por tres causas: (a) desde la 021 la política `tramite_desistir` le muestra a la persona sus trámites abiertos, de modo que el cambio de estado prohibido lo frena el disparador con un error y no la seguridad por filas con 0 filas; (b) el conteo total de trámites cambiaba con el contexto de seguridad por filas de cada petición; (c) `_mis_documentos` armaba los datos con una copia en memoria del tipo del MOP cuyo formulario un paso anterior había cambiado en la base («Hay campos que este trámite no tiene»). Corregido en el commit `437c3b1`: `verificar_tramites` **309/309** sobre la imagen candidata (`20_final_verificaciones_y_despliegue.txt`).
6. **VM1, segundo intento (19:14), las 8 verificaciones a la primera:** `verificar_esquema` OK, `verificar_tramites` 309/309, `verificar_autenticacion` 200/200, `verificar_plataforma` 154/154, `verificar_politicas` 38/38, `verificar_equipo` 163/163, `verificar_auditoria` 34/34 y `verificar_integracion` 15/15. **Backend desplegado** (candidata `c73aa6edf514`, servicios activos, salud 200). **nginx de producción** sin `politicas`, editado en el mismo inodo (51171641), con respaldo `nginx.conf.respaldo-2026-11-30`, `nginx -t` y `reload`: `/politicas/matriz/` da 404 y `/tramites/` sin sesión da 401. **Interfaz** con respaldo `frontend.respaldo-2026-11-30` (`index-ZLZpUDyo.js` responde 200). La inactividad sigue en 2 minutos (`20_final_verificaciones_y_despliegue_2.txt`).
7. **Ensayo completo:** el de las 19:15 dio **136/137**: falló «Ana ve Mis documentos» con 401, porque Ana cerraba sesión en la sección 9 y la comprobación estaba en la 10 (error de orden del ensayo al integrar el frente C). Se movió después del reingreso de Ana, en la sección 11 (commit `24bf30e`). Segunda corrida a las 19:26, **10 minutos después** para no sumar negaciones del PDP (umbral de 5 en 10 minutos): **137/137** (`20_final_ensayo.txt`). El total esperado es **137** y no 136.
8. **Alertas:** ninguna nueva; siguen solo las dos abiertas a propósito (`fabio.mop` e `ivan.identidades`), cuyo conteo actualizó el ensayo.

**Volver atrás:** imagen `respaldo-2026-11-30` como `dev` y reiniciar el backend; interfaz desde `frontend.respaldo-2026-11-30`; nginx desde `nginx.conf.respaldo-2026-11-30` (`sudo sh -c 'cat … > /home/siget/config/nginx.conf'` y `nginx -s reload`). La base solo se revierte restaurando `pre-021-…`, perdiendo todo lo posterior; el valor `Desistido` del enum no se quita.

**Lección:** los `verificar_*` que guardan objetos del ORM en memoria deben releerlos (`refresh_from_db`) si un paso anterior los cambia en la base, y las pruebas SQL deben convertir con un cast explícito al enum los estados de los `VALUES`.

## 49. Rotación de las credenciales de demostración (sin migración)

### 49.1 Por qué

Las contraseñas de las 15 cuentas de `sembrar_demo` eran tres palabras de una lista de 32 más cuatro dígitos (unos **28 bits** de entropía) y los secretos TOTP ya circularon. Los dos defectos se corrigen sin tocar la estructura de la base:

- **Generador nuevo** (`apps/nucleo/credenciales_demo.py`, lo usa `sembrar_demo` desde ahora): cuatro grupos de cuatro caracteres separados por guiones (`xxxx-xxxx-xxxx-xxxx`) de un alfabeto de 31 símbolos sin ambiguos (sin 0, O, 1, l ni I), con `secrets`: unos **79 bits** (mínimo exigido en el código: 75). Cada contraseña pasa la política de la plataforma o se genera otra.
- **Comando `rotar_cuentas_demo`**: cambia las credenciales de las cuentas que ya existen sin tocar sus trámites ni sus membresías.

### 49.2 Qué hace y qué no

Por cada persona de `PERSONAS` que exista y esté activa: contraseña nueva (hash Argon2), secreto TOTP nuevo (cifrado con `SIGET_MFA_KEY`), `mfa_activo` en verdadero, `mfa_verificado_en` en el momento de la rotación y `mfa_ultimo_paso` en NULL (el secreto es nuevo: el contador anterior no vale). **Revoca todas sus sesiones** (`Sesion.revocada`, la misma rutina que usan el cierre de sesiones y el restablecimiento) y deja un evento de seguridad `credenciales_demo_rotadas` por cuenta, con el número de sesiones cerradas.

No toca: `siembra.tecnica`, ninguna cuenta fuera de `PERSONAS`, las cuentas bloqueadas o suspendidas (las avisa por stderr y sigue), ni `intentos_fallidos` ni `bloqueado_hasta` (si una cuenta sigue bloqueada por intentos, avisa y la rota igual: el bloqueo vence solo). Todo ocurre en **una sola transacción**: o se rotan todas o ninguna, y las credenciales se imprimen recién cuando la transacción se confirmó.

Necesita `UPDATE` de `password_hash`, `mfa_secreto`, `mfa_activo`, `mfa_ultimo_paso` y `mfa_verificado_en` en `siget.usuario`, de `revocada` en `siget.sesion` e `INSERT` en `siget.evento_seguridad`: son permisos que `app_role` ya tiene (`diseno-roles-permisos.sql` y migración 004). No hace falta migración.

### 49.3 Cómo correrlo (VM1, con `ejecutar-comando.sh`)

1. **Ensayo primero.** `--ensayo` hace todo dentro de una transacción que se revierte, escribe en stdout solo `# ENSAYO: ...` y en stderr cuántas cuentas rotaría; **no imprime contraseñas ni secretos**. Confirma además que `app_role` tiene los permisos:

   ```bash
   bash ejecutar-comando.sh /tmp/ensayo-rotacion.out rotar_cuentas_demo --ensayo
   ```

   Debe terminar con «se rotarían 15 cuenta(s)» (menos las que no existan o estén bloqueadas o suspendidas, que se listan).

2. **Rotación real, con la salida directa a un archivo nuevo** (nunca a pantalla ni a git). Para un subconjunto: `--solo ana.ciudadana,aldo.auditor` (si un usuario no está en `PERSONAS`, el comando falla sin tocar nada):

   ```bash
   bash ejecutar-comando.sh /tmp/rotacion.out rotar_cuentas_demo
   ```

   **Ojo:** `ejecutar-comando.sh` manda stdout y stderr al mismo archivo, así que además de las líneas `usuario|descripcion|contrasena|secreto_totp` aparecen los avisos (empiezan con `aviso:`, `ensayo:` o `rotadas`). Antes de usarlo como `siembra.local.txt`, quedarse solo con las líneas de credenciales: `grep -E '^[a-z.]+\|' /tmp/rotacion.out > /tmp/siembra.nueva`.

3. **Traer el archivo a `demo-local/siembra.local.txt`** (carpeta ignorada por git; con `scp` directo a un archivo, sin abrirlo en pantalla), reemplazando el anterior, y **borrar la salida en VM1** (`shred -u /tmp/rotacion.out /tmp/siembra.nueva`). Las cuentas no rotadas (por ejemplo, con `--solo`) conservan su línea anterior: se reemplazan solo las rotadas.

4. **Comprobar:** `demo/codigo.py` con una cuenta rotada debe dar un código nuevo y `demo/ensayo.py` debe seguir en verde con las credenciales nuevas (ver 49.5 sobre los bloqueos).

### 49.4 Efectos que hay que esperar

- **Todas las sesiones de esas cuentas se cierran** al instante (el access token se valida contra `sesion` en cada petición): quien esté dentro vuelve al inicio de sesión.
- **Hay que reenrolar el TOTP en las apps** (Google Authenticator, Aegis o la que se use): el secreto cambió, así que el código que generaba la entrada vieja ya no sirve. Con el secreto nuevo de la línea de la cuenta se crea una entrada nueva y se borra la anterior.
- Los trámites, las membresías, la auditoría y las decisiones del PDP no cambian.

### 49.5 Gotchas y riesgos

1. **La salida contiene credenciales en claro:** no pegarla en chats, tickets ni commits; `demo-local/` es lo único que las guarda. Si llegara a git por error, hay que rotar de nuevo.
2. **Si el comando falla a medias no queda nada rotado** (una sola transacción) y no imprime credenciales: se corrige la causa y se repite.
3. **Una cuenta bloqueada o suspendida no se rota:** se avisa por stderr. Se desbloquea desde la consola de seguridad y se corre `--solo` con ese usuario.
4. **Tres códigos o contraseñas incorrectas bloquean la cuenta 5 minutos** (ver `demo/README.md`): al terminar, probar cada cuenta una sola vez.
5. **`sembrar_demo` sigue siendo idempotente:** no rota cuentas existentes; para eso está `rotar_cuentas_demo`. Las cuentas que cree de ahora en adelante ya salen con el generador nuevo.
6. **Pruebas:** `backend/tests/test_rotar_cuentas_demo.py` (generador y comando contra una base en memoria, sin PostgreSQL, como el resto del CI). Lo que depende de la base real (permisos de `app_role`) lo comprueba el `--ensayo` del paso 1.

### 49.6 Aplicado en producción el 2 de diciembre de 2026

Con aprobación de Jeison. Evidencia: `docs/sdlc/evidencia/21_rotacion_despliegue.{txt,png}` y `21_rotacion_ensayo.{txt,png}`.

1. **Imagen:** la anterior, `c73aa6edf514`, quedó guardada como `localhost/siget-backend:respaldo-2026-12-02`; la nueva, con `rotar_cuentas_demo`, es `6c40892d3112`. Para volver atrás: etiquetar el respaldo como `dev` y reiniciar el backend.
2. **Verificaciones contra la base real (las 8, todas revertidas):** `verificar_tramites` 309, `verificar_autenticacion` 200, `verificar_plataforma` 154, `verificar_politicas` 38, `verificar_equipo` 163, `verificar_auditoria` 34, `verificar_integracion` 15 y `verificar_esquema` OK.
3. **Ensayo de la rotación:** `rotar_cuentas_demo --ensayo` dijo «se rotarían 15 cuenta(s)» y 0 líneas con credenciales en su salida.
4. **Rotación real:** 15 cuentas. La salida viajó por SSH directo a `demo-local/siembra.local.txt`, con stdout sin pasar por `ejecutar-comando.sh` (no queda nada en VM1, ni siquiera el archivo temporal del paso 49.3).
5. **Ensayo completo:** **137/137** con las credenciales nuevas.
6. **Comprobación de las credenciales:** la contraseña vieja da `401 credenciales_invalidas`; la nueva da `401 mfa_requerido` (pide el segundo factor, como debe).
7. **Gotcha:** justo después del ensayo completo, el inicio de sesión devuelve **429** durante un rato (límite de tasa por IP). Hay que esperar unos 90 segundos antes de probar a mano.

## 50. URL pública para la evaluación (Tailscale Funnel)

Cierra el plan de [`abrir-a-internet.md`](./abrir-a-internet.md). La plataforma queda accesible desde cualquier navegador, sin Tailscale y sin instalar la CA del proyecto, en:

**https://siget-app-backend.tail2b0d88.ts.net**

Evidencia: `docs/sdlc/evidencia/22_url_publica_config.{txt,png}` y `22_url_publica_prueba.{txt,png}`. Aplicado el 2 de diciembre de 2026.

### 50.1 Qué se decidió y qué se aprobó

- Jeison aprobó **Funnel y HTTPS en la consola de Tailscale** (tailnet `tail2b0d88.ts.net`, nodo `siget-app-backend`, Tailscale 1.104.7).
- Abierta **para la evaluación**; registro **solo con invitación**; credenciales de demostración **rotadas** (sección 49), no suspendidas.

### 50.2 Funnel en VM1

```bash
sudo tailscale funnel --bg https+insecure://127.0.0.1:8443    # publicar (persiste tras reinicios)
sudo tailscale funnel status                                  # estado
sudo tailscale funnel --https=443 off                         # apagar
```

`https+insecure` es porque nginx presenta el certificado de la CA interna (el nombre público no figura en él): Funnel no valida ese tramo local. El certificado que ve el visitante es el público de Tailscale, y el TLS lo termina la propia VM, no los relays.

### 50.3 nginx de producción

Archivo `/home/siget/config/nginx.conf`, editado **en el mismo inodo** (`cat … >`, no `mv`, para que el contenedor siga viendo el archivo; inodo 51171641 antes y después). Respaldo: `nginx.conf.respaldo-2026-12-02-url`. Dos cambios, ya reflejados en `infra/podman/vm1-app-backend/nginx.conf`:

- Después de `limit_req_status 429;`: `set_real_ip_from 192.168.159.137/32;` y `real_ip_header X-Forwarded-For;`.
- El nombre `siget-app-backend.tail2b0d88.ts.net` en el `map $host $host_permitido`.

**Motivo del primero:** con podman rootless, las conexiones de tailscaled a `127.0.0.1:8443` le llegan a nginx como `192.168.159.137`. Sin esto, todos los visitantes públicos compartirían una IP para los límites de tasa y el bloqueo por intentos, y un solo atacante dejaría sin servicio a todos. Solo se confía en esa dirección (la propia VM), y se toma la **última** entrada de `X-Forwarded-For` (sin `real_ip_recursive`), que es la que agrega tailscaled; lo que mande el cliente antes no cuenta.

### 50.4 Backend

Unidad `siget-backend.container` (respaldo `siget-backend.container.respaldo-2026-12-02-url.bak`), tres cambios, también en `infra/`:

- el nombre público en `SIGET_ALLOWED_HOSTS`;
- `SIGET_REGISTRO=abierto` (el 2 de diciembre de 2026 pasó de `invitacion` a `abierto` a pedido del dueño del proyecto; ver 52);
- `SIGET_AVISO_DEMOSTRACION=true`.

### 50.5 Pruebas

- `Host` con el nombre `ts.net` → `/salud/` 200; `Host` inventado → **421**.
- Por el ingreso público de Funnel (209.177.145.137): `/salud/` 200 con certificado válido para el sistema (`ssl_verify` 0), `Strict-Transport-Security` y `Content-Security-Policy` presentes, y `/tramites/` sin sesión **401**.
- nginx registró la **IP pública real del cliente**, no la de la VM.
- Inicio de sesión con contraseña y TOTP por la URL pública → **200**.
- Se emitió **una invitación** para el profesor, con vencimiento a 7 días. El código está solo en `demo-local/` (fuera de git).

### 50.6 Observación

A los pocos segundos de abrirse llegaron **escáneres de internet**: el nombre aparece en los registros públicos de certificados (Certificate Transparency). Confirma que el registro por invitación y la IP real eran necesarios.

### 50.7 Riesgos y operación

1. **Solo funciona con la PC y las VMs encendidas.**
2. La inactividad sigue en **2 minutos**.
3. Una red que filtre `*.ts.net` o las IP de ingreso de Tailscale bloquearía el acceso. **Plan B:** un quick tunnel de Cloudflare (URL efímera, el TLS se descifra en Cloudflare).
4. Al terminar la evaluación: apagar con `sudo tailscale funnel --https=443 off`.
5. Volver atrás en la configuración: restaurar `nginx.conf.respaldo-2026-12-02-url` y `siget-backend.container.respaldo-2026-12-02-url.bak` y aplicar: `systemctl --user daemon-reload`, reiniciar `siget-backend.service` y, para nginx, `nginx -t` seguido de `nginx -s reload` dentro de `siget-nginx` (como en la instalación).

### 50.8 Plan B: túnel rápido de Cloudflare (preparado y apagado)

Por si una red (por ejemplo, la de la universidad) filtra `*.ts.net`. Preparado el 2 de diciembre de 2026 con aprobación de Jeison.

- **Instalación:** `cloudflared` 2026.11.2 desde el repositorio oficial `pkg.cloudflare.com`, con `gpgcheck=1` (firma RSA/SHA512, clave `8a682d308d4e5e73`).
- **Unidad del sistema:** `/etc/systemd/system/siget-plan-b.service`.
  - `DynamicUser=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `NoNewPrivileges=yes` y sin capacidades.
  - **No tiene `[Install]`**, así que no se puede habilitar al arrancar (`is-enabled` = `static`).
  - Ejecuta `cloudflared tunnel --no-autoupdate --url https://127.0.0.1:8443 --no-tls-verify --http-host-header siget-app-backend.tail2b0d88.ts.net`.
  - Con el Host forzado al nombre público ya permitido, no hubo que tocar ni nginx ni `SIGET_ALLOWED_HOSTS`.
- **Uso:**
  - Prender: `sudo systemctl start siget-plan-b`.
  - URL: `sudo journalctl -u siget-plan-b -o cat | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1`.
  - Apagar: `sudo systemctl stop siget-plan-b`.
  - **La URL cambia cada vez que se prende.**
- **Prueba del 2-dic-2026:**
  - `/salud/` respondió 200 con certificado válido;
  - HSTS y CSP llegaron intactos y `/tramites/` sin sesión respondió 401;
  - nginx registró la IP pública real del cliente: Cloudflare la agrega en `X-Forwarded-For` y el `set_real_ip_from 192.168.159.137/32` de 50.3 la toma;
  - apagado: la URL responde 530.
- **Diferencias con Funnel:** el TLS público lo termina Cloudflare, que ve el tráfico descifrado y se interpone en una prueba de penetración (su protección puede filtrar ataques). Por eso es solo un respaldo.

### 50.9 Respaldo previo a la prueba de penetración

El profesor va a hacer una prueba de penetración contra la URL pública. Antes de que empiece se tomó un respaldo verificado. Fue el 2 de diciembre de 2026 a las 18:59, en VM2, con `siget-respaldo.service`: `pg_dump`, restauración de prueba y comparación con la base viva.

- **Resultado:** `tramites_demo-20261202-185952.dump` (298 061 bytes, 21 tablas), con la restauración probada.
- **Copia fuera de la rotación:** `/var/backups/siget/pre-pentest-tramites_demo-20261202-185952.dump`, SHA-256 `cdbc3455e1c07a94…`. Quedan 49 GB libres.
- **Cómo volver a este estado** después de la prueba: restaurar esa copia con `pg_restore`. El procedimiento base es el de 16.6, que es de antes del contenedor: hay que adaptarlo a `psql-contenedor.sh` y probarlo primero en una base desechable, como hace `siget-respaldo.sh` (33.4).
  - La tabla de auditoría es de solo inserción, así que restaurar **borra la evidencia de la prueba**.
  - Antes de restaurar, exportar los eventos de seguridad y las alertas del período de la prueba para el informe.
- **Pendiente:** el respaldo vive solo en VM2. Una copia fuera de esa máquina sigue siendo una decisión abierta.
- **Evidencia:** `docs/sdlc/evidencia/23_respaldo_pre_pentest.{txt,png}`.

## 51. Blindaje previo a la prueba de penetración (2 de diciembre de 2026)

Cinco cambios mínimos en el backend, sin tocar la autenticación ni el bloqueo de cuentas. Rama `fix/blindaje-pre-pentest`.

| # | Cambio | Dónde | Por qué |
|---|---|---|---|
| 1 | Un JSON mal formado responde `400 {"codigo": "cuerpo_invalido", "detalle": "El cuerpo de la petición no es un JSON válido."}` | `apps/nucleo/errores.py` (`manejador`, ante `ParseError`) | Antes salía `JSON parse error - Expecting value: line 1 column 13 (char 12)`, que describe el analizador por dentro. El formato es el mismo `codigo`/`detalle` del resto de la API. También cubre un multipart roto (mismo `ParseError`). |
| 2 | `DEFAULT_METADATA_CLASS: None` | `config/settings.py` | `OPTIONS` ya no describe las vistas (docstrings, parsers, campos). Ahora responde `405`. El frontend usa `fetch` del mismo origen y `demo/ensayo.py` no usa `OPTIONS`, así que nada depende de él. |
| 3 | `Cache-Control: no-store` por defecto | `apps/nucleo/middleware.py` (`SinCacheSalvoQueSeIndique`), registrado en `MIDDLEWARE` | Las respuestas llevan datos de una persona y no deben guardarse en cachés. Si una vista ya define `Cache-Control`, se respeta. `/salud/` también sale con `no-store`: es lo que se quiere de un chequeo de salud y no cuesta nada. |
| 4 | Tasas propias: `subir_documentos` 30/hora y `crear_tramite` 20/hora, por cuenta | `apps/tramites/vistas.py` (`TasaDeSubida`, `TasaDeCreacion`) y `DEFAULT_THROTTLE_RATES` | Contra el llenado de disco y de la base. Cada tasa se suma a la de alcance `api` y **solo** al `POST` (los `GET` no cambian). Mismo patrón que `TasaDeCorreccion`. |
| 5 | `OPTIONS: {"MAX_ENTRIES": 10000}` en `CACHES` | `config/settings.py` | La caché es de archivos (contadores de tasa y bloqueos): con tope, un barrido con muchas IP o cuentas no llena el disco. Al pasar el tope borra entradas, no falla. |

**Cómo se eligieron las tasas.** Una corrida de `demo/ensayo.py` hace como máximo 6 `POST /tramites/` con una misma cuenta (Ana) y ninguna subida de documentos; las `verificar_*` limpian la caché después de cada petición, así que no las afectan. Con 20 por hora caben tres corridas seguidas del ensayo; una cuarta dentro de la misma hora recibiría `429` (pasa solo al hacer pasar la hora; borrar los archivos de la caché también lo reinicia).

**Cómo verificarlo** (con la plataforma arriba; el Host debe ser uno permitido):

1. JSON roto: `curl -sk -X POST https://<host>/auth/login/ -H 'Content-Type: application/json' -d '{"a":'` debe dar `400` con el cuerpo fijo y sin `parse error`.
2. OPTIONS: `curl -sk -i -X OPTIONS https://<host>/tramites/` debe dar `405` y ningún cuerpo con descripciones.
3. Cabecera: `curl -sk -i https://<host>/salud/` y cualquier respuesta de la API deben traer `Cache-Control: no-store`.
4. Tasas: con una cuenta de prueba, 21 `POST /tramites/` seguidos dan `429` en el 21; un `GET /tramites/` sigue respondiendo `200`.
5. Caché: `SIGET_CACHE_DIR` (o `/tmp/siget-cache-<uid>`) no pasa de 10 000 archivos.
6. Pruebas: `cd backend && python -m pytest -q` (1558 pasan; las nuevas están en `backend/tests/test_blindaje.py`) y, tras desplegar, el ensayo de 137 pasos debe seguir en verde.

## 52. Prueba de penetración propia y parches (2 de diciembre de 2026)

Prueba propia contra la URL pública, previa a la del profesor (3 de diciembre). El informe completo, con la evidencia de cada afirmación, está en [`docs/analisis-seguridad/pentest-2026-12-02/README.md`](./analisis-seguridad/pentest-2026-12-02/README.md).

- **Resultado:** ninguna vulnerabilidad explotable en lo probado (Nmap, sqlmap, OWASP ZAP y 59 controles manuales). Las 5 alertas Altas de ZAP (40018, inyección SQL) se verificaron a mano y son falsos positivos. El único hallazgo real, de riesgo medio, es que el bloqueo es por cuenta: quien conozca un usuario lo puede bloquear con 3 contraseñas malas. La corrección de fondo queda pendiente.
- **Registro abierto:** `SIGET_REGISTRO` pasó de `invitacion` a `abierto` a pedido del dueño del proyecto. Respaldo de la unidad: `siget-backend.container.respaldo-2026-12-02-registro.bak`. Ver 50.4.
- **Tanda A (solo nginx de producción):** se quitó `OPTIONS` de los métodos permitidos (ahora 405) y se agregó `Cross-Origin-Resource-Policy: same-origin`. Se editó en el mismo inodo del archivo, con el respaldo `nginx.conf.respaldo-2026-12-02-blindaje`. Reflejado en `infra/podman/vm1-app-backend/nginx.conf`. La tanda B es la sección 51.
- **Parches:** respaldo verificado previo `pre-parches-tramites_demo-20261202-212930.dump` y `dnf upgrade --security` en VM2 y VM1 (kernel 5.14.0-741.28.1), con reinicio de las dos. Quedaron 0 actualizaciones de seguridad pendientes. Tras el reinicio el pod y Funnel volvieron solos y el plan B (50.8) sigue apagado. Ensayo posterior 137 de 137 (`12_ensayo_tras_parches`). En VM1 había 10 actualizaciones críticas de PHP 8.3 de un checkpoint viejo, instalado pero inactivo, deshabilitado y sin puertos; quedó parcheado.
- **Desbloqueo de emergencia de una cuenta:**
  1. Lo normal: el operador de seguridad bloquea y desbloquea la cuenta desde su consola; eso limpia el bloqueo temporal (probado en `08_procedimiento_desbloqueo`).
  2. Si bloquean al propio operador, en VM2 con `database/psql-contenedor.sh` (entra como `postgres` por el socket local):

     ```bash
     /tmp/psql-contenedor.sh -d tramites_demo -c "UPDATE siget.usuario SET intentos_fallidos = 0, bloqueado_hasta = NULL WHERE username = '<usuario>'"
     ```

- **Pendientes después de la prueba:** corrección de fondo del bloqueo (contar los fallos por cuenta e IP, o bloquear solo cuando falla el TOTP con la contraseña correcta, y que «desbloquear» limpie `bloqueado_hasta` sin bloquear antes); `client_max_body_size` según la ruta; `CONN_MAX_AGE`; tramo verificado de tailscaled y cloudflared hacia nginx (hoy `https+insecure` y `--no-tls-verify`); imágenes base fijadas por digest y pip con `--require-hashes`; retirar el contenedor `siget-prueba`; igualar la inactividad de producción (2 minutos) con la del repositorio (R21).

## 53. Vuelta a las 6 instituciones originales (3 de diciembre de 2026)

Rama `feat/instituciones-originales`. A pedido del dueño del proyecto, el Directorio y el resto de la plataforma vuelven a mostrar **solo las 6 instituciones del inicio** (las de la migración 005): Alcaldía (Municipio de Panamá), Ministerio Público / 311, AMPYME, MINSA, MOP y MiAmbiente. Las 6 que agregó la 023 (Registro Público de Panamá, Ministerio de Comercio e Industrias (Panamá Emprende), ATTT, MEDUCA, IDAAN y Municipio de San Miguelito) **se ocultan, no se borran**.

### 53.1 Por qué se ocultan en lugar de borrarse

`siget.catalogo_cambio` es inalterable (disparador `catalogo_cambio_inalterable`) y guarda filas de los tipos de trámite de esas instituciones (el alta de cada uno, de la 023). Borrar una institución o un tipo obligaría a borrar esas filas, y la decisión del dueño es no tocar esa garantía. Ocultar conserva todo: instituciones, tipos, versiones y rastro de auditoría. En producción las 6 tienen 0 trámites y 0 membresías (verificado antes de la migración), así que ocultarlas no afecta a nadie.

### 53.2 Qué cambia

Migración [`024-instituciones-originales.sql`](../database/migraciones/024-instituciones-originales.sql): **una sola transacción** como `siget_owner`, idempotente, **después de la 023**.

- **Columna** `siget.institucion.activa boolean NOT NULL DEFAULT true`. Las 12 instituciones quedan activas salvo las 6 de la 023, que pasan a `activa = false` (identificadas por **nombre**, nunca por id).
- **Sus 17 tipos de trámite** (11 para la ciudadanía y 6 solicitudes interinstitucionales) pasan a `activo = false`. Es el mismo criterio que usó la 023 con los «Trámite de demostración»: `tipo_tramite_valida` sube la versión y `tipo_tramite_registra` deja en `catalogo_cambio` la acción `desactivado` con actor nulo (queda como evidencia).
- **Permisos: ninguno nuevo.** `app_role` tiene `SELECT` e `INSERT` sobre `siget.institucion` a nivel de tabla (`diseno-roles-permisos.sql`) y **no tiene `UPDATE` sobre ninguna columna**: no puede ocultar ni mostrar instituciones. El `SELECT` de la columna nueva lo cubre el de la tabla (también el de `pgadmin_lectura`, 009); `auditor_role` no lee `institucion`. No hay RLS ni vistas sobre `institucion`. Ocultar o mostrar solo lo hace el dueño, por migración.
- **Barrera en la base** (segunda barrera; la primera es el filtro de la API): dos disparadores `BEFORE`, `SECURITY DEFINER` con ruta de búsqueda fija. `institucion_activa_membresia` rechaza una membresía nueva en una institución inactiva; `institucion_activa_tipo` rechaza un tipo de trámite nuevo y activo, o activar uno, en una institución inactiva. Los cambios que no activan un tipo (renombrarlo, desactivarlo) no se bloquean. No cubren la reactivación de una membresía revocada (`UPDATE` de `revocada_en`): en las 6 no hay ninguna.
- **Backend:** `Institucion.activa` en el modelo y el filtro `activa=True` en `GET /catalogo/instituciones/`, `GET /auth/instituciones/` (la usa el login del personal), `GET /catalogo/tipos-tramite/` (no ofrece tipos de una institución inactiva, aunque estuvieran activos) y en las altas de coordinación de la plataforma (una institución inactiva responde «la institución no existe»). No se filtra en lo que ya existe: trámites, equipo, indicadores y cambios de catálogo se leen por membresía o por id, como antes.
- **Frontend:** sin cambios (nada hardcodea esas instituciones; el Directorio, «Iniciar un trámite» y las consolas leen las listas de arriba).
- `verificar_tramites` (paso del directorio) y `demo/ensayo.py` esperan ahora las 6 originales y ninguna oculta; las 6 ocultas se comprueban contra la base (existen, inactivas, sin tipos activos). `sembrar_demo`, `verificar_equipo`, `verificar_autenticacion`, `verificar_auditoria` y `verificar_plataforma` ya solo usan MOP, MINSA o las primeras instituciones por id (las originales).

### 53.3 Orden de despliegue: la base primero, el código después

1. **Respaldo previo, verificado**, como en 48.2 con sello `pre-024`.
2. **Ensayo con `ROLLBACK`** (la 023 ya está aplicada). Se cambia el `COMMIT;` final de la 024 por `RESET ROLE;` y se pegan las dos pruebas sin su propio `BEGIN;` (terminan en `ROLLBACK;`), como en 48.3:

   ```bash
   { sed -e 's/^COMMIT;$/RESET ROLE;/' database/migraciones/024-instituciones-originales.sql
     sed '1,/^BEGIN;$/d' database/pruebas-instituciones-originales.sql
     sed '1,/^BEGIN;$/d' database/pruebas-directorio.sql; } > /tmp/024-ensayo.sql
   cat /tmp/024-ensayo.sql | /tmp/psql-contenedor.sh -d tramites_demo -v ON_ERROR_STOP=1 2>&1 | grep -E 'PASA|FALLA|RESUMEN|ERROR'
   ```

   Debe terminar en `ROLLBACK` sin `FALLA` ni `ERROR`. Cada archivo de pruebas imprime su propio `RESUMEN`; los dos corren en la misma transacción, que se revierte al final. Después, `select count(*) from siget.institucion;` debe seguir en 12 y la columna `activa` **no debe existir** (`\d siget.institucion`).
3. **Migración real**, como en 48.4: `database/migraciones/024-instituciones-originales.sql` con `psql -v ON_ERROR_STOP=1` (ya trae su `BEGIN` y su `COMMIT`). Comprobar: `select nombre, activa from siget.institucion order by id;` (6 `t` y 6 `f`) y `select count(*) from siget.tipo_tramite t join siget.institucion i on i.id = t.institucion_id where not i.activa and t.activo;` en 0.
4. **Pruebas de la base ya aplicada:** `database/pruebas-instituciones-originales.sql` y `database/pruebas-directorio.sql` (cada una con su `BEGIN` y su `ROLLBACK`).
5. **Después, el código:** reconstruir y reiniciar el backend. Con el backend nuevo, correr `verificar_esquema`, `verificar_tramites` y el ensayo (`demo/ensayo.py`).

**El código nuevo no funciona sin la columna.** Si el backend nuevo corre antes que la 024, `verificar_esquema` marca `activa` como columna que falta en la base y las consultas que filtran por `activa` fallan con error de la base (`column "activa" does not exist`): el Directorio, el login del personal y «Iniciar un trámite» dejan de cargar. Por eso la base va primero.

**El backend viejo no falla con la columna nueva.** Sus consultas nombran las columnas una por una (`id`, `nombre`, `tipo`; el ORM no usa `SELECT *` y no hay SQL a mano sobre `institucion`) y el alta de instituciones inserta solo `nombre` y `tipo`, así que `activa` toma su valor por defecto. Entre la migración y el despliegue del código, el backend viejo sigue listando las 12 instituciones (las 6 ocultas aparecerían sin trámites en el Directorio): una ventana corta y sin riesgo. Un `verificar_tramites` del código viejo contra la base nueva fallaría en el paso del directorio (espera trámites activos en las 6 nuevas): correrlo solo con el código nuevo.

### 53.4 Cómo revertir

El orden importa: primero la institución y después sus tipos (con la institución inactiva, la base rechaza activar un tipo):

```sql
BEGIN;
SET LOCAL ROLE siget_owner;
UPDATE siget.institucion SET activa = true
 WHERE nombre IN ('Registro Público de Panamá', 'Ministerio de Comercio e Industrias (Panamá Emprende)', 'ATTT', 'MEDUCA', 'IDAAN', 'Municipio de San Miguelito');
UPDATE siget.tipo_tramite SET activo = true
 WHERE institucion_id IN (SELECT id FROM siget.institucion WHERE nombre IN ('Registro Público de Panamá', 'Ministerio de Comercio e Industrias (Panamá Emprende)', 'ATTT', 'MEDUCA', 'IDAAN', 'Municipio de San Miguelito'));
COMMIT;
```

Cada tipo vuelve a subir de versión y `catalogo_cambio` guarda `activado`. La columna y los disparadores se dejan: con todas las instituciones activas no cambian nada. Revertir solo el código no requiere tocar la base (el backend viejo ignora la columna).

### 53.5 Pruebas

- Backend: `cd backend && python -m pytest -q` (1566 pasan; las nuevas están en `backend/tests/test_instituciones_originales.py`, más un ajuste en `test_contenido_tramite.py`).
- Frontend: `npm run lint` y `npm test` (450 pasan; sin cambios en la interfaz).
- Base: `database/pruebas-instituciones-originales.sql` (columna, 6 y 6, tipos inactivos con su rastro, permisos de `app_role`, barrera y reversión) y `database/pruebas-directorio.sql` (ajustada: el contenido de la 023 sigue ahí y es válido; solo está activo lo de las 6 originales).

### 53.5 Aplicado en producción (3 de diciembre de 2026)

1. **Ensayo previo con ROLLBACK en VM2.** La 024 se probó con sus pruebas (28 de 28) y con `pruebas-directorio.sql` (24 de 24), en **dos transacciones separadas**: los dos archivos crean la misma tabla temporal `_res` y la misma función auxiliar `r()`. Después de cada ensayo, la columna `activa` no existía.
2. **Respaldo verificado** `pre-024-tramites_demo-20261203-172315.dump` (21 tablas, restauración probada), SHA-256 `3b9055e8e5c6683f…`.
3. **Migración 024:** 17 tipos desactivados y 6 instituciones inactivas. Quedan 6 activas (las originales) y 0 tipos activos en instituciones inactivas. Pruebas contra la base migrada: 28 de 28 y 24 de 24.
4. **Backend:** imagen `f5a548ae8418` (respaldo de la anterior: `siget-backend:respaldo-2026-12-03` → `73129df7f744`). Verificaciones:
   - `verificar_tramites` 317 de 317;
   - `verificar_autenticacion` 200;
   - `verificar_plataforma` 154;
   - `verificar_politicas` 38;
   - `verificar_equipo` 160;
   - `verificar_auditoria` 34;
   - `verificar_integracion` 15;
   - esquema OK.
   La inactividad sigue en 2 minutos.
5. **Desde internet,** `/auth/instituciones/` devuelve las 6 originales. Ensayo completo: 137 de 137.
6. **Evidencia:** `docs/sdlc/evidencia/24_migracion_024`, `24_despliegue_024` y `24_ensayo_024`.

**Falla intermitente del respaldo encontrada al aplicar (pendiente de corregir).** Desde el reinicio de VM2 por los parches del 2 de diciembre, `siget-respaldo.service` a veces falla con «el volcado trae 0 (o 9) tablas y se esperaban 11», y el respaldo nocturno del 3 de diciembre no se generó.
- **Lo que está sano:** el volcado se genera completo. Leído a mano trae 21 tablas.
- **Lo que falla:** la verificación pasa el archivo a `podman exec -i ... pg_restore -l` por la entrada estándar, y esa entrada a veces llega cortada.
- **La verificación hace su trabajo:** rechaza el respaldo en lugar de aceptar uno incompleto. Un «OK» sigue siendo confiable, porque restaura y compara con la base viva.
- **Corrección propuesta:** no pasar el volcado por la entrada estándar. Copiarlo al contenedor con `podman cp` y pasarle la ruta a `pg_restore` y a la restauración de prueba.
- **Mientras tanto:** confirmar cada respaldo con `systemctl status siget-respaldo` y reintentarlo si falla.

## 54. Cuentas de evaluación para el profesor (3 de diciembre de 2026)

Rama `feat/cuentas-evaluacion`. Sin migración. El comando `sembrar_evaluacion` crea cuentas de **todos los roles** y de **todas las instituciones activas**, para que quien evalúe la plataforma pueda entrar con cada perfil.

### 54.1 Qué crea (29 cuentas con las 6 instituciones activas de hoy)

Con un prefijo `{p}` elegido al ejecutar:

- **2 ciudadanos:** `{p}.ciudadano1` y `{p}.ciudadano2` (nivel 1, sin membresías).
- **3 por institución activa** (`Institucion.activa = true`): `{p}.{inst}.funcionario`, `{p}.{inst}.supervisor` y `{p}.{inst}.coordinador`, de nivel 2 y con su membresía (`funcionario`, `supervisor` y `coordinador_institucional`). `{inst}` es `alcaldia`, `mp311`, `ampyme`, `minsa`, `mop` y `miambiente`. Una institución activa que no esté en ese mapa recibe un identificador derivado de su nombre (sin tildes, solo `[a-z0-9]`, a lo sumo 10 caracteres); si dos dieran el mismo, el comando falla sin crear nada.
- **De plataforma** (nivel 2, salvo el auditor, que es de nivel 3): `{p}.infraestructura`, `{p}.identidades1` y `{p}.identidades2` (control dual), `{p}.catalogo1` y `{p}.catalogo2` (control dual), `{p}.seguridad1` y `{p}.seguridad2` (una puede desbloquear a la otra), `{p}.secretos` y `{p}.auditor`.

Total: 2 + 6 x 3 + 9 = **29**. Las cuentas se crean como las crea `sembrar_demo`: hash Argon2, segundo factor TOTP ya enrolado y contraseña de unos 79 bits (`credenciales_demo`). No llevan datos personales (el perfil es opcional y no se crea). Son SOLO para la evaluación.

**Largo de los nombres:** la plataforma acepta de 3 a 32 caracteres (`servicio.USERNAME_RE`). El prefijo es de 2 a 6, así que el nombre más largo posible es `{p}.miambiente.coordinador` con prefijo de 6: **29 caracteres**.

### 54.2 El prefijo no se anota en el repositorio

`--prefijo` es obligatorio (de 2 a 6 caracteres, solo `a-z` y `0-9`; si no, el comando falla). Se elige al ejecutar y **no se escribe en el repositorio, en el runbook, en un chat ni en un ticket**: así los nombres reales de las cuentas no son públicos y nadie los adivina para bloquearlas a propósito (el bloqueo por intentos es por cuenta, ver 52). El prefijo queda solo en el archivo local con las credenciales.

### 54.3 Cómo correrlo (VM1, con `ejecutar-comando.sh`)

1. **Ensayo primero.** Hace todo en una transacción que se revierte, **no imprime credenciales** y dice por stderr cuántas cuentas crearía. Confirma además que `app_role` tiene los permisos y que ningún disparador se opone:

   ```bash
   bash ejecutar-comando.sh /tmp/ensayo-evaluacion.out sembrar_evaluacion --prefijo XXXX --ensayo
   ```

   Debe terminar con «se crearían 29 cuenta(s)». (`XXXX` es el prefijo elegido; no copiarlo a ningún documento.)

2. **Modo real, con stdout directo a un archivo local** (como en 49.6: nunca a pantalla ni a git, y no por `ejecutar-comando.sh`, que mezcla stdout y stderr en un mismo archivo). El comando imprime en stdout SOLO una línea por cuenta nueva, `usuario|descripcion|contrasena|secreto_totp`, y todo lo demás en stderr. Las credenciales se imprimen recién cuando la transacción se confirmó. Se corre el comando en VM1 por SSH, con la salida estándar redirigida directo a `demo-local/evaluacion.local.txt` en la máquina local (como la rotación de 49.6), con el prefijo `XXXX` elegido.

   `demo-local/` está ignorada por git. La descripción de cada línea le sirve a quien evalúa («Funcionario del MOP», «Supervisor de AMPYME», «Coordinación institucional del MINSA», «Operador de identidades (1 de 2, control dual)»).

3. **Es idempotente:** una cuenta que ya existe no se toca (ni su contraseña ni su secreto) y no se vuelve a imprimir. Para entregar de nuevo la clave de una cuenta existente no sirve este comando: se restablece desde la consola de identidades.

4. **Comprobar** con una cuenta (una sola vez: tres intentos fallidos bloquean 5 minutos) y borrar toda copia temporal en VM1 (`shred -u`).

### 54.4 Disparadores y reglas de la base revisados

- **`usuario_valida_membresias` / `membresia_valida_rol_plataforma`** (rol de plataforma y membresías de institución son excluyentes): no chocan. Las cuentas de plataforma se insertan con su `rol_plataforma` y **sin** membresías; las de institución, con `rol_plataforma = 'ninguno'`. El disparador de `usuario` solo actúa en `UPDATE OF rol_plataforma`, que este comando nunca hace.
- **`institucion_activa_membresia`** (migración 024: no hay membresías nuevas en instituciones inactivas): no choca, porque solo se crean membresías en instituciones activas. Las 6 ocultas no reciben ninguna cuenta.
- **`membresia_no_autoasignada`** (nadie se asigna a sí mismo): las membresías las asigna `siembra.tecnica`, la cuenta técnica suspendida que ya usa `sembrar_demo` (se crea si falta).
- **Un solo coordinador por institución:** la base **no** tiene una regla así (ni disparador ni índice único; se buscó en `database/`). Lo que existe es el control dual del **alta de coordinadores por la API** (`aprobacion`, acción `alta_coordinador`), que este comando no usa: crea la membresía directo, igual que `sembrar_demo` con `carla.mop`. Aun si se agregara esa regla, hay una sola coordinación por institución.
- **Permisos de `app_role`:** `INSERT` en `usuario`, `membresia` y `evento_seguridad`; `UPDATE (estado_cuenta)` en `usuario` (para `--suspender`) y de `revocada` en `sesion`. Ya los tiene (`diseno-roles-permisos.sql`, migración 004).
- **Auditoría:** un evento de seguridad `cuenta_evaluacion_creada` por cuenta creada (sin credenciales) y `cuenta_evaluacion_suspendida` por cada suspendida.

### 54.5 Cómo suspenderlas al terminar la evaluación

Con el mismo prefijo, un comando: suspende las cuentas que existan (también las de una institución que se haya ocultado después), no repite las ya suspendidas, revoca todas sus sesiones, no borra nada y no imprime credenciales:

```bash
bash ejecutar-comando.sh /tmp/suspension.out sembrar_evaluacion --prefijo XXXX --suspender --ensayo   # cuántas suspendería
bash ejecutar-comando.sh /tmp/suspension.out sembrar_evaluacion --prefijo XXXX --suspender
```

También se puede por la consola de identidades, cuenta por cuenta. Una cuenta suspendida no la reactiva la consola de seguridad (solo reactiva las bloqueadas, ver 52).

### 54.6 Pruebas

`backend/tests/test_sembrar_evaluacion.py` (37 pruebas): prefijo inválido y obligatorio, las 29 cuentas con nombres, roles, niveles y membresías, solo instituciones activas, identificadores derivados, largo de los nombres, contraseñas que cumplen la política, idempotencia, `--ensayo` sin cambios ni credenciales, una sola transacción y `--suspender`. Sin PostgreSQL, como el resto del CI. Lo que depende de la base real lo comprueba el `--ensayo` del paso 1.
