/**
 * account_id -> { chatwootAccountId, siteUrl, knowledgeUrl, knowledgeToken, openrouterApiKey,
 * alertEmail, companyName, enabled, answersPricing } lookup.
 *
 * `knowledgeUrl` (optional): where the knowledge payload lives when the
 * customer's site is not bl-site (WordPress, ...): Hermes's
 * `https://<hermes>/api/bl/knowledge?client=<profile>`, which builds the same
 * payload from the customer's own site (ops/chat-assistant-wordpress.md).
 * `knowledgeToken` is then that profile's CHAT_KNOWLEDGE_TOKEN, and `siteUrl`
 * stays the customer's site, the only one a reply may link to. Unset: the
 * bl-site site's own `<siteUrl>/api/knowledge`, as always.
 *
 * `answersPricing: true` means the site publishes its prices and its
 * /api/knowledge carries them (products with price_eur/price_usd), so the
 * bot may quote them and a pricing question does not escalate on its own.
 * Leave it unset for a business that quotes per job. Hermes serves it as true
 * for every customer it set up (an explicit false stays): with no price in the
 * site's data the chat still hands a price question over (`src/webhook.js`).
 *
 * `webhookSecret` (optional): the secret in this account's Agent Bot
 * outgoing URL (`?secret=...`). With it set, webhooks naming this account
 * are accepted with this secret only; without it, WEBHOOK_SHARED_SECRET.
 *
 * `agentBotToken` (optional): the access token of this account's own Agent
 * Bot (Chatwoot scopes bots to one account; create one per customer with the
 * platform API, same webhook URL). Without it CHATWOOT_AGENT_BOT_TOKEN is used.
 *
 * `openrouterApiKey` (required for the bot to answer): the customer's own
 * OpenRouter key (BYOK, CEO 2026-12-11). Every model call for this account
 * uses it; there is no shared key. Without it the bot cannot answer: each
 * conversation is handed to a person and escalation_detail says the key is
 * missing. Ask the customer to enable zero data retention / no training on
 * their OpenRouter account too (the request also sends data_collection: deny).
 *
 * `alertEmail` (optional): where handoff and follow-up alerts are emailed
 * (Brevo SMTP, BREVO_SMTP_USER / BREVO_SMTP_PASSWORD). A comma-separated list
 * is allowed. The team also gets Chatwoot's own app notifications.
 *
 * `telegram: { chatId, threadId }` (optional, BigLobster's own account ONLY):
 * the shared bot (TELEGRAM_BOT_TOKEN) also posts the alert into that chat /
 * forum topic. Never set it for a customer: Telegram would become an
 * undeclared sub-processor of their visitors' data (CEO 2026-12-11).
 *
 * `voiceWebhookSecret` (optional): the Bearer secret the voice receptionist
 * (Dograh) sends to `POST /voice/call-ended`. It identifies the customer:
 * each customer gets its own. At least 32 characters; shorter values are
 * ignored.
 *
 * `voiceMemory: true` (optional, voice customers only): per-phone memory. Each
 * call leaves a private `[voz]` note on the caller's Chatwoot contact, and
 * `POST /voice/pre-call` reads them back for the next call (`src/memory.js`).
 * Off unless set: the customer is the controller and must have agreed to it.
 * «Olvida mis datos» clears the notes whether it is set or not.
 *
 * `businessRules` (optional): the stem of a file in `negocio/` (e.g.
 * "biglobster"), the fallback while BigLobster and Shoroban move to their
 * panels: the account has business rules when its own site publishes them
 * (`knowledge.business_rules`), or else from the `negocio/` file named here.
 * The text is shared with the voice receptionist and goes into every prompt
 * for this account. A missing file stops the service at startup
 * (`src/business.js`).
 *
 * `weeklyDigest` (boolean, optional, default true): `false` stops the Monday
 * "what changed on your website" email for that customer.
 *
 * `voiceLive` (boolean, optional, default true): `false` while the customer's
 * receptionist has no phone number yet. The customer then gets no notice about
 * it: no weekly digest, and the website-data failure alert and the end-of-call
 * notes (with any order) go to BigLobster (`DIGEST_PREVIEW_ACCOUNT`, default "2")
 * instead of the customer. Chat handoffs are not affected.
 *
 * Two registries, merged into the one requests read:
 *
 * - The LOCAL registry (below), loaded once at startup: BigLobster's own
 *   account (the only one with `telegram`) and any hand-made entry. A change
 *   here is still a restart.
 * - HERMES's registry: every customer the connect flow provisioned
 *   (hermes_cli/bl_chat_registry.py, Contract 1 of
 *   tasks/site-launch-step8-chat-design.md). With HERMES_REGISTRY_URL and
 *   BL_CHAT_REGISTRY_SECRET set, it is fetched at start and every
 *   REGISTRY_REFRESH_SECONDS (default 60), signed with
 *   `X-BL-Chat-Signature: t=<unix s>,v1=<hex HMAC-SHA256 of "<t>.GET.<path>">`.
 *   A new customer needs no restart. The body may also carry `rules`,
 *   BigLobster's own text edited on Hermes's page /reglas (`src/business.js`).
 *
 * The local registry wins for any account id it holds. Hermes's entries carry
 * no chatwootAccountId (the account id is their key), so the merge fills it in
 * from the key: the knowledge cache is keyed on it. A Hermes entry naming a
 * businessRules file missing from the image is left out. On any fetch error,
 * or a body that does not parse, the last good merged registry stays and only
 * the error class is logged: never an entry, never a key. Requests never wait
 * on a refresh; they read whatever registry is current.
 *
 * Local sources, checked in order:
 *
 * 1. REGISTRY_JSON_BASE64 -- the registry content as base64-encoded JSON.
 *    This is the one that actually works on Zeabur: its `variable env`
 *    .env-file loader silently strips double quotes from values, which
 *    corrupts raw JSON (found live -- {"a":"b"} became {a:b} in the
 *    running container, breaking JSON.parse). Base64's alphabet has no
 *    quote/comma/brace characters for any such loader to mangle.
 * 2. REGISTRY_JSON -- raw JSON string. Kept for environments that don't
 *    have that quote-stripping problem (e.g. a plain shell export).
 * 3. REGISTRY_PATH -- a file on disk, for local dev convenience.
 */

