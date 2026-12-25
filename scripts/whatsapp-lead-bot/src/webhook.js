/**
 * Chatwoot AgentBot webhook receiver.
 *
 * Chatwoot AgentBot webhooks are NOT HMAC-signed (constraint from the
 * implementation brief) -- the shared secret in WEBHOOK_SHARED_SECRET,
 * checked in constant time, is the only authentication. Reject anything
 * that doesn't present it, before looking at the body at all.
 *
 * The single guard in `shouldProcess` -- text, incoming, pending status,
 * known account -- is what prevents the bot from ever talking over a
 * human. It is checked once here on the webhook snapshot, and checked
 * AGAIN against a fresh Chatwoot read immediately before sending (see
 * `processTurn`), because the webhook's status field can be stale by the
 * time an OpenRouter round trip finishes.
 */

import { Router, json } from "express";
import { timingSafeEqual, createHash } from "node:crypto";
import { getRegistryEntry } from "./registry.js";
import { resolveBusinessRules } from "./business.js";
import { fetchKnowledge, searchCatalogue } from "./knowledge.js";
import { getAssistantReply } from "./assistant.js";
import { hasPublishedPrices } from "./facts.js";
import { decideHandoff, messageRequestsHuman, requestedHumanLanguage, smallTalkLanguage } from "./policy.js";
import { notifyHandoff, notifyChatOrder, notifyChatLead, conversationUrl } from "./notify.js";
import { handoffExpired, handoffTtlMs } from "./handoff.js";
import * as chatwoot from "./chatwoot.js";
import { maskPhone, redactBody } from "./redact.js";

const router = Router();

// Fixed, non-model-generated visitor-facing strings. These bypass the LLM
// entirely (that's the point -- a malformed/hallucinating model can't
// corrupt them), so they can't rely on the model's own detected_language
// for anything except the safe-escalation reply, which does have one
// available. Spanish is the fallback when no language signal exists at
// all (e.g. OpenRouter never got called). Extend only when a real account
// needs a third language -- see the note on SENSITIVE_TOPIC_PATTERNS in
// policy.js for the same policy.
const SAFE_ESCALATION_REPLY = {
  es: "No tengo información suficiente para responderte con seguridad. Se lo paso a una persona para que continúe contigo aquí.",
  en: "I don't have enough information to answer that safely. I'm handing this over to a person to continue with you here.",
};

// Appended to the model's own reply when the escalation is a *qualified
// lead*: the visitor got a real answer and is being handed to a person --
// the "not enough information" text would be false there. One message
// still (cost rule): reply + blank line + this.
const LEAD_HANDOFF_NOTICE = {
  es: "Te paso con una persona del equipo para que siga contigo aquí.",
  en: "I'm passing you to a person on the team to continue with you here.",
};

const HUMAN_REQUEST_REPLY = {
  es: "Claro. Te paso con una persona del equipo para que siga contigo aquí.",
  en: "Of course. I'm passing you to a person on the team to continue with you here.",
};

// Worded to fit a "hola" and a "gracias" alike, and it still says it is an AI
// in case this is the bot's first message in the conversation.
const SMALL_TALK_REPLY = {
  es: "Soy el asistente de inteligencia artificial de esta web. Cuando quieras, dime en qué puedo ayudarte.",
  en: "I'm this website's AI assistant. Whenever you're ready, tell me how I can help.",
};

// AI Act art. 50(1), in force since 2 Aug 2026: the visitor must know from the
// first message that they are talking to an AI. The system prompt asks for it,
// but a prompt is a request, not a guarantee, so the first reply the bot sends
// in a conversation is checked here and the disclosure is prepended when the
// model left it out. Later turns are untouched.
const AI_DISCLOSURE = {
  es: "Soy el asistente de inteligencia artificial de esta web.",
  en: "I'm this website's AI assistant.",
};
// Fail-closed: only our own fixed sentence counts as the disclosure. A keyword
// check would pass a reply like "sí, usamos IA" that never says the visitor is
// talking to one. The system prompt tells the model not to introduce itself,
// so the sentence is not said twice.
const OWN_DISCLOSURES = Object.values(AI_DISCLOSURE);

