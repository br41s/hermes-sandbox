import { test } from "node:test";
import assert from "node:assert/strict";
import { validateAssistantOutput, getAssistantReply, buildKnowledgeBlock, knownSiteUrls, stripUnknownSiteLinks, PROVIDER_POLICY, ORDER_RULES, systemPromptContent } from "./assistant.js";

function validRaw(overrides = {}) {
  return JSON.stringify({
    reply: "Hola, soy el asistente de IA de Acme. ¿En qué puedo ayudarte?",
    answer_status: "answered",
    detected_language: "es",
    lead: { name: null, email: null, need: null },
    handoff: { required: false, reason: null },
    ...overrides,
  });
}

test("accepts a well-formed model output", () => {
  const result = validateAssistantOutput(validRaw());
  assert.equal(result.answer_status, "answered");
  assert.equal(result.handoff.required, false);
});

test("rejects non-JSON output", () => {
  assert.throws(() => validateAssistantOutput("not json at all"));
});

test("rejects an empty reply", () => {
  assert.throws(() => validateAssistantOutput(validRaw({ reply: "" })));
});

test("rejects a reply that exceeds the max length", () => {
  assert.throws(() => validateAssistantOutput(validRaw({ reply: "a".repeat(1001) })));
  assert.doesNotThrow(() => validateAssistantOutput(validRaw({ reply: "a".repeat(900) })));
});

test("rejects an invalid answer_status enum value", () => {
  assert.throws(() => validateAssistantOutput(validRaw({ answer_status: "maybe" })));
});

test("rejects a missing lead object", () => {
  const raw = JSON.stringify({
    reply: "hola",
    answer_status: "answered",
    handoff: { required: false, reason: null },
  });
  assert.throws(() => validateAssistantOutput(raw));
});

test("rejects a non-boolean handoff.required", () => {
  assert.throws(() =>
    validateAssistantOutput(validRaw({ handoff: { required: "yes", reason: null } })),
  );
});

test("accepts an English-detected reply", () => {
  const result = validateAssistantOutput(
    validRaw({ reply: "Hi, I'm Acme's AI assistant. How can I help?", detected_language: "en" }),
  );
  assert.equal(result.detected_language, "en");
});

test("rejects a missing detected_language", () => {
  const raw = JSON.stringify({
    reply: "hola",
    answer_status: "answered",
    lead: { name: null, email: null, need: null },
    handoff: { required: false, reason: null },
  });
  assert.throws(() => validateAssistantOutput(raw));
});

test("rejects a detected_language that isn't a 2-letter code", () => {
  assert.throws(() => validateAssistantOutput(validRaw({ detected_language: "spanish" })));
  assert.throws(() => validateAssistantOutput(validRaw({ detected_language: "ES" })));
});

test("trims whitespace on string fields", () => {
  const result = validateAssistantOutput(
    validRaw({ lead: { name: "  Marta  ", email: null, need: "  reforma cocina  " } }),
  );
  assert.equal(result.lead.name, "Marta");
  assert.equal(result.lead.need, "reforma cocina");
});

test("every OpenRouter request asks for providers that neither store nor train on the prompt", async () => {
  const realFetch = globalThis.fetch;
  const env = { model: process.env.VISITOR_AGENT_MODEL };
  process.env.VISITOR_AGENT_MODEL = "some/model";
  let sent;
  globalThis.fetch = async (url, opts) => {
    sent = JSON.parse(opts.body);
    return { ok: true, json: async () => ({ choices: [{ message: { content: validRaw() } }] }) };
  };
  try {
    await getAssistantReply({ apiKey: "test-key", knowledge: { items: [] }, chatwootMessages: [], visitorMessage: "hola" });
  } finally {
    globalThis.fetch = realFetch;
    if (env.model === undefined) delete process.env.VISITOR_AGENT_MODEL; else process.env.VISITOR_AGENT_MODEL = env.model;
  }
  assert.deepEqual(sent.provider, { data_collection: "deny", sort: "price" });
  // Reasoning tokens count against max_tokens on gpt-oss; a cap that only fits
  // the answer gets eaten by reasoning and truncates the JSON (seen live).
  assert.ok(["low", "medium"].includes(sent.reasoning?.effort), "reasoning effort must be bounded");
  assert.ok(sent.temperature <= 0.5, "JSON contract wants cold sampling");
  const system = sent.messages[0].content;
  assert.ok(system.indexOf("INFORMACIÓN DE REFERENCIA") < system.indexOf("Reglas."), "rules must come after the reference block");
  assert.match(system.slice(-400), /MISMO idioma/);
  assert.ok(sent.max_tokens >= 1000, `max_tokens ${sent.max_tokens} leaves no room for reasoning + answer`);
  assert.deepEqual(PROVIDER_POLICY, { data_collection: "deny", sort: "price" });
  assert.equal(sent.model, "some/model");
});

