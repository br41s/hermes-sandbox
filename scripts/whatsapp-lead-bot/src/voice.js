/**
 * Voice receptionist (Dograh) webhooks.
 *
 * Dograh is a separate service: during a call it can search the customer's
 * catalogue and register an order, and when the call finishes it POSTs one JSON
 * webhook per call. Every route is authenticated with a per-customer Bearer
 * secret (`voiceWebhookSecret` in the registry). There is no signature, so the
 * secret is the only authentication and the customer is whoever owns it.
 *
 * Everything here is best-effort after the secret check: a note is emailed to
 * the customer's `alertEmail` (Brevo, like the handoff alert) and the call is
 * logged by result only -- never the number, the note or the email address.
 * Dograh retries with backoff, so a failed email must NOT be marked done.
 *
 * The two in-call routes keep a little state per run so the order can remember
 * what the catalogue actually said; that state is bounded and short-lived.
 */

import { createHash } from "node:crypto";
import { Router, json } from "express";
import { findEntryByVoiceSecret } from "./registry.js";
import { fetchKnowledge, searchCatalogue } from "./knowledge.js";
import { parseCallNote, notifyCallEnded } from "./notify.js";

const router = Router();

// Bounded so a long-running process cannot grow without limit; insertion order
// is completion order, so the oldest key is the first to go.
const MAX_DONE = 1000;
const RUN_ID = /^[A-Za-z0-9_-]{1,64}$/;
const doneKeys = new Map();

// Per-run catalogue/order state, same bounds as doneKeys plus a 2 h lifetime:
// a call lasts minutes, so an older entry can only be a run nobody finished.
const MAX_RUNS = 1000;
const RUN_TTL_MS = 2 * 60 * 60 * 1000;
const runs = new Map();

// Catalogue search for the live call: the voice agent needs a short answer.
const CATALOG_LIMIT = 20;
const CATALOG_TIMEOUT_MS = 3000;
const CATALOG_RESULTS = 5;
const MAX_QUERY = 200;
const MAX_NAME = 90;

// Order validation.
const MAX_ORDER_LINES = 30;
const MAX_UNITS = 9999;
const REF = /^[A-Za-z0-9._-]{1,64}$/;

export function resetVoiceStateForTests() {
  doneKeys.clear();
  runs.clear();
}

// "bearer <secret>" in any case; anything else presents nothing.
function bearerSecret(authorization) {
  const header = String(authorization ?? "").trim();
  const match = /^bearer\s+/i.exec(header);
  return match ? header.slice(match[0].length).trim() : "";
}

// Keyed by a digest of the secret that identified the customer: unique per
// customer by contract, present on every entry that got this far, and never
// the raw secret. Every route uses the same key so an order and its call note
// meet on the same run.
function runKey(entry, runId) {
  return `${createHash("sha256").update(entry.voiceWebhookSecret).digest("hex").slice(0, 32)}:${runId}`;
}

// Drop runs nobody finished: a call is minutes, so 2 h means abandoned.
function pruneRuns() {
  const now = Date.now();
  for (const [key, run] of runs) {
    if (now - run.touchedAt > RUN_TTL_MS) runs.delete(key);
  }
}

// Read-only access: a missing run stays missing (null).
function getRun(key) {
  pruneRuns();
  return runs.get(key) ?? null;
}

// Read-write access: creates the run, refreshes its lifetime and keeps the map
// bounded the way doneKeys is (oldest first).
function runFor(key) {
  pruneRuns();
  const now = Date.now();
  let run = runs.get(key);
  if (!run) {
    run = { seen: new Map(), order: null, touchedAt: now };
    runs.set(key, run);
    if (runs.size > MAX_RUNS) runs.delete(runs.keys().next().value);
  }
  run.touchedAt = now;
  return run;
}

// Tests only: the stored order for an entry/run, null when there is none or
// the sent note already consumed it.
export function voiceOrderForTests(entry, runId) {
  return getRun(runKey(entry, runId))?.order ?? null;
}

// --- catalogue re-ranking ---------------------------------------------------

function normalisedWords(text) {
  return String(text ?? "")
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .split(/[^a-z0-9]+/)
    .filter(Boolean);
}

// Same word with a trailing plural removed; both forms are kept so
// "lamparas" ~ "lampara" and "leds" ~ "led".
function wordForms(word) {
  const forms = [word];
  if (word.length > 4 && word.endsWith("es")) forms.push(word.slice(0, -2));
  if (word.length > 3 && word.endsWith("s")) forms.push(word.slice(0, -1));
  return forms;
}

function matchesWholeWord(queryWord, nameWord) {
  const nameForms = wordForms(nameWord);
  return wordForms(queryWord).some((form) => nameForms.includes(form));
}

