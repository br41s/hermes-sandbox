import { test } from "node:test";
import assert from "node:assert/strict";
import {
  FOLLOWUP_CHANNELS,
  followUpConfig,
  followUpDecision,
  runFollowUpSweep,
} from "./followup.js";
import { validateFollowUpOutput, getFollowUpReply } from "./assistant.js";
import { followUpAlertText } from "./notify.js";

const HOUR = 60 * 60 * 1000;
const MIN = 60 * 1000;
const NOW = Date.parse("2026-12-03T18:00:00Z");
// Just past the 23 h delay and inside the 23.75 h slot.
const IDLE = 23 * HOUR + 10 * MIN;
const sec = (ms) => Math.floor(ms / 1000);

const incoming = (text, ms) => ({ message_type: 0, content: text, created_at: sec(ms), sender: { type: "contact" } });
const outgoing = (text, ms, senderType = "agent_bot") => ({
  message_type: 1,
  content: text,
  created_at: sec(ms),
  sender: { type: senderType },
});

function config(overrides = {}) {
  return {
    accounts: new Set(["2"]),
    mode: "shadow",
    delayMs: 23 * HOUR,
    windowMs: 23.75 * HOUR,
    sweepMs: 15 * MIN,
    ...overrides,
  };
}

function conversation(overrides = {}) {
  return {
    id: 7,
    inbox_id: 1,
    status: "pending",
    custom_attributes: { bot_turn_count: 1 },
    last_activity_at: sec(NOW - IDLE),
    ...overrides,
  };
}

function baseMessages() {
  return [incoming("Hola, quiero información", NOW - IDLE), outgoing("Claro, ¿qué necesitas?", NOW - IDLE + MIN)];
}

function decide({ conv = conversation(), messages = baseMessages(), channelType = "Channel::Whatsapp", now = NOW, cfg = config() } = {}) {
  return followUpDecision({ conversation: conv, messages, channelType, now, config: cfg });
}

// --- followUpDecision -------------------------------------------------------

test("decision: due after the delay while the window is open", () => {
  assert.deepEqual(decide(), { due: true, reason: "due" });
});

test("decision: website chat is never followed up", () => {
  assert.equal(decide({ channelType: "Channel::WebWidget" }).reason, "channel_not_supported");
  assert.ok(FOLLOWUP_CHANNELS.has("Channel::Whatsapp"));
  assert.ok(!FOLLOWUP_CHANNELS.has("Channel::WebWidget"));
});

test("decision: a person owns the conversation when it is not pending", () => {
  assert.equal(decide({ conv: conversation({ status: "open" }) }).reason, "not_bot_owned");
  assert.equal(decide({ conv: conversation({ status: "resolved" }) }).reason, "not_bot_owned");
});

test("decision: one follow-up per conversation, ever", () => {
  const conv = conversation({ custom_attributes: { bot_turn_count: 1, followup_at: "2026-12-01T10:00:00.000Z" } });
  assert.equal(decide({ conv }).reason, "already_followed_up");
});

test("decision: only a conversation the bot already answered", () => {
  const conv = conversation({ custom_attributes: { bot_turn_count: 0 } });
  assert.equal(decide({ conv }).reason, "no_bot_reply");
});

test("decision: a person who wrote keeps the relationship", () => {
  const messages = [incoming("Hola", NOW - 5 * HOUR), outgoing("Te escribo yo", NOW - 5 * HOUR + MIN, "user")];
  assert.equal(decide({ messages }).reason, "human_involved");
});

test("decision: no incoming message at all", () => {
  const messages = [outgoing("Mensaje de plantilla", NOW - 5 * HOUR)];
  assert.equal(decide({ messages }).reason, "no_incoming");
});

test("decision: the lead spoke last, they are waiting for us", () => {
  const messages = [incoming("Hola", NOW - 5 * HOUR), outgoing("Hola", NOW - 5 * HOUR + MIN), incoming("¿Y el precio?", NOW - 4 * HOUR)];
  assert.equal(decide({ messages }).reason, "lead_spoke_last");
});

