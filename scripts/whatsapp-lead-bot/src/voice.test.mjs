import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { loadRegistry, findEntryByVoiceSecret } from "./registry.js";
import { clearKnowledgeCache } from "./knowledge.js";
import { parseCallNote, callNoteEmail, orderCsv, formatEur, setMailTransportForTests } from "./notify.js";
import { acceptFeed, resetSnapshotsForTests } from "./snapshot.js";
import {
  processAfterDial,
  processCallEnded,
  processCatalogSearch,
  processOrder,
  processPreCall,
  processSiteLookup,
  resetVoiceStateForTests,
  voiceOrderForTests,
} from "./voice.js";

const SECRET = "a".repeat(64);
const OTHER_SECRET = "b".repeat(64);

function setRegistry(entries) {
  delete process.env.REGISTRY_JSON_BASE64;
  process.env.REGISTRY_JSON = JSON.stringify(entries);
  loadRegistry();
}

function account(overrides = {}) {
  return { chatwootAccountId: 2, companyName: "Panadería", alertEmail: "equipo@panaderia.example", voiceWebhookSecret: SECRET, ...overrides };
}

function callBody(overrides = {}) {
  return {
    run_id: "11",
    call_time: "2026-12-11T13:41:59.512998+00:00",
    caller_number: "+34600000000",
    duration_seconds: "373",
    disposition: "user_hangup",
    note: '```json\n{"summary":"Quiere una web","nombre":"Lucas","telefono":"575573555","motivo":"presupuesto","quiere_que_le_llamen":true,"recomendacion":"Llamarle por la mañana"}\n```',
    ...overrides,
  };
}

function stubTransport(sent) {
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
}

const realFetch = globalThis.fetch;

function shopAccount(overrides = {}) {
  return account({ siteUrl: "https://shop.example", knowledgeToken: "tok", ...overrides });
}

// Orders need rules that take them: the `negocio/ejemplo.md` file says so.
function orderAccount(overrides = {}) {
  return shopAccount({ businessRules: "ejemplo", ...overrides });
}

// Stubs the site: /api/knowledge returns the payload, the search path returns
// `search` (a value or a function of the URL). restoreFetch() puts it back.
function stubSite({ knowledge = {}, search = { products: [], categories: [] } } = {}) {
  globalThis.fetch = async (url) => {
    if (String(url).includes("/api/search")) {
      const data = typeof search === "function" ? search(String(url)) : search;
      return { ok: true, status: 200, json: async () => data };
    }
    return { ok: true, status: 200, json: async () => knowledge };
  };
}

function restoreFetch() {
  globalThis.fetch = realFetch;
}

// Every route shares the knowledge cache and the run state: start each test clean.
function resetVoice() {
  resetVoiceStateForTests();
  clearKnowledgeCache();
  resetSnapshotsForTests();
}

function orderBody(overrides = {}) {
  return { run_id: "11", lineas: [{ nombre: "Sustrato de coco", unidades: 2 }], ...overrides };
}

// --- findEntryByVoiceSecret -------------------------------------------------

test("findEntryByVoiceSecret: the right secret finds the entry", () => {
  setRegistry({ "2": account() });
  assert.equal(findEntryByVoiceSecret(SECRET).companyName, "Panadería");
});

test("findEntryByVoiceSecret: a wrong secret finds nothing", () => {
  setRegistry({ "2": account() });
  assert.equal(findEntryByVoiceSecret(OTHER_SECRET), null);
});

test("findEntryByVoiceSecret: a configured secret shorter than 32 chars is ignored", () => {
  setRegistry({ "2": account({ voiceWebhookSecret: "short" }) });
  assert.equal(findEntryByVoiceSecret("short"), null);
});

test("findEntryByVoiceSecret: a disabled entry is ignored", () => {
  setRegistry({ "2": account({ enabled: false }) });
  assert.equal(findEntryByVoiceSecret(SECRET), null);
});

test("findEntryByVoiceSecret: a non-string secret is null", () => {
  setRegistry({ "2": account() });
  assert.equal(findEntryByVoiceSecret(undefined), null);
  assert.equal(findEntryByVoiceSecret(null), null);
  assert.equal(findEntryByVoiceSecret(123456789012345678901234567890123456789012), null);
});

// --- parseCallNote ----------------------------------------------------------

test("parseCallNote: fenced JSON is unwrapped and mapped", () => {
  const note = parseCallNote(callBody().note);
  assert.deepEqual(note, {
    summary: "Quiere una web",
    name: "Lucas",
    phone: "575573555",
    reason: "presupuesto",
    wantsCallback: true,
    recommendation: "Llamarle por la mañana",
    orderFromTranscript: [],
    forget: false,
  });
});

test("parseCallNote: plain JSON needs no fence", () => {
  const note = parseCallNote('{"summary":"Hola","nombre":"Ana","resumen":"ignored"}');
  assert.equal(note.summary, "Hola");
  assert.equal(note.name, "Ana");
});

test("parseCallNote: resumen is the summary when summary is absent", () => {
  const note = parseCallNote('{"resumen":"Desde resumen","quiere_que_le_llamen":"sí"}');
  assert.equal(note.summary, "Desde resumen");
  assert.equal(note.wantsCallback, true);
});

test("parseCallNote: only known truthy values mean wantsCallback", () => {
  for (const v of [true, "true", "sí", "SI", "yes"]) {
    assert.equal(parseCallNote(JSON.stringify({ quiere_que_le_llamen: v })).wantsCallback, true, JSON.stringify(v));
  }
  for (const v of [false, "false", "no", 1, null, undefined]) {
    assert.equal(parseCallNote(JSON.stringify({ quiere_que_le_llamen: v })).wantsCallback, false, JSON.stringify(v));
  }
});

test("parseCallNote: garbage text falls back to the note as summary", () => {
  const note = parseCallNote("  El cliente quiere que le llamen  ");
  assert.deepEqual(note, { summary: "El cliente quiere que le llamen", name: "", phone: "", reason: "", wantsCallback: false, recommendation: "", orderFromTranscript: [], forget: false });
});