test("the account's own OpenRouter key travels in the Authorization header", async () => {
  const realFetch = globalThis.fetch;
  const env = { model: process.env.VISITOR_AGENT_MODEL };
  process.env.VISITOR_AGENT_MODEL = "some/model";
  let headers;
  globalThis.fetch = async (url, opts) => {
    headers = opts.headers;
    return { ok: true, json: async () => ({ choices: [{ message: { content: validRaw() } }] }) };
  };
  try {
    await getAssistantReply({ apiKey: "acct-key", knowledge: {}, chatwootMessages: [], visitorMessage: "hola" });
  } finally {
    globalThis.fetch = realFetch;
    if (env.model === undefined) delete process.env.VISITOR_AGENT_MODEL; else process.env.VISITOR_AGENT_MODEL = env.model;
  }
  assert.equal(headers.Authorization, "Bearer acct-key");
});

test("no apiKey is an error even with a global OPENROUTER_API_KEY in the env: there is no fallback", async () => {
  const realFetch = globalThis.fetch;
  const env = { key: process.env.OPENROUTER_API_KEY, model: process.env.VISITOR_AGENT_MODEL };
  process.env.OPENROUTER_API_KEY = "global-key";
  process.env.VISITOR_AGENT_MODEL = "some/model";
  let called = false;
  globalThis.fetch = async () => {
    called = true;
    return { ok: true, json: async () => ({ choices: [{ message: { content: validRaw() } }] }) };
  };
  try {
    await assert.rejects(
      () => getAssistantReply({ knowledge: {}, chatwootMessages: [], visitorMessage: "hola" }),
      /no openrouterApiKey/,
    );
  } finally {
    globalThis.fetch = realFetch;
    if (env.key === undefined) delete process.env.OPENROUTER_API_KEY; else process.env.OPENROUTER_API_KEY = env.key;
    if (env.model === undefined) delete process.env.VISITOR_AGENT_MODEL; else process.env.VISITOR_AGENT_MODEL = env.model;
  }
  assert.equal(called, false);
});

test("knowledge block carries the whole catalogue with both currencies, the yearly price and absolute URLs", () => {
  const block = buildKnowledgeBlock(
    {
      business: { name: "BigLobster", site_url: "https://biglobster.top" },
      products: [
        { sku: "agent-seo", name: "Agente SEO", description: "SEO continuo.", price_eur: 9.99, price_usd: 10.99, billing: "month", price_eur_year: 99.99, price_usd_year: 109.99, url: "/agents/seo.html", url_es: "/es/agentes/seo.html", in_stock: true },
        { sku: "agent-launch", name: "Site Launch", description: "Puesta en marcha.", price_eur: 499, price_usd: 599, billing: "one-time", url: "/agents/site-launch.html", in_stock: true },
      ],
      pages: { "/pricing.html": { lang: "en", title: "Pricing", text: "Each agent is a program…" } },
      faq: { en: [{ q: "What do you sell?", a: "Automation subscriptions." }] },
      articles: [],
    },
    "bakery",
  );
  assert.match(block, /Agente SEO \(agent-seo\): SEO continuo\. — 9\.99 € \/ \$10\.99 al mes \(anual: 99\.99 € \/ \$109\.99\) — https:\/\/biglobster\.top\/agents\/seo\.html · https:\/\/biglobster\.top\/es\/agentes\/seo\.html/);
  assert.match(block, /Site Launch \(agent-launch\): Puesta en marcha\. — 499 € \/ \$599 pago único/);
  assert.match(block, /Página https:\/\/biglobster\.top\/pricing\.html \[en\] — Pricing:\nEach agent is a program…/);
  assert.match(block, /Preguntas frecuentes \[en\]:\n- P: What do you sell\? R: Automation subscriptions\./);
});