// Pure, exported for tests. The site's search matches substrings, which puts
// "Xilófono cocodrilo" next to "Sustrato de coco"; the voice agent gets a list
// ordered by how many query words appear as whole words in the product name.
// Stable: ties keep the site's order.
export function rankByWholeWords(products, query) {
  const list = Array.isArray(products) ? products : [];
  const queryWords = [...new Set(normalisedWords(query).filter((word) => word.length >= 3))];
  return list
    .map((product, index) => {
      const nameWords = normalisedWords(product?.name);
      const score = queryWords.reduce(
        (total, word) => total + (nameWords.some((nameWord) => matchesWholeWord(word, nameWord)) ? 1 : 0),
        0,
      );
      return { product, index, score };
    })
    .sort((a, b) => b.score - a.score || a.index - b.index)
    .map((item) => item.product);
}

function cutName(name) {
  const value = String(name ?? "");
  return value.length > MAX_NAME ? value.slice(0, MAX_NAME) + "…" : value;
}

// --- call-ended -------------------------------------------------------------

// Pure, exported for tests: takes the header and the parsed body, returns the
// status and JSON the route replies with. No Express request needed.
export async function processCallEnded({ authorization, body } = {}) {
  const entry = findEntryByVoiceSecret(bearerSecret(authorization));
  if (!entry) return { status: 401, json: { ok: false } };

  const runId = String(body?.run_id ?? "").trim();
  // Dograh run ids are integers; anything else is refused before it is logged.
  if (!RUN_ID.test(runId)) return { status: 400, json: { ok: false, error: "run_id required" } };

  const key = runKey(entry, runId);
  if (doneKeys.has(key)) return { status: 200, json: { ok: true, duplicate: true } };
  // Claimed before the send, so a retry overlapping a slow send is a duplicate.
  doneKeys.set(key, true);
  if (doneKeys.size > MAX_DONE) doneKeys.delete(doneKeys.keys().next().value);

  const run = getRun(key);
  const note = parseCallNote(body?.note);
  const result = await notifyCallEnded(entry, {
    runId,
    callTime: body?.call_time,
    callerNumber: body?.caller_number,
    durationSeconds: body?.duration_seconds,
    disposition: body?.disposition,
    note,
    order: run?.order ?? null,
  });
  console.log(`voice call note ${result} for ${entry.companyName} (run ${runId})`);

  if (result === "failed") {
    doneKeys.delete(key); // released, so Dograh's retry can still send
    return { status: 503, json: { ok: false } };
  }
  // Sent means the team has the order; a retry is a duplicate anyway.
  if (result === "sent" && run) run.order = null;
  return { status: 200, json: { ok: true, emailed: result === "sent" } };
}

// --- in-call catalogue search -----------------------------------------------

// Pure, exported for tests. Same authentication and run validation as
// /call-ended; the reply carries only what a voice agent can read aloud.
export async function processCatalogSearch({ authorization, body } = {}) {
  const entry = findEntryByVoiceSecret(bearerSecret(authorization));
  if (!entry) return { status: 401, json: { ok: false } };

  const runId = String(body?.run_id ?? "").trim();
  if (!RUN_ID.test(runId)) return { status: 400, json: { ok: false, error: "run_id required" } };

  const query = String(body?.q ?? "").trim();
  if (!query || query.length > MAX_QUERY) return { status: 400, json: { ok: false, error: "q required" } };

  const knowledge = await fetchKnowledge(entry);
  const search = await searchCatalogue(entry, knowledge, query, {
    limit: CATALOG_LIMIT,
    timeoutMs: CATALOG_TIMEOUT_MS,
  });
  // No search path, error or timeout: the agent is told to use the sample, not
  // that the catalogue is empty.
  if (!search) return { status: 200, json: { ok: true, sin_catalogo: true, resultados: [] } };

  const sorted = rankByWholeWords(search.products, query).slice(0, CATALOG_RESULTS);
  const run = runFor(runKey(entry, runId));
  const resultados = sorted.map((product) => {
    const ref = product?.sku ?? null;
    // Remembered by sku so a later /voice/order can trust the site's data.
    if (ref != null) run.seen.set(String(ref), product);
    const result = { ref, nombre: cutName(product?.name), disponible: product?.in_stock === true };
    if (entry.answersPricing === true && Number.isFinite(product?.price_eur)) result.precio_eur = product.price_eur;
    return result;
  });

  console.log(`voice catalog search for ${entry.companyName} (run ${runId}): ${resultados.length} results`);
  return { status: 200, json: { ok: true, resultados } };
}

// --- in-call order register -------------------------------------------------