test("parseCallNote: empty note is all empty", () => {
  assert.deepEqual(parseCallNote(""), { summary: "", name: "", phone: "", reason: "", wantsCallback: false, recommendation: "", orderFromTranscript: [], forget: false });
  assert.deepEqual(parseCallNote(undefined), { summary: "", name: "", phone: "", reason: "", wantsCallback: false, recommendation: "", orderFromTranscript: [], forget: false });
});

test("parseCallNote: a 5000-char summary is cut to 1000 plus an ellipsis", () => {
  const note = parseCallNote(JSON.stringify({ summary: "x".repeat(5000) }));
  assert.equal(note.summary.length, 1001);
  assert.ok(note.summary.endsWith("…"));
});

// --- callNoteEmail ----------------------------------------------------------

test("callNoteEmail: subject says a callback is wanted", () => {
  const body = callBody();
  const { subject } = callNoteEmail({
    companyName: "Panadería",
    runId: body.run_id,
    callTime: body.call_time,
    callerNumber: body.caller_number,
    durationSeconds: body.duration_seconds,
    disposition: body.disposition,
    note: parseCallNote(body.note),
  });
  assert.equal(subject, "Llamada · Panadería · pide que le llamen");
});

test("callNoteEmail: subject without a callback, and never the caller's text", () => {
  const note = parseCallNote('{"summary":"una web","nombre":"Lucas","motivo":"presupuesto"}');
  const { subject } = callNoteEmail({ companyName: "Panadería", runId: "11", callTime: "x", callerNumber: "+34", durationSeconds: "373", disposition: "user_hangup", note });
  assert.equal(subject, "Llamada · Panadería");
  for (const pii of ["Lucas", "presupuesto", "una web", "34600000000"]) assert.ok(!subject.includes(pii), pii);
});

test("callNoteEmail: body has caller, duration and how it ended", () => {
  const body = callBody();
  const { text } = callNoteEmail({
    companyName: "Panadería",
    runId: body.run_id,
    callTime: body.call_time,
    callerNumber: body.caller_number,
    durationSeconds: body.duration_seconds,
    disposition: body.disposition,
    note: parseCallNote(body.note),
  });
  assert.ok(text.includes("Llamó desde: +34600000000"), text);
  assert.ok(text.includes("Duración: 6 min 13 s"), text);
  assert.ok(text.includes("Cómo acabó: colgó quien llamaba"), text);
  assert.ok(text.includes("¿Pide que le llamen?: Sí"), text);
  assert.ok(text.includes("Nombre: Lucas"), text);
  assert.ok(text.includes("Teléfono que dio: 575573555"), text);
  assert.ok(text.includes("Motivo: presupuesto"), text);
  assert.ok(text.includes("Resumen: Quiere una web"), text);
  assert.ok(text.includes("Le recomendamos: Llamarle por la mañana"), text);
  assert.ok(text.includes("Llamada n.º 11 en Dograh."), text);
  assert.ok(text.includes("Aviso automático del recepcionista de voz."), text);
});

test("callNoteEmail: a missing caller number is número oculto", () => {
  const { text } = callNoteEmail({ companyName: "X", runId: "1", callerNumber: "", note: parseCallNote("") });
  assert.ok(text.includes("Llamó desde: número oculto"), text);
});

test("callNoteEmail: empty fields and a non-numeric duration are omitted", () => {
  const { text } = callNoteEmail({ companyName: "X", runId: "1", callTime: "", callerNumber: "+34", durationSeconds: "unknown", disposition: "", note: parseCallNote("") });
  assert.ok(!text.includes("Duración:"), text);
  assert.ok(!text.includes("Cómo acabó:"), text);
  assert.ok(!text.includes("Hora:"), text);
  assert.ok(!text.includes("Nombre:"), text);
  assert.ok(!text.includes("Motivo:"), text);
  assert.ok(text.includes("¿Pide que le llamen?: No"), text);
});

// --- processCallEnded -------------------------------------------------------

test("processCallEnded: no header is 401", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  assert.deepEqual(await processCallEnded({ authorization: undefined, body: callBody() }), { status: 401, json: { ok: false } });
});

test("processCallEnded: a wrong secret is 401", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  assert.deepEqual(await processCallEnded({ authorization: `Bearer ${OTHER_SECRET}`, body: callBody() }), { status: 401, json: { ok: false } });
});

test("processCallEnded: a missing run_id is 400", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  const result = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody({ run_id: "  " }) });
  assert.deepEqual(result, { status: 400, json: { ok: false, error: "run_id required" } });
});

test("processCallEnded: a good call emails once; the same run is a duplicate", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  const sent = [];
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
  try {
    const first = await processCallEnded({ authorization: `bearer ${SECRET}`, body: callBody() });
    assert.deepEqual(first, { status: 200, json: { ok: true, emailed: true } });
    const second = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    assert.deepEqual(second, { status: 200, json: { ok: true, duplicate: true } });
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.equal(sent.length, 1);
  assert.equal(sent[0].to, "equipo@panaderia.example");
  assert.equal(sent[0].from, '"BigLobster" <hola@biglobster.top>');
  assert.equal(sent[0].subject, "Llamada · Panadería · pide que le llamen");
});

test("processCallEnded: a failed send is 503 and a retry still sends", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  setMailTransportForTests({ sendMail: async () => { throw new Error("smtp down"); } });
  try {
    assert.deepEqual(await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() }), { status: 503, json: { ok: false } });
  } finally {
    setMailTransportForTests(undefined);
  }
  const sent = [];
  stubTransport(sent);
  try {
    assert.deepEqual(await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() }), { status: 200, json: { ok: true, emailed: true } });
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.equal(sent.length, 1);
});

test("processCallEnded: an entry without alertEmail is 200, not emailed", async () => {
  setRegistry({ "2": account({ alertEmail: "" }) });
  resetVoiceStateForTests();
  const sent = [];
  stubTransport(sent);
  let result;
  try {
    result = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.deepEqual(result, { status: 200, json: { ok: true, emailed: false } });
  assert.equal(sent.length, 0);
});

test("processCallEnded: a run_id that is not a plain id is 400 (never logged)", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  const result = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody({ run_id: "11\nvoice call note sent for X" }) });
  assert.equal(result.status, 400);
});