import { readFileSync } from "node:fs";
import { createHash, createHmac, timingSafeEqual } from "node:crypto";
import { loadBusinessRules, setPanelRules } from "./business.js";

// A voice secret identifies the customer, so it must be long enough to be a
// secret and not a label. Anything shorter is ignored as if unconfigured.
const MIN_VOICE_SECRET = 32;
// Hermes refuses a shorter BL_CHAT_REGISTRY_SECRET, so the bot does not try.
const MIN_REGISTRY_SECRET = 32;
const DEFAULT_REFRESH_SECONDS = 60;
const MIN_REFRESH_SECONDS = 10;
const FETCH_TIMEOUT_MS = 10_000;

let localRegistry = null; // REGISTRY_JSON_BASE64 / REGISTRY_JSON / file
let hermesEntries = {}; // last good entries from Hermes, chatwootAccountId filled in
let hermesVersion = null;
let lastFailure = null; // error class of the last failed fetch; null once one succeeds
let lastOkAt = null;
let registry = null; // the merged view every request reads
let refreshTimer = null;
let refreshing = false;

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function readLocalRegistry(path) {
  const base64Json = process.env.REGISTRY_JSON_BASE64;
  if (base64Json) {
    try {
      return JSON.parse(Buffer.from(base64Json, "base64").toString("utf8"));
    } catch (err) {
      throw new Error(`Failed to parse REGISTRY_JSON_BASE64: ${err.message}`);
    }
  }
  const inlineJson = process.env.REGISTRY_JSON;
  if (inlineJson) {
    try {
      return JSON.parse(inlineJson);
    } catch (err) {
      throw new Error(`Failed to parse REGISTRY_JSON: ${err.message}`);
    }
  }
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch (err) {
    throw new Error(`Failed to load registry from ${path}: ${err.message}`);
  }
}

// Hermes's entries first, then the local ones over them: local wins per account id.
export function mergeRegistries(local, hermes) {
  return { ...hermes, ...local };
}

export function loadRegistry(path = process.env.REGISTRY_PATH || "./registry.json") {
  localRegistry = readLocalRegistry(path);
  registry = mergeRegistries(localRegistry, hermesEntries);
  return registry;
}

