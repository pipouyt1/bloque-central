# Bloque Central · Panel de Minecraft para Home Assistant

Panel HTML para ver y controlar un servidor de **Minecraft Java** que corre en Docker dentro de Home Assistant OS, instalado como **add-on local** desde un repositorio de add-ons.

Se abre en la barra lateral de Home Assistant con el login de HA y habla con tu contenedor de Minecraft (por defecto `mc-server`, imagen [`itzg/minecraft-server`](https://github.com/itzg/docker-minecraft-server)) usando **RCON** y la **API de Docker**.

## Funciones

- **Perfil del servidor**: editar desde el panel la descripción (MOTD) y el icono del servidor (se recorta a 64×64 y se guarda como `server-icon.png`), con vista previa y reinicio automático para aplicarlo.
- **Playit.gg**: estado del agente `playit-agent`, túneles y direcciones públicas `.ply.gg`, copiar dirección, y botón para reiniciar el agente; usa la clave del propio agente y, opcionalmente, una API key de cuenta.
- **Resumen**: estado del servidor, uptime, RAM/CPU, TPS (en Paper/Spigot; en Forge se muestra sin datos), jugadores conectados, escena CSS animada del mundo (día/mediodía/noche/medianoche y despejado/lluvia/tormenta), cambio rápido Día/Noche, dificultad, guardar mundo, anuncios (en el chat o a **pantalla completa con título grande y subtítulo opcional** vía `/title`) y actividad reciente.
- **Jugadores**: lista de conectados, administradores OP (dar OP por nombre o quitar con confirmación) y lista blanca (activar/desactivar, añadir y quitar).
- **Mundo**: hora del mundo (`time set`), clima (`weather`) y dificultad (`difficulty`) con descripciones.
- **Mundos**: biblioteca de mundos guardados: crear mundos nuevos (semilla aleatoria), alternar entre ellos y borrar los que no estén activos (con confirmación escribiendo el nombre); el servidor guarda el mundo actual, se reinicia con el elegido y los jugadores se reconectan.
- **Instancias y watchdog de RAM**: crea servidores secundarios (un contenedor por mundo, puertos `25566+`), con estimado de RAM antes de crearlos, aviso de riesgo, y watchdog que pausa la secundaria más reciente si la RAM del host se acerca al límite (nunca el servidor principal). Los túneles de playit.gg se enrutan por su `local_port`.
- **Consola**: salida en vivo con los logs reales del contenedor. Los **administradores** pueden ejecutar **cualquier comando** de Minecraft/Paper/Forge por RCON (`gamemode`, `give`, `tp`, `ban`, `reload`, `time set 1000`, etc.); moderadores y demás roles siguen limitados a la **allowlist** (`list`, `tps`, `save-all`, `time set …`, `difficulty …`, `weather …`, `say …`, `op …`, `deop …`, `whitelist …`). Todo comando queda registrado en la consola y la auditoría.
- **Reiniciar**: confirmación, modal con progreso (`save-all` → `stop` → Docker levanta de nuevo el contenedor → espera a que RCON responda) y reconexión de jugadores.
- **Inicio de sesión propio**: pantalla de acceso con usuario y contraseña independiente de las cuentas de Home Assistant, con cookie de sesión `HttpOnly`/`SameSite=Strict`, caducidad de 12 horas, cierre de sesión y bloqueo temporal tras intentos fallidos. Protege el panel aunque alguien acceda desde HA con una cuenta invitado.
- **Usuarios y roles**: varias cuentas con roles **Administrador**, **Moderador** o **Solo lectura**, permisos comprobados en el backend, 2FA y cambio de contraseña por cuenta y gestión desde **Sistema → Usuarios y roles**.
- **Página pública de estado (`/status`)**: estado Online/Apagado, uptime, RAM, CPU, instancias, jugadores conectados, mundo, dirección del servidor y anuncios públicos (con tipo, fijados, imagen opcional y envío a webhook), accesible **sin iniciar sesión**. Los anuncios se gestionan desde **Sistema → Página pública** y se puede desactivar con `public_status_enabled: false`.
- **Dirección del servidor editable**: la IP/dominio que se muestra en la barra superior, el resumen y `/status` se puede cambiar desde **Sistema → Dirección del servidor** sin tocar la configuración del add-on ni reiniciar; el botón **Usar la del add-on** vuelve a `server_address`.
- **Modo demo local**: si abres `bloque-central/app/static/index.html` como archivo, el panel funciona con datos simulados y sin backend.

## Requisitos

- **Home Assistant OS** o **Home Assistant Supervised** (los add-ons no están disponibles en HA Container puro).
- Un servidor de **Minecraft Java en Docker** basado en `itzg/minecraft-server`, con RCON activado y `rcon-cli` disponible dentro del contenedor (la imagen oficial ya lo trae). El add-on espera por defecto que el contenedor se llame `mc-server`.
- Conexión a internet en Home Assistant la primera vez, para construir la imagen del add-on (`python:3.12-alpine`).

## Instalación desde la tienda de add-ons

1. En Home Assistant ve a **Ajustes → Apps → Tienda de apps** (o *Ajustes → Añadidos → Tienda de añadidos*).
2. Pulsa el menú de tres puntos (⋮) arriba a la derecha → **Repositorios**.
3. Pega la URL de este repositorio:
   ```
   https://github.com/pipouyt1/bloque-central
   ```
   Pulsa **Añadir**, luego **Cerrar**.
4. Recarga la tienda o pulsa **Comprobar actualizaciones**. Aparecerá el add-on **Bloque Central (Minecraft)**. Ábrelo y pulsa **Instalar**.
5. En la página del add-on, pestaña **Información**, **desactiva el Modo protección** (*Protection mode*). Es necesario para que el add-on pueda acceder al socket de Docker y controlar `mc-server`.
6. Revisa la pestaña **Configuración** (ver tabla abajo), guarda si cambias algo y pulsa **Iniciar**.
7. Abre **Bloque Central** en la barra lateral de Home Assistant. Si no aparece, activa **Mostrar en la barra lateral** en la página del add-on o pulsa **Abrir interfaz web**.

La primera vez que lo abras, la nota inferior de la barra lateral debe decir:

> **Conectado.** Panel enlazado a mc-server con RCON y Docker.

Si dice *“Modo concepto. Datos simulados…”*, estás abriendo el archivo local del panel y no el add-on.

## Configuración del add-on

| Opción | Por defecto | Descripción |
|---|---|---|
| `container_name` | `mc-server` | Nombre del contenedor Docker de Minecraft |
| `server_address` | `homeassistant.local:25565` | Dirección por defecto que el panel muestra y copia con el botón de copiar (por ejemplo `192.168.1.100:25565`). Se puede cambiar en caliente desde **Sistema → Dirección del servidor**, que guarda el cambio en `bloque-central/server-settings.json`; **Usar la del add-on** restaura este valor |
| `max_log_lines` | `220` | Máximo de líneas de log que se muestran en la consola (50–600) |
| `data_dir` | `/share/servidor` | Carpeta de datos de Minecraft tal como la ve el add-on (el add-on monta `/share`). Solo se usa para la gestión de varios mundos |
| `playit_container` | `playit-agent` | Nombre del contenedor Docker del agente de playit.gg |
| `playit_api_key` | *(vacío)* | API key de cuenta de playit.gg (opcional, campo tipo contraseña). Se usa para intentar leer `/tunnels/list`; si la key no tiene permiso, el panel lo avisa y sigue usando los datos del agente |
| `watchdog_enabled` | `true` | Activa la pausa automática de instancias secundarias cuando la RAM del host está en nivel crítico |
| `ha_reserve_gb` | `2.0` | RAM (GB) que se reserva para Home Assistant al calcular la RAM utilizable para Minecraft |
| `watchdog_critical_gb` | `1.0` | Umbral crítico (GB disponibles en el host) para que el watchdog pause la instancia secundaria más reciente; el umbral efectivo es `max(valor, 6 % de la RAM total)` |
| `panel_auth_enabled` | `true` | Activa el inicio de sesión propio del panel (independiente de las cuentas de Home Assistant) |
| `panel_username` | `admin` | Usuario de la **cuenta principal** (siempre administradora) |
| `panel_password` | *(vacío)* | Contraseña de la cuenta principal (campo tipo contraseña). Si se deja vacía, en el primer arranque se genera una contraseña inicial que aparece en la pestaña **Registro** del add-on; para cambiarla, escribe una nueva aquí y reinicia. Las cuentas adicionales se crean desde el panel |
| `public_status_enabled` | `true` | Publica la página pública de estado en `/status` (también `/estado` y `/public`) sin inicio de sesión. No expone logs, tokens, configuración ni datos de administración. Ponlo en `false` para desactivarla |

## Qué hace en modo real

- **Estado, uptime, RAM y CPU**: se leen de Docker (`inspect` y `stats`).
- **Jugadores**: del comando RCON `list`. RCON no da el ping de cada jugador, así que en modo real se muestra solo el tiempo de sesión (contado desde que el panel lo detecta).
- **TPS**: del comando `tps` de Paper/Spigot. En Forge/Vanilla ese comando no existe: se muestra `—` / *Sin datos* y el resto del panel funciona igual.
- **Hora del mundo**: de `time query day` o `time query daytime` según la versión (se muestra el reloj real del juego).
- **Dificultad**: del comando `difficulty`.
- **Clima**: RCON no permite consultarlo; empieza en *Despejado* y se actualiza al cambiarlo desde el panel.
- **OP y lista blanca**: se leen de `/data/ops.json`, `/data/whitelist.json` y `server.properties` dentro del contenedor.
- **Consola y actividad**: se leen los logs del contenedor y se filtran las líneas internas de RCON.
- **Reinicio**: `save-all` → `stop` por RCON → espera a que Docker relance el contenedor (tiene `restart=unless-stopped`; si no lo hace, el add-on llama a iniciar) → espera a que RCON responda.
- **Comandos**: se ejecutan por RCON. Para cuentas que no son administrador se aplica una allowlist validada en el backend; solo el rol **Administrador** puede ejecutar comandos arbitrarios (el backend recibe el rol de la sesión y lo comprueba en cada petición).

## Integración con playit.gg

La pestaña **Playit** del panel muestra el estado del túnel público y permite copiar la dirección para compartirla con los jugadores. No requiere configurar nada para funcionar: el add-on lee la clave del agente desde el propio contenedor.

- **Agente**: estado del contenedor `playit-agent` (en línea / detenido / no encontrado), uptime, imagen y botón **Reiniciar agente** (hace `docker restart playit-agent`; corta el túnel unos segundos, pero no detiene Minecraft). El nombre del contenedor se puede cambiar con `playit_container`.
- **Clave del agente**: el backend lee la variable de entorno `SECRET_KEY` del contenedor `playit-agent` vía Docker y consulta `POST https://api.playit.gg/agents/rundata` con `Authorization: Agent-Key ...` (la misma clave que usa el agente). De ahí salen el ID del agente, el estado de la cuenta y los túneles: nombre, tipo, protocolo, destino local (`local_ip:local_port`), dominio asignado (por ejemplo `stalling-sets.tun.ply.gg`) y si están deshabilitados.
- **API key de cuenta (opcional)**: si rellenas `playit_api_key` en la configuración del add-on (campo tipo contraseña), el backend intenta además `POST /tunnels/list` con `Authorization: Api-Key ...`, que aporta estado activo/deshabilitado, firewall y región. La API pública de cuenta de playit.gg es de playit Premium y sus scopes documentados son de firewalls; si tu key no tiene permiso para `/tunnels/list`, la respuesta `ScopeNotAllowed` se muestra como aviso y los datos del agente siguen funcionando.
- **Resumen**: si hay un túnel activo con dominio, aparece un chip con la dirección pública `.ply.gg` que se copia con un clic.
- **Privacidad**: ni `SECRET_KEY` ni `playit_api_key` se envían al navegador, no aparecen en `/api/state` ni en los logs. La clave del agente solo se usa en la cabecera de la petición al API de playit.gg; la API key de cuenta solo se guarda en las opciones del add-on.
- **Refresco**: se consulta cada 15 s en segundo plano, sin bloquear el resto del panel. Si el contenedor no existe o la red falla, se muestra un aviso y el resto del panel sigue funcionando.
- **Qué no hace (todavía)**: no crea ni borra túneles, no edita firewalls, no cambia el `local_port` de un túnel y no inicia/detiene el agente (solo lo reinicia). Esto es monitorización + copiar dominio + reinicio local. El enrutado hacia instancias secundarias se hace por `local_port` (ver sección de instancias).
- **Panel público con un túnel Website (HTTPS)**: el add-on publica el panel en el puerto **18099** del host (mapeo `8099/tcp → 18099` en `config.yaml`; el ingress de HA sigue usando el 8099 interno). Con playit Premium puedes crear en playit.gg un túnel **Website (HTTPS)** con Origin Config: Local IP `127.0.0.1`, Http Port `18099`, TLS Termination `letsencrypt`. El backend reconoce el túnel HTTPS (`tunnel_type: https`, `agent_config.fields` y `display_address`), y la pestaña **Playit** muestra una tarjeta con el estado **Enrutado al panel**, el dominio `https://…playit.plus` y un botón para abrirlo. **Mantén el inicio de sesión activado y una contraseña fuerte**: el túnel llega directo al panel y el puerto 18099 queda accesible en la red local del host.

## Perfil del servidor (descripción e icono)

En la tarjeta principal del **Resumen** hay un botón **Editar perfil** que abre un formulario para cambiar lo que se ve en la lista de servidores de Minecraft:

- **Descripción (MOTD)**: hasta 2 líneas de 60 caracteres. Admite códigos de color de Minecraft con `§` (por ejemplo `§aVerde`). El panel guarda el valor en `server.properties` con los escapes de Java (`\n`, `\uXXXX`), sin tocar el resto de propiedades. En el panel la descripción se muestra sin los códigos de color y con las líneas separadas por `·`.
- **Icono del servidor**: se elige una imagen PNG, JPG o WebP desde el navegador (máximo 8 MB). El propio navegador la recorta en cuadrado, la redimensiona a 64×64 y la envía como PNG; el backend valida que sea un PNG de 64×64 y la guarda como `server-icon.png` en la carpeta de datos. También se puede quitar el icono.
- **Aplicación**: los cambios de MOTD e icono se leen al arrancar el servidor, así que al guardar el add-on hace el mismo ciclo controlado que al cambiar de mundo: `save-all` + `stop`, pausa la política de reinicio del contenedor, escribe los archivos con el servidor detenido, restaura la política, arranca el contenedor y espera a que RCON responda. Si algo falla antes de arrancar, restaura los archivos anteriores.
- **Vista previa**: la vista previa del icono aparece en el propio modal; al terminar, el icono y la descripción se actualizan en la cabecera del panel. El icono se sirve en `GET api/server-icon` y el estado incluye `server.iconUrl` con un parámetro de versión para evitar caché.
- El modal avisa de que el servidor se reiniciará y los jugadores se reconectarán. Si no cambias nada, no reinicia.

## Varios mundos

La pestaña **Mundos** del panel permite tener varios mundos guardados en el mismo servidor y alternar entre ellos:

- **Crear mundo**: pide un nombre (2–32 caracteres). El servidor guarda el mundo actual, se detiene y arranca con un mundo nuevo generado con semilla aleatoria (con la dificultad y configuración actuales). Tarda más que un reinicio normal porque hay que generar el mundo.
- **Activar mundo**: guarda el mundo actual en el almacén, coloca el mundo elegido como activo, reinicia el servidor y espera a que RCON responda. Los jugadores conectados se desconectan y pueden volver al terminar.
- **Dónde se guarda**: el add-on monta `/share` (mapa `share` en `config.yaml`) y accede a la carpeta de datos de Minecraft (`data_dir`, por defecto `/share/servidor`, que corresponde al `/data` del contenedor `mc-server`). El mundo activo vive en las carpetas normales (`world`, `world_nether`, `world_the_end` para Paper; `world` para Forge); los mundos guardados viven en `bloque-central/worlds/<id>/` y la lista en `bloque-central/worlds.json`.
- **Cómo alterna**: no cambia `level-name` ni `server.properties`; mueve las carpetas del mundo (renombrado dentro del mismo sistema de archivos, instantáneo). Para que Docker no arranque el servidor mientras se mueven las carpetas, el backend pausa temporalmente la política de reinicio del contenedor (`unless-stopped` → `no`), detiene el servidor con `save-all` + `stop`, mueve las carpetas, restaura la política y vuelve a iniciar el contenedor. Si algo falla, intenta restaurar el mundo anterior y deja el servidor en marcha.
- **Borrar mundo**: solo se pueden borrar mundos **inactivos** (el activo hay que cambiarlo primero). Pide confirmación escribiendo el nombre exacto del mundo, muestra un modal de progreso y elimina sus carpetas del almacén y su entrada en `worlds.json`. **No reinicia el servidor** ni desconecta a los jugadores. Es irreversible.
- **Límites**: hasta 24 mundos. Solo hay un mundo activo a la vez.
- **Importante**: los mods, plugins, configuraciones y ajustes del servidor son globales; al alternar solo cambian las carpetas del mundo. Los mundos nuevos se crean con la configuración actual (dificultad, modo de juego, etc.). Haz copia de seguridad antes de cambiar de motor o de versión.

## Instancias secundarias y watchdog de RAM

La pestaña **Instancias** permite tener varios mundos en línea a la vez, cada uno en su propio contenedor Docker:

- **Instancia principal**: `mc-server` (puerto `25565`), la que ya tienes. El watchdog nunca la pausa ni la modifica. En el panel se puede editar su RAM declarada como presupuesto informativo; la RAM real se ajusta con `MEMORY` en el contenedor.
- **Instancias secundarias**: contenedores `bc-secondary-<id>` con la misma imagen (`itzg/minecraft-server`), motor (`TYPE`/`VERSION`) y mods/plugins que el principal. Cada una usa un mundo guardado inactivo (se elige al crearla), un puerto local (`25566`, `25567`…), su propia contraseña RCON y un límite de memoria Docker (`Memory`/`MemorySwap`) acorde a la RAM asignada.
- **Datos**: cada secundaria guarda su mundo y archivos en `/share/mc-instances/<id>/data` (el add-on traduce la ruta a la vista por el daemon de Docker). Al crearla se copian mods, plugins y configuración del principal; el mundo elegido se mueve del almacén a la instancia. Al eliminarla, el mundo vuelve al almacén de mundos. Con la instancia detenida se puede pulsar **Sincronizar mods** para volver a copiar `mods/`, `plugins/`, `config/` y los archivos de configuración sin tocar el mundo. La RAM asignada se edita con la instancia detenida; las marcadas como **protegidas** se saltan en la pausa automática.
- **Túneles de playit.gg**: el enrutado es por `local_port`: `25565` va a la instancia principal (mundo activo) y `25566`, `25567`… a las secundarias. La API pública de playit.gg no permite cambiar `local_port`, así que el puerto destino de cada túnel se edita en el panel de playit.gg; el add-on detecta el cambio en menos de 15 s y muestra a qué instancia va cada túnel. Si un túnel apunta a un puerto sin instancia, aparece un aviso con botón para crear una instancia en ese puerto.
- **Estimado de RAM**: al crear una instancia (o al editar su RAM) se muestra un desglose con la base del motor, coste de mods/plugins, factor del mundo, overhead de la JVM, rango estimado, máximo reservado, RAM utilizable (`MemAvailable − ha_reserve_gb`) y margen. El semáforo puede ser verde, ámbar (cabe justo) o rojo. En rojo se muestra el aviso de riesgo, la creación queda bloqueada hasta marcar la casilla de confirmación y el backend también rechaza la petición si no se confirma.
- **Watchdog**: hilo en segundo plano cada 2 s que lee `/proc/meminfo` del host (`MemTotal`, `MemAvailable`, swap). Aviso por debajo de `max(crítico + 0,75 GB, 18 % de la RAM total)`; crítico por debajo de `max(watchdog_critical_gb, 6 % de la RAM total)` durante 3 muestras seguidas. En crítico guarda y detiene de forma ordenada (`save-all` → `stop` por RCON → `docker stop` → `docker kill`) la **secundaria más reciente no protegida** (nunca la principal), la deja en estado **Pausada por RAM** y muestra un aviso persistente en el panel y en la actividad reciente. No se reanuda sola: hay que pulsar **Reanudar**, que vuelve a calcular el riesgo. Si Docker marca una secundaria como `OOMKilled`, se registra como evento.
- **Datos persistentes**: las definiciones de instancias se guardan en `bloque-central/instances.json` (dentro de `data_dir`).

## Anuncios a pantalla completa

El modal **Anunciar** del Resumen permite elegir entre:

- **Chat**: envía `say <mensaje>` a todos los jugadores (hasta 200 caracteres).
- **Pantalla completa**: muestra un título grande en toda la pantalla con `/title @a`, con **subtítulo opcional** debajo, vista previa en el modal y duración de 2, 4, 6 u 8 segundos. Límites: título 90 caracteres, subtítulo 120.

Por RCON se ejecutan `title @a times <fadeIn> <stay> <fadeOut>` (en ticks; fundido de 0,5 s), `title @a subtitle {"text":"..."}` si hay subtítulo y `title @a title {"text":"..."}`. El texto va como componente JSON de Minecraft, por lo que comillas y caracteres especiales funcionan; queda en la actividad reciente como `Pantalla completa: título — subtítulo`.

## Datapacks y Reinicio Seguro

- **Datapacks**: en **Mundos → Datapacks** se pueden listar, subir (`.zip` hasta 30 MB con `pack.mcmeta` válido) y eliminar datapacks de cada mundo (activo o guardado). En el mundo activo, los cambios abren un **Reinicio Seguro** para aplicarlos.
- **Datapacks globales**: el desplegable incluye **«Datapacks globales (todos los mundos)»**. Se guardan en `bloque-central/global-datapacks/` y se copian automáticamente en el mundo activo, los mundos guardados y las instancias secundarias (también al activar o crear un mundo, al iniciar una instancia y al arrancar el add-on). En cada mundo aparecen con la etiqueta **Global** y solo se borran desde la vista de globales, que los retira de todos los mundos a la vez mediante el manifiesto `bloque-central/global-datapacks.json`.
- **Reinicio Seguro**: al pulsar **Reiniciar** con una instancia secundaria disponible se elige mundo de espera, destino, barra de jefe y tiempo de aviso (3, 5, 8, 12 segundos o **1–5 minutos**). Los jugadores pasan al mundo de espera, se detiene y reinicia el principal, se activa la pasarela de mantenimiento y se comprueba que RCON responde, que `/datapack list` incluye todos los datapacks del mundo activo y que los logs del arranque no tienen errores de datapacks ni de mods. Si todo es correcto, todos vuelven automáticamente al mundo original; si falla, se quedan en el mundo de espera con el aviso en el panel y el botón **Devolver a todos**.

## Consola sin restricciones para administradores (v0.28.0)

- **Administrador**: la consola del panel ejecuta cualquier comando por RCON tal como se escribe (hasta 4000 caracteres), incluidos `gamemode`, `give`, `tp`, `effect`, `summon`, `fill`, `ban`, `kick`, `reload`, `time set 1000`, `save-all flush`, `whitelist list`, etc. Tras ejecutarlo se refresca el estado (hora, dificultad, archivos de OP/whitelist) y se registra el comando y su salida en la consola y la auditoría.
- **Moderador y demás roles**: siguen limitados a la allowlist de siempre; un moderador que intenta un comando fuera de ella recibe el error de allowlist y el comando no se envía por RCON. Un lector no puede usar la consola (`403`).
- **Comandos que cierran RCON** (`stop`, `restart`): si RCON no devuelve salida porque el servidor se está deteniendo/reiniciando, se informa como enviado correctamente.
- **Interfaz**: la consola muestra la insignia **Admin · cualquier comando** y un placeholder/hint distinto para administradores; el resto ve **Comandos permitidos** y la allowlist.
- **Pruebas**: se añadieron pruebas del permiso `allow_any` por rol en HTTP y de ejecución arbitraria/allowlist en `action_run_command`.

## Anuncios públicos con tipos, fijados y webhook (v0.27.0)

- **Tipos de anuncio**: al publicar se elige entre **Anuncio**, **Información**, **Advertencia**, **Error grave** o **Mantenimiento programado**. En el panel y en `/status` cada tipo tiene su insignia y color (verde, azul, ámbar, rojo y morado) y la tarjeta lleva un borde del color correspondiente.
- **Fijar anuncios**: la casilla **Fijar anuncio** hace que aparezca primero en `/status`; los anuncios fijados se muestran antes que el resto (dentro de cada grupo se conserva el orden de más reciente a más antiguo). En la lista del panel se puede **Fijar / Desfijar** cualquier anuncio existente con `POST api/extras/public_announcement_pin`.
- **Enviar a webhook**: al publicar se puede marcar **Enviar también al webhook configurado** en Sistema → Integraciones. El webhook recibe:
  - En **Discord** (`discord.com/api/webhooks/...`): `content` con el título como encabezado grande (`# Título`), la etiqueta del tipo si no es «Anuncio», y el texto debajo; si hay imagen se sube como `files[0]` en `multipart/form-data` con un embed `attachment://...` para que se vea debajo del mensaje.
  - En un **webhook genérico**: JSON con `title`, `type`, `typeLabel`, `pinned`, `message`, `content`/`text` (Markdown `# Título` + texto) y, si hay imagen, `imageBase64` (data URL) e `imageFilename`.
  - Si el webhook falla, el anuncio se guarda igualmente y el panel avisa del error. En la lista hay un botón **Webhook** para reenviar un anuncio existente (`POST api/extras/public_announcement_webhook`).
- **Persistencia**: los campos `type` y `pinned` se guardan en `bloque-central/public-announcements.json` (compatible con anuncios antiguos, que pasan a ser de tipo «Anuncio» y no fijados).

## Imágenes en anuncios y dirección editable (v0.26.0)

- **Imágenes en los anuncios públicos**: al publicar un anuncio se puede adjuntar una imagen **PNG, JPG, WebP o GIF** de hasta 4 MB. El panel muestra una vista previa antes de publicar; el backend valida el formato por cabecera mágica (no por la extensión), la guarda en `<data_dir>/bloque-central/public-media/` y la sirve en `GET api/public/announcement-image/<archivo>` sin login. En `/status` la imagen aparece como miniatura en la tarjeta del anuncio y a tamaño grande al desplegarlo (o encima del texto si el anuncio no tiene título). Al eliminar el anuncio (o al superar los 30 anuncios) se borra también su imagen.
- **Dirección visible editable**: en **Sistema → Dirección del servidor** (Administrador y Moderador) se puede cambiar la IP o dominio que se muestra en la barra superior, en el resumen, en el botón de copiar y en la página pública `/status`. Acepta `host:puerto`, `IP:puerto`, dominios e IPv6 (`[::1]:25565` o `::1`), se valida en el backend (`POST api/server/address`) y se guarda en `<data_dir>/bloque-central/server-settings.json`, aplicándose al instante sin reiniciar. El botón **Usar la del add-on** elimina el cambio y vuelve a la opción `server_address` de la configuración del add-on.
- **Pruebas**: se añadieron pruebas de validación de direcciones, persistencia, permisos del endpoint, subida/borrado de imágenes y servido público de las mismas.

## Página pública de estado `/status` (v0.25.0)

- **Sin iniciar sesión**: añade `/status` después de la dirección del panel (por ejemplo `http://homeassistant.local:18099/status` o `https://tu-tunel.ply.gg/status`). También responde en `/estado` y `/public`. Se actualiza sola cada 5 segundos.
- **Qué muestra**: icono del servidor, estado **Online / Apagado / Iniciando / Reiniciando**, uptime, porcentaje de RAM y CPU del servidor, instancias en línea, jugadores conectados (`7/20`) y sus nombres, dirección del servidor, mundo activo (nombre, dificultad, clima y hora del juego), lista de instancias y **Anuncios del servidor**.
- **Anuncios**: en el panel, **Sistema → Página pública** (Administrador y Moderador) muestra la URL pública para copiar/abrir, un formulario para publicar anuncios (tipo, título opcional, texto, imagen opcional, fijar y enviar a webhook, hasta 30 anuncios) y la lista de anuncios publicados con botones para fijar/desfijar, reenviar al webhook y eliminar. Se guardan en `<data_dir>/bloque-central/public-announcements.json`. Los anuncios con título se muestran como tarjetas desplegables; los que solo tienen texto se muestran como texto plano.
- **Qué NO expone**: la página pública usa `GET api/public/status` con un resumen saneado (`build_public_status`) que nunca incluye logs, tokens, claves de integraciones, configuración, rutas del servidor, auditoría, backups, usuarios ni datos de administración. El icono se sirve por `GET api/public/icon` sin login.
- **Desactivar**: `public_status_enabled: false` en la configuración del add-on (o `BLOQUE_PUBLIC_STATUS_ENABLED=false`); `/status` y `api/public/*` responden `404`. El resto del panel sigue protegido igual.
- **Endpoints públicos nuevos**: `GET api/public/status`, `GET api/public/icon`, `GET api/public/announcement-image/<archivo>`. En el panel autenticado: `POST api/extras/public_announcement_add` (acepta `type`, `pinned`, `sendToWebhook` e `imageBase64` opcionales), `POST api/extras/public_announcement_delete`, `POST api/extras/public_announcement_pin` y `POST api/extras/public_announcement_webhook` (permiso `content.manage`), y `POST api/server/address` (permiso `server.control`).

## Usuarios y roles del panel (v0.24.0)

- **Varias cuentas**: además de la cuenta principal (`panel_username` / `panel_password`, siempre administradora y no eliminable), un administrador puede crear, editar, cambiar de rol, restablecer la contraseña y eliminar cuentas locales desde **Sistema → Usuarios y roles**. Los usuarios locales se guardan en `<data_dir>/bloque-central/users.json` con contraseña PBKDF2-HMAC-SHA256 (nunca en texto plano).
- **Roles**:
  - **Administrador**: control total (servidor, jugadores, contenido, sistema, integraciones, archivos de configuración y usuarios).
  - **Moderador**: control del servidor, jugadores, anuncios, mundos, instancias, apagado suave, backups (crear/borrar, no restaurar), tareas programadas, datapacks/resource pack, plugins/mods (revisar salud y actualizaciones, no subir/borrar/actualizar), herramientas y auditoría. No puede tocar integraciones, archivos de configuración, actualizaciones del servidor, perfiles, restaurar backups ni gestionar usuarios.
  - **Solo lectura**: puede ver el panel, la consola, las métricas y las listas; no puede ejecutar ningún POST de control.
- **Permisos en el backend**: cada ruta `POST` y cada acción de `/api/extras/*` y `/api/action` tiene un permiso asignado (`server.control`, `players.manage`, `content.manage`, `system.manage`, `users.manage`, `audit.view`). Sin permiso la API responde `403` con `forbidden: true`; el panel también oculta secciones y bloquea botones según el rol.
- **Datos ocultos por rol**: a moderadores y lectores no se les envían en `api/state` los secretos de integraciones, la lista de usuarios, los archivos de configuración ni (a lectores) la auditoría. La descarga de backups queda reservada a administradores.
- **Contraseña y 2FA por cuenta**: cada usuario puede cambiar su propia contraseña desde **Sistema → Seguridad** y activar su propio TOTP. La contraseña de la cuenta principal se sigue cambiando en `panel_password`. Cambiar la contraseña de un usuario o eliminarlo cierra sus sesiones abiertas; cambiar su rol se aplica al instante en las sesiones activas.
- **Auditoría**: las acciones de gestión de usuarios (`users.create`, `users.update`, `users.delete`) y de contraseña (`auth.password.change`) se registran con el nombre del usuario que las realizó.
- **Pruebas**: `python3 -m unittest discover -s tests -v` (no requiere dependencias externas).

## Apagado Suave programado por horas (v0.23.0)

- Tarea `soft_shutdown`: una o varias horas diarias o intervalo, instancia destino, texto/color de barra de jefe y retardo; ejecuta el Apagado Suave con transferencia y pasarela de mantenimiento. Respeta el interruptor maestro de apagado automático.

## Anuncios y puente sin `[Rcon]` con `tellraw` (v0.22.0)

- Anuncios del panel, anuncios programados, `say` de la consola y mensajes entrantes del puente (URL `/api/bridge/chat`, Discord y Telegram) usan `tellraw @a`, sin el prefijo `[Rcon]`.
- Prefijo y colores configurables en Sistema → Integraciones (prefijo por defecto `[Servidor]`; vacío para mostrar solo el mensaje). Los mensajes del puente se muestran como `[Juan] mensaje` o `[Discord] Nombre: mensaje`.

## Interruptor maestro de apagado automático (v0.21.1)

- Opción **«Permitir apagado automático del servidor»** en Sistema → Integraciones: al desmarcarla no se ejecutan tareas de apagado por inactividad, `primary_stop`, `vacation_start`, `secondary_stop`, `secondary_idle_stop` ni mantenimiento programado. El apagado manual y el modo vacaciones manual siguen disponibles.

## Automatización del servidor principal y modo vacaciones (v0.21.0)

- Tareas programadas `primary_start` / `primary_stop` para encender y apagar el servidor principal por horario.
- **Modo vacaciones**: detiene el servidor con un mensaje, muestra un banner global y se puede salir manualmente o programar `vacation_start` / `primary_start`; persiste entre reinicios.
- Tareas `whitelist_on` / `whitelist_off` para abrir y cerrar la lista blanca por horario.

## Ampliación v0.20.0

- **Programador**: mantenimiento programado (apagado suave con instancia destino), encender/apagar secundarias por horario y apagado de secundarias por inactividad.
- **Backups**: incluyen `mc-instances` (datos de instancias secundarias) y las restauran deteniendo/reiniciando las secundarias.
- **Plugins/mods**: metadatos de JAR, dependencias faltantes y errores de carga; actualizaciones desde Modrinth, Hangar, SpigotMC/Spiget y CurseForge (API key).
- **Servidor**: actualizador para Paper, Purpur, Spigot, Vanilla, Fabric, Quilt, Forge y NeoForge.
- **Discord bidireccional**: token de bot + ID de canal (gateway WebSocket, activar Message Content Intent), además de webhook y puente HTTP.

## Todo en uno: backups, ranking, estadísticas, herramientas e integraciones (v0.19.0)

- **Jugadores**: ranking de tiempo jugado (sesiones, total, hoy, 7 días, estadísticas de Minecraft), historial de conexiones y moderación (mensaje privado, kick, ban, tempban, perdón).
- **Backups**: copias comprimidas de mundos, configuración, mods, plugins, datapacks y resource pack; retención configurable, descarga, restauración con copia previa y reinicio; perfiles de configuración aplicables al principal o a una secundaria; tareas programadas (backup, reinicio, anuncios, limpieza, resumen, apagado por inactividad) y apagado/encendido manual del servidor.
- **Herramientas**: gráficas históricas de CPU/RAM/jugadores/TPS y alertas; gestor de plugins/mods con subida, activación/desactivación, borrado y actualizaciones desde Modrinth; actualizador de Paper con backup previo; mapa BlueMap/Dynmap y posiciones; Chunky, Spark y limpieza de objetos; editor de archivos de configuración con validación y copia previa.
- **Sistema**: webhook Discord/genérico, Telegram bidireccional, sensores y notificaciones de Home Assistant (`homeassistant_api: true`), puente de chat entrante con token (`/api/bridge/chat`), 2FA TOTP para el login y registro de auditoría.

## Arreglo del bootloop por permisos: «AccessDeniedException: ./world/session.lock»

- El add-on corre como `root` y `mc-server` como `uid 1000`. Si el panel creaba o reescribía `server.properties`, `bukkit.yml`, `spigot.yml`, `world/datapacks`, mundos movidos o instancias secundarias, quedaban propiedad de `root` y Paper entraba en bucle con `AccessDeniedException: ./world/session.lock` y `Can not write to file server.properties, skipping.`, dejando `world` vacía.
- Al iniciar el add-on se corrige automáticamente el propietario de la carpeta de datos, mundos guardados e instancias secundarias (sin tocar el estado interno `bloque-central`), y todas las escrituras del panel dejan ya el dueño correcto. Basta actualizar y reiniciar el add-on.

## Creación de mundos segura y recuperación

- Si al crear o activar un mundo el servidor no llega a responder por RCON (bootloop, crash, falta de espacio…), el panel restaura automáticamente el mundo anterior, su `worlds.json` y la política de reinicio; borra la carpeta parcial del mundo nuevo (o devuelve el destino al almacén si era un cambio) y muestra el error con las últimas líneas de la consola del servidor.
- **Activar mundo** y borrar mundos guardados funcionan aunque el servidor esté apagado o en bootloop, para recuperarlo desde el panel.
- Antes de crear un mundo se exige al menos **1,5 GB libre** en el disco de datos; la tarjeta **Memoria swap** muestra el disco libre y avisa si queda poco.

## Transferencias sin «Connection throttled»

- Paper limita por defecto las conexiones por IP: en Paper moderno la opción está en **`bukkit.yml`** (`settings.connection-throttle: 4000`; en Spigot antiguo estaba en `spigot.yml`). Con playit.gg y la pasarela de mantenimiento todos los jugadores llegan desde la misma IP, así que al transferirlos en masa el servidor destino los expulsaba con **«Connection throttled! Please wait before reconnecting.»** (y el cliente mostraba «Connection failed while transferring to the server»).
- El add-on pone automáticamente `connection-throttle: -1` en **`bukkit.yml` y `spigot.yml`** del principal y de todas las secundarias (al arrancar, al crear/iniciar/sincronizar instancias y antes de Apagado Suave/Reinicio Seguro). Si la instancia de espera está encendida con el valor antiguo, se reinicia antes de transferir; el principal lo aplica al reiniciarse.

## Mantenimiento fiable en la dirección de playit.gg

- La pasarela `bc-maintenance` se comprueba de verdad al arrancar (que esté escuchando en el puerto del servidor) y se vigila cada pocos segundos mientras el Apagado Suave está activo. Si se cae, el panel la reinicia automáticamente; si no puede, muestra el aviso con un botón **«Reactivar pasarela»**.
- Si el túnel principal de playit.gg apunta directamente a la IP o al nombre del contenedor `mc-server`, el Apagado Suave y el Reinicio Seguro se bloquean: al detenerse el contenedor la pasarela (que escucha en el host) no sería alcanzable. Edita el túnel en playit.gg y pon como destino local `127.0.0.1:25565` (o la IP del host).

## Memoria swap con aviso de rendimiento

- En **Instancias → Memoria swap** se puede crear una swap de 0,5–16 GB (`bloque-central/swap/swapfile`), activarla, desactivarla o eliminarla. El panel la activa en el host con un contenedor auxiliar privilegiado temporal (`bc-swap-helper`, se elimina al terminar) y la reactiva al iniciar el add-on si estaba activada.
- Si el sistema empieza a usar la swap (≥ 0,10 GB) aparece un aviso rojo persistente en el panel, un toast y una notificación persistente en Home Assistant (`bloque_central_swap`). El aviso desaparece solo cuando el uso baja de 0,05 GB. La swap usa disco y baja el rendimiento cuando se usa; si `swapon` no está permitido en tu instalación, el panel muestra el error y borra el archivo a medias.

## Interfaz minimalista, RAM real y errores inmediatos

- **Tema claro / oscuro**: botón sol/luna en la barra superior; la preferencia se guarda en el navegador y, si no hay ninguna, se sigue el tema del sistema. Estilo minimalista en todas las vistas.
- **RAM real del host**: se combina `/proc/meminfo` con Docker `/info` (`MemTotal` y `NCPU`). Si falta alguna fuente o los totales no coinciden, se muestra el total real disponible y un aviso; nunca se asume una cifra y el watchdog no actúa a ciegas. La RAM de `mc-server` se detecta de su configuración; si no, queda como «desconocida» en vez de asumir 6 GB.
- **Errores inmediatos**: el Apagado Suave y el Reinicio Seguro verifican por RCON que los jugadores llegan al mundo de espera; si no llega ninguno, se aborta antes de tocar el principal. Antes de transferir hacen una comprobación TCP del destino y bloquean el inicio si el principal es público pero el mundo de espera no tiene túnel Minecraft Java para su puerto (crea el túnel en playit.gg apuntando a `127.0.0.1:<puerto>` o escribe el dominio público y puerto `25565` en «Host de destino»). Cualquier fallo de una operación en segundo plano se notifica al instante con un toast y un aviso rojo persistente («Ver consola» / «Descartar»), marca el paso fallido en el modal y detiene la operación; si el principal quedó apagado, se intenta recuperar o se deja disponible «Devolver a todos».

## Resource pack del servidor

- En **Mundos → Resource pack** se sube un `.zip` (hasta 100 MB, con `pack.mcmeta` válido), se marca si es **obligatorio para jugar** (`require-resource-pack`), se escribe el mensaje del prompt y se elige la URL de descarga.
- El add-on sirve el archivo en la ruta pública `/resourcepack/<token>/<archivo>.zip` (sin login; el token aleatorio de la URL hace de secreto) y detecta los túneles **Website (HTTPS)** de playit.gg que apuntan a `127.0.0.1:18099` para construir la URL automáticamente. También se puede indicar una URL personalizada.
- Al guardar se escriben `resource-pack`, `resource-pack-sha1`, `require-resource-pack`, `resource-pack-prompt` y `resource-pack-id` en `server.properties` del servidor principal y de las instancias secundarias; en el principal se aplica con **Reinicio Seguro**. Al entrar, Minecraft pide aceptar el pack, lo descarga y lo aplica; si es obligatorio y el jugador lo rechaza o falla la descarga, queda desconectado. En las instancias secundarias el pack se ofrece automáticamente pero nunca es obligatorio, para que nadie quede bloqueado al ser transferido al mundo de espera.
- En playit.gg basta con un túnel **Website (HTTPS)** hacia `127.0.0.1:18099` (el mismo del panel sirve).

## Modo mantenimiento en la dirección original

Durante el Apagado Suave, el add-on arranca un contenedor mínimo (`bc-maintenance`, reutiliza la propia imagen local del add-on basada en `python:3.12-alpine` sin descargar imágenes, red del host, límite 48 MB) que escucha en el mismo puerto del servidor principal (`25565`):

- **Ping de la lista de servidores**: responde con un **mensaje de mantenimiento editable de 2 líneas** (colores `§`), **icono opcional 64×64** (si no se elige, usa el icono actual del servidor) y versión «Mantenimiento». La dirección original de playit.gg se ve **en línea** con ese mensaje en lugar del cartel «Offline» de Playit.
- **Entrar a jugar**: reenvía el TCP en bruto al mundo de espera (`127.0.0.1:<puerto de la instancia>`); el login, online-mode y los mods los gestiona la instancia de espera. Si no está disponible, envía un mensaje de desconexión editable.
- **Edición**: el mensaje y el icono se editan antes de confirmar el Apagado Suave y también en caliente con el botón **Mantenimiento** (el gateway lee la configuración en cada conexión).
- **Devolver a todos**: pone la pasarela en **drenaje** (cierra el puerto de escucha para liberar `25565` pero mantiene vivas las conexiones existentes), arranca `mc-server`, espera a RCON, avisa con la barra de jefe en el mundo de espera y transfiere a todos al dominio original; después elimina la pasarela. Mientras el apagado suave está activo, el watchdog no pausa la instancia de espera.

## Ocultar los logs de RCON en el chat

Por defecto Minecraft envía a los operadores el resultado de los comandos de RCON y consola (`broadcast-rcon-to-ops=true` y `broadcast-console-to-ops=true`), lo que hace que acciones del panel como cambiar la hora, el clima, una barra de jefe o transferir jugadores dejen mensajes tipo log en el chat global. En **Resumen → Editar perfil** hay una casilla **«Ocultar los logs de RCON en el chat de operadores»**: al marcarla y guardar, el add-on pone `broadcast-rcon-to-ops=false` y `broadcast-console-to-ops=false` en `server.properties` y reinicia el servidor para aplicarlo. Se puede desmarcar para volver a mostrarlos. Las instancias secundarias se configuran automáticamente con ambos valores en `false`. Los anuncios, títulos y barras de jefe siguen funcionando igual.

## Apagado suave y barra de jefe

En la tarjeta de la instancia principal de **Instancias** hay un botón **Apagado suave** para apagar `mc-server` sin dejar tirados a los jugadores:

- **Destino**: eliges una instancia secundaria; si está detenida se arranca sola y el panel se asegura de poner `accepts-transfers=true` en su `server.properties`. La dirección de destino se rellena con el dominio del túnel de playit activo de esa instancia (puerto 25565 para túneles Minecraft Java) o con la dirección LAN, y se puede editar a mano.
- **Barra de jefe**: el modal permite escribir el mensaje, elegir color y segundos de aviso. El backend usa `/bossbar` (`bossbar add bloque:aviso ...`, `color`, `style`, `max`, `value` decreciente durante la cuenta atrás, `players @a`, `visible`) y muestra la barra también en el mundo destino al llegar.
- **Transferencia y apagado**: ejecuta `transfer <host> <puerto> @a` por RCON (requiere Minecraft Java 1.20.5+ en servidor y cliente), guarda, pausa el reinicio automático y detiene el contenedor principal.
- **Mientras está activo**: aparece un aviso global con los botones **Barra de jefe** (manda anuncios al mundo destino) y **Devolver a todos**. El estado se guarda en `bloque-central/soft-shutdown.json` y sobrevive a reinicios del add-on.
- **Devolver al mundo original**: arranca el servidor principal (con `accepts-transfers=true` y su política de reinicio restaurada), espera a RCON, avisa con otra barra de jefe en la instancia destino y ejecuta `transfer` desde el destino hacia el dominio del túnel principal para devolver a todos los jugadores.
- **Anunciar → Barra de jefe**: el modal **Anunciar** tiene una tercera pestaña para enviar anuncios con barra de jefe en cualquier momento (al mundo destino si hay apagado suave activo; si no, al servidor principal).
- **Requisitos**: los jugadores que entran por playit.gg necesitan un túnel activo para el puerto de la instancia destino (y para el principal de vuelta) con dominio válido. La operación se bloquea mientras haya otro reinicio, cambio de mundo o actualización de perfil en curso.

## Inicio de sesión del panel

El panel añade su propio inicio de sesión con usuario y contraseña, **independiente de las cuentas de Home Assistant**, para que una cuenta invitado o alguien no deseado con acceso al panel desde HA no pueda ver ni controlar el servidor:

- **Opciones**: `panel_auth_enabled` (`true`), `panel_username` (`admin`) y `panel_password` (vacía por defecto) definen la **cuenta principal**. Las cuentas adicionales con rol se gestionan desde **Sistema → Usuarios y roles** (ver *Usuarios y roles del panel*).
- **Primera vez**: si `panel_password` está vacía, el backend genera una contraseña aleatoria `XXXX-XXXX-XXXX`, la muestra una sola vez en la pestaña **Registro** del add-on y guarda solo su hash PBKDF2 en `<data_dir>/bloque-central/auth.json`. Para usar tu propia contraseña, escríbela en `panel_password` y reinicia el add-on; si olvidas la generada, define una nueva en `panel_password`.
- **Qué protege**: sin una sesión válida, `GET /api/state`, `GET /api/server-icon` y todos los `POST` de control responden `401` y el panel solo muestra la pantalla de acceso. `GET /api/health` es público (solo indica si hay login y si la sesión está activa). Los archivos estáticos del panel no contienen datos del servidor.
- **Sesión**: cookie `bc_session` con `HttpOnly` y `SameSite=Strict` (más `Secure` si el ingress llega por HTTPS), duración de 12 horas; las sesiones viven en memoria y se pierden al reiniciar el add-on. El botón **Cerrar sesión** invalida la sesión en el servidor y borra la cookie.
- **Seguridad**: contraseña con PBKDF2-HMAC-SHA256 (210 000 iteraciones) y comparación en tiempo constante; nunca se envía al navegador ni se escribe en el estado o en los logs (salvo la contraseña inicial generada, que se muestra una vez en el registro para que el administrador pueda entrar). Tras 6 intentos fallidos desde la misma IP, el login se bloquea 5 minutos (`429`). Cada cuenta tiene su propio hash, su propio 2FA y sus propios permisos de rol, comprobados siempre en el backend.
- **Desactivar**: con `panel_auth_enabled: false` el panel vuelve a depender solo de la autenticación de HA, sin pantalla de login.
- **Alcance**: protege el panel de control; el servidor de Minecraft y los túneles de playit.gg siguen funcionando igual para los jugadores.

## Compatibilidad con Forge / NeoForge

El panel también funciona si cambias el motor de Paper a **Forge** o **NeoForge** (por ejemplo `TYPE=FORGE` o `TYPE=NEOFORGE` en `itzg/minecraft-server`):

- `list`, `op`, `deop`, `whitelist`, `save-all`, `stop`, `say`, `weather`, `time set` y `difficulty` son comandos vanilla y funcionan igual por RCON.
- **TPS**: `tps` es un comando de Paper/Spigot; en Forge/Vanilla no existe. El backend lo detecta, deja de consultarlo cada 4 s y el panel muestra `—` / *Sin datos* (lo reintenta cada 60 s por si algún mod lo añade). Nada más se rompe.
- **Hora del mundo**: soporta el formato moderno (`time query day` → `... at N tick(s)`) y el antiguo (`time query daytime` → `The time is N`).
- **Logs**: se limpian también los prefijos de Forge/Vanilla (`[12:34:56] [Server thread/INFO] [minecraft/...]: ...`) y se sigue filtrando el ruido de RCON.
- **Reinicio**: el backend espera hasta 300 s a que RCON responda tras arrancar, porque Forge con mods tarda más que Paper.
- **Versión**: si el comando `version` no está disponible, se usa el tipo y la versión del contenedor (por ejemplo `Forge 1.20.1`).
- **Memoria**: se lee `MEMORY` del contenedor; si le das más RAM a Forge, la tarjeta de recursos se actualiza sola.

Al cambiar de motor: haz copia de seguridad del mundo, mantén `ENABLE_RCON=true` (misma contraseña y puerto RCON), pon los mods en `/data/mods` (los plugins de Paper en `/data/plugins` no se cargan en Forge) y ajusta `MEMORY` según los mods. En tu HA no hay que cambiar nada en el add-on: sigue apuntando al mismo contenedor `mc-server`.

## Seguridad

- El add-on usa **ingress**: se abre dentro de Home Assistant con la autenticación de HA y **no publica ningún puerto** en la red local ni en internet.
- `docker_api: true` requiere desactivar el **Modo protección** del add-on. El add-on es local y de código abierto; revísalo antes de instalarlo.
- Para la gestión de varios mundos y del perfil, el add-on monta `/share` con lectura y escritura (`map: share`) y accede a la carpeta de datos de Minecraft (`data_dir`). No expone esa carpeta por red; solo la usa internamente para mover las carpetas de los mundos y escribir `server.properties` / `server-icon.png`.
- No se imprime ni se expone la contraseña de RCON: los comandos se ejecutan con `rcon-cli` dentro del contenedor de Minecraft.
- Las claves de playit.gg (`SECRET_KEY` del agente y `playit_api_key` opcional) nunca se devuelven al navegador ni se escriben en logs; solo se usan en el backend para consultar la API de playit.gg con operaciones de lectura.
- La allowlist de comandos se valida siempre en el servidor (backend), no en el navegador. Solo las sesiones con rol **Administrador** pueden ejecutar comandos arbitrarios por RCON; moderadores y lectores quedan sujetos a la allowlist o bloqueados, y cada comando ejecutado queda en la auditoría.
- El inicio de sesión del panel es independiente de HA: sin cookie de sesión válida no se puede leer el estado ni ejecutar acciones. Las contraseñas se guardan solo como hash PBKDF2 (`bloque-central/auth.json` para la cuenta principal y `bloque-central/users.json` para las cuentas locales), las cookies son `HttpOnly` + `SameSite=Strict` y las sesiones caducan a las 12 horas o al reiniciar el add-on. Los permisos de cada rol se validan en el backend en cada petición (un `403` si el rol no basta).
- La página pública `/status` es la única parte accesible sin sesión: usa `api/public/status`, que solo devuelve el resumen saneado de estado del servidor, mundo, nombres de jugadores conectados, instancias y anuncios públicos. No incluye logs, tokens, IPs internas, rutas, archivos, auditoría, backups ni usuarios, y se puede desactivar con `public_status_enabled: false`.
- Las imágenes de los anuncios públicos se validan por cabecera mágica (PNG/JPG/WebP/GIF, máximo 4 MB), se guardan con nombre generado en `bloque-central/public-media/` y se sirven con rutas saneadas sin permitir traversal. La dirección visible del servidor se valida en el backend y solo puede cambiarla quien tenga `server.control`.
- El add-on solo crea, detiene o elimina contenedores con prefijo `bc-secondary-` y etiquetas `bloque-central.managed=true` / `bloque-central.role=secondary`; nunca detiene ni modifica `homeassistant`, `mc-server` ni `playit-agent` (salvo el reinicio explícito de `playit-agent`). Las contraseñas RCON de las secundarias se generan aleatoriamente y no salen del contenedor.

## Solución de problemas

Revisa la pestaña **Registro / Log** del add-on **Bloque Central** en Home Assistant.

- **`No se pudo conectar con Docker…` o `Permission denied` en el socket**:
  - El **Modo protección** sigue activado. Desactívalo en la página del add-on y reinícialo.
- **El panel carga pero el servidor aparece detenido o sin conexión**:
  - Comprueba que el contenedor `mc-server` esté corriendo.
  - Verifica que `container_name` coincide con el nombre real del contenedor.
  - Espera unos segundos tras iniciar el servidor: RCON tarda en responder mientras Paper arranca.
- **El add-on no aparece en la tienda**:
  - Revisa que la URL del repositorio esté bien añadida en **Repositorios** y pulsa **Comprobar actualizaciones**.
  - Recarga la página de la tienda o reinicia Home Assistant si acabas de añadir el repositorio.
- **La instalación (build) falla**:
  - Hace falta conexión a internet en HA para descargar `python:3.12-alpine`. El registro de instalación indica el motivo exacto.
- **El reinicio falla**:
  - Mira el registro del add-on y la consola de `mc-server`. El add-on espera hasta 25 s a que se detenga, hasta 35 s a que arranque y hasta 300 s a que RCON responda (Forge con mods puede tardar bastante).

## Estructura del repositorio

```
repository.yaml                 # define este repo como repositorio de add-ons de HA
bloque-central/
├── config.yaml                 # metadatos del add-on (ingress, docker_api, opciones)
├── Dockerfile                  # python:3.12-alpine + backend + panel
└── app/
    ├── server.py               # backend: Docker API + RCON + HTTP/API + estáticos
    ├── features.py             # extras: backups, scheduler, plugins/mods, integraciones…
    ├── maintenance_gateway.py  # pasarela TCP de mantenimiento
    └── static/
        ├── index.html
        ├── styles.css
        ├── app.js              # interfaz (elige modo demo o real automáticamente)
        ├── http-api.js         # adaptador real (fetch a api/health, api/state, …)
        └── mock-api.js         # adaptador de demo con datos simulados
tests/
└── test_auth_roles.py          # pruebas de usuarios, roles, permisos y sesiones
```

## Desarrollo local

- Abre `bloque-central/app/static/index.html` en un navegador para ver la demo con datos simulados.
- El backend usa solo la librería estándar de Python 3.12: `DockerClient` habla por `/var/run/docker.sock` y el panel se sirve con `ThreadingHTTPServer`.
- Pruebas: `python3 -m unittest discover -s tests -v` (desde la raíz del repositorio). Cubren cuentas locales, roles, permisos de endpoints, sesiones, cambio de contraseña, 2FA, filtrado del estado, página pública (resumen saneado, anuncios, tipos, fijados, imágenes, webhook Discord/genérico, rutas sin login y desactivación) y dirección editable del servidor.
- Endpoints: `GET api/health`, `GET api/public/status`, `GET api/public/icon`, `GET api/public/announcement-image/<archivo>`, `POST api/auth/login`, `POST api/auth/logout`, `POST api/auth/password`, `POST api/auth/totp/setup|enable|disable`, `GET api/users`, `POST api/users/create|update|delete`, `GET api/state`, `GET api/server-icon`, `POST api/action`, `POST api/extras/public_announcement_add|delete|pin|webhook`, `POST api/server/address`, `POST api/restart`, `POST api/worlds/create`, `POST api/worlds/switch`, `POST api/worlds/delete`, `POST api/server/profile`, `POST api/playit/restart`, `POST api/instances/estimate`, `POST api/instances/create`, `POST api/instances/start`, `POST api/instances/stop`, `POST api/instances/update`, `POST api/instances/delete`, `POST api/instances/sync`, `POST api/instances/primary-memory`, `POST api/watchdog/dismiss`.

## Licencia

MIT. Consulta [LICENSE](LICENSE).
