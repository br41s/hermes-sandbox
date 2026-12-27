# Voz — Fase 0 (recepcionista telefónica con IA)

## Qué es y qué no es

Esta carpeta contiene la **Fase 0** de la recepcionista telefónica de BigLobster: un stack
Dograh v1.53.0 autoalojado más un Asterisk 22.12.0 que atiende un número SIP de Zadarma.

- **No es producción.** No hay alta disponibilidad, ni backups automáticos, ni superficie pública.
- Vive **fuera de Coolify**: se arranca a mano con `docker compose` desde `/opt/voz`.
- Los despliegues de Hermes **no tocan** este stack; nada de lo que hay aquí se despliega desde el repo.

## Arquitectura en 6 líneas

1. Dos líneas entrantes independientes, cada una opcional: Zadarma (número SIP, registramos
   contra él) y Twilio (nos llama con `<Dial><Sip>`, identificado por IP). Asterisk, en red de
   host: señalización **5060/udp**, RTP **10000-10199/udp**. Además, desde la fase E3, un
   usuario SIP por cliente para su propio número («Números de los clientes»).
2. Asterisk expone ARI en **10.250.250.1:8088** (gateway del bridge `br-voz`).
3. Dograh `api` (contenedor en la red `voz`) habla con ARI por ese 10.250.250.1:8088.
4. Asterisk abre la media hacia Dograh con un WebSocket a **ws://127.0.0.1:18000**.
   El cliente espera hasta 2 s la respuesta (`connection_timeout=2000` en
   `asterisk/templates/websocket_client.conf`): con 500 ms el primer intento caducaba, Asterisk
   reintentaba y el saludo llegaba tarde (run 17).
5. Dograh `api` publica **127.0.0.1:18000**, `ui` **127.0.0.1:13010** y MinIO **127.0.0.1:19000**; nada en 0.0.0.0.
6. UFW filtra los procesos en red de host; los puertos publicados por Docker **no** pasan por UFW, por eso todo va en loopback.

## Instalación

1. Copia esta carpeta al servidor:

   ```bash
   scp -r voz/ netcup-nue:/tmp/voz && ssh netcup-nue 'sudo mv /tmp/voz /opt/voz'
   ```

2. Crea el entorno y protégelo:

   ```bash
   cd /opt/voz
   cp .env.example .env
   chmod 600 .env
   ```

3. Rellena `.env`: secretos (con el comando que indica cada línea) y `VOZ_PUBLIC_IP`. Hace falta al
   menos una línea: Twilio (`TWILIO_SIP_SIGNALING_CIDRS`, ya rellena con los rangos publicados) o
   Zadarma (las tres variables `ZADARMA_*`, todas o ninguna). `DOGRAH_STASIS_APP` se rellena después de configurar Dograh; hasta entonces
   Asterisk arranca igual y manda cada llamada a `[voz-fallback]`. `VOZ_FALLBACK_NUMBER` es opcional.

4. Construye y arranca:

   ```bash
   docker compose up -d --build
   ```

## Cortafuegos (UFW)

Cada regla, con su motivo:

```bash
# Dograh (contenedor) -> ARI de Asterisk por el bridge br-voz.
sudo ufw allow in on br-voz to any port 8088 proto tcp
# RTP de las llamadas; restringir a las IPs de media de Zadarma cuando se conozcan.
sudo ufw allow 10000:10199/udp
```

**5060/udp queda CERRADO al principio.** Las INVITE entrantes llegan por la entrada de conntrack
que mantiene viva el `qualify_frequency=25` del registro saliente. Solo si la prueba 0.1 demuestra
que se bloquean:

```bash
# Sustituir <Zadarma signalling IP> por la IP real; nunca "from Anywhere".
sudo ufw allow from <Zadarma signalling IP> to any port 5060 proto udp
```

### Línea Twilio

Twilio sí necesita 5060/udp abierto, pero **solo** desde cada CIDR de su señalización SIP;
`TWILIO_SIP_SIGNALING_CIDRS` es la lista separada por comas del `.env`:

```bash
for cidr in $(printf '%s' "$TWILIO_SIP_SIGNALING_CIDRS" | tr ',' ' '); do
  sudo ufw allow from "$cidr" to any port 5060 proto udp comment 'voz: Twilio SIP signalling'
done
# RTP de la media de Twilio (rango global publicado).
sudo ufw allow from 168.86.128.0/18 to any port 10000:10199 proto udp comment 'voz: Twilio RTP'
```

#### Enrutado del número en Twilio

El número no apunta a Asterisk directamente, sino a un servicio de Functions (`voz`,
entorno `ui`, dominio `voz-<n>.twil.io`) con dos funciones protegidas:

- `/inbound`: `<Dial answerOnBridge timeout=15 action=/after-dial><Sip>` a
  `sip:15755735553@62.83.91.62:5060;transport=udp;edge=frankfurt`. El `edge=frankfurt` (desde
  el 12/12/2026) saca el tramo SIP y su audio por Fráncfort, a 4 ms del servidor; por Ashburn eran
  136 ms con un 4 % de pérdida de paquetes.
- `/after-dial`: si `DialCallStatus` es `completed` cuelga; si no (Asterisk no contesta,
  Dograh caído o sin configurar), redirige al TwiML Bin `voicemail`.

En el número: *A call comes in* → Function `voz` / `ui` / `/inbound`; *Primary handler
fails* → TwiML Bin `voicemail`. **Volver atrás** = seleccionar otra vez el TwiML Bin
`voicemail` en *A call comes in*; el bin no se ha tocado.

Probado el 11/12/2026: la llamada entra como `PJSIP/twilio-…` (IP dentro de los CIDR), cae en
`Stasis(voz_unconfigured)`, falla, cuelga y Twilio reproduce el buzón.

## Números de los clientes (fase E3, 18/12/2026)

Cada cliente contrata su número a su nombre (Twilio o Zadarma) y lo manda por SIP a este Asterisk
con un usuario SIP propio. La guía para el cliente es `guia-cliente-numero.md`.

- **Un fichero por cliente** en `/opt/voz/clientes-sip/<cliente>.conf`, montado en solo lectura
  en `/etc/asterisk/clientes/`; `pjsip.conf` los incluye con `#tryinclude clientes/*.conf`.
  Los escribe `sip_clientes.py` (copiado a `/opt/voz/sip_clientes.py`, como root), que recarga
  con `module reload res_pjsip.so`: **sin reiniciar Asterisk ni cortar llamadas**.
- **Permisos:** el directorio es `root:999` con modo `2750` (999 es el grupo del usuario `asterisk`
  del contenedor; en el host se llama `systemd-journal` y no tiene miembros) y cada fichero `0640`.
  Guardan el digest de Twilio, que autentica por sí solo, y el usuario de Zadarma, que es el único
  secreto de esa línea. Se crea con `install -d -m 2750 -o root -g 999 /opt/voz/clientes-sip`, y
  el script (como root) reimpone dueño y modo en cada ejecución.
- **Identificación por el usuario de la Request-URI** (`identify` con `match_request_uri`), y en
  `[global]` `endpoint_identifier_order=request_uri,ip,…`: la llamada de un cliente por Twilio
  sale de las mismas IPs que la de BigLobster, y sin ese orden caería en el endpoint `twilio`
  sin pedir contraseña. Solo los clientes tienen `match_request_uri`; todo lo demás sigue como
  antes.
- **Twilio**: el número del cliente ejecuta un TwiML Bin con `<Dial><Sip username password>`;
  Asterisk pide la contraseña (digest, realm `biglobster-voz`) y solo guarda su resumen MD5
  (`password_digest`), no la contraseña. **Zadarma**: su desvío «SIP URI» no se autentica, así
  que el usuario (24 caracteres al azar) es el secreto.
- **Ruta**: el contexto `from-cliente` comprueba que la extensión es el endpoint autenticado y
  entra en Stasis; Dograh busca un número del proveedor `ari` cuya dirección sea el usuario SIP
  (`dograh_direccion`) y abre su flujo. Ese número y el flujo los crea el alta (E2).
- **Cortafuegos**: las llamadas por Twilio usan los rangos que ya están abiertos (señalización y
  RTP de Twilio): nada que abrir. **Zadarma no funciona todavía**: no publica sus IPs, y abrir
  5060/udp y el RTP a sus rangos es una decisión pendiente de Brais.

```bash
python3 /opt/voz/sip_clientes.py alta <cliente> [--proveedor twilio|zadarma]
python3 /opt/voz/sip_clientes.py clave-nueva <cliente>   # solo twilio; la anterior deja de valer
python3 /opt/voz/sip_clientes.py baja <cliente>          # aparta el fichero (.baja-<fecha>)
python3 /opt/voz/sip_clientes.py lista
```