test("decision: an explicit refusal is respected, accents and punctuation included", () => {
  const messages = [incoming("No, gracias", NOW - 5 * HOUR), outgoing("Sin problema", NOW - 5 * HOUR + MIN)];
  assert.equal(decide({ messages }).reason, "opted_out");
});

test("decision: too early before the delay", () => {
  const messages = [incoming("Hola", NOW - 1 * HOUR), outgoing("Hola", NOW - 1 * HOUR + MIN)];
  assert.equal(decide({ messages }).reason, "too_early");
});

test("decision: window closed after the 24 h messaging window", () => {
  const messages = [incoming("Hola", NOW - 30 * HOUR), outgoing("Hola", NOW - 30 * HOUR + MIN)];
  assert.equal(decide({ messages }).reason, "window_closed");
});

test("decision: default config opens at 23 h and closes at 23.75 h", () => {
  const cfg = followUpConfig({});
  const at = (idleMs) => [incoming("Hola", NOW - idleMs), outgoing("Hola", NOW - idleMs + MIN)];
  assert.equal(decide({ messages: at(22 * HOUR + 59 * MIN), cfg }).reason, "too_early");
  assert.deepEqual(decide({ messages: at(23 * HOUR + 10 * MIN), cfg }), { due: true, reason: "due" });
  assert.equal(decide({ messages: at(23 * HOUR + 50 * MIN), cfg }).reason, "window_closed");
});

test("decision: private notes and activity lines are ignored when finding the last message", () => {
  const messages = [
    ...baseMessages(),
    { message_type: 1, private: true, content: "nota interna", created_at: sec(NOW - 2 * HOUR), sender: { type: "user" } },
    { message_type: 2, content: "Conversation was marked as pending by Bot", created_at: sec(NOW - 1 * HOUR) },
    { message_type: "activity", content: "Bot added needs-attention", created_at: sec(NOW - 30 * MIN) },
  ];
  assert.deepEqual(decide({ messages }), { due: true, reason: "due" });
});

test("decision: ISO timestamps work like unix seconds", () => {
  const messages = [
    { message_type: 0, content: "Hola", created_at: new Date(NOW - IDLE).toISOString(), sender: { type: "contact" } },
    { message_type: 1, content: "Hola", created_at: new Date(NOW - IDLE + MIN).toISOString(), sender: { type: "agent_bot" } },
  ];
  assert.deepEqual(decide({ messages }), { due: true, reason: "due" });
});

// --- followUpConfig ---------------------------------------------------------

test("config: defaults", () => {
  const c = followUpConfig({});
  assert.equal(c.accounts.size, 0);
  assert.equal(c.mode, "shadow");
  assert.equal(c.delayMs, 23 * HOUR);
  assert.equal(c.windowMs, 23.75 * HOUR);
  assert.equal(c.sweepMs, 15 * MIN);
});

test("config: account ids opt in explicitly and live mode is opt-in", () => {
  const c = followUpConfig({
    FOLLOWUP_ACCOUNTS: "2, 3 ,",
    FOLLOWUP_MODE: "live",
    FOLLOWUP_DELAY_HOURS: "6",
    FOLLOWUP_WINDOW_HOURS: "20",
    FOLLOWUP_SWEEP_MINUTES: "5",
  });
  assert.deepEqual([...c.accounts], ["2", "3"]);
  assert.equal(c.mode, "live");
  assert.equal(c.delayMs, 6 * HOUR);
  assert.equal(c.windowMs, 20 * HOUR);
  assert.equal(c.sweepMs, 5 * MIN);
});

test("config: a window that is not longer than the delay falls back to defaults and warns", () => {
  const warnings = [];
  const realWarn = console.warn;
  console.warn = (line) => warnings.push(line);
  let c;
  try {
    c = followUpConfig({ FOLLOWUP_DELAY_HOURS: "23.75", FOLLOWUP_WINDOW_HOURS: "23.75" });
  } finally {
    console.warn = realWarn;
  }
  assert.equal(c.delayMs, 23 * HOUR);
  assert.equal(c.windowMs, 23.75 * HOUR);
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /follow-up window \(23\.75 h\) must be longer than the delay \(23\.75 h\); using defaults/);
});