// Hermes's body checked against Contract 1, or null. An entry naming a
// businessRules file this image lacks is left out and its id returned in
// `skipped`, so one bad entry cannot fail a visitor's message later.
function parseHermesBody(body) {
  if (!isPlainObject(body) || typeof body.version !== "string" || !isPlainObject(body.entries)) return null;
  const entries = {};
  const skipped = [];
  for (const [id, entry] of Object.entries(body.entries)) {
    if (!/^[1-9][0-9]{0,11}$/.test(id) || !isPlainObject(entry)) return null;
    if (entry.businessRules) {
      try {
        loadBusinessRules(entry.businessRules);
      } catch {
        skipped.push(id);
        continue;
      }
    }
    entries[id] = { ...entry, chatwootAccountId: Number(id) };
  }
  return { version: body.version, entries, rules: body.rules, skipped };
}

function errorClass(err) {
  if (err && err.httpStatus) return `HTTP ${err.httpStatus}`;
  return (err && err.name) || "Error";
}

function failure(name) {
  return Object.assign(new Error(name), { name });
}

// One fetch from Hermes. Never throws: on any failure the last good registry
// stays. Logs only counts, a version prefix, account ids and error classes --
// never an entry, a key, the secret or a message that could quote them.
export async function refreshHermesRegistry({ env = process.env, fetchImpl = fetch, now = Date.now, log = console } = {}) {
  const url = env.HERMES_REGISTRY_URL;
  const secret = env.BL_CHAT_REGISTRY_SECRET || "";
  if (!url || !secret) return "off";
  try {
    if (registry === null) loadRegistry();
    if (secret.length < MIN_REGISTRY_SECRET) throw failure("SecretTooShort");
    const t = Math.floor(now() / 1000);
    const path = new URL(url).pathname;
    const v1 = createHmac("sha256", secret).update(`${t}.GET.${path}`).digest("hex");
    const res = await fetchImpl(url, {
      method: "GET",
      headers: { "X-BL-Chat-Signature": `t=${t},v1=${v1}`, Accept: "application/json" },
      cache: "no-store",
      signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    });
    if (!res.ok) throw Object.assign(new Error("bad status"), { httpStatus: res.status });
    const parsed = parseHermesBody(await res.json());
    if (!parsed) throw failure("InvalidRegistryBody");
    lastOkAt = new Date(now()).toISOString();
    if (lastFailure) log.log("registry: hermes fetch recovered");
    lastFailure = null;
    if (parsed.version !== hermesVersion) {
      for (const id of parsed.skipped) log.warn(`registry: hermes entry ${id} skipped: its businessRules file is not in this image`);
      for (const name of setPanelRules(parsed.rules)) log.warn(`registry: rules of ${JSON.stringify(name.slice(0, 40))} from hermes ignored; the file stays`);
      hermesEntries = parsed.entries;
      hermesVersion = parsed.version;
      registry = mergeRegistries(localRegistry, hermesEntries);
      log.log(`registry: ${Object.keys(hermesEntries).length} hermes entries (version ${hermesVersion.slice(0, 8)})`);
    }
    return "ok";
  } catch (err) {
    const cls = errorClass(err);
    // Once per change of failure, not once a minute for as long as it lasts.
    if (cls !== lastFailure) log.error(`registry: hermes fetch failed (${cls}); keeping the last good registry`);
    lastFailure = cls;
    return "failed";
  }
}

export function refreshSeconds(env = process.env) {
  const n = Number(env.REGISTRY_REFRESH_SECONDS);
  return Number.isFinite(n) && n >= MIN_REFRESH_SECONDS ? n : DEFAULT_REFRESH_SECONDS;
}

// Background refresh. One fetch at a time; requests never wait for it.
export function startRegistryRefresher(env = process.env, log = console) {
  const url = Boolean(env.HERMES_REGISTRY_URL);
  const secret = Boolean(env.BL_CHAT_REGISTRY_SECRET);
  if (url !== secret) log.warn("registry: set both HERMES_REGISTRY_URL and BL_CHAT_REGISTRY_SECRET; hermes registry off");
  if (!url || !secret || refreshTimer) return;
  refreshTimer = setInterval(() => {
    if (refreshing) return;
    refreshing = true;
    refreshHermesRegistry({ env, log }).finally(() => {
      refreshing = false;
    });
  }, refreshSeconds(env) * 1000);
  refreshTimer.unref();
}

