// One knowledge contract, two places it can come from: a bl-site site's own
// /api/knowledge, or Hermes building the same payload from a WordPress site
// (`hermes_cli/bl_knowledge`). The bot must read both through one path, and a
// bl-site customer (Shoroban, the reference instance) must see no change at all.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const fixture = (name) => readFileSync(new URL(`./fixtures/${name}`, import.meta.url), "utf8");

const SHOROBAN = { chatwootAccountId: 3, siteUrl: "https://shoroban.com", knowledgeToken: "tok-shoroban" };
const TIENDA = {
  chatwootAccountId: 9,
  siteUrl: "https://tienda.example",
  knowledgeUrl: "https://hermes.example/api/bl/knowledge?client=bl-tienda",
  knowledgeToken: "tok-tienda-0123456789abcdef0123456789",
};

function mockFetch(answers) {
  const seen = [];
  globalThis.fetch = async (url, opts) => {
    seen.push({ url, auth: opts?.headers?.Authorization });
    const body = answers(url);
    return { ok: true, status: 200, json: async () => body };
  };
  return seen;
}

test("Shoroban: knowledge and search are fetched from the same URLs as before", async () => {
  const { fetchKnowledge, searchCatalogue, clearKnowledgeCache } = await import("./knowledge.js");
  clearKnowledgeCache();
  const shoroban = JSON.parse(fixture("shoroban-knowledge.json"));
  const seen = mockFetch((url) => (url.includes("/search") ? { products: [], categories: [], articles: [{ url: "/x" }] } : shoroban));
  const knowledge = await fetchKnowledge(SHOROBAN);
  assert.deepEqual(knowledge, shoroban);
  await searchCatalogue(SHOROBAN, knowledge, "una pluma");
  assert.deepEqual(seen, [
    { url: "https://shoroban.com/api/knowledge", auth: "Bearer tok-shoroban" },
    { url: "https://shoroban.com/api/knowledge/search?q=una%20pluma&limit=8", auth: "Bearer tok-shoroban" },
  ]);
});

test("Shoroban: the prompt block and the allowed links are byte-identical to the base commit's", async () => {
  // fixtures/shoroban-block.golden.txt was written by the assistant.js this
  // change started from, for the same payload, message and search answer.
  const { searchCatalogue } = await import("./knowledge.js");
  const { buildKnowledgeBlock, knownSiteUrls } = await import("./assistant.js");
  const k = JSON.parse(fixture("shoroban-knowledge.json"));
  mockFetch(() => ({
    products: [{ name: "Pluma Pilot", sku: "PI-1", price_eur: 15, url: "/productos/pilot" }],
    categories: [{ name: "Plumas estilográficas", url: "/productos/categoria/plumas/", products: 340 }],
  }));
  const matches = await searchCatalogue(SHOROBAN, k, "busco una pluma para regalar");
  assert.deepEqual(Object.keys(matches), ["products", "categories"], "a bl-site search answer keeps its two keys");
  const out = buildKnowledgeBlock(k, "busco una pluma para regalar", SHOROBAN.siteUrl, matches)
    + "\n---\n" + buildKnowledgeBlock(k, "hola", SHOROBAN.siteUrl, null)
    + "\n---\n" + [...knownSiteUrls(k, SHOROBAN.siteUrl, matches)].sort().join("\n") + "\n";
  assert.equal(out, fixture("shoroban-block.golden.txt"));
});

test("WordPress via Hermes: the payload comes from knowledgeUrl and search from Hermes, with the client kept", async () => {
  const { fetchKnowledge, searchCatalogue, clearKnowledgeCache } = await import("./knowledge.js");
  clearKnowledgeCache();
  const wp = JSON.parse(fixture("wordpress-knowledge.json"));
  const seen = mockFetch((url) => (url.includes("/search") ? { products: [], categories: [], articles: [{ title: "Envíos", url: "https://tienda.example/blog/envios/", excerpt: "" }] } : wp));
  const knowledge = await fetchKnowledge(TIENDA);
  assert.equal(knowledge.catalogue.search_path, "/api/bl/knowledge/search?client=bl-tienda");
  const found = await searchCatalogue(TIENDA, knowledge, "pluma azul");
  assert.deepEqual(seen.map((s) => s.url), [
    "https://hermes.example/api/bl/knowledge?client=bl-tienda",
    "https://hermes.example/api/bl/knowledge/search?client=bl-tienda&q=pluma%20azul&limit=8",
  ]);
  assert.ok(seen.every((s) => s.auth === `Bearer ${TIENDA.knowledgeToken}`));
  assert.equal(found.articles.length, 1);
});

test("WordPress via Hermes: a search_path on another host never gets the token", async () => {
  const { searchCatalogue } = await import("./knowledge.js");
  const seen = mockFetch(() => ({ products: [] }));
  for (const path of ["https://evil.example/steal", "//evil.example/steal"]) {
    assert.equal(await searchCatalogue(TIENDA, { catalogue: { search_path: path } }, "x"), null);
  }
  assert.equal(seen.length, 0);
});

test("WordPress via Hermes: the Hermes-built payload reads exactly like a bl-site one", async () => {
  const { buildKnowledgeBlock, knownSiteUrls, stripUnknownSiteLinks } = await import("./assistant.js");
  const wp = JSON.parse(fixture("wordpress-knowledge.json"));
  const matches = {
    products: [wp.products[0]],
    categories: [],
    articles: [{ title: "Cómo enviamos", url: "https://tienda.example/blog/envios/", excerpt: "" }],
  };
  const block = buildKnowledgeBlock(wp, "¿tenéis plumas?", TIENDA.siteUrl, matches);
  assert.match(block, /Empresa: .*"name":"Tienda & Papelería"/);
  assert.match(block, /Hechos operativos: Teléfono: \+34 986 000 000 \| /);
  assert.match(block, /- Pluma & tinta \(P-1\): Plumín acero\. — 24\.95 € — https:\/\/tienda\.example\/producto\/pluma\//);
  assert.match(block, /Categorías del catálogo \(1234 productos en total; arriba solo hay 2/);
  assert.match(block, /Página https:\/\/tienda\.example\/servicios\/ — Servicios:/);
  assert.match(block, /Preguntas frecuentes \[es\]:\n- P: ¿Abrís los sábados\? R: Sí, de 10:00 a 14:00\./);
  assert.match(block, /Páginas y artículos de la web que coinciden con la consulta:\n- Cómo enviamos \(https:\/\/tienda\.example\/blog\/envios\/\)/);
  // The links rule holds: the site's own URLs survive, anything else is stripped.
  const known = knownSiteUrls(wp, TIENDA.siteUrl, matches);
  assert.ok(known.has("https://tienda.example/blog/envios") && known.has("https://tienda.example/producto/pluma"));
  const { reply } = stripUnknownSiteLinks("Mira https://tienda.example/blog/envios/ y https://tienda.example/inventada", TIENDA.siteUrl, known);
  assert.ok(reply.includes("https://tienda.example/blog/envios/") && !reply.includes("/inventada"));
});

test("WordPress via Hermes: a site with no shop advertises no search, so the bot runs none", async () => {
  const { searchCatalogue } = await import("./knowledge.js");
  const seen = mockFetch(() => ({}));
  assert.equal(await searchCatalogue(TIENDA, { catalogue: {} }, "implantes"), null);
  assert.equal(seen.length, 0);
});
