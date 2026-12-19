/**
 * Business rules a customer writes in their own panel, served by their site as
 * `knowledge.business_rules` (same shape for the chat bot, Ali and the web).
 *
 * Pure and deterministic: no network, no LLM, no Date.now(). The payload is
 * data from the customer's site, so every field is untrusted: text is cleaned
 * of Dograh's `{{…}}` variables, of our own `=== … ===` markers and of any
 * heading it could open, and cut to a limit before it goes into a prompt.
 * `renderBusinessRules` is the ONE template: the chat bot and the voice
 * receptionist read the same text.
 */

export const RULES_LIMITS = {
  sells: 500,
  orders_how: 500,
  payment: 300,
  handoff: 500,
  never_promise: 300,
  notes: 1500,
};

const TEXT_KEYS = ["sells", "orders_how", "payment", "handoff", "never_promise", "notes"];

// Dograh would read {{…}} as a prompt variable; a line starting with # or ===
// could open a heading or close one of our markers. Everything else is the
// customer's text and keeps its own line breaks.
function cleanText(value, limit) {
  if (typeof value !== "string") return "";
  const text = value
    .replace(/\r\n?/g, "\n")
    .replace(/[\u0000-\u0009\u000B-\u001F\u007F]/g, "")
    .replace(/\{\{|\}\}/g, "")
    .split("\n")
    .map((line) => line.replace(/^#+ */, "").replace(/^={3,} */, ""))
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
  return [...text].slice(0, limit).join("").trim();
}

// The seven keys, or null when the site sent nothing usable: no rules text and
// no explicit "we take orders".
export function normalizeBusinessRules(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const rules = {
    sells: "",
    takes_orders: raw.takes_orders === true,
    orders_how: "",
    payment: "",
    handoff: "",
    never_promise: "",
    notes: "",
  };
  for (const key of TEXT_KEYS) rules[key] = cleanText(raw[key], RULES_LIMITS[key]);
  const hasText = TEXT_KEYS.some((key) => rules[key] !== "");
  return hasText || rules.takes_orders ? rules : null;
}

export function renderBusinessRules(rules, { companyName = "" } = {}) {
  if (!rules) return null;
  const name = typeof companyName === "string" ? companyName.trim() : "";
  const title = `### Reglas del negocio${name ? ` de ${name}` : ""}`;
  const blocks = [
    `${title}\nLas escribe la empresa en su panel. Si algo de aquí no coincide con los datos de la web, mandan los datos de la web.`,
  ];
  if (rules.sells) blocks.push(`#### Qué vende\n${rules.sells}`);

  const orders = rules.takes_orders
    ? "- Se toman pedidos en la conversación. Una persona del equipo los confirma después: nunca des un pedido por aceptado."
    : "- En la conversación no se toman pedidos. Si alguien quiere comprar, explícale cómo hacerlo según los datos de la web y, si lo pide, toma nota para que una persona le contacte.";
  const ordersBlock = ["#### Pedidos", orders];
  if (rules.orders_how) {
    ordersBlock.push("Cómo se hacen los pedidos, según la empresa:", rules.orders_how);
  }
  blocks.push(ordersBlock.join("\n"));

  if (rules.payment) blocks.push(`#### Cómo se paga\n${rules.payment}`);
  blocks.push(
    ["#### Cuándo lo lleva una persona", rules.handoff, "- Siempre: quejas, o si pide hablar con una persona."]
      .filter(Boolean)
      .join("\n"),
  );
  blocks.push(
    [
      "#### Lo que no haces",
      rules.never_promise,
      "- No prometes plazos, descuentos ni precios que no estén en los datos de la web.",
      "- No pides pagos en la conversación.",
    ]
      .filter(Boolean)
      .join("\n"),
  );
  if (rules.notes) blocks.push(`#### Notas de la empresa\n${rules.notes}`);
  return blocks.join("\n\n");
}