// Accepts numbers and numeric strings ("2"); anything else, fractions and
// out-of-range values fail so the agent can ask again.
function orderUnits(value) {
  const n = typeof value === "number" ? value : Number(String(value ?? "").trim());
  return Number.isInteger(n) && n >= 1 && n <= MAX_UNITS ? n : null;
}

function parseOrderLine(line) {
  const refRaw = line?.ref;
  const ref = refRaw === undefined || refRaw === null ? "" : String(refRaw).trim();
  if (ref && !REF.test(ref)) return { error: "referencia no válida" };

  const nombre = typeof line?.nombre === "string" ? line.nombre.trim() : "";
  if (!nombre || nombre.length > 120) return { error: "nombre no válido" };

  const unidades = orderUnits(line?.unidades);
  if (unidades === null) return { error: "unidades no válidas" };

  const nota = line?.nota === undefined || line?.nota === null ? "" : String(line.nota).trim();
  if (nota.length > 200) return { error: "nota demasiado larga" };

  return { line: { ref, nombre, unidades, nota } };
}

// Pure, exported for tests. The caller corrects an order by calling again, so a
// second call replaces the first; the reply tells the agent what it could not
// match against the site.
export async function processOrder({ authorization, body } = {}) {
  const entry = findEntryByVoiceSecret(bearerSecret(authorization));
  if (!entry) return { status: 401, json: { ok: false } };

  const runId = String(body?.run_id ?? "").trim();
  if (!RUN_ID.test(runId)) return { status: 400, json: { ok: false, error: "run_id required" } };

  const rawLines = body?.lineas;
  if (!Array.isArray(rawLines) || rawLines.length < 1) {
    return { status: 400, json: { ok: false, error: "no hay líneas" } };
  }
  if (rawLines.length > MAX_ORDER_LINES) {
    return { status: 400, json: { ok: false, error: "demasiadas líneas" } };
  }

  const parsed = [];
  for (const raw of rawLines) {
    const line = parseOrderLine(raw);
    if (line.error) return { status: 400, json: { ok: false, error: line.error } };
    parsed.push(line.line);
  }

  const nombreCliente = body?.nombre_cliente === undefined || body?.nombre_cliente === null
    ? ""
    : String(body.nombre_cliente).trim();
  if (nombreCliente.length > 100) {
    return { status: 400, json: { ok: false, error: "nombre del cliente demasiado largo" } };
  }
  const telefono = body?.telefono === undefined || body?.telefono === null
    ? ""
    : String(body.telefono).trim();
  if (telefono.length > 30) {
    return { status: 400, json: { ok: false, error: "teléfono demasiado largo" } };
  }

  const run = runFor(runKey(entry, runId));
  const lineas = parsed.map((line) => {
    const site = line.ref ? run.seen.get(line.ref) : null;
    if (!site) {
      return {
        ref: line.ref || null,
        nombre: line.nombre,
        unidades: line.unidades,
        nota: line.nota,
        verificado: false,
        precio_eur: null,
        disponible: null,
      };
    }
    const price = entry.answersPricing === true && Number.isFinite(site.price_eur) ? site.price_eur : null;
    return {
      ref: line.ref,
      nombre: String(site.name ?? line.nombre),
      unidades: line.unidades,
      nota: line.nota,
      verificado: true,
      precio_eur: price,
      disponible: site.in_stock === true,
    };
  });

  run.order = { lineas, nombre_cliente: nombreCliente, telefono, updatedAt: new Date().toISOString() };

  const sinVerificar = lineas.filter((line) => !line.verificado).map((line) => line.nombre);
  const reply = { ok: true, lineas: lineas.length, sin_verificar: sinVerificar };
  if (lineas.every((line) => Number.isFinite(line.precio_eur))) {
    const total = lineas.reduce((sum, line) => sum + line.precio_eur * line.unidades, 0);
    reply.total_eur = Math.round(total * 100) / 100;
  }

  console.log(`voice order stored for ${entry.companyName} (run ${runId}): ${lineas.length} lines`);
  return { status: 200, json: reply };
}

// --- routes -----------------------------------------------------------------

router.post("/call-ended", json({ limit: "64kb" }), async (req, res) => {
  const { status, json: reply } = await processCallEnded({
    authorization: req.get("authorization"),
    body: req.body,
  });
  res.status(status).json(reply);
});

router.post("/catalog-search", json({ limit: "16kb" }), async (req, res) => {
  const { status, json: reply } = await processCatalogSearch({
    authorization: req.get("authorization"),
    body: req.body,
  });
  res.status(status).json(reply);
});

router.post("/order", json({ limit: "16kb" }), async (req, res) => {
  const { status, json: reply } = await processOrder({
    authorization: req.get("authorization"),
    body: req.body,
  });
  res.status(status).json(reply);
});

export default router;
