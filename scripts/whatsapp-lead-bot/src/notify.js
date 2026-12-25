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

// Pure, exported for tests. An order taken in the chat is not confirmed: the
// email asks the team to confirm it and send the customer how to pay. Same
// plain-text shape as handoffAlertEmail.
export function chatOrderAlertEmail({ companyName, channel, order, phone, conversationUrl, corrected }) {
  const lines = [
    corrected
      ? "El cliente ha corregido su pedido por chat. Este sustituye al anterior y está por confirmar."
      : `El asistente de ${companyName || "tu web"} ha tomado un pedido por chat. Está por confirmar: confírmalo con el cliente y envíale cómo pagar.`,
    "",
    `Canal: ${channel || "chat"}`,
    "",
  ];
  // Every order field comes from the model, which read the visitor: one line
  // each, so none can forge a "Responder en…" or payment line in the email.
  for (const line of order?.lineas || []) {
    let item = `- ${line.unidades} × ${oneLine(line.nombre)}`;
    if (line.ref) item += ` (ref ${oneLine(line.ref)})`;
    if (line.nota) item += ` · nota: ${oneLine(line.nota)}`;
    lines.push(item);
  }
  lines.push("");
  if (order?.nombre_cliente) lines.push(`Cliente: ${oneLine(order.nombre_cliente)}`);
  if (order?.empresa === true) lines.push("Empresa: sí (se le dieron los precios sin IVA)");
  if (order?.contacto) lines.push(`Contacto: ${oneLine(order.contacto)}`);
  if (phone) lines.push(`Teléfono (WhatsApp): ${oneLine(phone)}`);
  if (conversationUrl) lines.push(`Responder en Chatwoot: ${conversationUrl}`);
  lines.push("", EMAIL_FOOTER);
  return {
    subject: `${corrected ? "Pedido corregido por chat" : "Pedido por chat"} · ${oneLine(companyName || "Cliente")}`,
    text: lines.join("\n"),
  };
}

// Pure, exported for tests. Like the handoff alert, no visitor data on
// Telegram: company, channel, label and the Chatwoot link only.
export function chatOrderAlertText({ companyName, channel, conversationUrl, corrected }) {
  const label = corrected ? "pedido corregido (por confirmar)" : "pedido por chat (por confirmar)";
  const lines = [
    `🛒 <b>${escapeHtml(companyName || "Cliente")}</b> · ${escapeHtml(channel || "chat")} · ${label}`,
  ];
  if (conversationUrl) lines.push(`➡️ <a href="${escapeHtml(conversationUrl)}">Responder en Chatwoot</a>`);
  return lines.join("\n");
}

// Pure, exported for tests. A lead in a chat that follows business rules is
// not a handoff: the assistant keeps the conversation, so the email says so
// and carries the details for whoever wants to look in.
export function chatLeadAlertEmail({ companyName, channel, visitorMessage, lead, conversationUrl }) {
  const quote = String(visitorMessage || "").trim();
  const who = [lead?.name, lead?.email].filter(Boolean).join(" · ");
  const lines = [
    `El asistente de ${companyName || "tu web"} está atendiendo a un cliente interesado. La conversación sigue con el asistente: no hace falta que respondas, salvo que quieras.`,
    "",
    `Canal: ${channel || "chat"}`,
  ];
  if (quote) lines.push(`Mensaje del visitante: «${quote.length > MAX_QUOTE ? quote.slice(0, MAX_QUOTE) + "…" : quote}»`);
  if (who) lines.push(`Visitante: ${who}`);
  if (lead?.need) lines.push(`Necesita: ${lead.need}`);
  if (conversationUrl) lines.push("", `Responder en Chatwoot: ${conversationUrl}`);
  lines.push("", EMAIL_FOOTER);
  return {
    subject: `Cliente interesado en el chat · ${oneLine(companyName || "Cliente")}`,
    text: lines.join("\n"),
  };
}

