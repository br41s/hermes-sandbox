/**
 * How many conversations each customer's chat had a day, reported to Hermes for the owner's page
 * /control/metricas (hermes_cli/bl_metrics/chats.py).
 *
 * Counts only: the day (Madrid) a conversation began and the channel it came in by. No name, text or
 * contact leaves here. A conversation is counted once, the day it was created, whoever answered it.
 *
 * On when the Hermes registry is (HERMES_REGISTRY_URL + BL_CHAT_REGISTRY_SECRET); the address is the
 * registry's with `/stats` for `/registry`. Signed as `<t>.POST.<path>.<sha256 of the body>`.
 */

import { createHash, createHmac } from "node:crypto";
import { listConversations, listInboxes } from "./chatwoot.js";
import { enabledEntries } from "./registry.js";

const DAYS = 30;
const MAX_PAGES = 80; // 25 conversations each
const DAY_MS = 24 * 60 * 60 * 1000;
const FIRST_RUN_MS = 2 * 60 * 1000;
const EVERY_MS = 3 * 60 * 60 * 1000;
const POST_TIMEOUT_MS = 15_000;

const CHANNELS = {
  "Channel::WebWidget": "web",
  "Channel::Whatsapp": "whatsapp",
  "Channel::FacebookPage": "facebook",
  "Channel::Instagram": "instagram",
};

const madridDay = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Madrid", year: "numeric", month: "2-digit", day: "2-digit" });

export function dayOf(ms) {
  return madridDay.format(new Date(ms));
}

function channelOf(inbox) {
  if (inbox?.channel_type === "Channel::TwilioSms" && inbox.medium === "whatsapp") return "whatsapp";
  return CHANNELS[inbox?.channel_type] || "other";
}

/**
 * `{ day: { channel: count } }` of one account, with an empty day for each one nobody wrote on.
 * It starts at the account's first conversation when that is inside the window, and after the last
 * day read whole when the pages run out: a day not in it was not counted.
 */
export async function countDays(accountId, { now = Date.now(), deps = { listConversations, listInboxes }, maxPages = MAX_PAGES } = {}) {
  const inboxes = new Map((await deps.listInboxes(accountId)).map((inbox) => [inbox.id, inbox]));
  const today = dayOf(now);
  const windowStart = dayOf(now - (DAYS - 1) * DAY_MS);
  const counts = {};
  let oldest = Infinity;
  let start = null;
  const seen = new Set();
  for (let page = 1; page <= maxPages && start === null; page += 1) {
    const found = await deps.listConversations(accountId, { status: "all", page, sortBy: "created_at_desc" });
    if (!found.length) {
      start = oldest === Infinity ? today : dayOf(oldest);
      break;
    }
    for (const conversation of found) {
      const at = Number(conversation.created_at) * 1000;
      if (!Number.isFinite(at)) throw new Error("conversation without created_at");
      if (seen.has(conversation.id)) continue; // one came in meanwhile and pushed the pages down
      seen.add(conversation.id);
      // The count stops at the first old one, so it is only right in this order.
      if (at > oldest) throw new Error("conversations not in creation order");
      oldest = at;
      const day = dayOf(at);
      if (day < windowStart) {
        start = windowStart;
        break;
      }
      const channel = channelOf(inboxes.get(conversation.inbox_id));
      counts[day] ??= {};
      counts[day][channel] = (counts[day][channel] || 0) + 1;
    }
  }
  // Out of pages: the oldest day seen may be cut short.
  if (start === null) start = dayOf(oldest + DAY_MS);
  const days = {};
  for (let n = DAYS - 1; n >= 0; n -= 1) {
    const day = dayOf(now - n * DAY_MS);
    if (day >= start) days[day] = counts[day] || {};
  }
  return days;
}

export function statsUrl(env = process.env) {
  const url = env.HERMES_REGISTRY_URL || "";
  return env.BL_CHAT_REGISTRY_SECRET && url.endsWith("/registry") ? url.replace(/\/registry$/, "/stats") : null;
}

// One report. Never throws; an account that cannot be read is left out, never sent as zeros.
export async function reportStats({ env = process.env, fetchImpl = fetch, now = Date.now, log = console, entries = enabledEntries(), deps } = {}) {
  const url = statsUrl(env);
  if (!url) return "off";
  const accounts = [];
  for (const entry of entries) {
    if (!entry.siteUrl || !entry.chatwootAccountId) continue;
    try {
      accounts.push({ site: entry.siteUrl, days: await countDays(entry.chatwootAccountId, { now: now(), deps }) });
    } catch (err) {
      log.error(`chat stats: account ${entry.chatwootAccountId} not counted (${err.message.slice(0, 120)})`);
    }
  }
  if (!accounts.length) return "nothing";
  try {
    const body = JSON.stringify({ accounts });
    const t = Math.floor(now() / 1000);
    const signed = `${t}.POST.${new URL(url).pathname}.${createHash("sha256").update(body).digest("hex")}`;
    const v1 = createHmac("sha256", env.BL_CHAT_REGISTRY_SECRET).update(signed).digest("hex");
    const res = await fetchImpl(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-BL-Chat-Signature": `t=${t},v1=${v1}` },
      body,
      signal: AbortSignal.timeout(POST_TIMEOUT_MS),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    log.log(`chat stats: ${accounts.length} accounts reported`);
    return "ok";
  } catch (err) {
    log.error(`chat stats: hermes did not take them (${err.message.slice(0, 120)})`);
    return "failed";
  }
}

export function startStatsReporter(env = process.env) {
  if (!statsUrl(env)) return;
  setTimeout(() => reportStats({ env }), FIRST_RUN_MS).unref();
  setInterval(() => reportStats({ env }), EVERY_MS).unref();
}