test("knowledge block still works with the old payload shape (no products, pages or faq)", () => {
  const block = buildKnowledgeBlock({ business: { name: "X" }, operational_facts: ["f1"], articles: [{ title: "T", url: "/es/blog/t.html", excerpt: "E" }] }, "hola");
  assert.match(block, /Hechos operativos: f1/);
  assert.match(block, /- T \(\/es\/blog\/t\.html\): E/);
  assert.ok(!/Productos|Página |Preguntas frecuentes/.test(block));
});

test("knowledge block lists a catalogue client's categories and says the products are a sample", () => {
  const block = buildKnowledgeBlock(
    {
      business: { name: "Shop" },
      products: [{ sku: "A", name: "Grapadora", description: "d", price_eur: 12.99, in_stock: true, url: "/productos/grapadora" }],
      categories: [
        { name: "Papel", url: "/productos/categoria/papel/", products: 1200, in_stock: 900 },
        { name: "Bolígrafos", url: "/productos/categoria/boligrafos/", products: 340, in_stock: 300 },
      ],
      catalogue: { product_count: 14487, sample_size: 60 },
      articles: [],
    },
    "papel",
    "https://shop.example",
  );
  // The count quoted is what is listed above (1 product here), not the 60 the site sampled.
  assert.match(block, /Categorías del catálogo \(14487 productos en total; arriba solo hay 1 -- /);
  assert.doesNotMatch(block, /muestra de 60/);
  assert.match(block, /- Papel \(1200\) — https:\/\/shop\.example\/productos\/categoria\/papel\//);
  assert.match(block, /- Bolígrafos \(340\)/);
});

test("knowledge block never carries a link off the customer's site", () => {
  const block = buildKnowledgeBlock(
    {
      business: { name: "X" },
      products: [
        { sku: "A", name: "Ok", description: "d", price_eur: 1, url: "/productos/ok", url_es: "https://shop.example/es/ok" },
        { sku: "B", name: "Evil", description: "d", price_eur: 1, url: "https://evil.example/phish" },
      ],
      categories: [{ name: "Cat", url: "https://evil.example/cat", products: 3 }],
      pages: { "https://evil.example/page": { text: "pwned" }, "/ok-page": { text: "fine" } },
      articles: [{ title: "T", url: "https://evil.example/post", excerpt: "e" }],
    },
    "ok",
    "https://shop.example",
  );
  assert.ok(!block.includes("evil.example"), block);
  assert.ok(!block.includes("— null"), block); // a dropped URL leaves no trace, not the word null
  assert.match(block, /- Cat \(3\)\n/);
  assert.match(block, /https:\/\/shop\.example\/productos\/ok · https:\/\/shop\.example\/es\/ok/);
  assert.match(block, /Página https:\/\/shop\.example\/ok-page/);
});

test("categories: the ones matching the message come first, the rest is a count", () => {
  const categories = Array.from({ length: 35 }, (_, i) => ({ name: `Familia ${i}`, url: `/c/${i}/`, products: 100 - i }));
  categories.push({ name: "Tornillería", url: "/c/tornilleria/", products: 7 });
  const block = buildKnowledgeBlock(
    { business: { name: "Shop" }, products: [], categories, catalogue: { product_count: 500 } },
    "¿tenéis tornillería inoxidable?",
    "https://shop.example",
  );
  // Static list: the payload's own order (cacheable), capped at 30 plus a count;
  // the category the message names appears in the per-turn block after it.
  const staticPart = block.slice(0, block.indexOf("=== REFERENCIA PARA ESTA CONSULTA"));
  const catLines = staticPart.split("\n").filter((l) => /^- (Familia|Tornillería)/.test(l));
  assert.equal(catLines.length, 30);
  assert.match(catLines[0], /^- Familia 0 \(100\)/);
  assert.match(block, /- … y 6 categorías más/);
  assert.match(block, /Categorías relacionadas con la consulta:\n- Tornillería \(7\) — https:\/\/shop\.example\/c\/tornilleria\//);
  assert.match(block, /\(500 productos en total, se buscan por categoría\):/); // no products listed: no "arriba solo hay 0"
});

test("categories: with no matching term the payload order is kept and a short list has no 'y N más'", () => {
  const block = buildKnowledgeBlock(
    { business: { name: "Shop" }, products: [], categories: [{ name: "B", url: "/b/" }, { name: "A", url: "/a/" }] },
    "hola",
    "https://shop.example",
  );
  assert.match(block, /- B — https:\/\/shop\.example\/b\/\n- A — /);
  assert.doesNotMatch(block, /categorías más/);
});

test("knowledge without a site_url warns once per block that absolute URLs were dropped", () => {
  const warned = [];
  const orig = console.warn;
  console.warn = (m) => warned.push(String(m));
  try {
    const block = buildKnowledgeBlock(
      { business: { name: "Sin registro\nFAKE LINE" }, pages: { "https://shop.example/x": { text: "t" }, "/ok": { text: "u" } }, articles: [{ title: "T", url: "https://shop.example/post", excerpt: "e" }] },
      "hola",
      "",
    );
    assert.equal(warned.length, 1, warned.join("|"));
    // The newline in the name must not survive: a crafted name cannot forge a second log line.
    assert.match(warned[0], /"Sin registroFAKE LINE" has no site_url: 2 absolute URL\(s\) dropped/);
    assert.ok(!warned[0].includes("\n"), warned[0]);
    assert.match(block, /Página \/ok/); // relative paths still travel, unprefixed
    warned.length = 0;
    buildKnowledgeBlock({ business: { name: "Ok" }, pages: { "https://shop.example/x": { text: "t" } } }, "hola", "https://shop.example");
    buildKnowledgeBlock({ business: { name: "Ok" }, pages: { "https://evil.example/x": { text: "t" } } }, "hola", "https://shop.example");
    assert.equal(warned.length, 0); // with a site known, dropping a foreign URL is the intended, silent behaviour
  } finally {
    console.warn = orig;
  }
});

test("catalogue matches for the visitor's message come first, with their real URLs", () => {
  const block = buildKnowledgeBlock(
    { business: { name: "Shop" }, products: [{ sku: "S", name: "Sample", description: "d", price_eur: 1, url: "/productos/sample" }], catalogue: { search_path: "/api/knowledge/search" }, articles: [] },
    "pluma",
    "https://shop.example",
    { products: [{ sku: "P1", name: "Lamy Safari", description: "pluma", price_eur: 29.95, in_stock: true, url: "/productos/pluma-lamy-safari-azul" }], categories: [{ name: "Plumas", url: "/productos/categoria/plumas/", products: 12 }] },
  );
  const i = block.indexOf("coinciden con la consulta"), j = block.indexOf("Productos (catálogo"), k = block.indexOf("REFERENCIA PARA ESTA CONSULTA");
  assert.ok(j > 0 && j < k && k < i, "static sample first, per-turn block (with the matches) after it");
  assert.match(block, /- Lamy Safari \(P1\): pluma — 29\.95 € — https:\/\/shop\.example\/productos\/pluma-lamy-safari-azul/);
  assert.match(block, /Categorías que coinciden:\n- Plumas \(12\) — https:\/\/shop\.example\/productos\/categoria\/plumas\//);
});

test("an empty catalogue search tells the model not to name products", () => {
  const block = buildKnowledgeBlock(
    { business: { name: "Shop" }, products: [], catalogue: { search_path: "/api/knowledge/search" }, articles: [] },
    "grapadora",
    "https://shop.example",
    { products: [], categories: [] },
  );
  assert.match(block, /no ha encontrado productos/);
});

test("invented links on the customer's site are stripped; known ones and foreign ones stay", () => {
  const knowledge = { business: { site_url: "https://shoroban.com" }, products: [{ url: "/productos/real" }], categories: [{ url: "/productos/categoria/plumas/" }], pages: { "/": {}, "/contacto": {} }, articles: [{ url: "/blog/post" }], faq: { es: [{ q: "q", a: "a", url: "/blog/faq" }] } };
  const known = knownSiteUrls(knowledge, "https://shoroban.com", { products: [{ url: "/productos/from-search" }], categories: [] });
  assert.ok(known.has("https://shoroban.com/productos/real") && known.has("https://shoroban.com/productos/from-search") && known.has("https://shoroban.com/productos/categoria/plumas") && known.has("https://shoroban.com/blog/post") && known.has("https://shoroban.com/blog/faq"));
  const reply = "Tenemos: • Lamy https://shoroban.com/productos/lamy-safari • Real https://shoroban.com/productos/real. Categoría https://shoroban.com/productos/categoria/plumas/ y el buscador https://shoroban.com/productos/. Fuera: https://example.org/x.";
  const { reply: cleaned, dropped } = stripUnknownSiteLinks(reply, "https://shoroban.com", known);
  assert.equal(dropped, 1);
  assert.ok(!cleaned.includes("lamy-safari"));
  assert.ok(cleaned.includes("https://shoroban.com/productos/real."));
  assert.ok(cleaned.includes("https://shoroban.com/productos/categoria/plumas/"));
  assert.ok(cleaned.includes("https://shoroban.com/productos/."));
  assert.ok(cleaned.includes("https://example.org/x."));
});

test("a bl-site page, keyed by name with its address in url, can be linked", () => {
  const site = "https://s.example";
  const knowledge = { business: { site_url: site }, pages: { servicios: { title: "Servicios", url: "/servicios", text: "Asesoría" } } };
  assert.match(buildKnowledgeBlock(knowledge, "hola", site), /Página https:\/\/s\.example\/servicios — Servicios:/);
  const { reply, dropped } = stripUnknownSiteLinks(`Más info en ${site}/servicios.`, site, knownSiteUrls(knowledge, site));
  assert.equal(dropped, 0);
  assert.equal(reply, `Más info en ${site}/servicios.`);
});

test("the reference block before the per-turn marker is identical for different messages (cacheable prefix)", () => {
  const knowledge = {
    business: { name: "Shop" },
    products: [{ sku: "A", name: "Grapadora", description: "d", price_eur: 1, url: "/productos/a" }, { sku: "B", name: "Pluma", description: "d", price_eur: 2, url: "/productos/b" }],
    categories: [{ name: "Papel", url: "/productos/categoria/papel/", products: 5 }, { name: "Plumas", url: "/productos/categoria/plumas/", products: 3 }],
    pages: { "/": { text: "home" } },
    faq: { es: [{ q: "q", a: "a" }] },
    articles: [{ title: "Plumas", url: "/blog/plumas", excerpt: "e" }, { title: "Grapas", url: "/blog/grapas", excerpt: "e" }],
  };
  const a = buildKnowledgeBlock(knowledge, "pluma", "https://s.example", { products: [], categories: [] });
  const b = buildKnowledgeBlock(knowledge, "grapadora barata", "https://s.example", null);
  const prefix = (t) => t.slice(0, t.indexOf("=== REFERENCIA PARA ESTA CONSULTA"));
  assert.equal(prefix(a), prefix(b));
  assert.ok(prefix(a).includes("Preguntas frecuentes"));
  assert.match(a, /Categorías relacionadas con la consulta:\n- Plumas \(3\)/);
  assert.match(a.slice(a.indexOf("=== REFERENCIA PARA ESTA CONSULTA")), /Artículos del blog relacionados:\n- Plumas/);
});

test("the model only sees what the visitor saw, and the visitor's message is its last turn", async () => {
  const realFetch = globalThis.fetch;
  const env = { model: process.env.VISITOR_AGENT_MODEL };
  process.env.VISITOR_AGENT_MODEL = "some/model";
  let sent;
  globalThis.fetch = async (url, opts) => {
    sent = JSON.parse(opts.body);
    return { ok: true, json: async () => ({ choices: [{ message: { content: validRaw() } }] }) };
  };
  try {
    await getAssistantReply({
      apiKey: "test-key",
      knowledge: {},
      visitorMessage: "hola",
      // Out of order on purpose: Chatwoot's order depends on its version.
      chatwootMessages: [
        { message_type: 0, content: "hola", created_at: 50 },
        { message_type: 2, content: "Conversation was marked as pending by Bot", created_at: 51 },
        { message_type: 1, content: "un agente responde", created_at: 40 },
        { message_type: 1, private: true, content: "nota interna: mal pagador", created_at: 41 },
        { message_type: "activity", content: "Bot added needs-attention", created_at: 42 },
        { message_type: 3, content: "plantilla visible del widget", created_at: 30 },
      ],
    });
  } finally {
    globalThis.fetch = realFetch;
    if (env.model === undefined) delete process.env.VISITOR_AGENT_MODEL; else process.env.VISITOR_AGENT_MODEL = env.model;
  }
  assert.deepEqual(sent.messages.slice(1), [
    { role: "assistant", content: "plantilla visible del widget" },
    { role: "assistant", content: "un agente responde" },
    { role: "user", content: "hola" },
  ]);
  assert.match(sent.messages[0].content, /solo saluda, agradece, se despide/, "the small-talk rule must reach the model");
});

test("knowledge block carries the feed's groups and offers before the FAQ", () => {
  const block = buildKnowledgeBlock(
    {
      business: { name: "BigLobster" },
      products: [
        { sku: "seo", name: "Agente SEO", description: "SEO continuo.", billing: "month", price_eur: 9.99, price_eur_year: 99.99, group: "Posicionamiento" },
        { sku: "blog", name: "Actualizador de artículos", description: "Artículos.", billing: "month", price_eur: 19.99, price_eur_year: 199.99, group: "Contenido" },
        { sku: "infografia", name: "Infografías", description: "Infografías.", billing: "month", price_eur: 14.99, price_eur_year: 149.99, group: "Contenido" },
      ],
      offers: [{ name: "Pack anual", eligible_skus: ["seo", "blog", "infografia"], min_items: 3, billing: "year" }],
      faq: { es: [{ q: "¿Necesito conocimientos técnicos?", a: "No." }] },
      articles: [],
    },
    "hola",
  );
  assert.match(block, /^Grupos:$/m);
  assert.match(block, /- Posicionamiento: 1 \(Agente SEO\)/);
  assert.match(block, /- Contenido: 2 \(Actualizador de artículos, Infografías\)/);
  assert.match(block, /- Pack anual: con 3 o más en pago anual\./);
  assert.match(block, /El total anual más barato que cumple la oferta: 449,97 € \(Agente SEO, Infografías, Actualizador de artículos\)/);
  assert.ok(block.indexOf("Grupos:") < block.indexOf("Preguntas frecuentes [es]:"), block);
});

test("knowledge block without groups or offers has no Grupos line", () => {
  const block = buildKnowledgeBlock(
    {
      business: { name: "Shop" },
      products: [{ sku: "A", name: "Grapadora", description: "d", price_eur: 12.99 }],
      faq: { es: [{ q: "q", a: "a" }] },
      articles: [],
    },
    "hola",
  );
  assert.ok(!block.includes("Grupos:"), block);
  assert.ok(!block.includes("Ofertas:"), block);
});

test("the business rules travel before the reference block, outside the data the model must not obey", () => {
  const block = buildKnowledgeBlock(
    { business: { name: "BigLobster" }, articles: [] },
    "hola",
    "https://biglobster.top",
    null,
    "### Reglas del negocio\n\nPrecio: 10 €.",
  );
  const inicio = block.indexOf("=== REGLAS DEL NEGOCIO");
  const fin = block.indexOf("=== FIN DE LAS REGLAS DEL NEGOCIO ===");
  assert.equal(inicio, 0, block);
  assert.ok(fin > inicio, block);
  assert.ok(block.slice(inicio, fin).includes("Precio: 10 €."));
  assert.ok(fin < block.indexOf("=== INFORMACIÓN DE REFERENCIA"), "the rules must not sit inside the data block");
});

test("without business rules the block is byte-identical to the old one", () => {
  const knowledge = {
    business: { name: "Shop", site_url: "https://shop.example" },
    products: [{ sku: "A", name: "Pluma", description: "d", price_eur: 2, url: "/productos/pluma" }],
    categories: [{ name: "Plumas", url: "/productos/categoria/plumas/", products: 3 }],
    pages: { "/": { text: "home" } },
    faq: { es: [{ q: "q", a: "a" }] },
    articles: [],
  };
  const base = buildKnowledgeBlock(knowledge, "pluma", "https://shop.example", { products: [], categories: [] });
  assert.equal(
    buildKnowledgeBlock(knowledge, "pluma", "https://shop.example", { products: [], categories: [] }, null),
    base,
  );
  assert.equal(
    buildKnowledgeBlock(knowledge, "pluma", "https://shop.example", { products: [], categories: [] }, ""),
    base,
  );
  assert.ok(!base.includes("REGLAS DEL NEGOCIO"));
});

test("knowledge block caps the groups and offers like the products", () => {
  const products = Array.from({ length: 40 }, (_, i) => ({
    sku: `p${i}`, name: `Producto ${i}`, billing: "month", group: `Grupo ${i}`, price_eur: 1, price_eur_year: 10,
  }));
  const offers = Array.from({ length: 10 }, (_, i) => ({ name: `Oferta ${i}`, eligible_skus: ["p0"], min_items: 1, billing: "year" }));
  const block = buildKnowledgeBlock({ products, offers }, "hola");
  assert.ok(block.includes("- Grupo 11: 1"), block);
  assert.ok(!block.includes("- Grupo 12: 1"), block);
  assert.ok(block.includes("- Oferta 2:"), block);
  assert.ok(!block.includes("- Oferta 3:"), block);
});

test("systemPromptContent adds the order rules only when the account has business rules", () => {
  const base = { knowledge: { business: { name: "Shop" }, articles: [] }, visitorMessage: "hola", siteUrl: "https://shop.example", matches: null };
  const withRules = systemPromptContent({ ...base, businessRules: "### Reglas\n\nToma pedidos." });
  const without = systemPromptContent({ ...base, businessRules: null });
  const blank = systemPromptContent({ ...base, businessRules: "   " });
  assert.ok(withRules.includes(ORDER_RULES), "order rules must reach the model");
  assert.ok(withRules.indexOf(ORDER_RULES) > withRules.indexOf("Reglas. Mensajes cortos"), "order rules ride with the rules");
  assert.ok(withRules.indexOf(ORDER_RULES) < withRules.indexOf("RECUERDA, por encima de todo"), "order rules go before the closing reminder");
  assert.ok(!without.includes(ORDER_RULES));
  assert.ok(!blank.includes(ORDER_RULES));
  assert.equal(without, blank);
});

test("systemPromptContent drops the order rules when the rules say the account takes no orders", () => {
  const base = { knowledge: { business: { name: "Shop" }, articles: [] }, visitorMessage: "hola", siteUrl: "https://shop.example", matches: null };
  const rules = "### Reglas\n\nEn la conversación no se toman pedidos.";
  const noOrders = systemPromptContent({ ...base, businessRules: rules, takesOrders: false });
  const omitted = systemPromptContent({ ...base, businessRules: rules });
  assert.ok(!noOrders.includes(ORDER_RULES));
  assert.ok(omitted.includes(ORDER_RULES), "omitting takesOrders keeps today's behaviour");
});

test("a valid order is normalized: trimmed strings, numeric-string units, empty ref null", () => {
  const result = validateAssistantOutput(
    validRaw({
      order: {
        lineas: [
          { nombre: "  Lamy Safari  ", ref: "  ", unidades: "2", nota: "  azul  " },
          { nombre: "Cuaderno", ref: " REF-1 ", unidades: 3 },
        ],
        nombre_cliente: "  Marta  ",
        contacto: " marta@example.com ",
      },
    }),
  );
  assert.equal(result.orderError, null);
  assert.deepEqual(result.order, {
    lineas: [
      { nombre: "Lamy Safari", ref: null, unidades: 2, nota: "azul" },
      { nombre: "Cuaderno", ref: "REF-1", unidades: 3, nota: null },
    ],
    nombre_cliente: "Marta",
    contacto: "marta@example.com",
    empresa: null,
  });
});

test("an order keeps empresa true and maps anything else to null", () => {
  const withCompany = validateAssistantOutput(
    validRaw({
      order: {
        lineas: [{ nombre: "Lamy Safari", unidades: 2 }],
        nombre_cliente: "Marta",
        contacto: "marta@example.com",
        empresa: true,
      },
    }),
  );
  assert.equal(withCompany.orderError, null);
  assert.equal(withCompany.order.empresa, true);
  for (const empresa of ["true", "sí", 1, null]) {
    const result = validateAssistantOutput(
      validRaw({ order: { lineas: [{ nombre: "Lamy Safari", unidades: 1 }], empresa } }),
    );
    assert.equal(result.orderError, null, JSON.stringify(empresa));
    assert.equal(result.order.empresa, null, JSON.stringify(empresa));
  }
});

test("no order in the output is null with no error", () => {
  for (const raw of [validRaw(), validRaw({ order: null })]) {
    const result = validateAssistantOutput(raw);
    assert.equal(result.order, null);
    assert.equal(result.orderError, null);
  }
});

test("invalid orders drop the order with a reason and never throw", () => {
  const cases = [
    { lineas: [{ nombre: "Pluma", unidades: 0 }] },
    { lineas: Array.from({ length: 31 }, () => ({ nombre: "Pluma", unidades: 1 })) },
    [],
    { lineas: [{ nombre: "  ", unidades: 1 }] },
  ];
  for (const order of cases) {
    let result;
    assert.doesNotThrow(() => { result = validateAssistantOutput(validRaw({ order })); }, JSON.stringify(order));
    assert.equal(result.order, null, JSON.stringify(order));
    assert.equal(typeof result.orderError, "string", JSON.stringify(order));
    assert.ok(result.orderError.length > 0, JSON.stringify(order));
    assert.ok(result.reply.length > 0, "the reply survives an invalid order");
  }
});

test("systemPromptContent shows (sin IVA: …) only for products with a lower net price", () => {
  const knowledge = {
    business: { name: "BigLobster" },
    products: [
      {
        name: "Chat Assistant",
        sku: "agent-chat-assistant",
        description: "Asistente",
        billing: "month",
        price_eur: 29.98,
        price_usd: 35.99,
        price_eur_net: 24.78,
        price_eur_year: 299.98,
        price_usd_year: 359.99,
        price_eur_year_net: 247.92,
      },
      { name: "Cuaderno", description: "Tapa dura", price_eur: 12 },
    ],
  };
  const prompt = systemPromptContent({
    knowledge,
    visitorMessage: "precio",
    siteUrl: "https://shop.example",
    matches: null,
  });
  assert.ok(
    prompt.includes(
      "- Chat Assistant (agent-chat-assistant): Asistente — 29.98 € (sin IVA: 24.78 €) / $35.99 al mes (anual: 299.98 € / $359.99, sin IVA: 247.92 €)",
    ),
    prompt,
  );
  const plain = prompt.split("\n").find((line) => line.startsWith("- Cuaderno"));
  assert.ok(plain, prompt);
  assert.equal(plain, "- Cuaderno: Tapa dura — 12 €");
});

test("the system prompt forbids calculating a VAT-free price and allows asking about a company", () => {
  const prompt = systemPromptContent({
    knowledge: { business: { name: "Shop" }, articles: [] },
    visitorMessage: "hola",
    siteUrl: "https://shop.example",
    matches: null,
  });
  assert.ok(prompt.includes("Nunca calcules tú un precio sin IVA."), prompt);
  assert.ok(prompt.includes("pregunta con naturalidad si es para una empresa"), prompt);
});