test("processCallEnded: two customers without chatwootAccountId do not share a run id", async () => {
  setRegistry({
    "a": account({ chatwootAccountId: undefined }),
    "b": account({ chatwootAccountId: undefined, companyName: "Taller", voiceWebhookSecret: OTHER_SECRET }),
  });
  resetVoiceStateForTests();
  const sent = [];
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
  try {
    const first = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    const second = await processCallEnded({ authorization: `Bearer ${OTHER_SECRET}`, body: callBody() });
    assert.deepEqual([first.json, second.json], [{ ok: true, emailed: true }, { ok: true, emailed: true }]);
    assert.equal(sent.length, 2);
  } finally {
    setMailTransportForTests(undefined);
  }
});

test("the registry example's placeholder secret never authenticates", async () => {
  const { readFileSync } = await import("node:fs");
  const example = JSON.parse(readFileSync(new URL("../registry.example.json", import.meta.url), "utf8"));
  setRegistry(example);
  for (const entry of Object.values(example)) assert.equal(findEntryByVoiceSecret(entry.voiceWebhookSecret), null);
});

test("processCallEnded: an overlapping retry of the same run emails once", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  const sent = [];
  let release;
  const gate = new Promise((r) => { release = r; });
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); await gate; } });
  try {
    const first = processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    const second = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    release();
    assert.deepEqual(second.json, { ok: true, duplicate: true });
    assert.deepEqual((await first).json, { ok: true, emailed: true });
    assert.equal(sent.length, 1);
  } finally {
    setMailTransportForTests(undefined);
  }
});

test("processCallEnded: missing SMTP credentials are 503, and the retry still sends", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  setMailTransportForTests(null); // null = BREVO_SMTP_USER/PASSWORD not set
  try {
    const down = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    assert.deepEqual(down, { status: 503, json: { ok: false } });
    const sent = [];
    setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
    const retry = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    assert.deepEqual(retry.json, { ok: true, emailed: true });
    assert.equal(sent.length, 1);
  } finally {
    setMailTransportForTests(undefined);
  }
});

// --- /voice/catalog-search --------------------------------------------------

test("catalog search: a wrong secret is 401", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  const result = await processCatalogSearch({ authorization: `Bearer ${OTHER_SECRET}`, body: { run_id: "11", q: "sustrato" } });
  assert.deepEqual(result, { status: 401, json: { ok: false } });
});

test("catalog search: a bad run_id or an empty/too-long q is 400", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  const badRun = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: " ", q: "sustrato" } });
  assert.equal(badRun.status, 400);
  const badQ = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "   " } });
  assert.equal(badQ.status, 400);
  const longQ = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "x".repeat(201) } });
  assert.equal(longQ.status, 400);
});

test("catalog search: no search_path says sin_catalogo", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  stubSite({ knowledge: {} });
  try {
    const result = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "sustrato" } });
    assert.deepEqual(result, { status: 200, json: { ok: true, sin_catalogo: true, resultados: [] } });
  } finally {
    restoreFetch();
  }
});

test("catalog search: keeps the site's order and asks it for five", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  let searchUrl = null;
  stubSite({
    knowledge: { catalogue: { search_path: "/api/search" } },
    search: (url) => {
      searchUrl = url;
      return {
        products: [
          { sku: "xilo", name: "Xilófono cocodrilo", in_stock: true },
          { sku: "coco", name: "Sustrato de coco 50 L", in_stock: true },
        ],
      };
    },
  });
  try {
    const { json } = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "sustrato coco" } });
    // The site ranks; the bot never re-sorts, even when a substring hit comes first.
    assert.deepEqual(json.resultados.map((r) => r.ref), ["xilo", "coco"]);
    assert.equal(new URL(searchUrl).searchParams.get("limit"), "5");
  } finally {
    restoreFetch();
  }
});

test("catalog search: price stays hidden unless the customer publishes prices", async () => {
  setRegistry({ "2": shopAccount() }); // no answersPricing
  resetVoice();
  stubSite({
    knowledge: { catalogue: { search_path: "/api/search" } },
    search: { products: [{ sku: "P1", name: "Lámpara LED", in_stock: true, price_eur: 12.5 }] },
  });
  try {
    const { json } = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "lampara" } });
    assert.equal(Object.prototype.hasOwnProperty.call(json.resultados[0], "precio_eur"), false);
  } finally {
    restoreFetch();
  }
});

test("catalog search: price is shown when the customer publishes prices", async () => {
  setRegistry({ "2": shopAccount({ answersPricing: true }) });
  resetVoice();
  stubSite({
    knowledge: { catalogue: { search_path: "/api/search" } },
    search: { products: [{ sku: "P1", name: "Lámpara LED", in_stock: true, price_eur: 12.5 }] },
  });
  try {
    const { json } = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "lampara" } });
    assert.equal(json.resultados[0].precio_eur, 12.5);
  } finally {
    restoreFetch();
  }
});

test("catalog search: at most five results", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  stubSite({
    knowledge: { catalogue: { search_path: "/api/search" } },
    search: { products: Array.from({ length: 8 }, (_, i) => ({ sku: `P${i}`, name: `Sustrato ${i}`, in_stock: true })) },
  });
  try {
    const { json } = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "sustrato" } });
    assert.equal(json.resultados.length, 5);
  } finally {
    restoreFetch();
  }
});

// --- /voice/order -----------------------------------------------------------

test("order: a wrong secret is 401", async () => {
  setRegistry({ "2": orderAccount() });
  resetVoice();
  const result = await processOrder({ authorization: `Bearer ${OTHER_SECRET}`, body: orderBody() });
  assert.deepEqual(result, { status: 401, json: { ok: false } });
});

