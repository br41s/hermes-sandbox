/**
 * One automatic follow-up for a lead who went quiet.
 *
 * A background sweep lists the pending conversations of the accounts that
 * opted in (FOLLOWUP_ACCOUNTS) and sends one short message per conversation
 * about 23 h after the lead's last message: roughly the same hour of day they
 * wrote, and still inside Meta/WhatsApp's 24 h window (a 23.75 h slot keeps
 * 15 min of margin and gives the 15 min sweep three chances). Only in
 * conversations the bot owns, and never twice (custom_attributes.followup_at
 * marks it before anything is sent).
 *
 * Ships in shadow mode: the draft is posted as a Chatwoot private note and
 * announced on Telegram, nothing reaches the lead. FOLLOWUP_MODE=live sends.
 *
 * Pure decision functions first, the sweep last -- see followup.test.mjs.
 */

import * as chatwoot from "./chatwoot.js";
import { getFollowUpReply } from "./assistant.js";
import { fetchKnowledge } from "./knowledge.js";
import { getRegistryEntry } from "./registry.js";
import { resolveBusinessRules } from "./business.js";
import { notifyFollowUp, conversationUrl } from "./notify.js";
import { redactBody } from "./redact.js";
import { recordFollowUpSweep, setFollowUpRunning, followUpSweepSnapshot } from "./health.js";

const HOUR_MS = 60 * 60 * 1000;
const MINUTE_MS = 60 * 1000;
const MAX_PAGES = 10;

// Website chat is excluded on purpose: the visitor has left the page, so a
// follow-up there is not a conversation, it is an email.
export const FOLLOWUP_CHANNELS = new Set([
  "Channel::Whatsapp",
  "Channel::FacebookPage",
  "Channel::Instagram",
]);

// The messages that read as an explicit refusal. Matched case- and
// accent-insensitively as whole words (see isOptOut).
const OPT_OUT_PHRASES = [
  "no gracias",
  "no me interesa",
  "no estoy interesado",
  "no estoy interesada",
  "stop",
  "baja",
  "not interested",
  "no thanks",
  "unsubscribe",
];