test("config: bad numbers and unknown modes fall back to defaults", () => {
  const c = followUpConfig({
    FOLLOWUP_ACCOUNTS: "   ",
    FOLLOWUP_MODE: "weird",
    FOLLOWUP_DELAY_HOURS: "abc",
    FOLLOWUP_WINDOW_HOURS: "0",
    FOLLOWUP_SWEEP_MINUTES: "-5",
  });
  assert.equal(c.accounts.size, 0);
  assert.equal(c.mode, "shadow");
  assert.equal(c.delayMs, 23 * HOUR);
  assert.equal(c.windowMs, 23.75 * HOUR);
  assert.equal(c.sweepMs, 15 * MIN);
});

// --- validateFollowUpOutput -------------------------------------------------

const followUpRaw = (overrides = {}) =>
  JSON.stringify({ reply: "¿Seguimos con lo que pediste?", detected_language: "es", skip: false, ...overrides });

test("follow-up validation: skip true with a null reply is valid", () => {
  const out = validateFollowUpOutput(followUpRaw({ reply: null, skip: true }));
  assert.deepEqual(out, { reply: null, detected_language: "es", skip: true });
});

test("follow-up validation: skip false requires a non-empty reply", () => {
  assert.throws(() => validateFollowUpOutput(followUpRaw({ reply: null })), /missing non-empty 'reply'/);
  assert.throws(() => validateFollowUpOutput(followUpRaw({ reply: "   " })), /missing non-empty 'reply'/);
});

test("follow-up validation: a reply over 400 characters is rejected", () => {
  assert.throws(() => validateFollowUpOutput(followUpRaw({ reply: "a".repeat(401) })), /exceeds max length/);
  assert.doesNotThrow(() => validateFollowUpOutput(followUpRaw({ reply: "a".repeat(400) })));
});

test("follow-up validation: detected_language must be a 2-letter lowercase code", () => {
  assert.throws(() => validateFollowUpOutput(followUpRaw({ detected_language: "ES" })));
  assert.throws(() => validateFollowUpOutput(followUpRaw({ detected_language: "spanish" })));
});

// --- runFollowUpSweep with fake deps ----------------------------------------

function makeDeps(overrides = {}) {
  const calls = {
    listInboxes: [],
    listConversations: [],
    getMessages: [],
    getConversation: [],
    sendMessage: [],
    sendPrivateNote: [],
    setCustomAttributes: [],
    notify: [],
    replyArgs: [],
    events: [],
  };
  const conv = conversation();
  const messages = baseMessages();
  const deps = {
    chatwoot: {
      listInboxes: async (accountId) => {
        calls.listInboxes.push(accountId);
        return overrides.inboxes || [{ id: 1, channel_type: "Channel::Whatsapp" }];
      },
      listConversations: async (accountId, opts) => {
        calls.listConversations.push(opts);
        return opts.page === 1 ? overrides.conversations || [conv] : [];
      },
      getMessages: async (accountId, conversationId) => {
        calls.getMessages.push(conversationId);
        if (typeof overrides.messages === "function") return overrides.messages(calls.getMessages.length);
        return overrides.messages || messages;
      },
      getConversation: async (accountId, conversationId) => {
        calls.getConversation.push(conversationId);
        return overrides.freshConversation ? overrides.freshConversation() : conv;
      },
      sendMessage: async (...args) => {
        calls.sendMessage.push(args);
        calls.events.push("send");
        if (overrides.sendMessage) await overrides.sendMessage(...args);
      },
      sendPrivateNote: async (...args) => {
        calls.sendPrivateNote.push(args);
        calls.events.push("note");
        if (overrides.sendPrivateNote) await overrides.sendPrivateNote(...args);
      },
      setCustomAttributes: async (...args) => {
        calls.setCustomAttributes.push(args);
        if (overrides.setCustomAttributes) await overrides.setCustomAttributes(...args);
        // The real API persists the attributes; mirror that so a second sweep
        // sees the claim.
        if (args[1] === conv.id) Object.assign(conv.custom_attributes, args[2]);
        calls.events.push(`attrs:${args[2].followup_mode}`);
      },
    },
    getFollowUpReply: async (args) => {
      calls.replyArgs.push(args);
      return overrides.reply
        ? overrides.reply()
        : { reply: "¿Te paso el enlace?", detected_language: "es", skip: false };
    },
    fetchKnowledge: async () => ("knowledge" in overrides ? overrides.knowledge : { business: { name: "X" } }),
    getRegistryEntry: (id) =>
      overrides.registryEntry
        ? overrides.registryEntry(id)
        : { companyName: "X", siteUrl: "https://x.example", openrouterApiKey: "acct-key", telegram: {} },
    notifyFollowUp: async (entry, details) => {
      calls.notify.push(details);
      calls.events.push("notify");
      return true;
    },
  };
  return { deps, calls, conv, messages };
}