test("order: validation rejects the shapes the agent must ask again for", async () => {
  setRegistry({ "2": orderAccount() });
  resetVoice();
  const bad = [
    { lineas: [] },
    { lineas: Array.from({ length: 31 }, () => ({ nombre: "X", unidades: 1 })) },
    { lineas: [{ nombre: "X", unidades: 0 }] },
    { lineas: [{ nombre: "X", unidades: 2.5 }] },
    { lineas: [{ nombre: "X", unidades: 10000 }] },
    { lineas: [{ nombre: "X", unidades: 1, ref: "no vale!" }] },
    { lineas: [{ nombre: "", unidades: 1 }] },
  ];
  for (const body of bad) {
    const result = await processOrder({ authorization: `Bearer ${SECRET}`, body: orderBody(body) });
    assert.equal(result.status, 400, JSON.stringify(body));
    assert.equal(result.json.ok, false);
    assert.equal(typeof result.json.error, "string");
  }
});

test("order: units accept numeric strings", async () => {
  setRegistry({ "2": orderAccount() });
  resetVoice();
  const result = await processOrder({
    authorization: `Bearer ${SECRET}`,
    body: orderBody({ lineas: [{ nombre: "Sustrato de coco", unidades: "2" }] }),
  });
  assert.equal(result.status, 200);
  assert.equal(result.json.lineas, 1);
});

test("order: a verified reference takes the site's name and price", async () => {
  setRegistry({ "2": orderAccount({ answersPricing: true }) });
  resetVoice();
  stubSite({
    knowledge: { catalogue: { search_path: "/api/search" } },
    search: { products: [{ sku: "P1", name: "Lámpara LED 600W", in_stock: true, price_eur: 12.5 }] },
  });
  try {
    await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "lampara" } });
  } finally {
    restoreFetch();
  }
  const result = await processOrder({
    authorization: `Bearer ${SECRET}`,
    body: orderBody({ lineas: [{ ref: "P1", nombre: "la lampara", unidades: "2" }] }),
  });
  assert.deepEqual(result, { status: 200, json: { ok: true, lineas: 1, sin_verificar: [], total_eur: 25 } });
  const stored = voiceOrderForTests(findEntryByVoiceSecret(SECRET), "11");
  assert.equal(stored.lineas[0].nombre, "Lámpara LED 600W");
  assert.equal(stored.lineas[0].precio_eur, 12.5);
  assert.equal(stored.lineas[0].verificado, true);
});

test("order: an unknown reference is unverified and has no total", async () => {
  setRegistry({ "2": orderAccount({ answersPricing: true }) });
  resetVoice();
  const result = await processOrder({
    authorization: `Bearer ${SECRET}`,
    body: orderBody({ lineas: [{ ref: "NOPE", nombre: "Cosa rara", unidades: 1 }] }),
  });
  assert.deepEqual(result, { status: 200, json: { ok: true, lineas: 1, sin_verificar: ["Cosa rara"] } });
  assert.equal(Object.prototype.hasOwnProperty.call(result.json, "total_eur"), false);
});

test("order: a second call replaces the first", async () => {
  setRegistry({ "2": orderAccount() });
  resetVoice();
  await processOrder({ authorization: `Bearer ${SECRET}`, body: orderBody({ lineas: [{ nombre: "Vieja", unidades: 1 }] }) });
  await processOrder({ authorization: `Bearer ${SECRET}`, body: orderBody({ lineas: [{ nombre: "Nueva", unidades: 3 }] }) });
  const stored = voiceOrderForTests(findEntryByVoiceSecret(SECRET), "11");
  assert.equal(stored.lineas.length, 1);
  assert.equal(stored.lineas[0].nombre, "Nueva");
});

test("catalog search: precio_sin_iva_eur only with answersPricing and a lower net", async () => {
  setRegistry({ "2": shopAccount({ answersPricing: true }) });
  resetVoice();
  stubSite({
    knowledge: { catalogue: { search_path: "/api/search" } },
    search: {
      products: [
        { sku: "P1", name: "Lámpara LED", in_stock: true, price_eur: 12.5, price_eur_net: 10.33 },
        { sku: "P2", name: "Lampara sin descuento", in_stock: true, price_eur: 20, price_eur_net: 20 },
      ],
    },
  });
  try {
    const { json } = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "lampara" } });
    assert.equal(json.resultados[0].precio_sin_iva_eur, 10.33);
    assert.equal(Object.prototype.hasOwnProperty.call(json.resultados[1], "precio_sin_iva_eur"), false);
  } finally {
    restoreFetch();
  }
});

test("catalog search: precio_sin_iva_eur stays hidden unless the customer publishes prices", async () => {
  setRegistry({ "2": shopAccount() }); // no answersPricing
  resetVoice();
  stubSite({
    knowledge: { catalogue: { search_path: "/api/search" } },
    search: { products: [{ sku: "P1", name: "Lámpara LED", in_stock: true, price_eur: 12.5, price_eur_net: 10.33 }] },
  });
  try {
    const { json } = await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "lampara" } });
    assert.equal(Object.prototype.hasOwnProperty.call(json.resultados[0], "precio_sin_iva_eur"), false);
  } finally {
    restoreFetch();
  }
});

test("order: empresa true is stored and adds total_sin_iva_eur", async () => {
  setRegistry({ "2": orderAccount({ answersPricing: true }) });
  resetVoice();
  stubSite({
    knowledge: { catalogue: { search_path: "/api/search" } },
    search: { products: [{ sku: "P1", name: "Lámpara LED 600W", in_stock: true, price_eur: 12.5, price_eur_net: 10.33 }] },
  });
  try {
    await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "lampara" } });
  } finally {
    restoreFetch();
  }
  const result = await processOrder({
    authorization: `Bearer ${SECRET}`,
    body: orderBody({ lineas: [{ ref: "P1", nombre: "lampara", unidades: 2 }], empresa: true }),
  });
  assert.deepEqual(result, {
    status: 200,
    json: { ok: true, lineas: 1, sin_verificar: [], total_eur: 25, total_sin_iva_eur: 20.66 },
  });
  const stored = voiceOrderForTests(findEntryByVoiceSecret(SECRET), "11");
  assert.equal(stored.empresa, true);
  assert.equal(stored.lineas[0].precio_sin_iva_eur, 10.33);
});

test("order: an account without business rules takes no orders", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  const result = await processOrder({ authorization: `Bearer ${SECRET}`, body: orderBody() });
  assert.equal(result.status, 403);
  assert.equal(result.json.sin_pedidos, true);
  assert.equal(result.json.ok, false);
});

