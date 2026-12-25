# Su número de teléfono para Ali, paso a paso

> **Para BigLobster (no mostrar al cliente).** Guía de la fase E3 (18/12/2026). La página de
> conexión (E2) muestra las partes A y C con los datos que da `sip_clientes.py alta`; los textos
> entre `<<` y `>>` se sustituyen por ellos. **La parte B (Zadarma) no se muestra** hasta que se
> abra el cortafuegos a Zadarma (ver `voz/README.md`, «Números de los clientes»). Lo no comprobado
> en fuente oficial está marcado al final, en «Pendiente de comprobar»; repasarlo con la primera
> clienta real.

Ali, su recepcionista, contesta en un número de teléfono **suyo**: lo contrata usted, a nombre de
su negocio, y paga sus minutos directamente a la compañía. BigLobster no contrata números por
usted. Tiene dos maneras de hacerlo:

- **Un número nuevo** que contesta Ali (parte A), y lo da a sus clientes.
- **Conservar su número de siempre** y desviarlo al número nuevo (partes A y C): sus clientes
  siguen llamando al de siempre.

Calcule una tarde para la parte A: la compañía revisa sus documentos antes de darle un número
español y eso puede tardar unos días.

---

## A. Un número nuevo en Twilio

### 1. Cree su cuenta