function positiveNumber(value, fallback) {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

export function followUpConfig(env = process.env) {
  const accounts = new Set(
    String(env.FOLLOWUP_ACCOUNTS || "")
      .split(",")
      .map((id) => id.trim())
      .filter(Boolean),
  );
  let delayMs = positiveNumber(env.FOLLOWUP_DELAY_HOURS, 23) * HOUR_MS;
  let windowMs = positiveNumber(env.FOLLOWUP_WINDOW_HOURS, 23.75) * HOUR_MS;
  // An empty slot never fires: the delay is the moment the window opens.
  if (windowMs <= delayMs) {
    console.warn(
      `follow-up window (${windowMs / HOUR_MS} h) must be longer than the delay (${delayMs / HOUR_MS} h); using defaults`,
    );
    delayMs = 23 * HOUR_MS;
    windowMs = 23.75 * HOUR_MS;
  }
  return {
    accounts,
    mode: env.FOLLOWUP_MODE === "live" ? "live" : "shadow",
    delayMs,
    windowMs,
    sweepMs: positiveNumber(env.FOLLOWUP_SWEEP_MINUTES, 15) * MINUTE_MS,
  };
}

function toMs(value) {
  if (value == null || value === "") return null;
  if (typeof value === "number") return value < 1e12 ? value * 1000 : value; // Chatwoot: unix seconds
  const t = Date.parse(value);
  return Number.isNaN(t) ? null : t;
}

function escapeRegExp(text) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function normalizeForMatch(text) {
  return String(text || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

const OPT_OUT_RE = new RegExp(
  `(?:^| )(?:${OPT_OUT_PHRASES.map(escapeRegExp).join("|")})(?= |$)`,
);

function isOptOut(text) {
  return OPT_OUT_RE.test(normalizeForMatch(text));
}

function isIncoming(message) {
  return message?.message_type === 0 || message?.message_type === "incoming";
}

// Same filter as buildHistoryMessages: private notes and activity lines are
// not part of the conversation the lead saw.
function visibleMessages(messages) {
  return (messages || [])
    .filter((m) => !m.private && m.message_type !== 2 && m.message_type !== "activity")
    .map((message) => ({ message, at: toMs(message.created_at) ?? 0 }))
    .sort((a, b) => a.at - b.at);
}

export function followUpDecision({ conversation, messages, channelType, now, config }) {
  if (!FOLLOWUP_CHANNELS.has(channelType)) return { due: false, reason: "channel_not_supported" };

  // open = a person owns it; resolved/snoozed = closed. Only pending is ours.
  if (conversation?.status !== "pending") return { due: false, reason: "not_bot_owned" };

  const attrs = conversation.custom_attributes || {};
  // One follow-up per conversation, ever -- shadow included, so switching to
  // live later cannot double-message a lead.
  if (attrs.followup_at) return { due: false, reason: "already_followed_up" };

  if (!Number.isInteger(attrs.bot_turn_count) || attrs.bot_turn_count <= 0) {
    return { due: false, reason: "no_bot_reply" };
  }

  const visible = visibleMessages(messages);
  const incoming = visible.filter(({ message }) => isIncoming(message));
  // A person already wrote: that relationship is theirs, not the bot's.
  if (visible.some(({ message }) => !isIncoming(message) && message.sender?.type === "user")) {
    return { due: false, reason: "human_involved" };
  }
  if (incoming.length === 0) return { due: false, reason: "no_incoming" };
  if (isIncoming(visible[visible.length - 1].message)) {
    return { due: false, reason: "lead_spoke_last" };
  }

  const lastIncoming = incoming[incoming.length - 1];
  if (isOptOut(lastIncoming.message.content)) return { due: false, reason: "opted_out" };

  const idleMs = now - lastIncoming.at;
  if (idleMs < config.delayMs) return { due: false, reason: "too_early" };
  if (idleMs > config.windowMs) return { due: false, reason: "window_closed" };

  return { due: true, reason: "due" };
}

const defaultDeps = {
  chatwoot,
  getFollowUpReply,
  fetchKnowledge,
  getRegistryEntry,
  notifyFollowUp,
};

function emptySummary() {
  return { checked: 0, due: 0, sent: 0, shadow: 0, skippedByModel: 0, errors: 0, reasons: {} };
}

function countReason(summary, reason) {
  summary.reasons[reason] = (summary.reasons[reason] || 0) + 1;
}

async function handleConversation({ accountId, entry, conversation, channelType, now, config, deps, summary }) {
  const messages = await deps.chatwoot.getMessages(accountId, conversation.id);
  summary.checked += 1;

  const decision = followUpDecision({ conversation, messages, channelType, now, config });
  if (!decision.due) {
    countReason(summary, decision.reason);
    return;
  }
  summary.due += 1;

  const knowledge = await deps.fetchKnowledge(entry);
  if (!knowledge) {
    countReason(summary, "no_knowledge");
    return;
  }

  let out;
  try {
    out = await deps.getFollowUpReply({
      apiKey: entry.openrouterApiKey,
      knowledge,
      chatwootMessages: messages,
      siteUrl: entry.siteUrl,
      leadNeed: conversation.custom_attributes?.lead_need || null,
      businessRules: resolveBusinessRules(entry, knowledge)?.text ?? null,
    });
  } catch (err) {
    // Do not mark: the next sweep retries while the window is still open.
    summary.errors += 1;
    countReason(summary, "model_error");
    console.error(`follow-up model error account=${accountId} conversation=${conversation.id}: ${err.message}`);
    return;
  }

  if (out.skip) {
    await deps.chatwoot.setCustomAttributes(accountId, conversation.id, {
      followup_at: new Date(now).toISOString(),
      followup_mode: "skipped",
    });
    summary.skippedByModel += 1;
    return;
  }

  // Race re-check: a person may have taken over or the lead may have written
  // again while the model was thinking.
  const [freshConversation, freshMessages] = await Promise.all([
    deps.chatwoot.getConversation(accountId, conversation.id),
    deps.chatwoot.getMessages(accountId, conversation.id),
  ]);
  const recheck = followUpDecision({
    conversation: freshConversation,
    messages: freshMessages,
    channelType,
    now,
    config,
  });
  if (!recheck.due) {
    countReason(summary, recheck.reason);
    console.log(`follow-up skipped conversation=${conversation.id} after re-check: ${recheck.reason}`);
    return;
  }

  if (config.mode === "live") {
    // Claim first: if anything after this fails, the lead gets no second
    // message. A follow-up that cannot be claimed is not sent at all.
    try {
      await deps.chatwoot.setCustomAttributes(accountId, conversation.id, {
        followup_at: new Date(now).toISOString(),
        followup_mode: "sending",
      });
    } catch (err) {
      summary.errors += 1;
      countReason(summary, "claim_failed");
      console.error(`follow-up claim failed account=${accountId} conversation=${conversation.id}: ${err.message}`);
      return;
    }
    try {
      await deps.chatwoot.sendMessage(accountId, conversation.id, out.reply);
    } catch (err) {
      // The claim stays: one lost follow-up is acceptable, a double message
      // is not.
      summary.errors += 1;
      countReason(summary, "send_failed");
      console.error(
        `follow-up send failed account=${accountId} conversation=${conversation.id} (claimed, not retried): ${err.message}`,
      );
      return;
    }
    summary.sent += 1;
    try {
      await deps.chatwoot.setCustomAttributes(accountId, conversation.id, {
        followup_at: new Date(now).toISOString(),
        followup_mode: "live",
      });
    } catch (err) {
      // Already claimed: the conversation is safe even if this update is lost.
      console.error(`follow-up mark failed account=${accountId} conversation=${conversation.id}: ${err.message}`);
    }
  } else {
    // Claim first, like live: a note posted before a lost mark would be
    // re-posted (and re-alerted) by every sweep left in the window.
    try {
      await deps.chatwoot.setCustomAttributes(accountId, conversation.id, {
        followup_at: new Date(now).toISOString(),
        followup_mode: "shadow",
      });
    } catch (err) {
      summary.errors += 1;
      countReason(summary, "claim_failed");
      console.error(`follow-up claim failed account=${accountId} conversation=${conversation.id}: ${err.message}`);
      return;
    }
    try {
      await deps.chatwoot.sendPrivateNote(
        accountId,
        conversation.id,
        "📝 Seguimiento automático (borrador, NO enviado al cliente):\n\n" + out.reply,
      );
      summary.shadow += 1;
    } catch (err) {
      // Claimed, so never retried; the alert email below still carries the draft.
      summary.errors += 1;
      countReason(summary, "note_failed");
      console.error(`follow-up note failed account=${accountId} conversation=${conversation.id}: ${err.message}`);
    }
  }

  Promise.resolve(
    deps.notifyFollowUp(entry, {
      channel: channelType,
      mode: config.mode,
      draft: out.reply,
      conversationUrl: conversationUrl(accountId, conversation.id),
    }),
  ).catch(() => {});
  console.log(
    `follow-up ${config.mode} account=${accountId} conversation=${conversation.id} reply=${redactBody(out.reply)}`,
  );
}

async function sweepAccount(accountId, entry, { now, config, deps }) {
  const summary = emptySummary();
  const inboxes = await deps.chatwoot.listInboxes(accountId);
  const channelByInbox = new Map((inboxes || []).map((inbox) => [inbox.id, inbox.channel_type]));
  const cutoff = now - config.windowMs;

  for (let page = 1; page <= MAX_PAGES; page += 1) {
    const conversations = await deps.chatwoot.listConversations(accountId, { status: "pending", page });
    if (!Array.isArray(conversations) || conversations.length === 0) break;

    for (const conversation of conversations) {
      const channelType = channelByInbox.get(conversation.inbox_id);
      const attrs = conversation.custom_attributes || {};
      // Pre-filter without extra calls: nothing else can become due.
      if (!FOLLOWUP_CHANNELS.has(channelType) || attrs.followup_at) continue;
      try {
        await handleConversation({ accountId, entry, conversation, channelType, now, config, deps, summary });
      } catch (err) {
        summary.errors += 1;
        console.error(
          `follow-up sweep account=${accountId} conversation=${conversation.id} failed: ${err.message}`,
        );
      }
    }

    // Chatwoot sorts by latest activity: once every conversation on a page is
    // past the window, later pages cannot hold a due one.
    const everyOld = conversations.every((conv) => (toMs(conv.last_activity_at) ?? 0) < cutoff);
    if (everyOld) break;
  }

  const reasons = Object.entries(summary.reasons)
    .map(([reason, count]) => `${reason}:${count}`)
    .join(",");
  console.log(
    `follow-up sweep account=${accountId} mode=${config.mode} checked=${summary.checked} due=${summary.due} sent=${summary.sent} shadow=${summary.shadow} skipped_by_model=${summary.skippedByModel} errors=${summary.errors} reasons={${reasons}}`,
  );
  return summary;
}

export async function runFollowUpSweep({ now = Date.now(), config = followUpConfig(), deps = defaultDeps } = {}) {
  if (followUpSweepSnapshot().running) {
    console.log("follow-up sweep still running; skipping this tick");
    return null;
  }
  setFollowUpRunning(true);
  const totals = emptySummary();
  try {
    for (const accountId of config.accounts) {
      const entry = deps.getRegistryEntry(accountId);
      if (!entry) {
        console.warn(`follow-up sweep account=${accountId} skipped: no enabled registry entry`);
        continue;
      }
      try {
        const summary = await sweepAccount(accountId, entry, { now, config, deps });
        totals.checked += summary.checked;
        totals.due += summary.due;
        totals.sent += summary.sent;
        totals.shadow += summary.shadow;
        totals.skippedByModel += summary.skippedByModel;
        totals.errors += summary.errors;
        for (const [reason, count] of Object.entries(summary.reasons)) {
          totals.reasons[reason] = (totals.reasons[reason] || 0) + count;
        }
      } catch (err) {
        totals.errors += 1;
        console.error(`follow-up sweep account=${accountId} failed: ${err.message}`);
      }
    }
  } finally {
    setFollowUpRunning(false);
    recordFollowUpSweep({ at: new Date(now).toISOString(), summary: totals });
  }
  return totals;
}

export function startFollowUpSweeper(config = followUpConfig()) {
  if (config.accounts.size === 0) {
    console.log("follow-ups off (FOLLOWUP_ACCOUNTS is empty)");
    return null;
  }
  const run = () =>
    runFollowUpSweep({ config }).catch((err) => console.error(`follow-up sweep failed: ${err.message}`));
  const interval = setInterval(run, config.sweepMs);
  interval.unref?.();
  const first = setTimeout(run, MINUTE_MS);
  first.unref?.();
  console.log(
    `follow-up sweeper started (mode=${config.mode}, accounts=${[...config.accounts].join(",")}, every ${config.sweepMs / MINUTE_MS} min)`,
  );
  return interval;
}

export function followUpState() {
  const config = followUpConfig();
  return {
    enabled: config.accounts.size > 0,
    mode: config.mode,
    accounts: [...config.accounts],
    ...followUpSweepSnapshot(),
  };
}