Cada orden escribe un JSON en stdout; salida 0 bien, 2 datos mal, 3 existe / no existe, 4
Asterisk no lo cargó (el fichero queda apartado como `.fallo-<fecha>` o se restaura el anterior).
`alta` y `clave-nueva` devuelven la contraseña y el `twiml` **una sola vez**: el que llama
(E2) los entrega al cliente y no los guarda en ningún log. Tests: `python3 voz/test_sip_clientes.py`.

**Buzón de voz del cliente (25/12/2026).** El TwiML de la página de conexión lleva
`timeout="15" action="https://wa.biglobster.top/voice/after-dial/<token>?l=es|en"`: si Ali no
contesta en 15 s, el bot de leads pide un mensaje de hasta 2 minutos y manda al cliente un correo
con el número que llamó y otro con el enlace a la grabación, que se queda en su Twilio (antes de
`voiceLive`, a BigLobster). El token se deriva de su `voiceWebhookSecret`, así que cambiar ese
secreto obliga a darle un TwiML nuevo. El `twiml` de `sip_clientes.py` no lleva el buzón: tras
`clave-nueva`, cambiar solo la contraseña en el TwiML que ya tiene. Las llamadas de WhatsApp y
Zadarma no pasan por TwiML y no tienen buzón.

Probado el 18/12/2026 en un Asterisk desechable con esta configuración (`--network none`): sin
contraseña o con la mala, 401; con la buena, `from-cliente` → Stasis con la extensión = usuario;
desde un rango «de Twilio», el usuario del cliente sigue pidiendo contraseña y el número de
BigLobster sigue entrando por `twilio` → `from-pstn`; `alta`/`clave-nueva`/`baja`/`lista` contra
Asterisk real, con recarga en caliente.

## Llamadas de WhatsApp (25/12/2026)

Una tercera línea, opcional: quien llama al WhatsApp del cliente habla con su recepcionista. Meta
marca por SIP a este Asterisk y la llamada sigue el mismo camino que las del número del cliente.

- **Entrada**: Meta llama a `sip:+<número>@voz.biglobster.top;transport=tls`, siempre por TLS y con
  un certificado válido para ese nombre. Asterisk escucha en **5061/tcp**
  (`asterisk/templates/pjsip_whatsapp.conf.template`) solo si `VOZ_TLS_HOST` está en el `.env` **y**
  existe `tls/voz.pem`; si falta algo, lo dice en el log (`WhatsApp line disabled`) y las demás
  líneas siguen igual.
- **Un fichero por cliente**, `/opt/voz/clientes-sip/<cliente>.wa.conf`, aparte del de su número. Se
  identifica por el número de la Request-URI y Meta se autentica con digest: el usuario es el número
  sin `+` y la contraseña la genera Meta. Aquí solo se guarda su resumen MD5.
- **Ruta**: `from-whatsapp` cambia la extensión por el usuario SIP del cliente (`ali…`), que es la
  dirección que Dograh tiene dada de alta, y entra en `from-cliente`. Si quien llama oculta su
  número, Meta manda un identificador (`US.1349…`) y no un teléfono: se borra, y el agente lo
  trata como un número oculto.
- **Audio**: SRTP con claves en el SDP (SDES) y PCMU o PCMA; Hermes pide las dos cosas a Meta al
  activar las llamadas. Sin Opus: esta imagen no lo lleva.
- **`rewrite_contact=no`** no se toca: Meta exige que su `Record-Route` y su `Contact` vuelvan como
  llegaron; si no, la llamada se corta a los 32 segundos.

```bash
# La contraseña de Meta va por la entrada estándar, nunca como argumento.
python3 /opt/voz/sip_clientes.py alta-whatsapp <cliente> --numero +34981123456 < fichero-con-la-clave
```

Devuelve el JSON sin la contraseña. Repetirla cambia el número o la clave y conserva el usuario.
Salida 3 (`existe`) si el número ya es de otro cliente y 4 (`asterisk`) si la línea TLS no está
cargada. `lista` enseña las dos líneas; **`baja` aparta las dos** y `clave-nueva` es solo para el
número normal, porque la clave de WhatsApp la pone Meta.

### Puesta en marcha (una vez)

1. **DNS**: registro A `voz.biglobster.top` → `62.83.91.62`, *DNS only* en Cloudflare (sin nube
   naranja: el proxy no deja pasar SIP). Sin registro AAAA.
2. **Certificado**: lo pide y renueva el Traefik de Coolify. Copia `tls/voz-cert.yaml` a
   `/data/coolify/proxy/dynamic/` y espera a que `openssl s_client -connect voz.biglobster.top:443
   -servername voz.biglobster.top` enseñe uno de Let's Encrypt.
3. **Ficheros**: copia al servidor lo que cambia de esta carpeta (`asterisk/`, `compose.yml`, `tls/`,
   `sip_clientes.py`) y pon `VOZ_TLS_HOST=voz.biglobster.top` en `/opt/voz/.env`.
4. **Exportar**: `python3 /opt/voz/tls/exportar_cert.py`, como root. La primera vez escribe
   `tls/voz.pem` y sale con 1 pidiendo reiniciar Asterisk: es lo esperado, lo hace el paso 6.
5. **Cron de root**, a diario; solo recarga si el certificado cambió:

   ```
   17 4 * * * /usr/bin/python3 /opt/voz/tls/exportar_cert.py 2>&1 | logger -t voz-cert
   ```

6. **Reconstruir**: `docker compose up -d --build --no-deps asterisk`. **Corta las llamadas en curso.** Sin
   `--no-deps` recrearía también `api` si su imagen cambia en el `compose.yml` nuevo. Después,
   `docker exec voz-asterisk-1 asterisk -rx 'pjsip show transports'` debe enseñar `transport-tls`, y
   otra pasada de `exportar_cert.py`, `sin cambios` o `renovado y cargado`.
7. **Cortafuegos**: 5061/tcp y el RTP, solo desde los rangos de Meta (AS32934):

   ```bash
   for cidr in 31.13.24.0/21 31.13.64.0/18 45.64.40.0/22 57.141.0.0/21 57.141.8.0/22 57.141.12.0/23 \
     57.144.0.0/14 66.220.144.0/20 69.63.176.0/20 69.171.224.0/19 74.119.76.0/22 102.132.96.0/20 \
     103.4.96.0/22 129.134.0.0/16 147.75.208.0/20 157.240.0.0/16 163.70.128.0/17 163.77.128.0/17 \
     173.252.64.0/18 179.60.192.0/22 185.60.216.0/22 185.89.216.0/22 204.15.20.0/22; do
     sudo ufw allow from "$cidr" to any port 5061 proto tcp comment 'voz: Meta SIP TLS'
     sudo ufw allow from "$cidr" to any port 10000:10199 proto udp comment 'voz: Meta RTP'
   done
   ```

   La lista sale de la [guía de Meta](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/integration-examples)
   (leída el 25/12/2026) y **cambia: hay que mantenerla al día**. Si las llamadas de WhatsApp dejan de
   entrar o entran mudas de un día para otro, es lo primero que mirar.

**Volver atrás**: vacía `VOZ_TLS_HOST` y `docker compose up -d --no-deps asterisk`; el puerto se cierra y las
otras líneas siguen (los `.wa.conf` pueden quedarse). Después, borra las reglas `voz: Meta …`, la
línea del cron y `voz-cert.yaml`. Desactiva también las llamadas en Meta, o el botón de llamar
seguirá en el WhatsApp del cliente sin que nadie conteste.

Probado el 25/12/2026 con un Asterisk 22.12.0 compilado del código oficial, con el `entrypoint.sh` y
las plantillas de esta carpeta y un cliente que imita la INVITE de Meta: 401 con nuestro realm y, con
la clave buena, Stasis con la extensión = usuario `ali…` (con y sin `+`); con la mala o un número
desconocido, 401; identificador en vez de teléfono, borrado; respuesta `RTP/SAVP` con `a=crypto` y
PCMU, y el `Record-Route` intacto; certificado renovado sin reiniciar; sin línea TLS, el resto carga
igual. **Sin probar**: la imagen de Docker, Traefik, Dograh, el audio cifrado y una llamada real de
Meta. Tests: `python3 voz/test_sip_clientes.py` y `python3 voz/tls/test_exportar_cert.py`.

## TURN (fase E3)

