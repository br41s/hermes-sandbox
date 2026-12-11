/**
 * Alert on every handoff: the moment a conversation becomes a person's,
 * somebody has to know. The alert is emailed to the registry entry's
 * `alertEmail` through Brevo SMTP (port 2525). Telegram
 * (`telegram: { chatId, threadId }`, shared bot TELEGRAM_BOT_TOKEN,
 * send-only, never poll) is optional and used only by BigLobster's own
 * account: never configure it for a customer (CEO 2026-12-11: Telegram would
 * be an undeclared sub-processor of the customer's visitor data).
 * Telegram gets no visitor data even then: reason and Chatwoot link only.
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
// No visitor data on Telegram, ever (CEO 2026-12-11): no message, name, email
// or need, only the reason and the Chatwoot link. Telegram offers bot owners
// no processing agreement, so the details travel only by email (Brevo, EU).
export function handoffAlertText({ companyName, channel, reason, conversationUrl }) {
  const label = REASON_LABEL[reason] || reason || "traspaso";
  const lines = [
    `🔔 <b>${escapeHtml(companyName || "Cliente")}</b> · ${escapeHtml(channel || "chat")} · ${escapeHtml(label)}`,
  ];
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

// Pure, exported for tests. Shadow announces a draft (a private note, nothing
// reaches the lead); live announces the message that did. Like the handoff
// alert, no text on Telegram: the draft is in the email and in Chatwoot.
export function followUpAlertText({ companyName, channel, mode, conversationUrl }) {
  const live = mode === "live";
  const prefix = live ? "📨" : "📝";
  const label = live ? "seguimiento enviado" : "seguimiento (borrador, no enviado)";
  const lines = [
    `${prefix} <b>${escapeHtml(companyName || "Cliente")}</b> · ${escapeHtml(channel || "chat")} · ${label}`,
  ];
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

// --- voice call notes -------------------------------------------------------

const MAX_NOTE_FIELD = 1000;

function cutField(s) {
  const v = String(s ?? "").trim();
  return v.length > MAX_NOTE_FIELD ? v.slice(0, MAX_NOTE_FIELD) + "…" : v;
}

// The model answers in a template that often wraps its JSON in a ```json
// fence. Keep the fence handling here so callers never see it.
function stripFence(text) {
  const s = String(text ?? "").trim();
  return s.startsWith("```") ? s.replace(/^```(?:json)?\s*/, "").replace(/\s*```$/, "").trim() : s;
}

function isCallback(value) {
  if (value === true) return true;
  if (typeof value !== "string") return false;
  return ["true", "sí", "si", "yes"].includes(value.trim().toLowerCase());
}

// Pure, exported for tests. The note is the raw text of a model answer, so
// anything can be in it: a fenced or bare object, or no JSON at all. A note
// that is not an object still has a summary (its own text) so the caller is
// told what the receptionist heard.
export function parseCallNote(note) {
  const empty = { summary: "", name: "", phone: "", reason: "", wantsCallback: false, recommendation: "" };
  let raw;
  try {
    raw = JSON.parse(stripFence(note));
  } catch {
    return { ...empty, summary: cutField(note) };
  }
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { ...empty, summary: cutField(note) };
  }
  return {
    summary: cutField(raw.summary ?? raw.resumen),
    name: cutField(raw.nombre),
    phone: cutField(raw.telefono),
    reason: cutField(raw.motivo),
    wantsCallback: isCallback(raw.quiere_que_le_llamen),
    recommendation: cutField(raw.recomendacion),
  };
}

// `durationSeconds` arrives as a string from the template; anything that is
// not a number means the value was missing, and the line is left out.
function callDuration(durationSeconds) {
  const raw = String(durationSeconds ?? "").trim();
  if (!raw) return null;
  const seconds = Number(raw);
  if (!Number.isFinite(seconds) || seconds < 0) return null;
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)} min ${total % 60} s`;
}

const CALL_ENDED_LABEL = { user_hangup: "colgó quien llamaba" };
const VOICE_EMAIL_FOOTER = "Aviso automático del recepcionista de voz. Para dejar de recibirlo, responde a este correo.";

// Dograh sends UTC ISO; the team reads Spain time. Unparseable -> as sent.
function callTimeLabel(callTime) {
  const raw = oneLine(callTime);
  const d = new Date(raw);
  if (!raw || Number.isNaN(d.getTime())) return raw;
  return d.toLocaleString("es-ES", { timeZone: "Europe/Madrid", dateStyle: "short", timeStyle: "short" }) + " (hora de Madrid)";
}

// Pure, exported for tests. Same rules as handoffAlertEmail: plain text to the
// customer's own team, and nothing the caller said ever reaches the subject.
export function callNoteEmail({ companyName, runId, callTime, callerNumber, durationSeconds, disposition, note }) {
  const company = companyName || "tu negocio";
  const ended = oneLine(disposition);
  const endedLabel = CALL_ENDED_LABEL[ended] || ended;
  const duration = callDuration(durationSeconds);
  const lines = [`El recepcionista de voz de ${company} ha atendido una llamada.`, ""];
  if (oneLine(callTime)) lines.push(`Hora: ${callTimeLabel(callTime)}`);
  lines.push(`Llamó desde: ${oneLine(callerNumber) || "número oculto"}`);
  if (duration) lines.push(`Duración: ${duration}`);
  if (endedLabel) lines.push(`Cómo acabó: ${endedLabel}`);
  lines.push("", `¿Pide que le llamen?: ${note.wantsCallback ? "Sí" : "No"}`);
  if (note.name) lines.push(`Nombre: ${note.name}`);
  if (note.phone) lines.push(`Teléfono que dio: ${note.phone}`);
  if (note.reason) lines.push(`Motivo: ${note.reason}`);
  if (note.summary) lines.push(`Resumen: ${note.summary}`);
  if (note.recommendation) lines.push(`Le recomendamos: ${note.recommendation}`);
  lines.push("");
  if (oneLine(runId)) lines.push(`Llamada n.º ${oneLine(runId)} en Dograh.`, "");
  lines.push(VOICE_EMAIL_FOOTER);
  return {
    subject: `Llamada · ${oneLine(companyName || "Cliente")}${note.wantsCallback ? " · pide que le llamen" : ""}`,
    text: lines.join("\n"),
  };
}

// Never throws. No Telegram here: a caller's number and note never leave the
// email path (same sub-processor rule as the handoff alert).
export async function notifyCallEnded(entry, details) {
  if (!entry?.alertEmail) return "not_configured";
  const transport = getMailTransport();
  if (!transport) {
    // A deploy without SMTP is fixable: fail so Dograh retries, never drop.
    console.error(`voice call note not sent for ${entry.companyName}: BREVO_SMTP_USER/BREVO_SMTP_PASSWORD not set`);
    return "failed";
  }
  const email = callNoteEmail({ companyName: entry.companyName, ...details });
  try {
    await transport.sendMail({ from: ALERT_FROM, to: entry.alertEmail, subject: email.subject, text: email.text });
    return "sent";
  } catch (err) {
    console.error(`voice call note email failed for ${entry.companyName}: ${err.message}`);
    return "failed";
  }
}
