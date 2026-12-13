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
 * Leave it unset for a business that quotes per job.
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
 * "biglobster"); its text is the business rules shared with the voice
 * receptionist and goes into every prompt for this account. A missing file
 * stops the service at startup (`src/business.js`).
 *
 * MVP storage: a single JSON blob, loaded once at startup. No hot-reload,
 * no database -- restart the service to pick up a new/changed customer
 * entry. This matches the project's "no new infra unless it earns it"
 * default: at pilot scale (a handful of customers) a flat file is not a
 * bottleneck, and it keeps the bot service from needing its own database
 * on top of Chatwoot's.
 *
 * Three sources, checked in order:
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
 *
 * Revisit with a real store once onboarding a customer needs to happen
 * without a deploy.
 */

import { readFileSync } from "node:fs";
import { createHash, timingSafeEqual } from "node:crypto";

// A voice secret identifies the customer, so it must be long enough to be a
// secret and not a label. Anything shorter is ignored as if unconfigured.
const MIN_VOICE_SECRET = 32;

let registry = null;

export function loadRegistry(path = process.env.REGISTRY_PATH || "./registry.json") {
  const base64Json = process.env.REGISTRY_JSON_BASE64;
  if (base64Json) {
    try {
      registry = JSON.parse(Buffer.from(base64Json, "base64").toString("utf8"));
      return registry;
    } catch (err) {
      throw new Error(`Failed to parse REGISTRY_JSON_BASE64: ${err.message}`);
    }
  }
  const inlineJson = process.env.REGISTRY_JSON;
  if (inlineJson) {
    try {
      registry = JSON.parse(inlineJson);
      return registry;
    } catch (err) {
      throw new Error(`Failed to parse REGISTRY_JSON: ${err.message}`);
    }
  }
  try {
    const raw = readFileSync(path, "utf8");
    registry = JSON.parse(raw);
  } catch (err) {
    throw new Error(`Failed to load registry from ${path}: ${err.message}`);
  }
  return registry;
}

export function getRegistryEntry(chatwootAccountId) {
  if (registry === null) loadRegistry();
  const entry = registry[String(chatwootAccountId)];
  if (!entry || entry.enabled === false) return null;
  return entry;
}

export function registrySize() {
  if (registry === null) loadRegistry();
  return Object.values(registry).filter((e) => e.enabled !== false).length;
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