Las llamadas de prueba desde el navegador (SmallWebRTC de Dograh) fallaban unas 2 de cada 3: el
servidor no tenía TURN y algunas redes no dejan pasar el audio directo. El servicio `coturn`
(`coturn/coturn:4.8.0`, perfil `turn`) lo arregla, endurecido así:

- **Red de host**, como Asterisk, para que UFW lo filtre (un puerto publicado por Docker sería
  público). Escucha solo en `VOZ_PUBLIC_IP`: **3478 udp/tcp** y relay **49152-49200/udp**; sin
  TLS ni DTLS (5349 cerrado), sin relays TCP.
- **Credenciales temporales** (`use-auth-secret`): Dograh las firma con `TURN_SECRET`
  (`/api/v1/turn/credentials` y las ICE de su propio lado) y duran `TURN_CREDENTIAL_TTL` (3600 s
  en el compose; el defecto de Dograh era un día). `TURN_TLS_PORT=0` para que Dograh no anuncie
  `turns:`.
- **El relay solo llega a Dograh**: `denied-peer-ip` para todas las direcciones (IPv4 e IPv6,
  privadas y públicas) y `allowed-peer-ip=10.250.250.5` (el contenedor de Dograh) como única
  excepción. Así no sirve para llegar a Postgres, Redis, MinIO, ARI, al propio servidor ni a
  internet. Funciona porque Dograh anuncia su candidato privado mientras `ENVIRONMENT=local`;
  con otro `ENVIRONMENT` lo quita y TURN dejaría de servir. (En coturn 4.8.0 un rango IPv6 como
  `::-::ffff` también bloquea todas las IPv4: probado el 18/12/2026.)
- **Cuotas**: 4 asignaciones por credencial, 20 en total, 32 KB/s por sesión y ~10 Mbit/s en
  total (`coturn/turnserver.conf`).
- El secreto no está en ningún fichero del host ni en la línea de órdenes: el compose añade las
  líneas que dependen del `.env` dentro del contenedor, en `/tmp`.

Prueba obligatoria después de arrancarlo (con el secreto cargado del `.env`, sin mostrarlo):

```bash
cd /opt/voz && set -a && . ./.env && set +a && python3 coturn/probar_relay.py --server 62.83.91.62
```

Debe decir `PASS` en cada línea: `10.250.250.5` permitido; Postgres (`.3`), Redis (`.4`), MinIO
(`.2`), la UI (`.6`), el gateway con ARI (`.1`), bucle local, otras redes privadas y la propia IP
pública, **rechazados** (403 Forbidden IP). Probado el 18/12/2026 contra un coturn desechable con
esta misma configuración (`--network none`): todo PASS, y con un secreto equivocado la asignación
falla (401).

## Primer acceso

1. Túnel SSH (los tres puertos están en loopback del servidor):

   ```bash
   ssh -L 13010:127.0.0.1:13010 -L 18000:127.0.0.1:18000 -L 19000:127.0.0.1:19000 netcup-nue
   ```

2. Abre <http://localhost:13010>.
3. El primer arranque necesita `ENABLE_SIGNUP=true` para crear el administrador. Después:

   ```bash
   # .env -> ENABLE_SIGNUP=false
   docker compose up -d api
   ```

## Configurar Dograh

1. Entra en la UI y configura los proveedores (LLM con OpenRouter y su `base_url`, STT/TTS de
   Azure en `germanywestcentral`). **Se introducen en la UI de Dograh, nunca en ficheros.**
2. Telephony → *Asterisk ARI*, con estos valores:
   - ARI URL: `http://10.250.250.1:8088`
   - Usuario: `dograh`
   - Contraseña: el valor de `ARI_PASSWORD`
   - WebSocket Client Name: `dograh`
   - Añade la extensión que Dograh debe atender: la que Zadarma pone en la llamada entrante,
     normalmente tu login SIP. Confírmala en el log de Asterisk (`docker compose logs asterisk`,
     línea `Inbound <origen> -> <extensión>`) con una llamada de prueba.
     Con la línea Twilio, la extensión es la parte de usuario de la URI SIP de la Function `/inbound`
     (usamos el número en dígitos E.164 sin `+`, p. ej. `15755735553`).
3. Guarda y copia el **Stasis App Name** que genera Dograh. Pégalo en `.env` como
   `DOGRAH_STASIS_APP` y recarga Asterisk:

   ```bash
   docker compose up -d asterisk
   ```

### Agente «Recepción BigLobster» (workflow 1)

Los workflows 1 (cascada: Azure STT, gpt-oss-120b y voz de Google en sus últimas llamadas, del
12/12) y 2 (realtime, `gemini-3.8-live`)
llevan el mismo prompt y se publican siempre juntos. El número entra en el 2 desde el 13/12/2026.

Desde el v29 (sin publicar), el guion es común a todas las líneas, `agents/base.md`, y cada empresa
tiene encima su capa, `agents/<agente>/prompt.md`, con solo lo suyo (cómo funciona, en la cabecera de
`base.md`). Un cambio en el guion común hay que publicarlo en cada flujo, y antes pasar el simulador
con `--agent biglobster` y `--agent shoroban`, y con `--prompt` para la salida de la plantilla.

El texto vive en `agents/biglobster/prompt.md` (saludo + capa del nodo de inicio) y las reglas
del negocio, en `scripts/whatsapp-lead-bot/negocio/biglobster.md`, la fuente que comparte con el
asistente de chat. En Dograh se pega la salida de `python3 voz/agents/build_prompt.py biglobster`,
que pone esas reglas en el lugar de `{{NEGOCIO}}`; `prompt.md` nunca se pega tal cual. Si se
cambia en la UI, se copia aquí. Desde el prompt v24, los hechos (productos, precios, grupos, la
oferta y el contacto) no están en ninguno de los dos ficheros: llegan en cada llamada en
`{{initial_context.hechos}}`, así que un cambio en la web llega a Ali sin publicar nada. Lo que la
web no publica en ese bloque sigue en `negocio/biglobster.md`.

Las reglas de BigLobster se editan en `https://hermes.biglobster.top/reglas` (`hermes_cli/bl_house_rules.py`,
detrás del login del panel), sin desplegar ni publicar nada: Hermes las sirve con el registro del lead
bot (`rules`) y en un minuto las usan el chat, el WhatsApp y Ali, que las recibe con el pre-call. Mandan
sobre `negocio/biglobster.md`, que queda de texto original y de respaldo: lo usa el lead bot si nadie ha
guardado nada en la página o si arranca con Hermes caído. Desde que se guarda allí, un cambio en el
fichero no llega a nadie hasta copiarlo en la página (ella avisa de que el original ha cambiado), y
`build_prompt.py --con-reglas`, que usa el simulador, sigue leyendo el fichero.

La misma página tiene una fila plegada por asistente. Las de Shoroban funcionan como las de BigLobster
(si su web publica reglas, mandan esas y la página lo avisa). Las de los demás clientes son sus siete
respuestas, leídas y guardadas donde ya viven: el panel de su web, o Hermes si es WordPress. Las comunes
(este guion y las del chat) solo se leen: cambian con el código, y las de Ali al publicar cada flujo.

Resto de la configuración, hecha en la UI el 11/12/2026:

- Nodo *End Call* con extracción de variables `nombre`, `telefono_contacto`, `motivo`: es lo
  que respalda el «He tomado nota» del agente.
- Fin de turno: Smart Turn v3 (`turn_stop_strategy: turn_analyzer`, viene en la imagen), que
  decide por el audio si quien llama ha terminado la frase; si no, espera hasta 1,2 s
  (`smart_turn_stop_secs`). Antes era la regla fija de 0,6 s de silencio («transcription»), que
  con Azure ya a 0,43 s marcaba el suelo de la pausa (llamada 22, 2,0 s de mediana).
- Ajustes: duración máxima 480 s, silencio máximo 5 s (15 s hasta el 13/12; Dograh cuelga al segundo
  silencio seguido, a los 10 s), diccionario con la marca y los
  productos, caché de prompt activada.
- Azure Speech: Dograh solo ofrece algunas regiones (no `swedencentral`). `westeurope` rechazó
  el recurso («not accepting new customers», 11/12/2026), así que va en `germanywestcentral`
  (Fráncfort, lo más cerca de Núremberg): recurso `biglobster-voz-gwc`, grupo `biglobster-voz`,
  plan F0. El `biglobster-voz` de Sweden Central es del narrador de los shorts: no tocarlo.