test("sweep: shadow posts a private note, marks shadow and never sends to the lead", async () => {
  const { deps, calls } = makeDeps();
  const summary = await runFollowUpSweep({ now: NOW, config: config(), deps });

  assert.equal(calls.sendPrivateNote.length, 1);
  assert.equal(calls.sendPrivateNote[0][0], "2");
  assert.equal(calls.sendPrivateNote[0][1], 7);
  assert.equal(calls.replyArgs[0].apiKey, "acct-key");
  assert.match(calls.sendPrivateNote[0][2], /^📝 Seguimiento automático \(borrador, NO enviado al cliente\):\n\n¿Te paso el enlace\?$/);
  assert.equal(calls.sendMessage.length, 0);
  assert.equal(calls.notify.length, 1);
  assert.equal(calls.notify[0].mode, "shadow");

  const attrs = calls.setCustomAttributes.at(-1)[2];
  assert.equal(attrs.followup_mode, "shadow");
  assert.equal(attrs.followup_at, new Date(NOW).toISOString());
  assert.equal(summary.shadow, 1);
  assert.equal(summary.sent, 0);
});

test("sweep: shadow claims before posting the note", async () => {
  const { deps, calls } = makeDeps();
  await runFollowUpSweep({ now: NOW, config: config(), deps });
  assert.deepEqual(calls.events, ["attrs:shadow", "note", "notify"]);
});

test("sweep: shadow posts no note when the claim cannot be written", async () => {
  const { deps, calls } = makeDeps({
    setCustomAttributes: async () => {
      throw new Error("claim boom");
    },
  });
  const summary = await runFollowUpSweep({ now: NOW, config: config(), deps });
  assert.equal(calls.sendPrivateNote.length, 0);
  assert.equal(calls.notify.length, 0);
  assert.equal(summary.reasons.claim_failed, 1);
  assert.equal(summary.shadow, 0);
});

test("sweep: a failed shadow note is counted as an error, not a draft, and never re-posted", async () => {
  const { deps, calls } = makeDeps({
    sendPrivateNote: async () => {
      throw new Error("note boom");
    },
  });
  const first = await runFollowUpSweep({ now: NOW, config: config(), deps });
  assert.equal(first.shadow, 0);
  assert.equal(first.reasons.note_failed, 1);
  const second = await runFollowUpSweep({ now: NOW + 15 * 60 * 1000, config: config(), deps });
  assert.equal(calls.sendPrivateNote.length, 1);
  assert.equal(second.due, 0);
});

test("sweep: live claims before sending, then marks live and notifies", async () => {
  const { deps, calls } = makeDeps();
  const summary = await runFollowUpSweep({ now: NOW, config: config({ mode: "live" }), deps });

  assert.equal(calls.sendMessage.length, 1);
  assert.deepEqual(calls.sendMessage[0], ["2", 7, "¿Te paso el enlace?"]);
  assert.equal(calls.sendPrivateNote.length, 0);
  assert.deepEqual(calls.events, ["attrs:sending", "send", "attrs:live", "notify"]);
  assert.equal(calls.setCustomAttributes.at(-1)[2].followup_at, new Date(NOW).toISOString());
  assert.equal(summary.sent, 1);
  assert.equal(summary.shadow, 0);
});

