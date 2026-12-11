import { test } from "node:test";
import assert from "node:assert/strict";
import {
  handoffAlertText,
  handoffAlertEmail,
  followUpAlertEmail,
  notifyHandoff,
  notifyFollowUp,
  conversationUrl,
  setMailTransportForTests,
} from "./notify.js";

const entry = { companyName: "BigLobster", telegram: { chatId: "-1001234567890", threadId: 42 } };
const details = {
  channel: "web chat",
  reason: "visitor_requested_human",
  visitorMessage: "can I talk to a <person>?",
  lead: { name: "Marta", email: null, need: "web para panadería" },
  conversationUrl: "https://cw.example/app/accounts/2/conversations/7",
};

function stubFetch(handler) {
  const calls = [];
  globalThis.fetch = async (url, opts) => {
    const body = JSON.parse(opts.body);
    calls.push({ url, body });
    const r = handler(body, calls.length);
    return { ok: r.ok, status: r.status, json: async () => r.json };
  };
  return calls;
}

test("alert text: company, channel, reason in words and link; no visitor data", () => {
  const t = handoffAlertText({ companyName: "BigLobster", ...details });
  assert.equal(
    t,
    '🔔 <b>BigLobster</b> · web chat · el visitante pide hablar con una persona\n' +
      '➡️ <a href="https://cw.example/app/accounts/2/conversations/7">Responder en Chatwoot</a>',
  );
  // Telegram has no processing agreement: the message, name and need stay in the email.
  for (const pii of ["talk to a", "Marta", "panadería"]) assert.ok(!t.includes(pii), pii);
});

test("alert text: unknown reason and no lead degrade gracefully", () => {
  const t = handoffAlertText({ companyName: "X", reason: "something_new", visitorMessage: "", lead: null, conversationUrl: null });
  assert.equal(t, "🔔 <b>X</b> · chat · something_new");
});

test("conversationUrl needs CHATWOOT_BASE_URL", () => {
  const prev = process.env.CHATWOOT_BASE_URL;
  process.env.CHATWOOT_BASE_URL = "https://cw.example/";
  assert.equal(conversationUrl(2, 7), "https://cw.example/app/accounts/2/conversations/7");
  delete process.env.CHATWOOT_BASE_URL;
  assert.equal(conversationUrl(2, 7), null);
  if (prev) process.env.CHATWOOT_BASE_URL = prev;
});

test("sends into the customer's topic with the shared token; never throws", async () => {
  process.env.TELEGRAM_BOT_TOKEN = "123:abc";
  const calls = stubFetch(() => ({ ok: true, status: 200, json: { ok: true } }));
  assert.equal(await notifyHandoff(entry, details), true);
  assert.equal(calls.length, 1);
  assert.match(calls[0].url, /\/bot123:abc\/sendMessage$/);
  assert.equal(calls[0].body.chat_id, "-1001234567890");
  assert.equal(calls[0].body.message_thread_id, 42);
  assert.equal(calls[0].body.parse_mode, "HTML");
});

test("a deleted topic falls back to the group root instead of losing the alert", async () => {
  process.env.TELEGRAM_BOT_TOKEN = "123:abc";
  const calls = stubFetch((body, n) =>
    n === 1 ? { ok: false, status: 400, json: { ok: false, description: "Bad Request: message thread not found" } } : { ok: true, status: 200, json: { ok: true } },
  );
  assert.equal(await notifyHandoff(entry, details), true);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].body.message_thread_id, undefined);
});

test("unconfigured (no token or no chat) is a quiet no-op; network failure returns false", async () => {
  delete process.env.TELEGRAM_BOT_TOKEN;
  const calls = stubFetch(() => ({ ok: true, status: 200, json: { ok: true } }));
  assert.equal(await notifyHandoff(entry, details), false);
  process.env.TELEGRAM_BOT_TOKEN = "123:abc";
  assert.equal(await notifyHandoff({ companyName: "NoTelegram" }, details), false);
  assert.equal(calls.length, 0);
  globalThis.fetch = async () => { throw new Error("ECONNRESET"); };
  assert.equal(await notifyHandoff(entry, details), false);
});

// --- email alerts -----------------------------------------------------------