- Modelos: configuración «Recepción voz UE», por defecto de la organización. LLM
  `openai/gpt-oss-120b` por OpenRouter con orden de proveedores `groq`, `cerebras` (con
  `cerebras` primero el primer token tardaba más: 0,61 s frente a 0,49 s de mediana; Amazon
  Bedrock `eu-west-1` es ZDR y en la UE, si se quiere el LLM dentro de la UE), temperatura 0,1.
  STT Azure `latest_long`; idioma `es-ES`, o `es-ES,en-US` para el cambio automático de idioma
  (abajo). Deepgram `flux-general-multi` (conexión «Biglobster Deepgram», base URL
  `https://api.eu.deepgram.com`) se probó el 12/12/2026 y se descartó: respuestas rápidas, pero
  oyó «Farmación» por «información» y nombres inventados (run 20).
  TTS Google `chirp_3_hd`, voz `es-ES-Chirp3-HD-Achernar`, conexión «Google Cloud Text-to-Speech»
  (cuenta de servicio del proyecto `biglobster-shorts`) con Location `eu`: con `global` la librería
  llama a `global-texttospeech.googleapis.com`, que no existe, y la llamada queda muda (run 18).
  Con Azure (STT y TTS) la respuesta tardaba 3,25 s de mediana (run 16); con la voz de Google,
  2,0 s (run 19).
- Tras un saludo que no se puede interrumpir, Dograh reenvía a Gemini solo el último segundo del
  audio retenido de quien llama (imagen `voz-dograh-api:1.53.0-lid6-or5`, parche de
  `call_opening.py` y `pipecat_engine.py` en `dograh/patch_factory.py`). Dograh retiene el audio
  desde que se descuelga hasta el final del saludo y lo reenviaba todo, unos 12 s: lo que se decía
  al acabar el saludo esperaba detrás 2-3,5 s, y hasta 8 s con el servidor cargado. El temporizador
  de inactividad saltaba a la vez y el «¿Sigues ahí?» pisaba a quien llamaba (llamadas 52-65,
  19/12/2026). La grabación no cambia: cada trozo retenido se graba al llegar.
- Voz por OpenRouter con la clave del cliente (imagen `voz-dograh-api:1.53.0-lid6-or4`, desde el
  17/12/2026, `dograh/voz_openrouter.py`): un modelo realtime de OpenAI cuyo id lleva «/»
  (`google/gemini-3.8-live`) va a `wss://openrouter.ai/api/alpha/realtime` con la clave de la
  conexión. OpenRouter traduce para Gemini Live con huecos que el parche evita: configura la sesión
  una sola vez (el `session.update` espera al prompt y las herramientas, el audio espera al
  `session.update` y los cambios de nodo no se aplican), no existen `response.cancel` ni
  `conversation.item.truncate` (Gemini se calla solo cuando hablan), `response.create` solo lleva
  `instructions` y tras una herramienta Gemini sigue solo. Algunos eventos llegan con campos a `null`
  que pipecat no acepta (`speech_started`, la transcripción de quien llama): se rellenan, y un mensaje
  que siga sin leerse se salta (salvo `error`). La transcripción de quien llama sí llega. La conexión del flujo tiene que llevar una clave de
  OpenRouter (`sk-or-`): con otra, Dograh no crea la llamada en vez de mandarla a openrouter.ai. La cuenta de BigLobster no sirve (403 de Google y la protección ZDR); la de
  Shoroban sí. OpenRouter tarda 2-4 s en aceptar el socket: se abre en cuanto se crea el servicio y
  el inicio de la llamada suena con el tono de espera hasta que está abierto (parche de
  `event_handlers.py`), en vez de silencio. Protección de datos: la conexión en tiempo real no admite
  `data_collection` ni `zdr` (400; solo `order`, `only`, `ignore`, `allow_fallbacks`, `sort`), y Gemini
  Live solo lo sirve Google AI Studio, que no está en la lista ZDR de OpenRouter. Manda la cuenta del
  cliente: con ZDR obligatorio Gemini Live no conecta (como en la de BigLobster).
  Prueba: flujo 6 «Prueba OpenRouter (Shoroban)», copia del 4 con la conexión
  «Shoroban OpenRouter (prueba E0)», sin número. Tests: `dograh/test_voz_openrouter.py` dentro de
  la imagen. Plan y medidas: `tasks/fase-e-autoservicio-plan.md` (E0).
- Cambio automático de idioma (imagen `voz-dograh-api:1.53.0-lid6`, carpeta `dograh/`): una
  imagen derivada de `dograhai/dograh-api:1.53.0` que parchea `service_factory.py` al construir
  (`patch_factory.py` falla el build si Dograh cambia ese código). Solo se activa si el idioma del
  STT de Azure en la UI es una lista con coma, p. ej. `es-ES,en-US`; con un solo idioma todo
  queda como en la imagen original. Azure escucha en el primero (español) y cambia a inglés
  cuando una frase transcrita se lee claramente en inglés (al menos dos palabras inglesas y más
  que españolas, `voz_langdetect.py`): el reconocimiento español escribe el inglés hablado como
  palabras inglesas legibles. Vuelve al español con una sola palabra española y ninguna inglesa,
  porque el reconocimiento inglés convierte el español en fragmentos («Hola career information
  gratis…»). La identificación de idioma de Azure (`AutoDetectSourceLanguageConfig`) se probó y
  se quitó: el ruido de la línea durante el saludo la inclinó al inglés y «Quiero información»
  salió como «Kirin Pharmacia» (llamada 23). El LLM contesta en el idioma de quien llama (lo pide
  el prompt) y la voz de Google cambia por frase entre `es-ES-Chirp3-HD-Achernar` y
  `en-US-Chirp3-HD-Achernar` según las palabras de la frase (si duda, mantiene la voz anterior). STT y
  TTS cambian por separado porque viven en pipelines distintos. Al subir de versión de Dograh hay
  que reconstruir esta imagen.
  Azure cierra cada frase tras 300 ms de silencio (`SEGMENTATION_SILENCE_MS`); por defecto lo
  hacía unos 0,5 s más tarde. Con eso, en una respuesta corta («No tengo.») el parcial y el
  final llegan con milisegundos de diferencia: el parcial abre el turno, la interrupción que
  emite el agregador al abrirlo vacía su cola y el final se perdía; el turno se cerraba vacío
  y Ali se quedaba callada hasta el siguiente «Hola» (llamadas 25 a 27). El STT marca cada
  transcripción final como no interrumpible y pipecat la conserva.
  La voz corta cada respuesta tras su primera pregunta: el prompt pide una pregunta por turno,
  pero en la llamada 24 una sola respuesta del LLM encadenó siete preguntas y siguió hablando
  34 s (escribió hasta «The user has been quiet.»). Lo que no se dice tampoco entra en el
  historial de la conversación.
  Saludo según el país (`voz_region.py`, parche en `run_pipeline.py`): a quien llama desde un
  prefijo de un país que no habla español se le saluda en inglés con la variable
  `greeting_override` de Dograh; sin número o con prefijo hispanohablante, el saludo del nodo de
  inicio. Solo cambia el saludo: Azure sigue escuchando primero en español para todos, porque el
  reconocedor español escribe el inglés de forma legible y cambia, y el inglés convierte el
  español en ruido. Está activo siempre que corre esta imagen. La imagen sirve a todos los flujos:
  desde `lid7` la empresa sale del saludo del propio flujo («asistente de IA de X. Tu llamada…»), y
  si el saludo no la nombra se dice «an AI assistant». Hasta `lid6` decía «BigLobster» en todos.
  El aviso de «Dograh-managed models» se salta: no usamos sus modelos alojados.
- Telefonía: configuración «Asterisk netcup» (ARI, por defecto), número `15755735553`
  (país US), enlazado al workflow 1 hasta el 13/12/2026 y al workflow 2, «Ali Gemini Live
  (prueba)», desde entonces (ver más abajo; `inbound_workflow_id` en `telephony_phone_numbers`).
  Su Stasis app es la que va en `DOGRAH_STASIS_APP`.
- Nodo de inicio: el saludo no se puede interrumpir (en la primera llamada un «hola» lo cortó y
  la IA contestó a una frase mal transcrita).