// Pure, exported for testing.
export function withAiDisclosure(text, lang, isFirstBotMessage) {
  const body = String(text || "");
  if (!isFirstBotMessage || OWN_DISCLOSURES.some((d) => body.trimStart().startsWith(d))) return text;
  return `${AI_DISCLOSURE[lang] || AI_DISCLOSURE.es} ${body}`;
}

// Pure, exported for testing. bot_turn_count is a conversation attribute the
// widget SDK could also write, so anything but a positive integer counts as
// "no bot message yet" and the disclosure goes out.
export function isFirstBotTurn(turnCount) {
  return !(Number.isInteger(turnCount) && turnCount > 0);
}

// Pure, exported for testing: what a small-talk turn sends. The model's reply
// when it answered normally. If it gave up or failed, its text says it cannot
// help, which is wrong for a greeting, so a fixed reply takes its place, in the
// same shape as a model answer so the normal reply path needs no special case.
export function smallTalkOutput(modelOutput, lang) {
  if (modelOutput?.answer_status === "answered" && !modelOutput.handoff?.required) return modelOutput;
  return {
    reply: SMALL_TALK_REPLY[lang],
    answer_status: "answered",
    detected_language: lang,
    lead: { name: null, email: null, need: null },
    handoff: { required: false, reason: null },
    order: null,
    orderError: null,
  };
}

// Pure, exported for testing: the one-line summary stored on the conversation
// for the team. Capped so a long order cannot bloat the attribute.
export function orderSummary(order) {
  return (order?.lineas || [])
    .map((line) => `${line.unidades} × ${line.nombre}`)
    .join("; ")
    .slice(0, 500);
}

const NOTICE_ATTRIBUTES = ["order_key", "order_at", "order_summary", "lead_notified_at"];

// Returns { attributes, notice } where notice is null, { kind: "order", corrected } or { kind: "lead" }.
// Accounts without written business rules get nothing here: their chats behave
// exactly as before. For the rest, a new or corrected order is announced once
// per distinct order, and an interested lead is announced once per conversation
// without changing who owns it -- the assistant keeps the chat.
export function chatNoticeUpdate({ followsBusinessRules, modelOutput, existingAttributes, now }) {
  const attrs = existingAttributes || {};
  if (!followsBusinessRules) return { attributes: {}, notice: null };
  // Chatwoot's custom_attributes write REPLACES the whole hash (v4.17, unless
  // `merge` is sent), so the keys that stop a repeat notice are carried on
  // every write, or the next turn would wipe them and announce again.
  const kept = {};
  for (const name of NOTICE_ATTRIBUTES) {
    if (attrs[name] != null) kept[name] = attrs[name];
  }
  if (modelOutput?.order) {
    const key = createHash("sha256").update(JSON.stringify(modelOutput.order)).digest("hex").slice(0, 16);
    if (attrs.order_key === key) return { attributes: kept, notice: null };
    return {
      attributes: {
        ...kept,
        order_key: key,
        order_at: now.toISOString(),
        order_summary: orderSummary(modelOutput.order),
        lead_notified_at: attrs.lead_notified_at || now.toISOString(),
      },
      notice: { kind: "order", corrected: Boolean(attrs.order_key) },
    };
  }
  if (modelOutput?.lead?.need && !attrs.lead_notified_at) {
    return {
      attributes: { ...kept, lead_notified_at: now.toISOString() },
      notice: { kind: "lead" },
    };
  }
  return { attributes: kept, notice: null };
}

// Pure, exported for testing: the single outbound message for an
// escalation. A qualified lead with a valid model reply gets that reply
// plus the handoff notice; every other reason (cannot answer, invalid
// output, sensitive topic, turn cap, visitor asked for a person...) gets
// the fixed safe reply, because in those cases the model's text is exactly
// what must not go out.
export function escalationMessage({ reason, modelOutput, lang }) {
  const code = SAFE_ESCALATION_REPLY[lang] ? lang : "es";
  if (reason === "lead_qualified" && modelOutput?.reply) {
    return `${modelOutput.reply}\n\n${LEAD_HANDOFF_NOTICE[code]}`;
  }
  if (reason === "visitor_requested_human") {
    // They asked for a person: "I don't have enough information" is the
    // wrong sentence to answer that with.
    return HUMAN_REQUEST_REPLY[code];
  }
  return SAFE_ESCALATION_REPLY[code];
}