test("order: the site's takes_orders decides, over no file", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  const entry = findEntryByVoiceSecret(SECRET);
  acceptFeed(entry, { business: { name: "Panadería" }, business_rules: { sells: "Pan", takes_orders: false } });
  const refused = await processOrder({ authorization: `Bearer ${SECRET}`, body: orderBody() });
  assert.equal(refused.status, 403);

  acceptFeed(entry, { business: { name: "Panadería" }, business_rules: { sells: "Pan", takes_orders: true } });
  const taken = await processOrder({ authorization: `Bearer ${SECRET}`, body: orderBody() });
  assert.equal(taken.status, 200);
  assert.equal(taken.json.ok, true);
});

test("order: empresa must be a boolean or null", async () => {
  setRegistry({ "2": orderAccount() });
  resetVoice();
  const result = await processOrder({ authorization: `Bearer ${SECRET}`, body: orderBody({ empresa: "maybe" }) });
  assert.deepEqual(result, { status: 400, json: { ok: false, error: "empresa no válida" } });
});

// --- call-ended with an order -----------------------------------------------

test("call-ended: the email carries the order subject, table and CSV", async () => {
  setRegistry({ "2": orderAccount({ answersPricing: true }) });
  resetVoice();
  stubSite({
    knowledge: { catalogue: { search_path: "/api/search" } },
    search: { products: [{ sku: "P1", name: "Lámpara LED 600W", in_stock: true, price_eur: 12.5 }] },
  });
  try {
    await processCatalogSearch({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "lampara" } });
  } finally {
    restoreFetch();
  }
  await processOrder({
    authorization: `Bearer ${SECRET}`,
    body: orderBody({
      lineas: [
        { ref: "P1", nombre: "lampara", unidades: 2 },
        { nombre: "<Cosa>", unidades: 1, nota: '=HYPERLINK("http://evil")' },
      ],
      nombre_cliente: "Ana <b>",
      telefono: "600 111 222",
    }),
  });

  const sent = [];
  stubTransport(sent);
  try {
    const result = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    assert.deepEqual(result.json, { ok: true, emailed: true });
  } finally {
    setMailTransportForTests(undefined);
  }

  const mail = sent[0];
  assert.equal(mail.subject, "Pedido · Panadería · 2 productos");
  assert.ok(mail.html.includes("<table"), mail.html);
  assert.ok(mail.html.includes("Lámpara LED 600W"), mail.html);
  assert.ok(mail.html.includes("&lt;Cosa&gt;"), mail.html);
  assert.ok(mail.html.includes("A nombre de: Ana &lt;b&gt;"), mail.html);
  assert.ok(mail.text.includes("Teléfono para el pedido: 600 111 222"), mail.text);
  assert.equal(mail.attachments.length, 1);
  const [attachment] = mail.attachments;
  assert.match(attachment.filename, /^pedido-\d{8}-11\.csv$/);
  assert.equal(attachment.contentType, "text/csv; charset=utf-8");
  assert.ok(attachment.content.startsWith("\uFEFF"), "BOM");
  assert.ok(attachment.content.includes(";"), "semicolon separator");
  assert.ok(attachment.content.includes('"12,50"'), attachment.content);
  assert.ok(attachment.content.includes('"25,00"'), attachment.content);
  assert.ok(attachment.content.includes("'=HYPERLINK"), attachment.content);
  assert.ok(mail.text.includes("- 2 × Lámpara LED 600W (ref P1) · 12,50 € /u"), mail.text);
  assert.ok(mail.text.includes("· sin verificar"), mail.text);
  assert.ok(mail.text.includes("El pedido no está confirmado"), mail.text);
});

test("call-ended: a failed send keeps the order, a sent one consumes it", async () => {
  setRegistry({ "2": orderAccount() });
  resetVoice();
  await processOrder({ authorization: `Bearer ${SECRET}`, body: orderBody() });
  const entry = findEntryByVoiceSecret(SECRET);

  setMailTransportForTests({ sendMail: async () => { throw new Error("smtp down"); } });
  try {
    assert.deepEqual(await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() }), { status: 503, json: { ok: false } });
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.ok(voiceOrderForTests(entry, "11"), "order kept after a failed send");

  const sent = [];
  stubTransport(sent);
  try {
    assert.deepEqual(await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() }), { status: 200, json: { ok: true, emailed: true } });
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.equal(sent[0].subject, "Pedido · Panadería · 1 producto");
  assert.equal(voiceOrderForTests(entry, "11"), null, "order consumed after a sent email");
});

test("call-ended: a transcript-only order is listed without references or CSV", async () => {
  setRegistry({ "2": orderAccount() });
  resetVoice();
  const note = '{"summary":"Quiere sustrato","pedido":[{"producto":"Sustrato de coco","unidades":"2"}]}';
  const sent = [];
  stubTransport(sent);
  try {
    await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody({ note }) });
  } finally {
    setMailTransportForTests(undefined);
  }
  const mail = sent[0];
  assert.equal(mail.subject, "Llamada · Panadería");
  assert.ok(mail.text.includes("Pedido según la transcripción (sin referencias, revisar):"), mail.text);
  assert.ok(mail.text.includes("- 2 × Sustrato de coco"), mail.text);
  assert.ok(mail.html.includes("Pedido según la transcripción"), mail.html);
  assert.equal(mail.attachments, undefined);
});

test("call-ended: an account that takes no orders gets no transcript order", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  const note = '{"summary":"Quiere sustrato","pedido":[{"producto":"Sustrato de coco","unidades":"2"}]}';
  const sent = [];
  stubTransport(sent);
  try {
    await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody({ note }) });
  } finally {
    setMailTransportForTests(undefined);
  }
  const mail = sent[0];
  assert.ok(mail.text.includes("Resumen: Quiere sustrato"), mail.text);
  assert.ok(!mail.text.includes("Pedido"), mail.text);
});

// --- pure helpers -----------------------------------------------------------