test("sweep: live sends nothing when the claim cannot be written", async () => {
  const { deps, calls } = makeDeps({
    setCustomAttributes: async (accountId, conversationId, attrs) => {
      if (attrs.followup_mode === "sending") throw new Error("claim boom");
    },
  });
  const summary = await runFollowUpSweep({ now: NOW, config: config({ mode: "live" }), deps });

  assert.equal(calls.sendMessage.length, 0);
  assert.equal(calls.notify.length, 0);
  assert.equal(summary.sent, 0);
  assert.equal(summary.errors, 1);
  assert.equal(summary.reasons.claim_failed, 1);
});

test("sweep: a failed live send keeps the claim, never notifies and never retries", async () => {
  const { deps, calls, conv } = makeDeps({
    sendMessage: async () => {
      throw new Error("send boom");
    },
  });
  const first = await runFollowUpSweep({ now: NOW, config: config({ mode: "live" }), deps });

  assert.equal(calls.sendMessage.length, 1);
  assert.equal(calls.notify.length, 0);
  assert.equal(first.sent, 0);
  assert.equal(first.errors, 1);
  assert.equal(first.reasons.send_failed, 1);
  assert.equal(conv.custom_attributes.followup_mode, "sending");
  assert.equal(conv.custom_attributes.followup_at, new Date(NOW).toISOString());

  const second = await runFollowUpSweep({ now: NOW, config: config({ mode: "live" }), deps });
  assert.equal(calls.sendMessage.length, 1);
  assert.equal(calls.notify.length, 0);
  assert.equal(second.sent, 0);
});

test("sweep: the model can skip and the conversation is marked skipped", async () => {
  const { deps, calls } = makeDeps({ reply: () => ({ reply: null, detected_language: "es", skip: true }) });
  const summary = await runFollowUpSweep({ now: NOW, config: config(), deps });

  assert.equal(calls.sendMessage.length, 0);
  assert.equal(calls.sendPrivateNote.length, 0);
  assert.equal(calls.notify.length, 0);
  assert.equal(calls.setCustomAttributes.at(-1)[2].followup_mode, "skipped");
  assert.equal(summary.skippedByModel, 1);
});

test("sweep: a model error marks nothing, so the next sweep retries", async () => {
  const { deps, calls } = makeDeps({
    reply: () => {
      throw new Error("boom");
    },
  });
  const summary = await runFollowUpSweep({ now: NOW, config: config(), deps });

  assert.equal(calls.sendMessage.length, 0);
  assert.equal(calls.sendPrivateNote.length, 0);
  assert.equal(calls.setCustomAttributes.length, 0);
  assert.equal(summary.errors, 1);
});

test("sweep: a new incoming message during generation cancels the follow-up", async () => {
  const { deps, calls } = makeDeps({
    messages: (n) => (n === 1 ? baseMessages() : [...baseMessages(), incoming("Una pregunta más", NOW - MIN)]),
  });
  const summary = await runFollowUpSweep({ now: NOW, config: config(), deps });

  assert.equal(calls.sendMessage.length, 0);
  assert.equal(calls.sendPrivateNote.length, 0);
  assert.equal(calls.setCustomAttributes.length, 0);
  assert.equal(summary.reasons.lead_spoke_last, 1);
});

test("sweep: an account without an enabled registry entry is skipped", async () => {
  const { deps, calls } = makeDeps({ registryEntry: () => null });
  await runFollowUpSweep({ now: NOW, config: config({ accounts: new Set(["9"]) }), deps });

  assert.equal(calls.listInboxes.length, 0);
  assert.equal(calls.getMessages.length, 0);
  assert.equal(calls.sendMessage.length, 0);
});

test("sweep: a website-chat conversation is never fetched", async () => {
  const { deps, calls } = makeDeps({ inboxes: [{ id: 1, channel_type: "Channel::WebWidget" }] });
  const summary = await runFollowUpSweep({ now: NOW, config: config(), deps });

  assert.equal(calls.getMessages.length, 0);
  assert.equal(calls.sendMessage.length, 0);
  assert.equal(calls.setCustomAttributes.length, 0);
  assert.equal(summary.checked, 0);
});