// No model call happens on this path (see handleUnsupportedMedia below),
// so there is no detected_language to key off of -- sent bilingually in
// one message rather than guessing, which still respects the
// one-outbound-message-per-turn cost rule.
const UNSUPPORTED_MEDIA_REPLY =
  "He recibido tu archivo. Ahora mismo solo puedo leer mensajes de texto, así que voy a pasarle esto a una persona para que lo revise.\n\nI've received your file. Right now I can only read text messages, so I'm passing this along to a person to review.";

// Chatwoot message_created webhook retries -- dedupe on the message id so
// a retry never produces a second reply. Bounded in-memory set: this
// service is stateless-restart-tolerant by design (a lost dedupe entry on
// restart just risks one duplicate reply in the rare restart-mid-retry
// window, not a crash or a wrong recipient), so a DB isn't justified here.
const seenMessageIds = new Set();
const MAX_SEEN = 5000;
function alreadyProcessed(messageId) {
  if (seenMessageIds.has(messageId)) return true;
  seenMessageIds.add(messageId);
  if (seenMessageIds.size > MAX_SEEN) {
    const first = seenMessageIds.values().next().value;
    seenMessageIds.delete(first);
  }
  return false;
}

function secretMatches(presented, configured) {
  if (!configured) return false; // never accept an unconfigured secret
  const a = Buffer.from(presented || "");
  const b = Buffer.from(configured);
  if (a.length !== b.length) return false;
  return timingSafeEqual(a, b);
}

// The secret is bound to the account the payload names: an account whose
// registry entry carries its own `webhookSecret` (its Agent Bot's outgoing
// URL carries it) is accepted with that secret only, never with the shared
// one -- otherwise a leaked shared secret would let a forged webhook act in
// every account, with every account's bot token. Accounts without one keep
// WEBHOOK_SHARED_SECRET. Exported for tests.
export function expectedSecretFor(accountId) {
  const entry = accountId != null ? getRegistryEntry(accountId) : null;
  return entry?.webhookSecret || process.env.WEBHOOK_SHARED_SECRET || "";
}

// Chatwoot's Agent Bot "outgoing_url" is configured as a plain URL with no
// documented way to attach a custom Authorization header, so the shared
// secret is accepted either way: as a query param (?secret=..., put
// directly in the outgoing_url Chatwoot is configured with -- this is the
// one guaranteed to work) or as a Bearer header (kept for any deployment
// that can set one). Exported and pure so both paths are testable without
// a full Express request.
export function resolvePresentedSecret(authHeader, querySecret) {
  const header = authHeader || "";
  if (header.startsWith("Bearer ")) return header.slice(7);
  return header || querySecret || "";
}

// "en-US" / "es" / "pt-BR" -> "en" / "es" / "pt"; null when absent. Pure,
// exported for testing. Only the languages SAFE_ESCALATION_REPLY knows
// matter downstream -- anything else falls back to Spanish there.
export function languageFromBrowser(browserLanguage) {
  if (typeof browserLanguage !== "string") return null;
  const code = browserLanguage.trim().toLowerCase().split(/[-_]/)[0];
  return /^[a-z]{2}$/.test(code) ? code : null;
}

// Pure decision, exported for testing: given a webhook payload, should
// this event be handed to the AI pipeline at all?
export function shouldProcess(payload) {
  if (payload?.event !== "message_created") return { process: false, reason: "wrong_event" };
  const messageType = payload?.message_type;
  if (messageType !== "incoming" && messageType !== 0) {
    return { process: false, reason: "not_incoming" };
  }
  if (payload?.content_type && payload.content_type !== "text") {
    return { process: false, reason: "unsupported_media" };
  }
  if (payload?.conversation?.status !== "pending") {
    return { process: false, reason: "not_bot_owned" };
  }
  return { process: true, reason: null };
}