test("orderCsv: BOM, header, quotes, decimal comma and formula guard", () => {
  const order = {
    lineas: [
      { ref: "P1", nombre: 'Lámpara "LED"', unidades: 2, verificado: true, precio_eur: 12.5, disponible: true, nota: '=HYPERLINK("http://evil")' },
      { ref: null, nombre: "Cosa", unidades: 1, verificado: false, precio_eur: null, disponible: null, nota: "" },
    ],
  };
  const csv = orderCsv(order, { answersPricing: true, runId: "11" });
  assert.ok(csv.startsWith("\uFEFF"), "BOM");
  const rows = csv.slice(1).split("\r\n");
  assert.equal(rows[0], '"ref";"producto";"unidades";"precio_unitario_eur";"subtotal_eur";"disponible";"verificado";"nota"');
  assert.ok(csv.includes('"Lámpara ""LED"""'), csv);
  assert.ok(csv.includes('"12,50"'), csv);
  assert.ok(csv.includes('"25,00"'), csv);
  assert.ok(csv.includes(`"'=HYPERLINK(""http://evil"")"`), csv);
  assert.ok(csv.includes('"si"'), csv);
  assert.ok(csv.includes('"no"'), csv);

  const withoutPrices = orderCsv(order, { answersPricing: false });
  assert.ok(!withoutPrices.includes("12,50"), withoutPrices);
  assert.equal(formatEur(12.5), "12,50");
  assert.equal(formatEur(0), "0,00");
});

// --- /voice/pre-call facts ---------------------------------------------------

function factsDir() {
  process.env.FACTS_DIR = mkdtempSync(join(tmpdir(), "facts-"));
}

test("pre-call: hechos come from the snapshot and no fetch happens", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  factsDir();
  const entry = findEntryByVoiceSecret(SECRET);
  acceptFeed(entry, {
    business: { name: "Panadería", description: "Horno de barrio" },
    operational_facts: ["Abrimos a las 7"],
  });

  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    throw new Error("pre-call must not fetch");
  };
  try {
    const result = await processPreCall({
      authorization: `Bearer ${SECRET}`,
      body: { event: "call_inbound", call_inbound: { from_number: "+34600000000" } },
    });
    assert.equal(result.status, 200);
    // Memory keys stay as they were, next to the facts block.
    assert.equal(result.json.initial_context.memoria, "");
    assert.equal(result.json.initial_context.saludo, "");
    assert.ok(result.json.initial_context.hechos.includes("Empresa: Panadería. Horno de barrio"), result.json.initial_context.hechos);
    assert.ok(result.json.initial_context.hechos.includes("- Abrimos a las 7"), result.json.initial_context.hechos);
    assert.equal(calls, 0);
  } finally {
    restoreFetch();
    delete process.env.FACTS_DIR;
    resetSnapshotsForTests();
  }
});

test("pre-call: without a snapshot hechos is empty, not an error", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    throw new Error("pre-call must not fetch");
  };
  try {
    const result = await processPreCall({ authorization: `Bearer ${SECRET}`, body: { call_inbound: { from_number: "+34600000000" } } });
    assert.equal(result.status, 200);
    assert.equal(result.json.initial_context.hechos, "");
    assert.equal(result.json.initial_context.memoria, "");
    assert.equal(result.json.initial_context.reglas, "");
    assert.equal(calls, 0);
  } finally {
    restoreFetch();
  }
});

test("pre-call: reglas come from the snapshot's business rules, with no fetch", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  factsDir();
  const entry = findEntryByVoiceSecret(SECRET);
  acceptFeed(entry, {
    business: { name: "Panadería" },
    business_rules: { sells: "Tartas por encargo", takes_orders: true, handoff: "Solo por la mañana" },
  });

  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    throw new Error("pre-call must not fetch");
  };
  try {
    const result = await processPreCall({
      authorization: `Bearer ${SECRET}`,
      body: { call_inbound: { from_number: "+34600000000" } },
    });
    assert.equal(result.status, 200);
    assert.match(result.json.initial_context.reglas, /### Reglas del negocio/);
    assert.ok(result.json.initial_context.reglas.includes("Tartas por encargo"), result.json.initial_context.reglas);
    assert.ok(result.json.initial_context.reglas.includes("Solo por la mañana"), result.json.initial_context.reglas);
    assert.equal(calls, 0);
  } finally {
    restoreFetch();
    delete process.env.FACTS_DIR;
    resetSnapshotsForTests();
  }
});

test("pre-call: a snapshot without business rules leaves reglas empty", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  factsDir();
  acceptFeed(findEntryByVoiceSecret(SECRET), { business: { name: "Panadería" } });
  try {
    const result = await processPreCall({
      authorization: `Bearer ${SECRET}`,
      body: { call_inbound: { from_number: "+34600000000" } },
    });
    assert.equal(result.status, 200);
    assert.equal(result.json.initial_context.reglas, "");
  } finally {
    delete process.env.FACTS_DIR;
    resetSnapshotsForTests();
  }
});

test("pre-call: a wrong secret is 401", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  assert.deepEqual(await processPreCall({ authorization: `Bearer ${OTHER_SECRET}`, body: {} }), { status: 401, json: { ok: false } });
});

// --- /voice/site-lookup ------------------------------------------------------

function lookupFeed() {
  return {
    business: { name: "Panadería" },
    faq: {
      es: [
        { q: "¿Hacéis encargos?", a: "Sí, para bodas y cumpleaños." },
        { q: "¿Repartís a domicilio?", a: "Solo en el barrio." },
      ],
    },
  };
}

test("site lookup: a wrong secret is 401", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  const result = await processSiteLookup({ authorization: `Bearer ${OTHER_SECRET}`, body: { run_id: "11", q: "encargos" } });
  assert.deepEqual(result, { status: 401, json: { ok: false } });
});

test("site lookup: a bad run_id or an empty/too-long q is 400", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  assert.equal((await processSiteLookup({ authorization: `Bearer ${SECRET}`, body: { run_id: " ", q: "encargos" } })).status, 400);
  assert.equal((await processSiteLookup({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "   " } })).status, 400);
  assert.equal((await processSiteLookup({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "x".repeat(201) } })).status, 400);
});

test("site lookup: no saved feed says sin_datos and never fetches", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    throw new Error("site lookup must not fetch");
  };
  try {
    const result = await processSiteLookup({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "encargos" } });
    assert.deepEqual(result, { status: 200, json: { ok: true, sin_datos: true, resultados: [] } });
    assert.equal(calls, 0);
  } finally {
    restoreFetch();
  }
});

