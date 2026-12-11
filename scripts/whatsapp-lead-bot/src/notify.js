/**
 * Alert on every handoff: the moment a conversation becomes a person's,
 * somebody has to know. The alert is emailed to the registry entry's
 * `alertEmail` through Brevo SMTP (port 2525). Telegram
 * (`telegram: { chatId, threadId }`, shared bot TELEGRAM_BOT_TOKEN,
 * send-only, never poll) is optional and used only by BigLobster's own
 * account: never configure it for a customer (CEO 2026-12-11: Telegram would
 * be an undeclared sub-processor of the customer's visitor data).
 *
 * Nothing here may break a turn: no configuration -> false, any error ->
 * logged and false. The handoff itself (status, label, reply) is already
 * done by the time this runs.
 */

import nodemailer from "nodemailer";

const TELEGRAM_API = "https://api.telegram.org";
const MAX_QUOTE = 300;
const ALERT_FROM = '"BigLobster" <hola@biglobster.top>';
const EMAIL_FOOTER = "Aviso automático del asistente de chat. Para dejar de recibirlo, responde a este correo.";

const REASON_LABEL = {
  visitor_requested_human: "el visitante pide hablar con una persona",
  lead_qualified: "lead cualificado",
  sensitive_topic: "tema sensible (precio, queja, legal…)",
  turn_cap_reached: "se agotaron los turnos del bot",
  model_cannot_answer: "el bot no sabe responder",
  invalid_model_output: "fallo del modelo",
  no_knowledge_available: "sin acceso al conocimiento del sitio",
  unsupported_media: "el visitante envió un archivo o audio",
  repeated_question: "pregunta repetida sin resolver",
};

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[c]);
}

// Headers are single lines: a newline in a value would let it forge one.
function oneLine(s) {
  return String(s ?? "").replace(/[\r\n]+/g, " ").trim();
}

// Pure, exported for tests. Plain text on purpose (no HTML): it is an email
// to the customer's own team, and visitor text never reaches the subject.
export function handoffAlertEmail({ companyName, channel, reason, visitorMessage, lead, conversationUrl }) {
  const label = REASON_LABEL[reason] || reason || "traspaso";
  const quote = String(visitorMessage || "").trim();
  const who = [lead?.name, lead?.email].filter(Boolean).join(" · ");
  const lines = [
    `El asistente de ${companyName || "tu web"} ha pasado una conversación a tu equipo.`,
    "",
    `Canal: ${channel || "chat"}`,
    `Motivo: ${label}`,
  ];
  if (quote) lines.push(`Mensaje del visitante: «${quote.length > MAX_QUOTE ? quote.slice(0, MAX_QUOTE) + "…" : quote}»`);
  if (who) lines.push(`Visitante: ${who}`);
  if (lead?.need) lines.push(`Necesita: ${lead.need}`);
  if (conversationUrl) lines.push("", `Responder en Chatwoot: ${conversationUrl}`);
  lines.push("", EMAIL_FOOTER);
  return {
    subject: `Conversación para tu equipo · ${oneLine(companyName || "Cliente")} · ${oneLine(label)}`,
    text: lines.join("\n"),
  };
}

// Same shape as handoffAlertEmail: shadow announces a draft (a private note,
// nothing reaches the lead); live announces the message that did.
export function followUpAlertEmail({ companyName, channel, mode, draft, conversationUrl }) {
  const label = mode === "live" ? "seguimiento enviado" : "seguimiento (borrador, no enviado)";
  const quote = String(draft || "").trim();
  const lines = [`Canal: ${channel || "chat"}`];
  if (quote) lines.push(`Mensaje: «${quote.length > MAX_QUOTE ? quote.slice(0, MAX_QUOTE) + "…" : quote}»`);
  if (conversationUrl) lines.push("", `Ver en Chatwoot: ${conversationUrl}`);
  lines.push("", EMAIL_FOOTER);
  return {
    subject: `${oneLine(label[0].toUpperCase() + label.slice(1))} · ${oneLine(companyName || "Cliente")} · ${oneLine(channel || "chat")}`,
    text: lines.join("\n"),
  };
}

// Pure, exported for tests. Telegram HTML parse mode: only the tags we emit.
export function handoffAlertText({ companyName, channel, reason, visitorMessage, lead, conversationUrl }) {
  const label = REASON_LABEL[reason] || reason || "traspaso";
  const quote = String(visitorMessage || "").trim();
  const lines = [
    `🔔 <b>${escapeHtml(companyName || "Cliente")}</b> · ${escapeHtml(channel || "chat")} · ${escapeHtml(label)}`,
  ];
  if (quote) lines.push(`«${escapeHtml(quote.length > MAX_QUOTE ? quote.slice(0, MAX_QUOTE) + "…" : quote)}»`);
  const who = [lead?.name, lead?.email].filter(Boolean).join(" · ");
  if (who) lines.push(`👤 ${escapeHtml(who)}`);
  if (lead?.need) lines.push(`🎯 ${escapeHtml(lead.need)}`);
  if (conversationUrl) lines.push(`➡️ <a href="${escapeHtml(conversationUrl)}">Responder en Chatwoot</a>`);
  return lines.join("\n");
}