// For /health: no entry content, no keys.
export function hermesRegistryState(env = process.env) {
  return {
    configured: Boolean(env.HERMES_REGISTRY_URL && env.BL_CHAT_REGISTRY_SECRET),
    entries: Object.keys(hermesEntries).length,
    version: hermesVersion ? hermesVersion.slice(0, 8) : null,
    lastOkAt,
    lastFailure,
  };
}

export function _resetHermesRegistryForTests() {
  setPanelRules(null);
  hermesEntries = {};
  hermesVersion = null;
  lastFailure = null;
  lastOkAt = null;
  registry = localRegistry ? mergeRegistries(localRegistry, {}) : null;
}

export function getRegistryEntry(chatwootAccountId) {
  if (registry === null) loadRegistry();
  const entry = registry[String(chatwootAccountId)];
  if (!entry || entry.enabled === false) return null;
  return entry;
}

export function enabledEntries() {
  if (registry === null) loadRegistry();
  return Object.values(registry).filter((e) => e && e.enabled !== false);
}

export function registrySize() {
  return enabledEntries().length;
}

// False while the receptionist has no number: the customer is not told about it yet.
export function voiceLive(entry) {
  return entry?.voiceLive !== false;
}

// Where BigLobster's own notices go (the digest preview, alerts for customers not yet live).
// Local registry only: an entry from Hermes (connect page) must never receive them.
export function biglobsterNoticeEntry() {
  if (registry === null) loadRegistry();
  const entry = localRegistry?.[String(process.env.DIGEST_PREVIEW_ACCOUNT || "2")];
  return entry && entry.enabled !== false ? entry : null;
}

// Who hears about the receptionist: the customer once live, BigLobster before. The customer's
// name and settings stay; only the email and Telegram recipients change. Without a BigLobster
// entry nobody is notified, never the customer.
export function voiceNoticeTarget(entry) {
  if (voiceLive(entry)) return entry;
  const bl = biglobsterNoticeEntry();
  return { ...entry, alertEmail: bl?.alertEmail ?? null, telegram: bl?.telegram ?? null };
}

// What identifies the customer in the URL their phone line calls when the receptionist did not
// answer (`/voice/after-dial/<token>`). Derived, so the voice secret itself never sits in a URL.
// Same value as `after_dial_url` in hermes_cli/bl_connect/voice.py.
export function afterDialToken(secret) {
  return createHmac("sha256", secret).update("after-dial").digest("hex").slice(0, 40);
}

export function findEntryByAfterDialToken(token) {
  if (typeof token !== "string" || !/^[0-9a-f]{40}$/.test(token)) return null;
  const wanted = digest(token);
  return voiceEntries().find((entry) => timingSafeEqual(wanted, digest(afterDialToken(entry.voiceWebhookSecret)))) ?? null;
}

// Enabled entries that have a voice receptionist (a valid voiceWebhookSecret).
export function voiceEntries() {
  if (registry === null) loadRegistry();
  return Object.values(registry).filter(
    (e) => e && e.enabled !== false && typeof e.voiceWebhookSecret === "string" && e.voiceWebhookSecret.length >= MIN_VOICE_SECRET,
  );
}

function digest(s) {
  return createHash("sha256").update(s).digest();
}

// The voice receptionist presents one secret per customer, so the registry is
// the only way to tell whose call this is. Digests first: timingSafeEqual needs
// equal lengths, and hashing keeps the comparison from leaking the length.
export function findEntryByVoiceSecret(secret) {
  if (typeof secret !== "string" || secret.length < MIN_VOICE_SECRET) return null;
  if (registry === null) loadRegistry();
  const wanted = digest(secret);
  for (const entry of Object.values(registry)) {
    if (!entry || entry.enabled === false) continue;
    const configured = entry.voiceWebhookSecret;
    if (typeof configured !== "string" || configured.length < MIN_VOICE_SECRET) continue;
    if (timingSafeEqual(wanted, digest(configured))) return entry;
  }
  return null;
}