// Route-scoped body parser so this router is mountable standalone without
// relying on server.js to have applied one globally first.
router.post("/", json(), async (req, res) => {
  const presented = resolvePresentedSecret(req.headers.authorization, req.query.secret);
  if (!secretMatches(presented, expectedSecretFor(req.body?.account?.id))) {
    // Logged: the first live delivery vanished without a trace because every
    // early-exit here was silent. Keys only -- never the secret or the body.
    console.warn(
      `webhook rejected: bad or missing secret (auth header: ${req.headers.authorization ? "present" : "absent"}, query secret: ${req.query.secret ? "present" : "absent"})`,
    );
    return res.status(401).json({ error: "unauthorized" });
  }

  const payload = req.body;

  // Acknowledge immediately -- never make Chatwoot's webhook delivery
  // wait on an OpenRouter round trip. Everything after this point is
  // fire-and-forget from Chatwoot's perspective.
  res.status(200).json({ received: true });

  try {
    await handleWebhookEvent(payload);
  } catch (err) {
    console.error(`webhook processing failed: ${err.message}`);
  }
});

// Pure, exported for testing. `payload.id` is only a message id on
// message_created; on conversation_updated / webwidget_triggered it is the
// conversation's. Deduping every event by bare id let a conversation's own
// updates poison the seen-set, so a visitor message whose id happened to
// equal a conversation id was dropped as a "duplicate" and never answered
// (the likeliest cause of the unanswered first live widget turn on
// 2026-10-13: the logs of that build did not record drops yet).
export function dedupeKey(payload) {
  if (payload?.event !== "message_created" || payload?.id == null) return null;
  return payload.id;
}

export async function handleWebhookEvent(payload) {
  const messageId = dedupeKey(payload);
  if (messageId != null && alreadyProcessed(messageId)) {
    console.log(`webhook ignored: duplicate delivery of message ${messageId}`);
    return;
  }

  const { process: shouldRun, reason } = shouldProcess(payload);
  if (!shouldRun) {
    // One line per drop with the fields the decision was made on -- enough to
    // see a payload-shape mismatch from the logs alone, without any content.
    console.log(
      `webhook ignored: ${reason} (event=${payload?.event} message_type=${payload?.message_type} content_type=${payload?.content_type} conversation=${payload?.conversation?.id} status=${payload?.conversation?.status} id=${payload?.id})`,
    );
    if (reason === "unsupported_media") {
      await handleUnsupportedMedia(payload).catch((err) =>
        console.error(`failed to handle unsupported media: ${err.message}`),
      );
    }
    if (reason === "not_bot_owned" && payload?.conversation?.status === "open") {
      await maybeReclaim(payload).catch((err) =>
        console.error(`reclaim check failed for conversation ${payload?.conversation?.id}: ${err.message}`),
      );
    }
    return;
  }

  await processTurn(payload);
}

// A visitor wrote into a conversation a person owns. If that person (or
// anyone) has been silent for longer than the handoff TTL, the handoff has
// expired: take the conversation back and answer. See handoff.js.
async function maybeReclaim(payload) {
  const accountId = payload?.account?.id;
  const conversationId = payload?.conversation?.id;
  if (!accountId || !conversationId || !getRegistryEntry(accountId)) return;
  const [conversation, messages] = await Promise.all([
    chatwoot.getConversation(accountId, conversationId),
    chatwoot.getMessages(accountId, conversationId),
  ]);
  const attrs = conversation?.custom_attributes || {};
  const { expired, idleMs } = handoffExpired({ messages, escalationAt: attrs.escalation_at });
  const idleMin = idleMs == null ? "unknown" : Math.round(idleMs / 60000);
  if (!expired) {
    console.log(`conversation ${conversationId} stays with a person (last human activity ${idleMin} min ago, ttl ${handoffTtlMs() / 60000} min)`);
    return;
  }
  console.log(`handoff expired in conversation ${conversationId} (idle ${idleMin} min): bot takes it back`);
  await chatwoot.setStatus(accountId, conversationId, "pending");
  await chatwoot.setCustomAttributes(accountId, conversationId, {
    handoff_expired_at: new Date().toISOString(),
    bot_turn_count: 0, // a new episode: the turn cap counts from here
  });
  await processTurn({ ...payload, conversation: { ...payload.conversation, status: "pending" } }, { reclaimed: true });
}

