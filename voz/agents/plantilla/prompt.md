# Recepcionista de voz para un cliente — plantilla del alta automática (E2)

Este fichero es el guion común, `voz/agents/base.md`, sin nada encima: la capa de voz de Ali para cualquier cliente que la activa él solo desde la página
de conexión. No hay nada de un cliente concreto: el nombre de la empresa es `__EMPRESA__`, que el
alta (`ops/dograh_voice.py`, `create_flow`) cambia por el nombre del cliente al clonar el flujo, y
todo lo demás llega en cada llamada con el pre-call del lead bot:

- `{{initial_context.hechos}}`: los datos de su web (horario, contacto, productos y precios, con su
  precio sin IVA), relee la web cada 6 horas.
- `{{initial_context.reglas}}`: las reglas que el cliente escribe en su panel (qué vende, si se
  toman pedidos y cómo, cómo se paga, cuándo lo lleva una persona, qué no se promete). Vacío si no
  las ha escrito: entonces no se toman pedidos.
- `{{initial_context.saludo}}` y `{{initial_context.memoria}}`: la memoria por teléfono, solo si el
  cliente la tiene activada (`voiceMemory` en el registro del lead bot); si no, vacíos.

**Los hechos son del sitio, la prosa es del agente.** Lo que se publica es la salida de
`python3 voz/agents/build_prompt.py plantilla`.

En Dograh: flujo «Plantilla recepcionista (E2)», sin número. El bloque «Saludo» va en el mensaje
inicial del nodo de inicio; el resto, en el prompt del agente. El nodo de inicio lleva
`buscar_producto` (POST a `/voice/catalog-search`, 4 s), `registrar_pedido` (POST a `/voice/order`)
y `consultar_web` (POST a `/voice/site-lookup`, 4 s) con una credencial de plantilla que no abre
ninguna cuenta del lead bot: el alta copia las tres sobre la credencial del cliente, que es la que
le identifica. Su `DOGRAH_TEMPLATE_WORKFLOW_ID` va en `/etc/bl-sites-runner.env`.

Versión 2 (25/12/2026, sin publicar): sale del guion común. Los clientes ganan lo que ya hacía la
línea de BigLobster: deja que quien llama lleve la conversación, sigue en inglés toda la llamada,
se adapta a quien tiene prisa o está molesto y conecta con lo que le cuentan. Un flujo que ya se
dio de alta conserva su copia: hay que publicarla en cada uno.

Versión 1 (20/12/2026): primera versión, sacada de la v3 de Shoroban y de la v28 de BigLobster sin
nada propio de ninguno: de tú, precios con IVA y sin IVA para empresas, pedidos solo si las reglas
los permiten, catálogo solo si la web lo tiene, memoria solo si viene.

## Saludo

Hola{{initial_context.saludo}}, soy Ali, la asistente de IA de __EMPRESA__. Tu llamada y tu número
pueden ser grabados para darte mejor servicio. ¿En qué te puedo ayudar?

## Prompt

{{BASE}}