export function conversationUrl(accountId, conversationId) {
  const base = String(process.env.CHATWOOT_BASE_URL || "").replace(/\/+$/, "");
  return base ? `${base}/app/accounts/${accountId}/conversations/${conversationId}` : null;
}

async function sendMessage(token, body) {
  const res = await fetch(`${TELEGRAM_API}/bot${token}/sendMessage`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok && data.ok !== false, status: res.status, description: data.description || "" };
}

// Pure, exported for tests. Shadow posts a draft (a private note, nothing
// reaches the lead); live announces the message that did.
export function followUpAlertText({ companyName, channel, mode, draft, conversationUrl }) {
  const live = mode === "live";
  const prefix = live ? "📨" : "📝";
  const label = live ? "seguimiento enviado" : "seguimiento (borrador, no enviado)";
  const quote = String(draft || "").trim();
  const lines = [
    `${prefix} <b>${escapeHtml(companyName || "Cliente")}</b> · ${escapeHtml(channel || "chat")} · ${label}`,
  ];
  if (quote) lines.push(`«${escapeHtml(quote.length > MAX_QUOTE ? quote.slice(0, MAX_QUOTE) + "…" : quote)}»`);
  if (conversationUrl) lines.push(`➡️ <a href="${escapeHtml(conversationUrl)}">Ver en Chatwoot</a>`);
  return lines.join("\n");
}

// Shared delivery: the customer's forum topic, falling back to the group
// root when that topic was deleted, and never throwing at the caller.
async function deliverByTelegram(entry, text, describe) {
  const token = process.env.TELEGRAM_BOT_TOKEN;
  const chatId = entry?.telegram?.chatId;
  if (!token || !chatId) return false;
  const threadId = entry.telegram.threadId;
  const base = { chat_id: chatId, text, parse_mode: "HTML", disable_web_page_preview: true };
  try {
    let r = await sendMessage(token, threadId ? { ...base, message_thread_id: threadId } : base);
    if (!r.ok && threadId && /thread not found/i.test(r.description)) {
      console.error(`telegram topic ${threadId} not found for ${entry.companyName}; posting to the group root`);
      r = await sendMessage(token, base);
    }
    if (!r.ok) {
      console.error(`telegram alert failed for ${entry.companyName}: ${r.status} ${r.description}`);
      return false;
    }
    console.log(`telegram alert sent for ${entry.companyName} (${describe}, topic ${threadId || "root"})`);
    return true;
  } catch (err) {
    console.error(`telegram alert failed for ${entry.companyName}: ${err.message}`);
    return false;
  }
}

let mailTransport; // undefined = not built yet, null = not configured
function getMailTransport() {
  if (mailTransport !== undefined) return mailTransport;
  const user = process.env.BREVO_SMTP_USER;
  const pass = process.env.BREVO_SMTP_PASSWORD;
  // Port 2525, never 587: outbound 587 times out from the Netcup server
  // (2026-12-06). Brevo accepts the same STARTTLS login on 2525.
  mailTransport = user && pass
    ? nodemailer.createTransport({ host: "smtp-relay.brevo.com", port: 2525, secure: false, auth: { user, pass }, connectionTimeout: 10_000 })
    : null;
  return mailTransport;
}
// Tests only: inject a stub with sendMail(), or undefined to rebuild from env.
export function setMailTransportForTests(t) { mailTransport = t; }

// Email delivery: never throws, never logs the recipient or the body.
async function deliverByEmail(entry, { subject, text }, describe) {
  if (!entry?.alertEmail) return false;
  const transport = getMailTransport();
  if (!transport) {
    console.error(`alert email not sent for ${entry.companyName}: BREVO_SMTP_USER/BREVO_SMTP_PASSWORD not set`);
    return false;
  }
  try {
    await transport.sendMail({ from: ALERT_FROM, to: entry.alertEmail, subject, text });
    console.log(`alert email sent for ${entry.companyName} (${describe})`);
    return true;
  } catch (err) {
    console.error(`alert email failed for ${entry.companyName}: ${err.message}`);
    return false;
  }
}

// Returns true when an alert went out, by email or Telegram. A thread that no
// longer exists (topic deleted) must not swallow the alert: retry in the
// group root.
export async function notifyHandoff(entry, details) {
  const text = handoffAlertText({ companyName: entry?.companyName, ...details });
  const email = handoffAlertEmail({ companyName: entry?.companyName, ...details });
  const [emailed, telegraphed] = await Promise.all([
    deliverByEmail(entry, email, details.reason),
    deliverByTelegram(entry, text, details.reason),
  ]);
  return emailed || telegraphed;
}

// Same delivery and error handling as notifyHandoff: a failed follow-up
// alert must never break the sweep.
export async function notifyFollowUp(entry, details) {
  const text = followUpAlertText({ companyName: entry?.companyName, ...details });
  const email = followUpAlertEmail({ companyName: entry?.companyName, ...details });
  const [emailed, telegraphed] = await Promise.all([
    deliverByEmail(entry, email, `seguimiento ${details.mode}`),
    deliverByTelegram(entry, text, `seguimiento ${details.mode}`),
  ]);
  return emailed || telegraphed;
}