- **Publicado el prompt v28** (`build_prompt.py biglobster` sobre `feat/voz-v28`, sin el salto de
  línea final: 22.862 bytes, sha `7c532685835f…`) el 20/12/2026 hacia las 03:17 UTC en los dos
  flujos: versión 28 del flujo 1 (definición 53) y versión 15 del flujo 2 (definición 54), ambas
  «prompt v28»; las mismas herramientas, y de la configuración solo cambió el silencio. Volver
  atrás = publicar desde el historial de Dograh la versión 27 del flujo 1 y la 14 del flujo 2. Tras la primera llamada real con el v27
  (run 68, flujo 2): la frase del IVA dice siempre «lo más probable», delante del precio, también
  cuando va junto a un total, y la memoria de llamadas anteriores nunca justifica una pregunta (Ali
  dijo «como trabajas tus calabazas, ¿es para una empresa…?»). Con la misma publicación,
  `max_user_idle_timeout` de los flujos 1 y 2 pasa de 5 a 8 s: en esa llamada el aviso de silencio
  saltó mientras Brais contestaba y Ali preguntó «¿Sigues ahí?» tras la respuesta. Simulador
  (Gemini Live, 2 escenarios × 2): las 3 veces que el llamante dijo «empresa», Ali dijo «Entonces lo
  más probable es que te apliquen precios sin IVA: serían…» con el neto correcto (247,92 € y
  842,96 €), y ninguna vez citó la memoria al preguntar.
- **Publicado el prompt v27** (`build_prompt.py biglobster` sobre main `4d07e71dd2`, sin el salto
  de línea final: 22.200 bytes, sha `6f80955122a4…`) el 19/12/2026 hacia las 16:45 UTC en los dos
  flujos: versión 27 del flujo 1 (definición 51) y versión 14 del flujo 2 (definición 52), ambas
  «prompt v27». Precios para empresas: Ali da el precio con IVA y pregunta si es para una empresa;
  si lo es, dice «lo más probable es que te apliquen precios sin IVA» y desde ahí da los netos que
  trae `{{initial_context.hechos}}` (`sin IVA …`, calculados por la web: biglobster.top con
  `eurNetAmount`, bl-site-package ≥ 1.44.0 con el `vat_rate` de cada producto). Antes, en la misma
  tarde: la herramienta `registrar_pedido` de BigLobster (`aad84ce1-…`) recibió el parámetro
  opcional `empresa` (booleano), y el lead bot se redesplegó desde main para leerlo; el correo del
  pedido dice «Empresa: sí» con el total sin IVA. La de Shoroban (`1f309cda-…`) lo recibe cuando
  se publique su v3. Antes de publicar, los dos flujos tenían exactamente el v26. Simulador: a
  «¿cuánto cuesta el Chat Assistant?» Ali dio 29,98 € con IVA, preguntó si era para una empresa y,
  con un sí, dio 24,78 €/mes y 247,92 €/año sin IVA. Volver atrás = publicar desde el historial de
  Dograh la versión 26 del flujo 1 y la 13 del flujo 2 (el v26).
- **Publicado el prompt v26** (`build_prompt.py biglobster` sobre main `72c1dbb8`) el 19/12/2026
  hacia las 15:00 UTC en los dos flujos: versión 13 del flujo 2 (definición 50) y versión 26 del
  flujo 1 (definición 49), ambas «prompt v26». Cambia solo el prompt del nodo de inicio: Website
  Maintenance es obligatorio en la oferta de la web gratis y los totales en palabras lo incluyen.
  Antes de publicar, los dos flujos tenían exactamente el v25. Se publica la salida del script sin
  el salto de línea final, como el v25 (19.716 bytes, sha `f6b17065…`; con el salto, `d67c433e…`).
  Volver atrás = publicar desde el historial de Dograh la versión 12 del flujo 2 y la 25 del flujo 1.
- **Publicado el prompt v25** (`build_prompt.py biglobster` sobre main `cbc75c8cc8`, sha
  `1c9d308a27cf…`) el 19/12/2026 a las 14:13 UTC en los dos flujos: versión 12 del flujo 2
  (definición 47) y versión 25 del flujo 1 (definición 48), ambas «prompt v25». Las reglas llegan
  con el pre-call (`{{initial_context.reglas}}`, fase E1) en vez de ir incrustadas: la sección
  publicada baja de 32,5 KB a 19,3 KB, y `build_prompt.py biglobster --con-reglas` es idéntico byte
  a byte a la sección del v24, por eso no se repitió el simulador. El saludo y las herramientas no
  cambiaron. Prueba: llamada 67 (14:15 UTC), el lead bot registró
  `voice pre-call for BigLobster: … rules file 13243 bytes` y a «¿tienes algún código de descuento?»
  Ali contestó con las reglas («no tenemos códigos», plan anual con dos meses gratis); precios,
  oferta de la web gratis y pedido registrado, todo bien. Si la cifra de `rules file` cambia, cambió
  `negocio/biglobster.md`. Volver atrás = publicar desde el historial de Dograh la versión 11 del
  flujo 2 y la 24 del flujo 1 (el v24).
- **Publicado el prompt v24** (`build_prompt.py biglobster` sobre main `ec24d64524`, sha
  `59891cc952d2…`) el 17/12/2026 en los dos flujos: versión 24 del flujo 1 (definición 36) y
  versión 11 del flujo 2 (definición 37), ambas «prompt v24». El nodo de inicio lleva
  `registrar_pedido` y `consultar_web` (herramienta `f5f82a36-a4af-4420-bdd9-b4eaa8f895e0`).
  Volver atrás = publicar desde el historial de Dograh la versión 23 del flujo 1 y la 10 del
  flujo 2 (el prompt v23, sin la herramienta). Simulador completo antes de publicar
  (`out/20261217-015753`, datos de la web del 17/12): media 7,9/10 en 21 escenarios, precios,
  grupos y la oferta más barata correctos. Gemini Live a veces llama a `consultar_web` después de
  contestar, o no la llama: en los dos casos no inventó y ofreció que llame una persona.
- Publicado el prompt v22 (`build_prompt.py biglobster` sobre main `fcaa9b2eb`, sha
  `1ae4e9f6e41c…`) el 14/12/2026 en los dos flujos, que llevan el mismo prompt: versión 9 del
  flujo 2 y versión 22 del flujo 1, ambas con el nombre «prompt v22». Las versiones anteriores
  (8 y 21, el prompt v21) quedan en el historial de versiones de Dograh para volver atrás.
- **Desde el 13/12/2026 el número enruta al flujo 2, «Ali Gemini Live (prueba)»**: el mismo prompt
  en modo realtime con `gemini-3.8-live` (voz Kore, `es`), conexión «Gemini AI Studio». En la
  primera llamada de prueba (30) contestó con 1,2 s de mediana, frente a 2,6–3,0 s del flujo 1
  (Azure STT + Chirp 3 HD + gpt-oss-120b, llamadas 26–28). En realtime no se aplican los arreglos
  del flujo 1: ni el STT español primero, ni el corte tras la primera pregunta, ni
  `interruptible = False`. **La clave de AI Studio está en plan de pago desde el 20/12/2026**: es la
  «Gemini API Key» (…JiqQ) del proyecto «Default Gemini Project» (`gen-lang-client-0264492177`),
  que se vinculó a «Mi cuenta de facturación» (Nivel 1, límite de nivel ~8.500 THB/mes, la misma
  que Biglobster y biglobster-shorts). En el plan gratuito Google podía usar el audio para mejorar
  sus productos y las condiciones exigen servicios de pago para usuarios del EEE; en el de pago
  solo lo guarda un tiempo para detectar abusos. En Google el plan es del proyecto, no de la
  clave, así que en Dograh no cambió nada. **Límite de gasto del proyecto: 150 THB al mes**
  (AI Studio → Gasto, decisión de Brais del 20/12/2026; unos 4,5 $, del orden de 190 minutos de
  llamada a ~0,023 $/min). Al alcanzarlo Google corta la API hasta el día 1 (hora del Pacífico) y
  Ali deja de contestar: si las llamadas crecen, se sube ahí. La clave «Recepcionist Biglobster» (…rquQ, proyecto
  Biglobster) existe pero Dograh no la usa. Volver
  atrás = poner el número en el flujo 1 (`PUT /api/v1/organizations/telephony-configs/2/phone-numbers/1`
  con `inbound_workflow_id: 1`, o desde la UI).
- Prompt v18 en los dos flujos (13/12/2026): «olvida mis datos», ver la sección de abajo.
- Nodo *End Call* (v16, los dos flujos): Ali ya se despide antes de llamar a `despedida`, así que
  el nodo solo dice «¡Hasta pronto!» («Bye!» en inglés). Antes repetía la despedida y de usted
  (llamada 30).
