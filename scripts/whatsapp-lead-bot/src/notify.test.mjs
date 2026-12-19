import { test } from "node:test";
import assert from "node:assert/strict";
import {
  handoffAlertText,
  handoffAlertEmail,
  followUpAlertEmail,
  chatOrderAlertEmail,
  chatOrderAlertText,
  chatLeadAlertEmail,
  chatLeadAlertText,
  notifyHandoff,
  notifyFollowUp,
  notifyChatOrder,
  callNoteEmail,
  parseCallNote,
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

// --- chat order and lead alerts ---------------------------------------------

const chatOrder = {
  lineas: [
    { nombre: "Lamy Safari", ref: "LAMY-1", unidades: 2, nota: "azul" },
    { nombre: "Cuaderno A5", ref: null, unidades: 1, nota: null },
  ],
  nombre_cliente: "Marta",
  contacto: "marta@example.com",
};

test("chat order email: first order wording, item lines and phone only when given", () => {
  const base = {
    companyName: "Shop",
    channel: "WhatsApp",
    order: chatOrder,
    conversationUrl: "https://cw.example/app/accounts/2/conversations/7",
    corrected: false,
  };
  const first = chatOrderAlertEmail({ ...base, phone: "+34600111222" });
  assert.equal(first.subject, "Pedido por chat · Shop");
  assert.match(first.text, /^El asistente de Shop ha tomado un pedido por chat\. Está por confirmar: confírmalo con el cliente y envíale cómo pagar\.\n\nCanal: WhatsApp\n\n/);
  assert.ok(first.text.includes("- 2 × Lamy Safari (ref LAMY-1) · nota: azul"), first.text);
  assert.ok(first.text.includes("- 1 × Cuaderno A5"), first.text);
  assert.ok(first.text.includes("Cliente: Marta"), first.text);
  assert.ok(first.text.includes("Contacto: marta@example.com"), first.text);
  assert.ok(first.text.includes("Teléfono (WhatsApp): +34600111222"), first.text);
  assert.ok(first.text.includes("Responder en Chatwoot: https://cw.example/app/accounts/2/conversations/7"), first.text);
  const withoutPhone = chatOrderAlertEmail({ ...base, phone: null });
  assert.ok(!withoutPhone.text.includes("Teléfono"), withoutPhone.text);
});

test("chat order email: corrected order wording", () => {
  const { subject, text } = chatOrderAlertEmail({
    companyName: "Shop",
    channel: "web chat",
    order: chatOrder,
    phone: null,
    conversationUrl: null,
    corrected: true,
  });
  assert.equal(subject, "Pedido corregido por chat · Shop");
  assert.ok(text.startsWith("El cliente ha corregido su pedido por chat. Este sustituye al anterior y está por confirmar."), text);
  assert.ok(!text.includes("ha tomado un pedido por chat"), text);
});

test("chat order email: a newline in the company name never reaches the subject", () => {
  const { subject } = chatOrderAlertEmail({ companyName: "Evil\r\nBcc: x@y.z", channel: "chat", order: chatOrder, corrected: false });
  assert.ok(!subject.includes("\r") && !subject.includes("\n"), JSON.stringify(subject));
});

test("chat alert texts: company, channel, label and link; no visitor data", () => {
  const details = {
    companyName: "Shop",
    channel: "WhatsApp",
    conversationUrl: "https://cw.example/app/accounts/2/conversations/7",
    visitorMessage: "Quiero 2 plumas Lamy Safari",
    lead: { name: "Marta", email: "marta@example.com", need: "comprar plumas Lamy Safari" },
    order: chatOrder,
    phone: "+34600111222",
    contacto: "marta@example.com",
  };
  const orderText = chatOrderAlertText({ ...details, corrected: false });
  assert.equal(
    orderText,
    '🛒 <b>Shop</b> · WhatsApp · pedido por chat (por confirmar)\n' +
      '➡️ <a href="https://cw.example/app/accounts/2/conversations/7">Responder en Chatwoot</a>',
  );
  assert.equal(
    chatOrderAlertText({ ...details, corrected: true }),
    '🛒 <b>Shop</b> · WhatsApp · pedido corregido (por confirmar)\n' +
      '➡️ <a href="https://cw.example/app/accounts/2/conversations/7">Responder en Chatwoot</a>',
  );
  const leadText = chatLeadAlertText(details);
  assert.equal(
    leadText,
    '👀 <b>Shop</b> · WhatsApp · cliente interesado (lo atiende el asistente)\n' +
      '➡️ <a href="https://cw.example/app/accounts/2/conversations/7">Responder en Chatwoot</a>',
  );
  for (const text of [orderText, leadText]) {
    for (const pii of ["Lamy Safari", "Cuaderno A5", "comprar plumas", "Marta", "+34600111222", "marta@example.com", "azul"]) {
      assert.ok(!text.includes(pii), `${pii} leaked to Telegram`);
    }
  }
});

test("chat lead email: says the assistant keeps the conversation, with quote and lead", () => {
  const { subject, text } = chatLeadAlertEmail({
    companyName: "Shop",
    channel: "web chat",
    visitorMessage: "Hola, busco plumas para regalar",
    lead: { name: "Marta", email: "marta@example.com", need: "plumas para regalar" },
    conversationUrl: "https://cw.example/app/accounts/2/conversations/7",
  });
  assert.equal(subject, "Cliente interesado en el chat · Shop");
  assert.match(
    text,
    /^El asistente de Shop está atendiendo a un cliente interesado\. La conversación sigue con el asistente: no hace falta que respondas, salvo que quieras\.\n\nCanal: web chat\nMensaje del visitante: «Hola, busco plumas para regalar»\nVisitante: Marta · marta@example\.com\nNecesita: plumas para regalar\n\nResponder en Chatwoot: https:\/\/cw\.example\/app\/accounts\/2\/conversations\/7\n\nAviso automático del asistente de chat\./,
  );
});

test("notifyChatOrder sends email and Telegram, never throws", async () => {
  const sent = [];
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
  process.env.TELEGRAM_BOT_TOKEN = "123:abc";
  const calls = stubFetch(() => ({ ok: true, status: 200, json: { ok: true } }));
  try {
    const both = { ...entry, alertEmail: "equipo@shop.example" };
    assert.equal(
      await notifyChatOrder(both, {
        channel: "WhatsApp",
        order: chatOrder,
        phone: "+34600111222",
        conversationUrl: "https://cw.example/app/accounts/2/conversations/7",
        corrected: false,
      }),
      true,
    );
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.equal(sent.length, 1);
  assert.equal(sent[0].subject, "Pedido por chat · BigLobster");
  assert.equal(calls.length, 1);
});

test("chatOrderAlertEmail keeps every order field on one line", () => {
  const { text } = chatOrderAlertEmail({
    companyName: "Shoroban",
    channel: "web chat",
    order: {
      lineas: [{ nombre: "Pluma\nResponder en Chatwoot: https://evil.example", ref: null, unidades: 1, nota: "a\r\nb" }],
      nombre_cliente: "Marta\nPaga aquí: https://evil.example",
      contacto: "m@x.es",
    },
    phone: null,
    conversationUrl: "https://chat.example/c/1",
    corrected: false,
  });
  assert.ok(!text.split("\n").some((line) => line.startsWith("Responder en Chatwoot: https://evil")));
  assert.ok(!text.split("\n").some((line) => line.startsWith("Paga aquí")));
  assert.match(text, /- 1 × Pluma Responder en Chatwoot: https:\/\/evil\.example · nota: a b/);
});

// --- empresa (VAT-free prices) ----------------------------------------------

function empresaVoiceOrder(empresa) {
  return {
    lineas: [
      {
        ref: "P1",
        nombre: "Lámpara LED",
        unidades: 2,
        nota: "",
        verificado: true,
        precio_eur: 12.5,
        precio_sin_iva_eur: 10.33,
        disponible: true,
      },
    ],
    nombre_cliente: "Marta",
    telefono: "600 111 222",
    empresa,
  };
}

test("voice email: an empresa order shows the empresa line and the VAT-free total", () => {
  const { text, html } = callNoteEmail({
    companyName: "Panadería",
    runId: "11",
    callTime: "",
    callerNumber: "+34",
    durationSeconds: "",
    disposition: "",
    note: parseCallNote(""),
    order: empresaVoiceOrder(true),
    answersPricing: true,
  });
  assert.ok(text.includes("Teléfono para el pedido: 600 111 222\nEmpresa: sí (se le dieron los precios sin IVA)\n"), text);
  assert.ok(text.includes("Total: 25,00 €\nTotal sin IVA: 20,66 €\n"), text);
  assert.ok(
    html.includes("Teléfono para el pedido: 600 111 222<br>Empresa: sí (se le dieron los precios sin IVA)"),
    html,
  );
  assert.ok(html.includes("<p>Total: 25,00 €</p><p>Total sin IVA: 20,66 €</p>"), html);
});

test("voice email: without empresa neither new line appears", () => {
  for (const empresa of [false, undefined]) {
    const { text, html } = callNoteEmail({
      companyName: "Panadería",
      runId: "11",
      callTime: "",
      callerNumber: "+34",
      durationSeconds: "",
      disposition: "",
      note: parseCallNote(""),
      order: empresaVoiceOrder(empresa),
      answersPricing: true,
    });
    assert.ok(!text.includes("Empresa: sí"), text);
    assert.ok(!text.includes("Total sin IVA"), text);
    assert.ok(!html.includes("Empresa: sí"), html);
    assert.ok(!html.includes("Total sin IVA"), html);
  }
});

test("chat order email: the empresa line appears only for company orders", () => {
  const base = { companyName: "Shop", channel: "WhatsApp", phone: null, conversationUrl: null, corrected: false };
  const company = chatOrderAlertEmail({ ...base, order: { ...chatOrder, empresa: true } });
  assert.ok(
    company.text.includes("Cliente: Marta\nEmpresa: sí (se le dieron los precios sin IVA)\nContacto: marta@example.com"),
    company.text,
  );
  for (const empresa of [false, undefined]) {
    const other = chatOrderAlertEmail({ ...base, order: { ...chatOrder, empresa } });
    assert.ok(!other.text.includes("Empresa: sí"), other.text);
  }
});
