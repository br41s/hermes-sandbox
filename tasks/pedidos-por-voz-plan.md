# Pedidos por teléfono — plan (12/12/2026)

Objetivo: la recepcionista de voz (Dograh) toma pedidos con el catálogo de la web de cada cliente,
buscando en directo sin silencios, y el equipo recibe **un solo email** por llamada con la nota y el
pedido en tabla + CSV. Para BigLobster y para clientes (Shoroban el primero).

## Lo que ya hay (comprobado)

- **Búsqueda en la web del cliente**: bl-site-package tiene `GET /api/knowledge/search?q=&limit=`
  (Bearer `KNOWLEDGE_API_TOKEN`, sin acentos, sin palabras vacías, ranking por nombre y stock,
  máx. 20). Shoroban (~14.500 productos) responde en **140–360 ms**. Devuelve `sku`, `name`,
  `price_eur` (IVA incl.), `in_stock`, `url` y una descripción larga en HTML.
  - Problema: busca por subcadena: «sustrato coco» devolvió un xilófono «coco*drilo*».
- **BigLobster** no tiene búsqueda (404): su catálogo son ~10 servicios que ya están en el prompt.
- **Dograh** tiene herramientas HTTP con **mensajes de espera**: frases de inicio (una al azar
  entre varias) y frases «delayed» (a los N ms si tarda). Es justo lo de «De acuerdo, un segundo,
  lo busco…». Mientras suena la frase, la herramienta ya está buscando.
- Las herramientas reciben `{{initial_context.workflow_run_id}}`: el pedido se puede guardar con el
  id de la llamada y juntarse con la nota en el mismo email.
- La nota post-llamada (QA) solo ve el *nombre* de la herramienta, no lo que encontró: las
  referencias del pedido tienen que guardarse durante la llamada, no deducirse después.

## Diseño

```
llamada ──► Dograh (prompt + 2 herramientas) ──► lead bot /voice/catalog-search ──► web del cliente
                                         └────► lead bot /voice/order (guarda el pedido por run)
fin de llamada ──► QA nota ──► webhook ──► lead bot /voice/call-ended ──► 1 email: nota + tabla + CSV
```

Todo pasa por el lead bot con el **mismo secreto Bearer** que ya usa el webhook: identifica al
cliente, y el lead bot ya tiene la URL y el token de su web en el registry.