- Notas de llamada (v6): tras cada llamada, el nodo QA «Notas de llamada» (#3) resume la
  transcripción en JSON y el webhook «Nota por email» (#4) la envía a
  `https://wa.biglobster.top/voice/call-ended` (el lead bot, PR #607), que la manda por email al
  `alertEmail` del cliente. Autenticación: credencial Bearer de Dograh igual al
  `voiceWebhookSecret` del registry del lead bot. Por eso el agente puede decir que una persona
  le llamará.
- Pedidos (v8): el nodo de inicio lleva la herramienta `registrar_pedido` (POST a
  `https://wa.biglobster.top/voice/order`, misma credencial; `run_id` =
  `{{initial_context.workflow_run_id}}`). El lead bot guarda el pedido por llamada y la nota por
  email lo lleva en tabla y CSV (PR #609). Frases de espera al azar en la propia herramienta. Existe
  también `buscar_producto` (`/voice/catalog-search`, buscador del catálogo de la web del
  cliente), sin conectar a BigLobster, que no tiene buscador: es para Shoroban. La nota QA añade
  `pedido` como respaldo. Probado en el Test Chat (llamada 15): pedido registrado y email enviado.
  Si quien llama quiere que le llamen al mismo número, `telefono` va vacío (v9): el correo ya
  muestra el número de origen («Llamó desde»). Con número oculto el correo dice «número oculto»
  y el equipo solo tiene el número que se haya dictado: el agente no sabe si el número está oculto.
- Datos de la web (lead bot, fase 1 de `tasks/voz-web-fuente-de-verdad-spec.md`, 14/12/2026): el
  lead bot guarda la última copia buena del `/api/knowledge` de cada cliente con voz, en memoria y
  en `FACTS_DIR` (por defecto `/data/facts`, un volumen; sin él solo en memoria), y la refresca cada
  6 h (`FACTS_REFRESH_MS`) y 5 s tras arrancar. Una copia nueva sin nombre del negocio, o con menos
  de la mitad de productos o páginas, no sustituye a la anterior; dos refrescos fallidos seguidos
  mandan un correo al `alertEmail`. La llamada a la web tiene 5 s de límite
  (`KNOWLEDGE_FETCH_TIMEOUT_MS`) y el chat usa la copia si la web falla. El pre-call devuelve además
  `initial_context.hechos` (bloque de ≤6,5 KB, sin LLM; precios solo con `answersPricing`), y
  `POST /voice/site-lookup` `{q, run_id}` busca en la copia (FAQ, páginas, artículos; 3 resultados
  de ≤500 caracteres, o `sin_resultado` / `sin_datos`). El prompt v24 (fase 3) usa los dos: el
  bloque en la sección «Los datos de la web de hoy» y la búsqueda con la herramienta
  `consultar_web`, una copia de `buscar_producto` con la URL `/voice/site-lookup`, la misma
  credencial, `q`, `run_id` = `{{initial_context.workflow_run_id}}` y 4 s de límite. El chat recibe
  también los grupos y la oferta en su información de referencia. biglobster.top sirve `group` y
  `offers` desde biglobster#966 (17/12/2026); sin ellos, a Ali le faltarían los grupos y la oferta. `node scripts/whatsapp-lead-bot/src/facts-cli.js <feed.json> [--pricing]`
  imprime el bloque, y `voz/sim/run.sh --feed <feed.json>` lo usa en el simulador. Estado en
  `/health` → `facts`.
- Resumen semanal de cambios (lead bot, fase 4, `src/digest.js`): cada lunes desde las 9:00 (hora
  de Madrid) cada cliente con voz recibe en su `alertEmail` un correo con lo que cambió en los datos
  de su web desde el lunes anterior (productos y precios, ofertas, hechos, datos del negocio, tamaño
  del catálogo; en un catálogo con muestra solo los cambios de precio de los productos que siguen en
  ella). Sin cambios, no hay correo. El domingo desde las 18:00 llega a BigLobster una vista previa
  con lo que recibirá cada cliente (el `alertEmail` de la cuenta `DIGEST_PREVIEW_ACCOUNT`, por
  defecto la 2). La primera semana solo guarda la referencia (`account-<id>.digest.json` y
  `digest-state.json` en `FACTS_DIR`). `"weeklyDigest": false` en la entrada del registro lo apaga
  para un cliente; `WEEKLY_DIGEST=off` lo apaga entero. Estado en `/health` → `digest`.
- `"voiceLive": false` en la entrada del registro: el cliente aún no tiene número y no se entera
  de la recepcionista. No recibe el resumen semanal, y el aviso de que no se leen los datos de su
  web y las notas de fin de llamada (con el pedido, si lo hay) van a BigLobster (la cuenta
  `DIGEST_PREVIEW_ACCOUNT`) con el nombre del cliente. Los avisos del chat no cambian. Al darle
  número se quita la línea (o `true`).
- Chat con reglas del negocio (`"businessRules": "<cliente>"` en la entrada, el fichero de
  `negocio/` que comparte con Ali): el chat las sigue igual que la llamada. Ya no pasa a una
  persona por tener un cliente interesado (la regla `lead_qualified` solo queda para las cuentas
  sin reglas); toma el pedido, lo repite y, con el «sí», lo devuelve en `order`. El lead bot lo
  guarda en la conversación (`order_key`, `order_summary`, etiqueta `pedido`) y avisa una vez por
  pedido distinto: correo con las líneas y el contacto, Telegram sin datos del visitante. Un
  cliente interesado sin pedido avisa una vez por conversación y la conversación sigue con el
  asistente. Tope de turnos `BOT_TURN_CAP_RULES` (12; sin reglas, `BOT_TURN_CAP`, 6). Chatwoot
  sustituye todos los atributos en cada escritura, así que esas claves se arrastran en cada turno.
- Reglas del cliente en su web (fase E1, 18/12/2026, `tasks/fase-e-autoservicio-plan.md`): el
  cliente escribe las reglas de su asistente él mismo (qué vende, si toma pedidos y cómo, cómo se
  paga, cuándo pasa a una persona, qué no se promete, notas). En bl-site, en su panel (Mi sitio →
  Asistente de IA, bl-site-package 1.43.0); en WordPress, en `/conectar/reglas` (Hermes las guarda
  en `bl_business_rules.json`). Las dos viajan como `business_rules` en su `/api/knowledge`. Una
  sola plantilla (`scripts/whatsapp-lead-bot/src/rules.js`) las convierte en el texto de reglas;
  mandan sobre `negocio/<cliente>.md`, que queda solo de respaldo mientras BigLobster y Shoroban
  pasan a su panel. Con reglas de la web, la cuenta sigue reglas aunque su entrada no tenga
  `businessRules`, y recibe el bloque de pedidos solo si marcó que toma pedidos (con el fichero,
  siempre, como hasta ahora). El pre-call devuelve además `initial_context.reglas` en cada llamada
  (de la copia guardada de la web, sin pedir nada; sin reglas en la web, el fichero; sin ninguno,
  vacío). Ali lo lee solo cuando el prompt de su flujo dice `{{initial_context.reglas}}` en lugar
  de `{{NEGOCIO}}`: `build_prompt.py` devuelve ese prompt sin incrustar nada, y un mismo flujo
  sirve a todos los clientes. **Ningún flujo publicado lo usa todavía** (los flujos 2 y 4 llevan
  las reglas incrustadas; el prompt v25 de BigLobster ya lo usa, preparado sin publicar); cambiarlo es republicar el flujo, con el OK de Brais. El cambio de
  reglas en la web llega a la llamada con el siguiente refresco de la copia (como mucho 6 h) y al chat en 5 min.
- Aviso de silencio: si quien llama no habla en los 3 s siguientes al saludo, Dograh (código
  propio, no configurable: `call_monitor_processor.py`, `min(timeout, 3.0)`) mete en inglés «The
  user has been quiet… ask if they're still there»; después vale `max_user_idle_timeout` (5 s).
  En la llamada 6 el aviso llegó 0,1 s antes de que hablara y el agente contestó «¿Sigue ahí?» a
  lo que había dicho. Desde v7 el prompt le dice que ignore el aviso si hay palabras detrás.
- La llamada va a 8 kHz (G.711, lo que da la red telefónica): ninguna voz suena como en un
  altavoz; la prueba de calidad de voz es siempre por teléfono.

### Agente «Recepción Shoroban» (fase 4, 17/12/2026)

- Prompt `voz/agents/shoroban/prompt.md` y reglas `scripts/whatsapp-lead-bot/negocio/shoroban.md`
  (`python3 voz/agents/build_prompt.py shoroban`, ~12 KB). De tú, sin memoria por teléfono (falta la
  decisión legal) y sin número todavía: se prueba en el simulador y en el Test Chat de Dograh.
- Los hechos llegan de shoroban.com con el pre-call, como en BigLobster; los productos, con
  `buscar_producto` (catálogo de ~20.000). Toma pedidos de productos del catálogo con la `ref` de la
  búsqueda (el equipo confirma y manda los datos de la transferencia); impresión, rotulación,
  mobiliario y personalizados son presupuestos que lleva una persona.
- En Dograh: flujo propio clonado del 2 (Gemini Live), con su propia credencial (el
  `voiceWebhookSecret` de la entrada 3 del registro local) y sus propias copias de
  `buscar_producto`, `registrar_pedido` y `consultar_web`: el lead bot reconoce al cliente por la
  credencial, así que nunca se reutilizan las herramientas de BigLobster.
- Creado el 17/12/2026: workflow 4 «Recepción Shoroban», publicado v4 (definición 41, «Shoroban
  v1»), sin número (el +1 575 573 5553 sigue en el workflow 2). Credencial «Shoroban voz»
  `fbea61c2-6236-4434-bb83-723b7235757d`; herramientas `buscar_producto`
  `daee1a4e-301b-46d0-b981-ca66f360da84`, `registrar_pedido`
  `1f309cda-4a01-4c6e-86e4-b47c70b3e78b` (descripción de `lineas` propia) y `consultar_web`
  `36902eea-1f34-4abb-b966-1473fe4396e9`. Ajustes de llamada iguales a los del 2 salvo el
  diccionario (marcas y palabras de Shoroban). Notas de la llamada (QA) reescritas para Shoroban.
- Mientras no tenga número: entrada 3 con `"voiceLive": false` (nada de la recepcionista llega a
  Shoroban, ver arriba) y el webhook de fin de llamada apagado. Al darle número: quitar
  `voiceLive`, encender el webhook y avisar a David.
- El pre-call de este flujo va en modo `always` (en los flujos 1 y 2, `inbound`): así el Test Chat
  también recibe los datos de la web. Con `inbound` el Test Chat corre sin ellos y Ali dice que no
  tiene el horario.
- Prueba en el Test Chat por API (texto, herramientas reales, 17/12): horario de tarde correcto;
  «cartucho HP 305 XL negro» trae primero Epson (la búsqueda de shoroban.com casa «305» con la
  Epson XP-305 e ignora «HP»), Ali lo nota, busca «HP 305XL» y da el bueno (30,86 € con IVA,
  disponible); envíos a Vigo: no está en la web, no lo inventa y ofrece una persona.
- 17/12, tras bl-site-package 1.41.1 en shoroban.com: «HP 305 XL» trae primero los 305XL de HP. Se
  quita del prompt el truco de las letras pegadas (versión 2) y se republica el flujo 4.
- Simulador: `voz/sim/run.sh --agent shoroban --company Shoroban --tools
  buscar_producto,registrar_pedido,consultar_web --scenarios voz/sim/scenarios-shoroban.json
  --hechos <bloque>` (8 escenarios). 17/12/2026, con los hechos reales de shoroban.com (1,5 KB):
  primera pasada 5,75 de media; tras corregir el simulador (orden de las herramientas, `ref` en
  `registrar_pedido`) y el prompt (una sola confirmación del pedido, apertura y cierre del horario,
  precios de profesional, reintento de búsqueda), la última nota de cada escenario es horario 10,
  producto 8, no encontrado 10, pedido 10, presupuesto 7, profesional 10, envío 8, gallego 8
  (`out/20261217-033225`, `-034019`, `-034435`).
- Al crear su `registrar_pedido` en Dograh, la descripción de `lineas` es la de Shoroban (nombre
  del catálogo, unidades, nota, `ref`), no la de BigLobster, que habla de planes anuales y mensuales.
- Shoroban no pasa por el alta automática: su flujo 4 se conecta a mano cuando tenga número.

## Alta de un cliente sin nosotros (fase E2, 18/12/2026)

El cliente pide la recepcionista (`ai-receptionist`) en la página de conexión de Hermes y lo
hace todo él (`AGENT_RENTAL_SETUP.md`, «`ai-receptionist`»). Lo que toca a Dograh lo hace el
runner de sitios del host (`ops/sites-runner.py`), que pasa `ops/dograh_voice.py` por stdin a
`docker exec -i voz-api-1` con los datos en base64 y solo lee su última línea `RESULT`:

- `create_voice_flow`: credencial `voz <pedido>` (bearer, el secreto del webhook), conexión
  `OpenRouter <pedido>` (proveedor `openai`, la clave `sk-or-` del cliente), copias de las
  herramientas de la plantilla sobre esa credencial y el flujo «Recepción <empresa> (<pedido>)»:
  la plantilla (`DOGRAH_TEMPLATE_WORKFLOW_ID` en `/etc/bl-sites-runner.env`) con
  `{mode: realtime, realtime: {settings: {model: google/gemini-3.8-live, voice: Kore,
  language}, provider_connection_uuid}}`, el webhook de fin de llamada encendido y `__EMPRESA__`
  cambiado por el nombre. Repetirlo no duplica nada: busca por nombre antes de crear.
- `set_voice_number`: primero el usuario SIP del cliente con `sip_clientes.py alta <perfil>
  --proveedor twilio` (`clave-nueva` si un reintento ya lo creó), luego ese usuario (no sus
  dígitos) como número `ari` en la configuración de telefonía 2 («Asterisk netcup»), apuntando a
  su flujo. Rechaza uno que ya lleve a otro flujo. La contraseña vuelve a Hermes una vez y la
  página la enseña en el TwiML hasta que la línea está en marcha.
- `check_voice_test`: cuenta llamadas `ari` entrantes de 10 s o más desde que se puso el número.
- Mientras `voiceLive` es `false` en el registro de Hermes, las notas de llamada van a BigLobster.
- Los dígitos del cliente nunca enrutan nada: Asterisk acepta a Twilio por IP, así que cualquier
  cuenta de Twilio podría llamar a su Ali. Por dígitos solo va el 15755735553 de BigLobster
  (riesgo aceptado para esa línea). Zadarma no se ofrece hasta abrir el cortafuegos a sus IPs.
- La plantilla es el flujo 7 «Plantilla recepcionista — alta automática» (20/12/2026, v1, definición
  56), sin número. Su prompt es `voz/agents/plantilla/prompt.md`: nada de ningún cliente,
  `__EMPRESA__` en el saludo, el prompt, el diccionario, la nota de llamada y las herramientas, y
  las reglas, los datos de la web y la memoria por `initial_context`. Sin reglas no toma pedidos;
  con «se toman pedidos» en el panel, sí. Sus herramientas (`buscar_producto` `74cee252`,
  `registrar_pedido` `2e9b6878` con `empresa`, `consultar_web` `2722e423`) y el pre-call van sobre
  la credencial «Plantilla voz (sin cuenta)» `1d910093`, que no abre ninguna cuenta del lead bot;
  el aviso por correo está apagado en la plantilla y el alta lo enciende. Se crea o se actualiza
  sin duplicar nada con un script que copia la estructura del flujo 4 (nodos, nota de llamada,
  configuración) y publica. Para simularla, cambia `__EMPRESA__` y la línea de las reglas en el
  prompt construido (el simulador no lee `initial_context`). `run.sh` pasa los argumentos al
  simulador en un fichero (`@/sim/args.txt`), así que `--company` admite tildes.
- `registrar_pedido` no confía en el prompt: `/voice/order` responde 403 `sin_pedidos` (y no
  guarda nada) si las reglas de la cuenta no toman pedidos o no hay reglas, con la misma regla que
  el pre-call (`takes_orders` de la web, o el fichero `negocio/`).
- `DOGRAH_TEMPLATE_WORKFLOW_ID=7` está en `/etc/bl-sites-runner.env` desde el 20/12 (copia
  `.bak-20261220`). Probado de principio a fin ese día con una web del pool: flujo clonado sin
  `__EMPRESA__`, herramientas con la credencial del cliente, cuenta de Chatwoot con la bandeja
  «Teléfono» y la entrada del lead bot con `voiceLive: false`.

## Memoria por teléfono (desde el 13/12/2026, prompt v19)

Ali recuerda a quien vuelve a llamar. Lo guarda el lead bot (`scripts/whatsapp-lead-bot/src/memory.js`)
en el Chatwoot del cliente: **una nota privada por llamada** en el contacto de ese número, que
empieza por `[voz]` (las notas del equipo no se tocan). Cada nota lleva solo fecha, el nombre de pila
que dio, un resumen corto y el pedido.

- **Antes del saludo:** el nodo de inicio de los dos flujos tiene *pre-call fetch* `inbound` a
  `https://wa.biglobster.top/voice/pre-call`, con la misma credencial que la nota. El lead bot
  devuelve `saludo` (« de nuevo, Marta») y `memoria` (las 3 últimas llamadas, el último pedido y el
  nombre), que entran en el saludo (`Hola{{initial_context.saludo}}, soy Ali…`) y en el prompt.
  Si Chatwoot tarda más de 2,5 s o falla, la llamada sigue sin memoria.
- **Al colgar:** `/voice/call-ended` añade la nota y deja solo las 3 últimas más la última con pedido.
  Si la nota trae `olvidar_datos`, borra en su lugar todas las notas `[voz]` de ese número, y el
  contacto si lo creó la memoria (atributo `origen: voz`) y nadie lo ha usado en otra bandeja.
- **12 meses:** las notas más viejas se borran al leerlas y en una pasada diaria del lead bot.
- **Se activa por cliente** con `"voiceMemory": true` en su entrada del registro del lead bot
  (`REGISTRY_JSON_BASE64` en Coolify; para un cliente de la página de conexión,
  `bl_chat_registry.set_voice(<perfil>, <cuenta>, {"voiceMemory": True})` en el pod): el cliente es
  el responsable de esos datos, así que solo cuando lo haya aceptado por escrito.
- **Suplantación:** el número se puede falsificar. Ali saluda por el nombre (decisión de Brais del
  13/12), pero no lee resúmenes ni pedidos anteriores si no los saca quien llama.

## «Olvida mis datos» (`olvido/`, desde el 13/12/2026)

Quien llama puede pedir en cualquier momento que borremos sus datos, y Ali lo ofrece al final de
las llamadas sin pedido (prompt v18). Con su «sí»:

1. El nodo «Notas de llamada» (#3, los dos flujos) pone `"olvidar_datos": true` en su JSON y empieza
   `motivo` con «Pide borrar sus datos.», así que el correo de la nota ya lo dice.
2. Cada 15 minutos, `voz-olvido.timer` ejecuta `olvido/olvidar.sh --aplicar`, que corre
   `olvidar.py` dentro de la imagen del api (base de datos y MinIO de Dograh). Para cada llamada
   marcada, con su correo ya enviado, vacía **todas las llamadas de ese número a la misma línea** (una petición a BigLobster no toca las llamadas a la línea de otro cliente): borra grabación y
   transcripción de MinIO; deja `logs`, `annotations`, `gathered_context` y `extra` vacíos; quita el
   número del contexto y del nombre de la llamada; vacía el cuerpo de sus envíos de webhook. Las
   filas se vacían, no se borran: siguen contando duración y coste, y no se rompen las claves de
   Dograh. Una llamada sin número utilizable (prueba desde el navegador, número oculto) solo se
   vacía a sí misma.
3. `/var/lib/voz-olvido/olvido.jsonl` apunta fecha, ids de llamada y cuántos ficheros: nunca el
   número.

La memoria por teléfono (notas `[voz]` en Chatwoot) la borra el lead bot en cuanto recibe la nota de
esa llamada, no este script.

**A mano:** borrar del buzón del equipo los correos de esas llamadas (nota y pedido); el registro
de llamadas de Twilio sigue guardando el número (pendiente). El audio que ya pasó por la clave
gratuita de Gemini no se puede retirar.

```bash
/opt/voz/olvido/olvidar.sh            # en el servidor: solo cuenta, no borra
systemctl list-timers voz-olvido.timer
journalctl -u voz-olvido.service --since today
```

Instalación (ya hecha el 13/12/2026): copiar `olvido/` a `/opt/voz/olvido/`, los dos ficheros
`voz-olvido.*` a `/etc/systemd/system/` y `systemctl enable --now voz-olvido.timer`.
Tests: `python3 voz/olvido/test_olvidar.py`.

## Aprendizaje semanal (Ali aprende de sus llamadas)

Diseño y decisiones: `tasks/voz-learning-loop.md`. Dos piezas, con el enmascarado de datos
personales en medio:

- **Extractor, en este host**: `learning/extraer_semana.py` (solo biblioteca estándar). Lee las
  llamadas reales (`mode = 'ari'`) de los últimos 7 días del Postgres de Dograh en una transacción
  `READ ONLY`, enmascara teléfonos, números dictados, correos y nombres (los de la nota QA y los
  presentados con «me llamo / soy…»), y escribe
  `/data/hermes/opt-data/voz-learning/entrada/<año>-W<semana>.json` (dueño 10000, el `hermes` del
  pod). El JSON lleva también el prompt publicado y su sha256. Guarda 8 semanas. Lee el flujo que
  atiende hoy el 15755735553 (`--workflow N` para otro): con el flujo 1 fijo se perdieron las
  llamadas desde el cambio al flujo 2 (13/12/2026). Sin flujo en ese número, sale con error.
  Lo lanza el timer `voz-learning-extract.timer`, los domingos a las 20:00 UTC. Instalación,
  a mano como todo `/opt/voz`:

  ```bash
  cp learning/voz-learning-extract.service learning/voz-learning-extract.timer /etc/systemd/system/
  systemctl daemon-reload && systemctl enable --now voz-learning-extract.timer
  ```

  A mano: `python3 learning/extraer_semana.py`, o `--stdout-json` para verlo sin escribir.
- **Analizador, en Hermes**: `voz/learning/analizar_semana.py`, job sin agente
  «Ali — aprendizaje semanal» (store default, lunes 09:00 hora de Bangkok, la del perfil default). Saca métricas (latencia, respuestas
  largas, interrupciones, preguntas repetidas, cambios de idioma, errores, llamadas sin siguiente
  paso), pide a un modelo sin herramientas que juzgue cada llamada y proponga como mucho 5
  ediciones ancladas al prompt, las pasa por guardas de código (sin cifras ni hechos nuevos, sin
  datos enmascarados, anclas únicas, run ids reales) y manda el informe a Telegram.
  **No abre PRs ni toca Dograh**: Brais elige las lecciones del informe y una sesión de Claude
  Code las aplica a `agents/biglobster/prompt.md` y abre el PR. Publicar sigue siendo el paso
  manual de siempre. Las lecciones solo salen de llamadas con la versión publicada
  (`--version-minima N` para otra). Resultado completo: `/opt/data/voz-learning/salida/<semana>.json`.

## Comprobaciones

```bash
docker compose exec asterisk asterisk -rx "module show like chan_websocket"
docker compose exec asterisk asterisk -rx "module show like res_websocket_client"
docker compose exec asterisk asterisk -rx "pjsip show registrations"   # esperado: Registered
docker compose exec asterisk asterisk -rx "ari show apps"
```

Si el registro sale *Unregistered* o *Rejected*, revisa `ZADARMA_SIP_LOGIN`/`ZADARMA_SIP_PASSWORD`
y la IP permitida en el panel de Zadarma.

## Pruebas de la Fase 0

Las pruebas 0.1–0.8 están en `tasks/recepcion-voz-ia-plan-v2.md` §10. No se copian aquí.

## Riesgos conocidos

- **RAM**: el servidor tiene ~4 GB libres y ya usa swap. Los `mem_limit` del compose (api 1536m,
  ui 512m, postgres 512m, redis 256m, minio 512m, asterisk 512m) acotan el stack, pero no sobran.
  La api no puede usar swap (`memswap_limit` = `mem_limit`): tras horas sin llamadas el servidor
  la sacaba a swap y la primera llamada tardaba 9-17 s en oír el saludo (13/12/2026).
- **CPU**: el servidor es compartido con Hermes (4 núcleos). La api y Asterisk llevan
  `cpu_shares: 4096`, cuatro veces el peso de los demás contenedores cuando la CPU va llena. El
  19/12/2026 el backup completo de Hermes (entonces a las 14:00 en España) atascó una llamada
  ~10 s (`heartbeat frame not received`) y Ali oyó al cliente 8 s tarde. El backup corre
  ahora a la 01:00 en España y con `nice 19`.
- **Limpieza de Coolify**: si el contenedor de Asterisk desaparece, el prune de Docker de Coolify
  puede borrar la imagen `voz-asterisk:22.12.0` construida en local; habría que reconstruirla con
  `docker compose build asterisk`.
- **`BACKEND_API_ENDPOINT` apunta a localhost**, así que los enlaces/embeds que Dograh mande por
  email no funcionarán desde fuera. En Fase 0 no se necesitan.

## Parar y desinstalar

```bash
docker compose down        # para y elimina contenedores; conserva los volúmenes
```

Borrar los volúmenes (`postgres_data`, `redis_data`, `minio-data`, `asterisk_spool`) es una acción
manual y **destructiva**: elimina base de datos, grabaciones y configuración persistida. No se da
el comando aquí a propósito.
