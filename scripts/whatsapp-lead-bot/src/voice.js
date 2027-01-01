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
 * The in-call catalogue and order routes keep a little state per run so the
 * order can remember what the catalogue actually said; that state is bounded
 * and short-lived. Site lookup is stateless: it searches the saved feed.
 */

import { createHash } from "node:crypto";
import { Router, json, urlencoded } from "express";
import { findEntryByAfterDialToken, findEntryByVoiceSecret, voiceNoticeTarget } from "./registry.js";
import { fetchKnowledge, searchCatalogue } from "./knowledge.js";
import { parseCallNote, notifyCallEnded, notifyMissedCall } from "./notify.js";
import { lookupMemory, rememberCall, forgetCaller } from "./memory.js";
import { getSnapshot } from "./snapshot.js";
import { renderFacts, hasNet } from "./facts.js";
import { resolveBusinessRules } from "./business.js";
import { searchSite } from "./sitelookup.js";
import { matchFeedLines, sumLines } from "./orderprices.js";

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
const CATALOG_TIMEOUT_MS = 3000;
const CATALOG_RESULTS = 5;
const SITE_RESULTS = 3;
const MAX_QUERY = 200;
const MAX_NAME = 90;

// Order validation.
const MAX_ORDER_LINES = 30;
const MAX_UNITS = 9999;
const REF = /^[A-Za-z0-9._-]{1,64}$/;

// Missed-call emails: one per call and kind, and a ceiling per customer and hour, because the
// URL's token is all that protects the route.
const MAX_MISSED_PER_HOUR = 30;
const CALL_SID = /^CA[0-9a-f]{32}$/i;
const missedDone = new Set();
const missedSent = new Map(); // account id -> times of the last hour

export function resetVoiceStateForTests() {
  missedDone.clear();
  missedSent.clear();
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
  // Same gate as processOrder: an account that takes no orders gets no order,
  // not even one the call note read from the transcript.
  if (!takesVoiceOrders(entry)) note.orderFromTranscript = [];
  // Read before the send: a sent order is cleared from the run below.
  const order = run?.order?.lineas ?? note.orderFromTranscript;
  const forCompany = run?.order?.empresa === true;
  const result = await notifyCallEnded(voiceNoticeTarget(entry), {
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
  // Memory after the email, so a Chatwoot failure never holds the note back.
  const memory = note.forget
    ? await forgetCaller(entry, body?.caller_number)
    : await rememberCall(entry, { callerNumber: body?.caller_number, callTime: body?.call_time, note, order, forCompany });
  console.log(`voice memory ${note.forget ? "forget" : "save"}: ${memory} for ${entry.companyName} (run ${runId})`);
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
    limit: CATALOG_RESULTS,
    timeoutMs: CATALOG_TIMEOUT_MS,
  });
  // No search path, error or timeout: the agent is told to use the sample, not
  // that the catalogue is empty.
  if (!search) return { status: 200, json: { ok: true, sin_catalogo: true, resultados: [] } };

  // The site ranks whole words and plurals first (bl-site-package 1.36.4), so
  // its order is kept; the slice only guards a site that ignores `limit`.
  const products = search.products.slice(0, CATALOG_RESULTS);
  const run = runFor(runKey(entry, runId));
  const resultados = products.map((product) => {
    const ref = product?.sku ?? null;
    // Remembered by sku so a later /voice/order can trust the site's data.
    if (ref != null) run.seen.set(String(ref), product);
    const result = { ref, nombre: cutName(product?.name), disponible: product?.in_stock === true };
    if (entry.answersPricing === true && Number.isFinite(product?.price_eur)) result.precio_eur = product.price_eur;
    if (entry.answersPricing === true && hasNet(product?.price_eur_net, product?.price_eur)) result.precio_sin_iva_eur = product.price_eur_net;
    return result;
  });

  console.log(`voice catalog search for ${entry.companyName} (run ${runId}): ${resultados.length} results`);
  return { status: 200, json: { ok: true, resultados } };
}