// --- followUpAlertText ------------------------------------------------------

test("follow-up alert: shadow and live first lines, escaping and truncation", () => {
  const url = "https://cw.example/app/accounts/2/conversations/7";
  const shadow = followUpAlertText({ companyName: "BigLobster", channel: "WhatsApp", mode: "shadow", draft: "Hola <b>Marta</b>", conversationUrl: url });
  assert.match(shadow, /^📝 <b>BigLobster<\/b> · WhatsApp · seguimiento \(borrador, no enviado\)/);
  assert.match(shadow, /«Hola &lt;b&gt;Marta&lt;\/b&gt;»/);
  assert.match(shadow, /<a href="https:\/\/cw\.example\/app\/accounts\/2\/conversations\/7">Ver en Chatwoot<\/a>/);

  const live = followUpAlertText({ companyName: "BigLobster", channel: "WhatsApp", mode: "live", draft: "Te paso el enlace", conversationUrl: url });
  assert.match(live, /^📨 <b>BigLobster<\/b> · WhatsApp · seguimiento enviado/);

  const long = followUpAlertText({ companyName: "X", channel: "WhatsApp", mode: "shadow", draft: "a".repeat(350), conversationUrl: null });
  assert.ok(long.includes("a".repeat(300) + "…"));
  assert.ok(!long.includes("a".repeat(301)));
});

// --- getFollowUpReply -------------------------------------------------------

test("follow-up model call ends on the system instruction and caps tokens", async () => {
  const realFetch = globalThis.fetch;
  const env = { model: process.env.VISITOR_AGENT_MODEL };
  process.env.VISITOR_AGENT_MODEL = "some/model";
  let sent;
  globalThis.fetch = async (url, opts) => {
    sent = JSON.parse(opts.body);
    return {
      ok: true,
      json: async () => ({
        choices: [{ message: { content: JSON.stringify({ reply: "¿Seguimos?", detected_language: "es", skip: false }) } }],
      }),
    };
  };
  try {
    await getFollowUpReply({
      apiKey: "test-key",
      knowledge: {},
      chatwootMessages: baseMessages(),
      siteUrl: "https://x.example",
      leadNeed: "precio del plan",
    });
  } finally {
    globalThis.fetch = realFetch;
    if (env.model === undefined) delete process.env.VISITOR_AGENT_MODEL; else process.env.VISITOR_AGENT_MODEL = env.model;
  }

  assert.equal(sent.max_tokens, 1200);
  const last = sent.messages.at(-1);
  assert.equal(last.role, "user");
  assert.match(last.content, /INSTRUCCIÓN DEL SISTEMA/);
  assert.match(sent.messages[0].content, /Reglas del seguimiento/);
  assert.match(sent.messages[0].content, /precio del plan/);
  assert.deepEqual(sent.provider, { data_collection: "deny", sort: "price" });
});

test("follow-up: no apiKey is an error even with a global OPENROUTER_API_KEY in the env", async () => {
  const realFetch = globalThis.fetch;
  const env = { key: process.env.OPENROUTER_API_KEY, model: process.env.VISITOR_AGENT_MODEL };
  process.env.OPENROUTER_API_KEY = "global-key";
  process.env.VISITOR_AGENT_MODEL = "some/model";
  let called = false;
  globalThis.fetch = async () => {
    called = true;
    return { ok: true, json: async () => ({}) };
  };
  try {
    await assert.rejects(
      () => getFollowUpReply({ knowledge: {}, chatwootMessages: baseMessages(), siteUrl: "https://x.example" }),
      /no openrouterApiKey/,
    );
  } finally {
    globalThis.fetch = realFetch;
    if (env.key === undefined) delete process.env.OPENROUTER_API_KEY; else process.env.OPENROUTER_API_KEY = env.key;
    if (env.model === undefined) delete process.env.VISITOR_AGENT_MODEL; else process.env.VISITOR_AGENT_MODEL = env.model;
  }
  assert.equal(called, false);
});