async function handleUnsupportedMedia(payload) {
  const accountId = payload?.account?.id;
  const conversationId = payload?.conversation?.id;
  if (!accountId || !conversationId) return;
  await chatwoot.sendMessage(accountId, conversationId, UNSUPPORTED_MEDIA_REPLY);
  await chatwoot.setStatus(accountId, conversationId, "open");
  await chatwoot.addLabels(accountId, conversationId, ["needs-attention"]);
  await chatwoot
    .setCustomAttributes(accountId, conversationId, { escalation_reason: "unsupported_media", escalation_at: new Date().toISOString() })
    .catch(() => {});
  const entry = getRegistryEntry(accountId);
  if (entry) {
    notifyHandoff(entry, {
      channel: channelLabel(payload),
      reason: "unsupported_media",
      visitorMessage: "",
      lead: null,
      conversationUrl: conversationUrl(accountId, conversationId),
    }).catch(() => {});
  }
}

// "web chat" / "WhatsApp" for the alert, from Chatwoot's inbox channel type.
function channelLabel(payload) {
  const type = String(payload?.inbox?.channel_type || payload?.conversation?.channel || "");
  if (/whatsapp/i.test(type)) return "WhatsApp";
  if (/webwidget|website/i.test(type)) return "web chat";
  return type ? type.replace(/^Channel::/, "") : "chat";
}

// Prefixed to the first bot reply after an expired handoff, in the
// visitor's language: they were told a person would continue.
const RECLAIM_NOTICE = {
  es: "Sigo ayudándote yo mientras una persona del equipo se incorpora.",
  en: "I'll keep helping you while a person from the team joins.",
};

// A stored order is labelled and announced (email/Telegram, fire-and-forget);
// the conversation stays with the bot. Phone travels only for WhatsApp, where
// the channel itself supplies it.
// Chatwoot's labels POST REPLACES the whole list (v4.17 LabelConcern#create),
// so `labels` is the full set to keep, "pedido" included. The alert goes out
// first and a label failure is only logged: neither may cost the other.
async function announceOrder({ entry, payload, accountId, conversationId, order, corrected, labels }) {
  const channel = channelLabel(payload);
  const phone = channel === "WhatsApp" ? payload?.sender?.phone_number || null : null;
  notifyChatOrder(entry, {
    channel,
    order,
    phone,
    conversationUrl: conversationUrl(accountId, conversationId),
    corrected,
  }).catch(() => {});
  await chatwoot.addLabels(accountId, conversationId, labels).catch((err) => {
    console.error(`could not label order in conversation ${conversationId}: ${err.message}`);
  });
  console.log(
    `chat order stored in conversation ${conversationId} (account ${accountId}): ${order.lineas.length} lines`,
  );
}

// Pure, exported for testing: the label set to write, since a write replaces it.
export function labelsWith(existing, ...added) {
  return [...new Set([...(Array.isArray(existing) ? existing : []), ...added])];
}