// --- in-call site lookup ----------------------------------------------------

// Pure, exported for tests. Same authentication and run validation as
// /catalog-search, but served only from the saved feed: a live call never waits
// on the site.
export async function processSiteLookup({ authorization, body } = {}) {
  const entry = findEntryByVoiceSecret(bearerSecret(authorization));
  if (!entry) return { status: 401, json: { ok: false } };

  const runId = String(body?.run_id ?? "").trim();
  if (!RUN_ID.test(runId)) return { status: 400, json: { ok: false, error: "run_id required" } };

  const query = String(body?.q ?? "").trim();
  if (!query || query.length > MAX_QUERY) return { status: 400, json: { ok: false, error: "q required" } };

  const snapshot = getSnapshot(entry);
  if (!snapshot) return { status: 200, json: { ok: true, sin_datos: true, resultados: [] } };

  const resultados = searchSite(snapshot.feed, query, { limit: SITE_RESULTS });
  console.log(`voice site lookup for ${entry.companyName} (run ${runId}): ${resultados.length} results`);
  if (!resultados.length) return { status: 200, json: { ok: true, sin_resultado: true, resultados: [] } };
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

// Whether the account takes orders on the phone, from the same rules the
// pre-call hands Ali: the site's `takes_orders`, or the text its entry names. No
// rules at all means no orders, as the template prompt says.
function takesVoiceOrders(entry) {
  try {
    return resolveBusinessRules(entry, getSnapshot(entry)?.feed ?? null)?.takesOrders === true;
  } catch (err) {
    console.error(`voice order rules failed for ${entry.companyName}: ${err.message}`);
    return false;
  }
}

// Pure, exported for tests. The caller corrects an order by calling again, so a
// second call replaces the first; the reply tells the agent what it could not
// match against the site.
export async function processOrder({ authorization, body } = {}) {
  const entry = findEntryByVoiceSecret(bearerSecret(authorization));
  if (!entry) return { status: 401, json: { ok: false } };

  const runId = String(body?.run_id ?? "").trim();
  if (!RUN_ID.test(runId)) return { status: 400, json: { ok: false, error: "run_id required" } };

  // The tool decides, not the prompt: an account that takes no orders never
  // receives one, even if Ali calls anyway. Dograh hands this body to Ali.
  if (!takesVoiceOrders(entry)) {
    console.log(`voice order refused for ${entry.companyName} (run ${runId}): the account takes no phone orders`);
    return { status: 403, json: { ok: false, sin_pedidos: true, error: "esta empresa no toma pedidos por teléfono" } };
  }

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
  let empresa = null;
  if (body?.empresa === true || body?.empresa === "true") empresa = true;
  else if (body?.empresa === false || body?.empresa === "false") empresa = false;
  else if (body?.empresa !== undefined && body?.empresa !== null) {
    return { status: 400, json: { ok: false, error: "empresa no válida" } };
  }

  const run = runFor(runKey(entry, runId));
  const fromFeed = matchFeedLines(getSnapshot(entry)?.feed ?? null, parsed);
  const lineas = parsed.map((line, i) => {
    const site = line.ref ? run.seen.get(line.ref) : null;
    const match = fromFeed[i];
    if (!site && match) {
      const priced = entry.answersPricing === true;
      return {
        ref: match.sku,
        nombre: match.nombre,
        unidades: line.unidades,
        nota: line.nota,
        verificado: true,
        precio_eur: priced ? match.precio_eur : null,
        precio_sin_iva_eur: priced ? match.precio_sin_iva_eur : null,
        periodo: priced ? match.periodo : null,
        disponible: match.disponible,
      };
    }
    if (!site) {
      return {
        ref: line.ref || null,
        nombre: line.nombre,
        unidades: line.unidades,
        nota: line.nota,
        verificado: false,
        precio_eur: null,
        precio_sin_iva_eur: null,
        disponible: null,
      };
    }
    const price = entry.answersPricing === true && Number.isFinite(site.price_eur) ? site.price_eur : null;
    const netPrice =
      entry.answersPricing === true && hasNet(site.price_eur_net, site.price_eur) ? site.price_eur_net : null;
    return {
      ref: line.ref,
      nombre: String(site.name ?? line.nombre),
      unidades: line.unidades,
      nota: line.nota,
      verificado: true,
      precio_eur: price,
      precio_sin_iva_eur: netPrice,
      disponible: site.in_stock === true,
    };
  });

  run.order = { lineas, nombre_cliente: nombreCliente, telefono, empresa, updatedAt: new Date().toISOString() };

  const sinVerificar = lineas.filter((line) => !line.verificado).map((line) => line.nombre);
  const reply = { ok: true, lineas: lineas.length, sin_verificar: sinVerificar };
  const total = sumLines(lineas, "precio_eur");
  if (total !== null) reply.total_eur = total;
  const totalNet = sumLines(lineas, "precio_sin_iva_eur");
  if (totalNet !== null) reply.total_sin_iva_eur = totalNet;

  console.log(`voice order stored for ${entry.companyName} (run ${runId}): ${lineas.length} lines`);
  return { status: 200, json: reply };
}

// --- pre-call memory --------------------------------------------------------

// Pure, exported for tests. Dograh's pre-call fetch: it POSTs
// {event, call_inbound: {from_number, ...}} before the greeting and merges
// `initial_context` into the call. Always 200 once authenticated: no memory, no
// facts and no rules is an ordinary call, never an error the caller could hear.
// `reglas` is the account's business rules as text (`src/rules.js`).
export async function processPreCall({ authorization, body } = {}) {
  const entry = findEntryByVoiceSecret(bearerSecret(authorization));
  if (!entry) return { status: 401, json: { ok: false } };
  // Synchronous and from memory: the call starts on the facts block and the
  // business rules, never on a site round-trip. No snapshot yet is an ordinary
  // call without facts or rules.
  const snapshot = getSnapshot(entry);
  const hechos = snapshot
    ? renderFacts(snapshot.feed, { answersPricing: entry.answersPricing === true, fetchedAt: snapshot.fetchedAt })
    : "";
  let reglas = "";
  let rulesSource = "none";
  try {
    const rules = resolveBusinessRules(entry, snapshot?.feed ?? null);
    if (rules) {
      reglas = rules.text;
      rulesSource = rules.source;
    }
  } catch (err) {
    // The rules are a bonus for the call: a broken payload must never fail it.
    reglas = "";
    console.error(`voice pre-call rules failed for ${entry.companyName}: ${err.message}`);
  }
  const memory = await lookupMemory(entry, body?.call_inbound?.from_number);
  console.log(
    `voice pre-call for ${entry.companyName}: ${memory.memoria ? "memory" : "none"}, facts ${hechos ? `${Buffer.byteLength(hechos, "utf8")} bytes` : "none"}, rules ${reglas ? `${rulesSource} ${Buffer.byteLength(reglas, "utf8")} bytes` : "none"}`,
  );
  return { status: 200, json: { initial_context: { ...memory, hechos, reglas } } };
}

// --- the receptionist did not answer ----------------------------------------

const VOICEMAIL_SAY = {
  es: { language: "es-ES", greeting: "Ahora mismo no podemos atenderte. Deja tu nombre y tu mensaje después de la señal y te llamaremos.", bye: "Gracias, hemos recibido tu mensaje." },
  en: { language: "en-US", greeting: "We can't take your call right now. Please leave your name and message after the tone and we'll call you back.", bye: "Thank you, we have received your message." },
};

const twiml = (body) => `<?xml version="1.0" encoding="UTF-8"?><Response>${body}</Response>`;

function mayNotifyMissed(entry, key) {
  if (missedDone.has(key)) return false;
  const now = Date.now();
  const recent = (missedSent.get(entry.chatwootAccountId) ?? []).filter((at) => now - at < 60 * 60 * 1000);
  if (recent.length >= MAX_MISSED_PER_HOUR) return false;
  missedDone.add(key);
  if (missedDone.size > MAX_DONE) missedDone.delete(missedDone.values().next().value);
  missedSent.set(entry.chatwootAccountId, [...recent, now]);
  return true;
}

// Only Twilio's own recording address goes into an email, never whatever a request carries.
function twilioRecordingUrl(value) {
  try {
    const url = new URL(String(value ?? ""));
    const ok = url.protocol === "https:" && url.hostname === "api.twilio.com" && !url.port && !url.username;
    return ok && /^\/2010-04-01\/Accounts\/AC[0-9a-f]{32}\/Recordings\/RE[0-9a-f]{32}$/i.test(url.pathname) ? `${url.origin}${url.pathname}.mp3` : null;
  } catch {
    return null;
  }
}

// Pure, exported for tests. Twilio calls it (the `action` of the customer's <Dial>) when the leg
// to the receptionist ends, and again with the recording. An answered call just hangs up; any
// other one gets the voicemail, and the customer an email.
export async function processAfterDial({ token, lang, body, recorded = false } = {}) {
  const entry = findEntryByAfterDialToken(token);
  if (!entry) return { status: 404, xml: twiml("<Hangup/>") };
  const language = lang === "en" ? "en" : "es";
  const say = (key) => `<Say language="${VOICEMAIL_SAY[language].language}">${VOICEMAIL_SAY[language][key]}</Say>`;
  const callSid = CALL_SID.test(body?.CallSid ?? "") ? body.CallSid : null;
  const details = { callerNumber: body?.From, calledNumber: body?.To };

  if (recorded) {
    const recordingUrl = twilioRecordingUrl(body?.RecordingUrl);
    if (callSid && recordingUrl && mayNotifyMissed(entry, `${callSid}:recording`)) {
      await notifyMissedCall(voiceNoticeTarget(entry), { ...details, recordingUrl, durationSeconds: body?.RecordingDuration });
    }
    return { status: 200, xml: twiml(`${say("bye")}<Hangup/>`) };
  }

  const status = String(body?.DialCallStatus ?? "");
  // `canceled`: the caller hung up while it rang; there is nobody left to talk to.
  if (["completed", "answered", "canceled"].includes(status)) return { status: 200, xml: twiml("<Hangup/>") };
  console.log(`voice line not answered for ${entry.companyName} (${/^[a-z-]{1,20}$/.test(status) ? status : "unknown"})`);
  // Not awaited: the caller is on the line, and the email never throws.
  if (callSid && mayNotifyMissed(entry, `${callSid}:missed`)) void notifyMissedCall(voiceNoticeTarget(entry), details);
  const action = `/voice/after-dial/${token}/recording?l=${language}`;
  return { status: 200, xml: twiml(`${say("greeting")}<Record action="${action}" maxLength="120" timeout="5" playBeep="true"/><Hangup/>`) };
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

router.post("/site-lookup", json({ limit: "16kb" }), async (req, res) => {
  const { status, json: reply } = await processSiteLookup({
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

router.post("/pre-call", json({ limit: "16kb" }), async (req, res) => {
  const { status, json: reply } = await processPreCall({
    authorization: req.get("authorization"),
    body: req.body,
  });
  res.status(status).json(reply);
});

for (const recorded of [false, true]) {
  router.post(`/after-dial/:token${recorded ? "/recording" : ""}`, urlencoded({ extended: false, limit: "16kb" }), async (req, res) => {
    const { status, xml } = await processAfterDial({ token: req.params.token, lang: req.query.l, body: req.body, recorded });
    res.status(status).type("text/xml").send(xml);
  });
}

export default router;