test("site lookup: no match says sin_resultado", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  factsDir();
  acceptFeed(findEntryByVoiceSecret(SECRET), lookupFeed());
  try {
    const result = await processSiteLookup({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "astronauta" } });
    assert.deepEqual(result, { status: 200, json: { ok: true, sin_resultado: true, resultados: [] } });
  } finally {
    delete process.env.FACTS_DIR;
    resetSnapshotsForTests();
  }
});

test("site lookup: finds a saved FAQ answer, at most three, without fetching", async () => {
  setRegistry({ "2": shopAccount() });
  resetVoice();
  factsDir();
  const feed = lookupFeed();
  feed.faq.es.push(
    { q: "¿Encargos grandes?", a: "Sí, con 48 h." },
    { q: "¿Encargos urgentes?", a: "Llámanos." },
  );
  acceptFeed(findEntryByVoiceSecret(SECRET), feed);

  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    throw new Error("site lookup must not fetch");
  };
  try {
    const result = await processSiteLookup({ authorization: `Bearer ${SECRET}`, body: { run_id: "11", q: "encargos" } });
    assert.equal(result.status, 200);
    assert.equal(result.json.ok, true);
    assert.equal(result.json.resultados.length, 3);
    assert.deepEqual(result.json.resultados[0], {
      fuente: "faq",
      titulo: "¿Hacéis encargos?",
      texto: "P: ¿Hacéis encargos? R: Sí, para bodas y cumpleaños.",
      url: null,
    });
    assert.equal(calls, 0);
  } finally {
    restoreFetch();
    delete process.env.FACTS_DIR;
    resetSnapshotsForTests();
  }
});

test("processCallEnded: before the receptionist has a number, the note goes to BigLobster, never the customer", async () => {
  const savedPreview = process.env.DIGEST_PREVIEW_ACCOUNT;
  delete process.env.DIGEST_PREVIEW_ACCOUNT;
  setRegistry({
    "2": { chatwootAccountId: 2, companyName: "BigLobster", alertEmail: "equipo@biglobster.example" },
    "3": account({ chatwootAccountId: 3, voiceLive: false }),
  });
  resetVoiceStateForTests();
  const sent = [];
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
  try {
    const result = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    assert.equal(result.status, 200);
  } finally {
    setMailTransportForTests(undefined);
    if (savedPreview !== undefined) process.env.DIGEST_PREVIEW_ACCOUNT = savedPreview;
  }
  assert.equal(sent.length, 1);
  assert.equal(sent[0].to, "equipo@biglobster.example");
  assert.equal(sent[0].subject, "Llamada · Panadería · pide que le llamen", "still named after the customer");
});

// --- voicemail ---------------------------------------------------------------

const AFTER_DIAL_TOKEN = "64507b19839972df873e152d416b9be9d6527b25"; // HMAC of SECRET; Hermes's test holds the same vector
const CALL = `CA${"1".repeat(32)}`;
const RECORDING = `https://api.twilio.com/2010-04-01/Accounts/AC${"2".repeat(32)}/Recordings/RE${"3".repeat(32)}`;
const dial = (overrides = {}) => ({ CallSid: CALL, From: "+34600000000", To: "+34986000000", DialCallStatus: "no-answer", ...overrides });

function voicemailSetup(overrides) {
  setRegistry({ "2": account(overrides) });
  resetVoiceStateForTests();
  const sent = [];
  stubTransport(sent);
  return sent;
}

test("after-dial: a call the receptionist took just hangs up", async () => {
  const sent = voicemailSetup();
  for (const status of ["completed", "answered", "canceled"]) {
    const { status: http, xml } = await processAfterDial({ token: AFTER_DIAL_TOKEN, body: dial({ DialCallStatus: status }) });
    assert.equal(http, 200);
    assert.ok(xml.includes("<Hangup/>") && !xml.includes("<Record"), status);
  }
  assert.equal(sent.length, 0);
});

test("after-dial: an unanswered call gets the voicemail and one email", async () => {
  const sent = voicemailSetup();
  for (const status of ["no-answer", "failed", "busy", undefined]) {
    const { xml } = await processAfterDial({ token: AFTER_DIAL_TOKEN, lang: "es", body: dial({ DialCallStatus: status }) });
    assert.ok(xml.includes(`<Record action="/voice/after-dial/${AFTER_DIAL_TOKEN}/recording?l=es"`), String(status));
    assert.ok(xml.includes("después de la señal"));
  }
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(sent.length, 1);
  assert.equal(sent[0].to, "equipo@panaderia.example");
  assert.ok(sent[0].text.includes("+34600000000"));
  assert.ok(!sent[0].subject.includes("600000000"));
});

test("after-dial: the recording is emailed once, and only from Twilio", async () => {
  const sent = voicemailSetup();
  const evil = ["https://evil.example/x", `http://api.twilio.com/2010-04-01/x`, `${RECORDING}/../../x`, `https://api.twilio.com@evil.example/`, ""];
  for (const RecordingUrl of evil) {
    await processAfterDial({ token: AFTER_DIAL_TOKEN, recorded: true, body: dial({ RecordingUrl }) });
  }
  assert.equal(sent.length, 0);
  for (let i = 0; i < 2; i += 1) {
    const { xml } = await processAfterDial({ token: AFTER_DIAL_TOKEN, lang: "en", recorded: true, body: dial({ RecordingUrl: RECORDING, RecordingDuration: "12" }) });
    assert.ok(xml.includes("Thank you"));
  }
  assert.equal(sent.length, 1);
  assert.ok(sent[0].text.includes(`${RECORDING}.mp3`));
});

test("after-dial: an unknown token is refused and emails nobody", async () => {
  const sent = voicemailSetup();
  for (const token of ["f".repeat(40), SECRET, "", undefined]) {
    assert.equal((await processAfterDial({ token, body: dial() })).status, 404);
  }
  assert.equal(sent.length, 0);
});