// Pure, exported for tests. No visitor data on Telegram, same rule as above.
export function chatLeadAlertText({ companyName, channel, conversationUrl }) {
  const lines = [
    `👀 <b>${escapeHtml(companyName || "Cliente")}</b> · ${escapeHtml(channel || "chat")} · cliente interesado (lo atiende el asistente)`,
  ];
  if (conversationUrl) lines.push(`➡️ <a href="${escapeHtml(conversationUrl)}">Responder en Chatwoot</a>`);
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

// Same delivery and error handling as notifyHandoff: a failed chat alert
// must never break a turn.
export async function notifyChatOrder(entry, details) {
  const text = chatOrderAlertText({ companyName: entry?.companyName, ...details });
  const email = chatOrderAlertEmail({ companyName: entry?.companyName, ...details });
  const [emailed, telegraphed] = await Promise.all([
    deliverByEmail(entry, email, "pedido por chat"),
    deliverByTelegram(entry, text, "pedido por chat"),
  ]);
  return emailed || telegraphed;
}

// Same delivery and error handling as notifyHandoff: the lead stays with the
// assistant, so this is a heads-up, not a handoff.
export async function notifyChatLead(entry, details) {
  const text = chatLeadAlertText({ companyName: entry?.companyName, ...details });
  const email = chatLeadAlertEmail({ companyName: entry?.companyName, ...details });
  const [emailed, telegraphed] = await Promise.all([
    deliverByEmail(entry, email, "cliente interesado"),
    deliverByTelegram(entry, text, "cliente interesado"),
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

// The transcript order is the model's own summary of what the caller asked
// for: names may not match the catalogue, so it is a fallback for the email
// only, never a stored order. At most 30 items.
function parseTranscriptOrder(pedido) {
  if (!Array.isArray(pedido)) return [];
  return pedido.slice(0, 30).map((item) => ({
    producto: cutField(item?.producto),
    unidades: cutField(item?.unidades),
  }));
}

// Pure, exported for tests. The note is the raw text of a model answer, so
// anything can be in it: a fenced or bare object, or no JSON at all. A note
// that is not an object still has a summary (its own text) so the caller is
// told what the receptionist heard.
export function parseCallNote(note) {
  const empty = { summary: "", name: "", phone: "", reason: "", wantsCallback: false, recommendation: "", orderFromTranscript: [], forget: false };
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
    orderFromTranscript: parseTranscriptOrder(raw.pedido),
    // «Olvida mis datos»: only a JSON true counts (same rule as voz/olvido).
    forget: raw.olvidar_datos === true,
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

// --- voice order helpers ----------------------------------------------------

// "12,50": the team reads Spanish decimals. No € here so the CSV stays plain.
export function formatEur(n) {
  const value = Number(n);
  return Number.isFinite(value) ? value.toFixed(2).replace(".", ",") : "";
}

// Rounded to cents; null when any line has no price, so no total is invented.
function orderTotal(lines) {
  let sum = 0;
  for (const line of lines) {
    if (!Number.isFinite(line.precio_eur)) return null;
    sum += line.precio_eur * line.unidades;
  }
  return Math.round(sum * 100) / 100;
}

// Same rule for the VAT-free prices: null unless every line has one.
function orderNetTotal(lines) {
  let sum = 0;
  for (const line of lines) {
    if (!Number.isFinite(line.precio_sin_iva_eur)) return null;
    sum += line.precio_sin_iva_eur * line.unidades;
  }
  return Math.round(sum * 100) / 100;
}

// One text line per item: what the agent registered, with the site's data when
// the reference was verified.
function orderItemLine(line, answersPricing) {
  let text = `- ${line.unidades} × ${line.nombre}`;
  if (line.ref) text += ` (ref ${line.ref})`;
  if (answersPricing && Number.isFinite(line.precio_eur)) text += ` · ${formatEur(line.precio_eur)} € /u`;
  if (line.verificado === false) text += " · sin verificar";
  if (line.nota) text += ` · nota: ${line.nota}`;
  return text;
}

// Every cell is quoted and internal quotes are doubled. A cell that starts with
// = + - @ or a tab/CR gets a leading apostrophe so a spreadsheet never runs it
// as a formula (CSV injection).
function csvCell(value) {
  let text = String(value ?? "");
  if (/^[=+\-@\t\r]/.test(text)) text = "'" + text;
  return `"${text.replace(/"/g, '""')}"`;
}

// Pure, exported for tests: the order as a spreadsheet the team can open. UTF-8
// BOM and ; with decimal commas so Excel in Spain reads accents and numbers.
export function orderCsv(order, { answersPricing = false } = {}) {
  const lines = Array.isArray(order?.lineas) ? order.lineas : [];
  const rows = [
    ["ref", "producto", "unidades", "precio_unitario_eur", "subtotal_eur", "disponible", "verificado", "nota"],
  ];
  for (const line of lines) {
    const priced = answersPricing && Number.isFinite(line.precio_eur);
    rows.push([
      line.ref ?? "",
      line.nombre ?? "",
      line.unidades,
      priced ? formatEur(line.precio_eur) : "",
      priced ? formatEur(line.precio_eur * line.unidades) : "",
      line.disponible === true ? "si" : line.disponible === false ? "no" : "",
      line.verificado === true ? "si" : line.verificado === false ? "no" : "",
      line.nota ?? "",
    ]);
  }
  return "\uFEFF" + rows.map((cells) => cells.map(csvCell).join(";")).join("\r\n") + "\r\n";
}

function orderAttachment({ order, answersPricing, runId }) {
  const id = String(runId ?? "").replace(/[^A-Za-z0-9_-]/g, "") || "llamada";
  const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, "");
  return {
    filename: `pedido-${stamp}-${id}.csv`,
    content: orderCsv(order, { answersPricing }),
    contentType: "text/csv; charset=utf-8",
  };
}

const TABLE_HEAD = 'style="border:1px solid #ddd; padding:6px; text-align:left; background:#f3f3f3"';
const TABLE_CELL = 'style="border:1px solid #ddd; padding:6px; text-align:left"';

// The same columns as the CSV, price ones only when the customer publishes
// prices. Every value goes through escapeHtml; styles are inline only.
function orderTableHtml(lines, answersPricing) {
  const head = ["Ref", "Producto", "Unidades"];
  if (answersPricing) head.push("Precio/u", "Subtotal");
  head.push("Disponible", "Nota");
  const rows = lines.map((line) => {
    const cells = [line.ref ?? "", line.nombre ?? "", line.unidades];
    if (answersPricing) {
      cells.push(Number.isFinite(line.precio_eur) ? `${formatEur(line.precio_eur)} €` : "");
      cells.push(Number.isFinite(line.precio_eur) ? `${formatEur(line.precio_eur * line.unidades)} €` : "");
    }
    cells.push(line.disponible === true ? "Sí" : line.disponible === false ? "No" : "");
    cells.push(line.nota ?? "");
    return `<tr>${cells.map((cell) => `<td ${TABLE_CELL}>${escapeHtml(cell)}</td>`).join("")}</tr>`;
  }).join("");
  return (
    `<table style="border-collapse: collapse; width: 100%">` +
    `<thead><tr>${head.map((h) => `<th ${TABLE_HEAD}>${escapeHtml(h)}</th>`).join("")}</tr></thead>` +
    `<tbody>${rows}</tbody></table>`
  );
}

// Pure, exported for tests. Same rules as handoffAlertEmail: plain text to the
// customer's own team, and nothing the caller said ever reaches the subject.
export function callNoteEmail({ companyName, runId, callTime, callerNumber, durationSeconds, disposition, note, order, answersPricing }) {
  const company = companyName || "tu negocio";
  const ended = oneLine(disposition);
  const endedLabel = CALL_ENDED_LABEL[ended] || ended;
  const duration = callDuration(durationSeconds);
  const orderLines = Array.isArray(order?.lineas) ? order.lineas : [];
  const hasOrder = orderLines.length > 0;
  const transcript = Array.isArray(note.orderFromTranscript) ? note.orderFromTranscript : [];
  const transcriptOnly = !hasOrder && transcript.length > 0;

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

  if (hasOrder) {
    lines.push("", "Pedido");
    if (order.nombre_cliente) lines.push(`A nombre de: ${oneLine(order.nombre_cliente)}`);
    if (order.telefono) lines.push(`Teléfono para el pedido: ${oneLine(order.telefono)}`);
    if (order.empresa === true) lines.push("Empresa: sí (se le dieron los precios sin IVA)");
    for (const line of orderLines) lines.push(orderItemLine(line, answersPricing));
    const total = orderTotal(orderLines);
    if (total !== null) lines.push(`Total: ${formatEur(total)} €`);
    const netTotal = orderNetTotal(orderLines);
    if (order.empresa === true && netTotal !== null) lines.push(`Total sin IVA: ${formatEur(netTotal)} €`);
    lines.push("El pedido no está confirmado: confirma con el cliente precio, stock y entrega.");
  } else if (transcriptOnly) {
    lines.push("", "Pedido según la transcripción (sin referencias, revisar):");
    for (const item of transcript) lines.push(`- ${item.unidades} × ${item.producto}`);
  }

  lines.push("");
  if (oneLine(runId)) lines.push(`Llamada n.º ${oneLine(runId)} en Dograh.`, "");
  lines.push(VOICE_EMAIL_FOOTER);

  const html = [];
  html.push(`<p>${escapeHtml(`El recepcionista de voz de ${company} ha atendido una llamada.`)}</p>`);
  const meta = [];
  if (oneLine(callTime)) meta.push(`Hora: ${escapeHtml(callTimeLabel(callTime))}`);
  meta.push(`Llamó desde: ${escapeHtml(oneLine(callerNumber) || "número oculto")}`);
  if (duration) meta.push(`Duración: ${escapeHtml(duration)}`);
  if (endedLabel) meta.push(`Cómo acabó: ${escapeHtml(endedLabel)}`);
  meta.push(`¿Pide que le llamen?: ${note.wantsCallback ? "Sí" : "No"}`);
  if (note.name) meta.push(`Nombre: ${escapeHtml(note.name)}`);
  if (note.phone) meta.push(`Teléfono que dio: ${escapeHtml(note.phone)}`);
  if (note.reason) meta.push(`Motivo: ${escapeHtml(note.reason)}`);
  if (note.summary) meta.push(`Resumen: ${escapeHtml(note.summary)}`);
  if (note.recommendation) meta.push(`Le recomendamos: ${escapeHtml(note.recommendation)}`);
  html.push(`<p>${meta.join("<br>")}</p>`);

  if (hasOrder) {
    html.push("<p><strong>Pedido</strong></p>");
    const who = [];
    if (order.nombre_cliente) who.push(`A nombre de: ${escapeHtml(oneLine(order.nombre_cliente))}`);
    if (order.telefono) who.push(`Teléfono para el pedido: ${escapeHtml(oneLine(order.telefono))}`);
    if (order.empresa === true) who.push(escapeHtml("Empresa: sí (se le dieron los precios sin IVA)"));
    if (who.length) html.push(`<p>${who.join("<br>")}</p>`);
    html.push(orderTableHtml(orderLines, answersPricing));
    const total = orderTotal(orderLines);
    if (total !== null) html.push(`<p>Total: ${escapeHtml(formatEur(total))} €</p>`);
    const netTotal = orderNetTotal(orderLines);
    if (order.empresa === true && netTotal !== null) html.push(`<p>Total sin IVA: ${escapeHtml(formatEur(netTotal))} €</p>`);
    html.push(`<p>${escapeHtml("El pedido no está confirmado: confirma con el cliente precio, stock y entrega.")}</p>`);
  } else if (transcriptOnly) {
    html.push(`<p><strong>${escapeHtml("Pedido según la transcripción (sin referencias, revisar):")}</strong></p>`);
    html.push(`<ul>${transcript.map((item) => `<li>${escapeHtml(`${item.unidades} × ${item.producto}`)}</li>`).join("")}</ul>`);
  }

  if (oneLine(runId)) html.push(`<p>${escapeHtml(`Llamada n.º ${oneLine(runId)} en Dograh.`)}</p>`);
  html.push(`<p>${escapeHtml(VOICE_EMAIL_FOOTER)}</p>`);

  const attachments = hasOrder
    ? [orderAttachment({ order: { lineas: orderLines }, answersPricing, runId })]
    : [];

  return {
    subject: hasOrder
      ? `Pedido · ${oneLine(companyName || "Cliente")} · ${orderLines.length} ${orderLines.length === 1 ? "producto" : "productos"}`
      : `Llamada · ${oneLine(companyName || "Cliente")}${note.wantsCallback ? " · pide que le llamen" : ""}`,
    text: lines.join("\n"),
    html: html.join(""),
    attachments,
  };
}

// Never throws; same email delivery and logging as the handoff alert.
export async function notifyFactsFailure(entry, { subject, text }) {
  return deliverByEmail(entry, { subject, text }, "facts");
}

// Pure, exported for tests. A call the receptionist did not answer; `recordingUrl` when the
// caller left a message (it stays in the customer's own Twilio account).
export function missedCallEmail({ companyName, callerNumber, calledNumber, recordingUrl = null, durationSeconds = null }) {
  const company = oneLine(companyName || "tu negocio");
  const lines = [
    recordingUrl
      ? `Han dejado un mensaje en el buzón de voz de ${company}.`
      : `El recepcionista de voz de ${company} no ha podido atender una llamada. Ha saltado el buzón de voz.`,
    "",
    `Llamó desde: ${oneLine(callerNumber) || "número oculto"}`,
  ];
  if (oneLine(calledNumber)) lines.push(`Llamó a: ${oneLine(calledNumber)}`);
  if (recordingUrl) {
    const duration = callDuration(durationSeconds);
    if (duration) lines.push(`Duración: ${duration}`);
    lines.push("", `Escúchalo: ${recordingUrl}`, "La grabación está en tu cuenta de Twilio (Monitor → Logs → Call recordings).");
  } else {
    lines.push("", "Si deja un mensaje, te llega en otro correo.");
  }
  return {
    subject: `${recordingUrl ? "Mensaje de voz" : "Llamada sin atender"} · ${oneLine(companyName || "Cliente")}`,
    text: lines.join("\n"),
  };
}

// Never throws. Email only, like the call note: a caller's number never goes to Telegram.
export async function notifyMissedCall(entry, details) {
  const email = missedCallEmail({ companyName: entry?.companyName, ...details });
  return deliverByEmail(entry, email, details.recordingUrl ? "voicemail" : "missed call");
}

// Never throws; weekly digest and its preview both go to the entry's alertEmail.
export async function notifyDigest(entry, { subject, text }) {
  return deliverByEmail(entry, { subject, text }, "digest");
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
  const email = callNoteEmail({ companyName: entry.companyName, ...details, answersPricing: entry.answersPricing === true });
  try {
    const message = { from: ALERT_FROM, to: entry.alertEmail, subject: email.subject, text: email.text };
    if (email.html) message.html = email.html;
    if (email.attachments?.length) message.attachments = email.attachments;
    await transport.sendMail(message);
    return "sent";
  } catch (err) {
    console.error(`voice call note email failed for ${entry.companyName}: ${err.message}`);
    return "failed";
  }
}