### A. Lead bot (código, delegado con spec; PR + deploy)
1. `POST /voice/catalog-search` `{q}` → llama a la búsqueda de la web (pide 5, en el orden de la web)
   y devuelve ≤5 productos
   compactos: `ref`, `nombre`, `disponible`, `precio_eur` (solo si el cliente tiene
   `answersPricing`). Sin descripciones: menos tokens, respuesta más rápida. Recuerda lo que
   devolvió en esa llamada (ref → producto) para que el pedido use datos de la web, no del modelo.
   (Hasta 2026-12-12 el bot reordenaba por palabras enteras para arreglar «coco» → «cocodrilo»;
   lo hace ya la web: bl-site-package #160 y #161, v1.36.4/1.36.5.)
2. `POST /voice/order` `{run_id, lineas:[{ref, nombre, unidades, nota}], nombre_cliente, telefono}`
   → valida (≤30 líneas, unidades enteras 1–9999), guarda por (cliente, run) 2 h; si se llama otra
   vez, sustituye (el cliente corrigió). Precio y disponibilidad salen de lo que devolvió la web.
3. `/voice/call-ended`: si hay pedido guardado, el email lleva:
   - asunto `Pedido · <cliente> · N productos`;
   - cuerpo HTML con la tabla (ref, producto, unidades, precio unitario, subtotal, disponible, nota)
     + versión texto;
   - **CSV adjunto** `pedido-<fecha>-<run>.csv` (separador `;`, UTF-8 con BOM: se abre bien en
     Excel en español).
   - Si no hay pedido guardado pero la nota QA trae `pedido`, se incluye como «pedido según la
     transcripción, sin referencias: revisar».
4. Tests (`node:test`) de todo lo anterior. Coste por llamada: ~0.

### B. Dograh (yo, en la UI; sin deploy)
- Herramienta `buscar_producto` (POST a `/voice/catalog-search`, timeout 4 s) con frases de inicio
  al azar: «Un segundo, que lo busco.», «Vale, lo miro ahora mismo.», «De acuerdo, déjeme
  comprobarlo.», «Mmm, un momento, lo estoy buscando.», y a los 2,5 s «Sigo buscando, un segundo
  más.» / «Ya casi lo tengo.».
- Herramienta `registrar_pedido` (POST a `/voice/order`, `run_id` = `{{initial_context.workflow_run_id}}`).
- La nota QA añade `pedido` (respaldo).
- Saludo nuevo (ver decisiones).

### C. Prompt: toma de pedidos (yo, en español)
Flujo: intención → por cada producto: buscar → si hay uno claro, confirmarlo por su nombre corto;
si hay varios, ofrecer como mucho dos o tres; si no hay, decirlo y pedir otra forma de llamarlo →
unidades → siguiente producto → **leer el pedido completo** («Entonces: dos sacos de…, y una
lámpara…; ¿es correcto?») → con su «sí», `registrar_pedido` → nombre y si le llamamos a este mismo
número → «El equipo le confirma el pedido y el total».
Reglas: nunca inventar productos ni precios (solo los de la búsqueda); sin cobros ni datos de
pago por teléfono; disponibilidad «según la web», sin prometer plazos; números y unidades siempre
repetidos para confirmar; si se corrige, volver a registrar el pedido entero; turnos cortos como
ahora.

### D. Shoroban
Hoy no tiene línea ni workflow de voz. Se crea «Recepción Shoroban» clonando el de BigLobster con
su prompt y su secreto; se prueba en el Test Chat de Dograh (no necesita teléfono). Para llamadas
reales hace falta un número (decisión abajo).

## Decisiones (Brais, 12/12/2026)
1. **Saludo y tono: tuteo.** «Hola, soy Ali, la asistente de IA de BigLobster. ¿Quieres
   información o hacer un pedido?». Todo el prompt pasa de usted a tú.
2. **BigLobster toma pedidos por teléfono**: agentes, plan y web; una persona lo confirma y envía
   el enlace de pago. Sustituye la regla de v5 «por teléfono no se contrata».
3. **Shoroban: RECORDATORIO** — sin línea ni workflow de voz. Se monta cuando BigLobster esté
   terminado: workflow «Recepción Shoroban» (clon), su prompt de tú con su catálogo, su
   `voiceWebhookSecret` + `alertEmail` en el registry, Test Chat y luego número de teléfono.
4. **Búsqueda**: reordenar por palabras enteras en el lead bot ahora, y mejorar la búsqueda de la
   propia web (bl-site-package) en su propio PR.
5. **Que no suene igual en cada llamada**: variar la forma de decir las cosas (no las cifras ni
   los nombres de producto, que siguen exactos). Frases de espera al azar; el prompt pide variar
   aperturas y cierres; probar temperatura 0,4 (ahora 0,1) y comprobar que los importes siguen
   exactos en el Test Chat antes de publicar.
6. **Memoria por número de teléfono**: pendiente de decisión legal y de diseño (ver abajo). No se
   construye en esta fase.

## Memoria por teléfono (aprobada 12/12/2026: se construye cuando los pedidos estén en marcha)
- Aviso al inicio (Brais, texto fijo): «Tu llamada y tu número pueden ser grabados para darte
  mejor servicio.» «Pueden» porque no todas las llamadas se graban. Va en el saludo, tal cual. El
  resto (para qué, cuánto tiempo, cómo borrarlo) va en la política de privacidad de la web.
- «Olvida mis datos»: el agente lo ofrece al final de las llamadas que no son pedido, y lo
  cumple siempre que se pida, en cualquier momento de la llamada.
- Clientes: cada uno tendrá su propia cuenta o subcuenta, controlada por él (es el responsable).
  Si el servidor sigue siendo nuestro, BigLobster sigue siendo encargado: hace falta igualmente
  un contrato de encargo de tratamiento.
- Guardar por (cliente, número): nombre que dio, resumen corto de las últimas llamadas, último
  pedido. Nada más. Retención 12 meses. Borrado si lo pide («olvida mis datos»).
- Dónde: en Chatwoot, como contacto por teléfono con notas: es el backoffice unificado del plan
  `backoffice-atencion-plan.md`, y deja el estado en un solo sitio.
- Riesgo: el número de quien llama se puede falsificar. El agente no lee en voz alta datos
  guardados (pedidos, resúmenes) si no los saca quien llama; los usa para no volver a preguntar lo
  que ya dijo. **Cambio de Brais (13/12/2026): sí saluda por el nombre** («Hola de nuevo, Marta»),
  aceptando que quien falsifique el número oiga ese nombre.
- **Construida el 13/12/2026** (prompt v19): una nota privada `[voz]` por llamada en el contacto de
  Chatwoot (elección de Brais frente a un atributo del contacto), lead bot `src/memory.js`,
  `POST /voice/pre-call`. Detalle en `voz/README.md`, «Memoria por teléfono».
- Aviso obligatorio al inicio de la llamada y en la política de privacidad; para clientes,
  contrato de encargo de tratamiento.

## Orden
A (PR + deploy) → B + C para BigLobster (v8, Test Chat + llamada) → D (Shoroban).
Un solo deploy del lead bot para A.