test("after-dial: a flood stops at the hourly ceiling and the caller still gets the voicemail", async () => {
  const sent = voicemailSetup();
  let last;
  for (let i = 0; i < 40; i += 1) {
    last = await processAfterDial({ token: AFTER_DIAL_TOKEN, body: dial({ CallSid: `CA${String(i).padStart(32, "0")}` }) });
  }
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(sent.length, 30);
  assert.ok(last.xml.includes("<Record"));
});

test("after-dial: before the line is live the notice goes to BigLobster, never the customer", async () => {
  const sent = voicemailSetup({ voiceLive: false });
  await processAfterDial({ token: AFTER_DIAL_TOKEN, body: dial() });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(sent.filter((m) => m.to === "equipo@panaderia.example").length, 1); // account 2 is BigLobster's own here
  setRegistry({ "7": account({ chatwootAccountId: 7, voiceLive: false }) });
  resetVoiceStateForTests();
  sent.length = 0;
  await processAfterDial({ token: AFTER_DIAL_TOKEN, body: dial() });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(sent.length, 0);
});

// --- orders by name, priced from the saved feed ------------------------------

const PLANS_FEED = {
  business: { name: "Panadería" },
  products: [
    { sku: "m", name: "Agente Mantenimiento", billing: "month", in_stock: true, price_eur: 79, price_eur_net: 65.29, price_eur_year: 790, price_eur_year_net: 652.89 },
    { sku: "c", name: "Agente Contenidos", billing: "month", in_stock: true, price_eur: 4.99, price_eur_net: 4.12, price_eur_year: 49.99, price_eur_year_net: 41.31 },
    { sku: "i", name: "Agente Infografías", billing: "month", in_stock: true, price_eur: 5.99, price_eur_net: 4.95, price_eur_year: 59.99, price_eur_year_net: 49.58 },
    { sku: "w", name: "Agente Lanzamiento — tu web en marcha", billing: "one-time", in_stock: true, price_eur: 499, price_eur_net: 499 },
    { sku: "d1", name: "Repetido", billing: "one-time", in_stock: true, price_eur: 1 },
    { sku: "d2", name: "repetido", billing: "one-time", in_stock: true, price_eur: 2 },
  ],
  offers: [{ id: "web-gratis", billing: "year", open: true, min_items: 3, eligible_skus: ["m", "c", "i"], required_skus: ["m"] }],
};

const PACK = [
  { nombre: "Mantenimiento", unidades: 1, nota: "plan anual" },
  { nombre: "agente contenidos", unidades: 1, nota: "plan anual" },
  { nombre: "Infografias", unidades: 1, nota: "Plan anual" },
  { nombre: "Web gratis (oferta)", unidades: 1 },
];

async function orderByName(lineas, { feed = PLANS_FEED, account: overrides = {}, ...body } = {}) {
  setRegistry({ "2": orderAccount({ answersPricing: true, ...overrides }) });
  resetVoice();
  const entry = findEntryByVoiceSecret(SECRET);
  acceptFeed(entry, feed);
  const { json } = await processOrder({ authorization: `Bearer ${SECRET}`, body: orderBody({ lineas, ...body }) });
  return { json, entry };
}

test("order by name: yearly plans and the free website get the site's prices and a total", async () => {
  const { json } = await orderByName(PACK, { empresa: true });
  assert.deepEqual(json, { ok: true, lineas: 4, sin_verificar: [], total_eur: 899.98, total_sin_iva_eur: 743.78 });

  const sent = [];
  stubTransport(sent);
  try {
    await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.ok(sent[0].text.includes("Total: 899,98 € al año"), sent[0].text);
  assert.ok(sent[0].text.includes("Total sin IVA: 743,78 € al año"), sent[0].text);
  assert.ok(sent[0].html.includes("Total: 899,98 € al año"), sent[0].html);
  assert.ok(!sent[0].text.includes("sin verificar"), sent[0].text);
});

test("order by name: monthly and yearly prices are never added up", async () => {
  const { json, entry } = await orderByName([PACK[0], { nombre: "Contenidos", unidades: 1, nota: "plan mensual" }]);
  assert.deepEqual(json, { ok: true, lineas: 2, sin_verificar: [] });
  assert.deepEqual(voiceOrderForTests(entry, "11").lineas.map((l) => l.precio_eur), [790, 4.99]);
});

test("order by name: without the plan there is no price, and an unknown or repeated name stays unverified", async () => {
  const { json, entry } = await orderByName([
    { nombre: "Contenidos", unidades: 1 },
    { nombre: "Contenidos y más", unidades: 1, nota: "plan anual" },
    { nombre: "Repetido", unidades: 1 },
  ]);
  assert.deepEqual(json, { ok: true, lineas: 3, sin_verificar: ["Contenidos y más", "Repetido"] });
  assert.equal(voiceOrderForTests(entry, "11").lineas[0].precio_eur, null);
});

test("order by name: the free website is free only while the order meets an open offer", async () => {
  const closed = { ...PLANS_FEED, offers: [{ ...PLANS_FEED.offers[0], open: false }] };
  const monthly = PACK.map((l, i) => (i === 1 ? { ...l, nota: "plan mensual" } : l));
  for (const [lineas, options] of [
    [PACK, { feed: closed }],
    [PACK.slice(1), {}], // the required agent is missing
    [monthly, {}],
  ]) {
    const { json } = await orderByName(lineas, options);
    assert.deepEqual(json.sin_verificar, ["Web gratis (oferta)"]);
    assert.equal(json.total_eur, undefined);
  }
});

test("order by name: no price leaves an account that does not publish prices", async () => {
  const { json, entry } = await orderByName(PACK, { account: { answersPricing: false } });
  assert.equal(json.total_eur, undefined);
  assert.equal(json.total_sin_iva_eur, undefined);
  assert.ok(voiceOrderForTests(entry, "11").lineas.every((l) => l.precio_eur === null && l.precio_sin_iva_eur === null));
});

test("order by name: a service is found without its tagline, at its one-time price", async () => {
  const { json } = await orderByName([{ nombre: "Lanzamiento", unidades: 1 }]);
  assert.deepEqual(json, { ok: true, lineas: 1, sin_verificar: [], total_eur: 499 });
});