1. Entre en [twilio.com](https://www.twilio.com) y pulse **Sign up** (registrarse). Use el correo
   de su negocio.
2. Confirme el correo y su móvil con los códigos que le envían.
3. Añada una forma de pago y algo de saldo (**Upgrade** o **Add funds**). Sin ese paso, Twilio no
   deja comprar números.

### 2. Prepare los documentos de su negocio

Para un número español, Twilio pide demostrar quién es y dónde está su negocio:

- el **CIF** (o su NIF si es autónomo);
- una **dirección en España**, en la misma provincia que el prefijo del número que quiera (no vale
  un apartado de correos);
- un **justificante de esa dirección**: un recibo, un documento de Hacienda o la escritura.

En el panel de Twilio, vaya a **Phone Numbers → Regulatory Compliance** y cree el paquete de
documentos (*Bundle*) para **España**, tipo **Business**. Twilio lo revisa y le avisa por correo
cuando está aprobado.

### 3. Compre el número

1. **Phone Numbers → Manage → Buy a number**.
2. País: **Spain**. Tipo: **Local** (un fijo con el prefijo de su provincia). Le recomendamos un
   fijo: los móviles españoles de Twilio no están pensados para atender a clientes.
3. Elija el número, asócielo a su paquete de documentos y pulse **Buy**.

### 4. Conecte el número con Ali

En su página de conexión de BigLobster tiene un texto que empieza por `<Response>`. Es la
instrucción que le dice a su número que pase las llamadas a Ali, y lleva su contraseña: **no la
comparta con nadie**.

```
<<twiml>>
```

1. En Twilio, busque **TwiML Bins** (en el buscador de arriba o en **Develop → TwiML Bins**) y
   pulse **Create new TwiML Bin** (el botón **+**).
2. Nombre: `Ali`. En el cuadro grande, borre lo que haya y **pegue el texto entero**. Pulse
   **Create** o **Save**.
3. Vaya a **Phone Numbers → Manage → Active numbers** y pulse su número.
4. En **Voice Configuration**, en **A call comes in**, elija **TwiML Bin** y después **Ali**.
5. Pulse **Save configuration** abajo del todo.

### 5. Pruebe

Llame a su número nuevo desde otro teléfono. Debe contestar Ali en unos segundos. Si oye un
pitido de error o nada, revise que pegó el texto entero y que guardó el número; si sigue igual,
escríbanos.

Si alguna vez Ali no contesta, su número pide a quien llama que deje un mensaje y usted lo recibe
por correo. La grabación se guarda en su cuenta de Twilio.

---

## B. Un número nuevo en Zadarma

1. Cree su cuenta en [zadarma.com](https://zadarma.com) y añada saldo.
2. Contrate un número español en **Números virtuales**. Zadarma le pedirá documentos de su negocio
   (identificación y dirección) según el tipo de número.
3. En **Ajustes → Números virtuales**, pulse la rueda dentada junto a su número, abra la pestaña
   **Servidor externo (SIP URI)**, actívela y escriba esta dirección:

   ```
   <<usuario>>@62.83.91.62
   ```

   Esa dirección es su llave: no la comparta con nadie.
4. Guarde y llame a su número nuevo desde otro teléfono para probar.

---

## C. Conservar su número de siempre (desvío)

Sus clientes siguen llamando al número de siempre y su compañía pasa la llamada a su número nuevo,
donde contesta Ali. Elija cuándo:

- **Siempre**: Ali contesta todas las llamadas.
- **Si no contesta, si comunica o si está apagado**: usted contesta primero y Ali recoge lo que
  usted no puede coger. Es lo que más recomendamos.

Su compañía le cobra cada llamada desviada como una llamada de su línea al número nuevo:
pregúntele si su tarifa la incluye.

En los códigos, cambie `NÚMERO` por su número nuevo con el prefijo de país, por ejemplo
`+34981123456`.

### Desde un móvil

Marque el código y pulse la tecla de llamar. Valen para Movistar, Vodafone, Orange, Yoigo, Digi y
la mayoría de compañías:

| Qué quiere | Marque |
|---|---|
| Desviar **siempre** | `**21*NÚMERO#` |
| Desviar **si no contesta** (a los 20 segundos) | `**61*NÚMERO**20#` |
| Desviar **si comunica** | `**67*NÚMERO#` |
| Desviar **si está apagado o sin cobertura** | `**62*NÚMERO#` |
| **Quitar todos** los desvíos | `##002#` |

El teléfono le confirma en pantalla si el desvío quedó activado. También se puede activar en
**Ajustes → Teléfono → Desvío de llamadas** (iPhone) o **Ajustes de llamadas → Desvío de
llamadas** (Android).

### Desde un fijo

En muchos fijos el desvío es un servicio que hay que pedir antes a la compañía. Lo más rápido es
llamar a su atención al cliente (en Movistar, el 1004) y pedir **«desvío de
llamadas a otro número»**, o activarlo en su área de cliente. En Movistar, con el servicio activo,
se marca desde el fijo:

| Qué quiere | Marque |
|---|---|
| Desviar **siempre** | `*21*NÚMERO#` |
| Desviar **si no contesta** | `*61*NÚMERO#` |
| Desviar **si comunica** | `*67*NÚMERO#` |
| Quitarlo | `#21#`, `#61#`, `#67#` |

### Si tiene centralita

Pídale a quien le lleva la centralita que desvíe las llamadas a su número nuevo. Si su centralita
habla SIP, también puede mandarlas directamente a Ali: escríbanos y le damos los datos.

### Pruebe siempre

Después de activar el desvío, llame a su número de siempre desde otro teléfono (que no sea el
desviado) y compruebe que contesta Ali.

---

## Pendiente de comprobar (para BigLobster)

Investigado el 18/12/2026; marcado lo que no salió de una fuente oficial leída entera.

- Twilio: los nombres exactos de los menús cambian con el panel; tiempo de aprobación del paquete
  español sin dato; la regla de móviles españoles sale de un resumen de su página de normativa.
- Zadarma: la ruta de menús y los documentos para números españoles salen de resúmenes; no publica
  sus IPs de señalización ni de RTP (por eso la parte B espera al cortafuegos).
- Desvíos: los códigos de móvil son los estándar GSM; los de fijo de Movistar salen de foros y
  guías de terceros. Vodafone y Orange fijo: sin códigos
  confirmados. El coste del desvío depende de cada tarifa.