async function processTurn(payload, { reclaimed = false } = {}) {
  const accountId = payload.account.id;
  const conversationId = payload.conversation.id;
  const visitorMessage = String(payload.content || "");

  const entry = getRegistryEntry(accountId);
  if (!entry) {
    console.error(`webhook for unknown/disabled account ${accountId}`);
    return;
  }
  const knowledge = await fetchKnowledge(entry);
  // The account follows business rules when it has any: its site's, or the
  // `negocio/` file named by its registry entry.
  const rules = resolveBusinessRules(entry, knowledge);
  const followsBusinessRules = Boolean(rules);
  let existingAttributes = {};
  let conversationSnapshot = null;
  try {
    conversationSnapshot = await chatwoot.getConversation(accountId, conversationId);
    existingAttributes = conversationSnapshot?.custom_attributes || {};
  } catch (err) {
    console.error(`could not read conversation ${conversationId}: ${err.message}`);
  }
  const turnCount = Number(existingAttributes.bot_turn_count || 0);
  // An order needs more turns than a lead question: accounts with written
  // business rules get a higher cap.
  const turnCap = followsBusinessRules
    ? Number(process.env.BOT_TURN_CAP_RULES || 12)
    : Number(process.env.BOT_TURN_CAP || 6);

  // "Talk to a person" is decided before the model is consulted (see the
  // order in decideHandoff), so calling it would only add ~10 s and a paid
  // request whose answer is thrown away -- measured 13 s vs 2 s live.
  const visitorRequestedHuman = messageRequestsHuman(visitorMessage);
  const smallTalkLang = smallTalkLanguage(visitorMessage);
  // Small talk does not hand off at the turn cap, so the cap's other job moves
  // here: past it, a visitor repeating "hola" costs no more model calls.
  const skipModel = visitorRequestedHuman || (smallTalkLang && turnCount >= turnCap);

  let modelOutput = null;
  let modelError = null;
  let catalogueMatches = null;
  if (knowledge && !skipModel) {
    try {
      // No catalogue search on small talk: it would put "the search found no
      // products for the visitor's query" in the prompt for a plain "hola".
      const [chatwootMessages, matches] = await Promise.all([
        chatwoot.getMessages(accountId, conversationId),
        smallTalkLang ? null : searchCatalogue(entry, knowledge, visitorMessage),
      ]);
      catalogueMatches = matches;
      modelOutput = await getAssistantReply({ apiKey: entry.openrouterApiKey, knowledge, chatwootMessages, visitorMessage, siteUrl: entry.siteUrl, matches, businessRules: rules?.text ?? null, takesOrders: rules?.takesOrders ?? false });
    } catch (err) {
      modelError = err;
      console.error(
        `assistant call failed for conversation ${conversationId}: ${err.message}`,
      );
    }
  }

  if (smallTalkLang) {
    const output = smallTalkOutput(modelOutput, smallTalkLang);
    if (output !== modelOutput) {
      // Logged so a model still giving up on greetings stays visible now that
      // no escalation or alert will show it.
      console.log(`small talk in conversation ${conversationId}: fixed reply sent (model: ${modelOutput?.answer_status ?? "no output"})`);
    }
    modelOutput = output;
  }

  if (modelOutput?.orderError) {
    console.log(`invalid order in conversation ${conversationId}: ${modelOutput.orderError}`);
  }

  const decision = decideHandoff({
    visitorMessage,
    modelOutput,
    turnCount,
    turnCap,
    knowledgeAvailable: Boolean(knowledge),
    hasUnsupportedMedia: false, // already filtered out in shouldProcess
    visitorRequestedHuman,
    repeatedUnresolvedQuestion: false, // requires history diffing -- left conservative for MVP, see report
    // The registry flag allows quoting; a site with no price to quote still hands a price question over.
    pricingIsPublic: entry.answersPricing === true && hasPublishedPrices(knowledge?.products, catalogueMatches?.products),
    followsBusinessRules,
  });

  // Race check: re-read status right before sending. If a human took the
  // conversation while we were generating, drop the reply -- this is the
  // exact mechanic that replaces the original design's custom
  // state_version column.
  let liveConversation;
  try {
    liveConversation = await chatwoot.getConversation(accountId, conversationId);
  } catch (err) {
    console.error(`pre-send status re-check failed: ${err.message}`);
    return; // safer to drop than to send blind
  }
  if (liveConversation?.status !== "pending") {
    console.log(
      `dropping reply for conversation ${conversationId}: status changed to ${liveConversation?.status} during generation`,
    );
    return;
  }

  if (decision.required) {
    // modelOutput can be null (e.g. OpenRouter was unavailable) -- fall
    // back to Spanish, matching this service's original default, rather
    // than guessing the visitor's language from scratch here.
    // No model output (e.g. OpenRouter down) means no detected language; the
    // website channel still tells us the visitor's browser language, which
    // beats defaulting an English visitor to Spanish (seen live 2026-10-13).
    // On the human-request path there is no model output, and WhatsApp
    // carries no browser language: the request's own wording is the last clue.
    // The message's own language beats the browser's: a Spanish "quiero
    // hablar con una persona" from an English browser got an English reply
    // (2026-10-15).
    const lang =
      modelOutput?.detected_language ||
      requestedHumanLanguage(visitorMessage) ||
      languageFromBrowser(conversationSnapshot?.additional_attributes?.browser_language);
    const outbound = withAiDisclosure(escalationMessage({ reason: decision.reason, modelOutput, lang }), lang, isFirstBotTurn(turnCount));
    await chatwoot.sendMessage(accountId, conversationId, outbound);
    await chatwoot.setStatus(accountId, conversationId, "open");
    await chatwoot.addLabels(accountId, conversationId, ["needs-attention"]);
    const chatUpdate = chatNoticeUpdate({ followsBusinessRules, modelOutput, existingAttributes, now: new Date() });
    await chatwoot.setCustomAttributes(accountId, conversationId, {
      bot_turn_count: turnCount + 1,
      escalation_reason: decision.reason,
      escalation_at: new Date().toISOString(), // the handoff TTL counts from here (handoff.js)
      // Bounded, operator-facing detail on *why* the model output was
      // unusable -- useful when debugging a spike in escalations without
      // needing to grep service logs for the conversation id.
      escalation_detail: modelError ? String(modelError.message).slice(0, 200) : null,
      lead_need: modelOutput?.lead?.need || existingAttributes.lead_need || null,
      lead_name: modelOutput?.lead?.name || existingAttributes.lead_name || null,
      lead_email: modelOutput?.lead?.email || existingAttributes.lead_email || null,
      ...chatUpdate.attributes,
    });
    console.log(
      `escalated conversation ${conversationId} (account ${accountId}, ${maskPhone(payload?.sender?.phone_number)}): ${decision.reason}`,
    );
    // Someone has to pick this up now: email the customer's alert address (and Telegram, for BigLobster's own account only).
    // Fire-and-forget by design -- the handoff is already done above.
    notifyHandoff(entry, {
      channel: channelLabel(payload),
      reason: decision.reason,
      visitorMessage,
      lead: modelOutput?.lead || null,
      conversationUrl: conversationUrl(accountId, conversationId),
    }).catch(() => {});
    if (chatUpdate.notice?.kind === "order") {
      await announceOrder({
        entry,
        payload,
        accountId,
        conversationId,
        order: modelOutput.order,
        corrected: chatUpdate.notice.corrected,
        labels: labelsWith(conversationSnapshot?.labels, "needs-attention", "pedido"),
      });
    }
    return;
  }

  const chatUpdate = chatNoticeUpdate({ followsBusinessRules, modelOutput, existingAttributes, now: new Date() });
  const notice = reclaimed ? RECLAIM_NOTICE[modelOutput.detected_language] || RECLAIM_NOTICE.es : null;
  const reply = withAiDisclosure(modelOutput.reply, modelOutput.detected_language, isFirstBotTurn(turnCount));
  await chatwoot.sendMessage(accountId, conversationId, notice ? `${notice}\n\n${reply}` : reply);
  await chatwoot.setCustomAttributes(accountId, conversationId, {
    bot_turn_count: turnCount + 1,
    lead_need: modelOutput.lead.need || existingAttributes.lead_need || null,
    lead_name: modelOutput.lead.name || existingAttributes.lead_name || null,
    lead_email: modelOutput.lead.email || existingAttributes.lead_email || null,
    ...chatUpdate.attributes,
  });
  if (chatUpdate.notice?.kind === "order") {
    await announceOrder({
      entry,
      payload,
      accountId,
      conversationId,
      order: modelOutput.order,
      corrected: chatUpdate.notice.corrected,
      labels: labelsWith(conversationSnapshot?.labels, "pedido"),
    });
  } else if (chatUpdate.notice?.kind === "lead") {
    notifyChatLead(entry, {
      channel: channelLabel(payload),
      visitorMessage,
      lead: modelOutput.lead,
      conversationUrl: conversationUrl(accountId, conversationId),
    }).catch(() => {});
  }
  console.log(
    `replied in conversation ${conversationId}: ${redactBody(modelOutput.reply)}`,
  );
}

export default router;