test("handoff email: subject, plain-text body, no HTML escaping, Chatwoot link", () => {
  const { subject, text } = handoffAlertEmail({ companyName: "BigLobster", ...details });
  assert.equal(subject, "Conversación para tu equipo · BigLobster · el visitante pide hablar con una persona");
  assert.match(text, /^El asistente de BigLobster ha pasado una conversación a tu equipo\.\n\nCanal: web chat\nMotivo: el visitante pide hablar con una persona\n/);
  assert.ok(text.includes("Mensaje del visitante: «can I talk to a <person>?»"), text);
  assert.ok(text.includes("Visitante: Marta"), text);
  assert.ok(text.includes("Necesita: web para panadería"), text);
  assert.ok(text.includes("Responder en Chatwoot: https://cw.example/app/accounts/2/conversations/7"), text);
});

test("handoff email: a newline in the company name never reaches the subject", () => {
  const { subject } = handoffAlertEmail({ companyName: "Evil\r\nBcc: x@y.z", ...details });
  assert.ok(!subject.includes("\r") && !subject.includes("\n"), JSON.stringify(subject));
});

test("follow-up email: live and shadow subjects say which one it is", () => {
  const live = followUpAlertEmail({ companyName: "Shop", channel: "WhatsApp", mode: "live", draft: "¿Seguimos?" });
  const shadow = followUpAlertEmail({ companyName: "Shop", channel: "WhatsApp", mode: "shadow", draft: "¿Seguimos?" });
  assert.ok(live.subject.startsWith("Seguimiento enviado"), live.subject);
  assert.ok(shadow.subject.startsWith("Seguimiento (borrador, no enviado)"), shadow.subject);
});

test("notifyHandoff emails the account's alert address; an account without telegram never calls fetch", async () => {
  const sent = [];
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
  process.env.TELEGRAM_BOT_TOKEN = "123:abc";
  const calls = stubFetch(() => ({ ok: true, status: 200, json: { ok: true } }));
  try {
    assert.equal(await notifyHandoff({ companyName: "Shop", alertEmail: "equipo@shop.example" }, details), true);
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.equal(calls.length, 0);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].from, '"BigLobster" <hola@biglobster.top>');
  assert.equal(sent[0].to, "equipo@shop.example");
  assert.equal(sent[0].subject, "Conversación para tu equipo · Shop · el visitante pide hablar con una persona");
});

test("notifyHandoff with alertEmail AND telegram sends both", async () => {
  const sent = [];
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
  process.env.TELEGRAM_BOT_TOKEN = "123:abc";
  const calls = stubFetch(() => ({ ok: true, status: 200, json: { ok: true } }));
  try {
    const both = { ...entry, alertEmail: "equipo@shop.example" };
    assert.equal(await notifyHandoff(both, details), true);
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.equal(sent.length, 1);
  assert.equal(calls.length, 1);
});

test("a failing SMTP send is false, not a throw; with a working telegram it is still true", async () => {
  setMailTransportForTests({ sendMail: async () => { throw new Error("smtp down"); } });
  try {
    assert.equal(await notifyHandoff({ companyName: "Shop", alertEmail: "equipo@shop.example" }, details), false);
    process.env.TELEGRAM_BOT_TOKEN = "123:abc";
    stubFetch(() => ({ ok: true, status: 200, json: { ok: true } }));
    assert.equal(await notifyHandoff({ ...entry, alertEmail: "equipo@shop.example" }, details), true);
  } finally {
    setMailTransportForTests(undefined);
  }
});

test("SMTP not configured is a quiet false", async () => {
  const prev = { user: process.env.BREVO_SMTP_USER, pass: process.env.BREVO_SMTP_PASSWORD };
  delete process.env.BREVO_SMTP_USER;
  delete process.env.BREVO_SMTP_PASSWORD;
  try {
    assert.equal(await notifyHandoff({ companyName: "Shop", alertEmail: "equipo@shop.example" }, details), false);
  } finally {
    setMailTransportForTests(undefined);
    if (prev.user !== undefined) process.env.BREVO_SMTP_USER = prev.user;
    if (prev.pass !== undefined) process.env.BREVO_SMTP_PASSWORD = prev.pass;
  }
});

test("notifyFollowUp emails a subject that says it is a follow-up", async () => {
  const sent = [];
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
  try {
    assert.equal(
      await notifyFollowUp(
        { companyName: "Shop", alertEmail: "equipo@shop.example" },
        { channel: "WhatsApp", mode: "shadow", draft: "¿Seguimos?", conversationUrl: null },
      ),
      true,
    );
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.equal(sent.length, 1);
  assert.ok(sent[0].subject.startsWith("Seguimiento"), sent[0].subject);
});
