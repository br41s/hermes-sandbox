import { test } from "node:test";
import assert from "node:assert/strict";
import { loadRegistry, findEntryByVoiceSecret } from "./registry.js";
import { parseCallNote, callNoteEmail, setMailTransportForTests } from "./notify.js";
import { processCallEnded, resetVoiceStateForTests } from "./voice.js";

const SECRET = "a".repeat(64);
const OTHER_SECRET = "b".repeat(64);

function setRegistry(entries) {
  delete process.env.REGISTRY_JSON_BASE64;
  process.env.REGISTRY_JSON = JSON.stringify(entries);
  loadRegistry();
}

function account(overrides = {}) {
  return { chatwootAccountId: 2, companyName: "Panadería", alertEmail: "equipo@panaderia.example", voiceWebhookSecret: SECRET, ...overrides };
}

function callBody(overrides = {}) {
  return {
    run_id: "11",
    call_time: "2026-12-11T13:41:59.512998+00:00",
    caller_number: "+34600000000",
    duration_seconds: "373",
    disposition: "user_hangup",
    note: '```json\n{"summary":"Quiere una web","nombre":"Lucas","telefono":"575573555","motivo":"presupuesto","quiere_que_le_llamen":true,"recomendacion":"Llamarle por la mañana"}\n```',
    ...overrides,
  };
}

function stubTransport(sent) {
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
}

// --- findEntryByVoiceSecret -------------------------------------------------

test("findEntryByVoiceSecret: the right secret finds the entry", () => {
  setRegistry({ "2": account() });
  assert.equal(findEntryByVoiceSecret(SECRET).companyName, "Panadería");
});

test("findEntryByVoiceSecret: a wrong secret finds nothing", () => {
  setRegistry({ "2": account() });
  assert.equal(findEntryByVoiceSecret(OTHER_SECRET), null);
});

test("findEntryByVoiceSecret: a configured secret shorter than 32 chars is ignored", () => {
  setRegistry({ "2": account({ voiceWebhookSecret: "short" }) });
  assert.equal(findEntryByVoiceSecret("short"), null);
});

test("findEntryByVoiceSecret: a disabled entry is ignored", () => {
  setRegistry({ "2": account({ enabled: false }) });
  assert.equal(findEntryByVoiceSecret(SECRET), null);
});

test("findEntryByVoiceSecret: a non-string secret is null", () => {
  setRegistry({ "2": account() });
  assert.equal(findEntryByVoiceSecret(undefined), null);
  assert.equal(findEntryByVoiceSecret(null), null);
  assert.equal(findEntryByVoiceSecret(123456789012345678901234567890123456789012), null);
});

// --- parseCallNote ----------------------------------------------------------

test("parseCallNote: fenced JSON is unwrapped and mapped", () => {
  const note = parseCallNote(callBody().note);
  assert.deepEqual(note, {
    summary: "Quiere una web",
    name: "Lucas",
    phone: "575573555",
    reason: "presupuesto",
    wantsCallback: true,
    recommendation: "Llamarle por la mañana",
  });
});

test("parseCallNote: plain JSON needs no fence", () => {
  const note = parseCallNote('{"summary":"Hola","nombre":"Ana","resumen":"ignored"}');
  assert.equal(note.summary, "Hola");
  assert.equal(note.name, "Ana");
});

test("parseCallNote: resumen is the summary when summary is absent", () => {
  const note = parseCallNote('{"resumen":"Desde resumen","quiere_que_le_llamen":"sí"}');
  assert.equal(note.summary, "Desde resumen");
  assert.equal(note.wantsCallback, true);
});

test("parseCallNote: only known truthy values mean wantsCallback", () => {
  for (const v of [true, "true", "sí", "SI", "yes"]) {
    assert.equal(parseCallNote(JSON.stringify({ quiere_que_le_llamen: v })).wantsCallback, true, JSON.stringify(v));
  }
  for (const v of [false, "false", "no", 1, null, undefined]) {
    assert.equal(parseCallNote(JSON.stringify({ quiere_que_le_llamen: v })).wantsCallback, false, JSON.stringify(v));
  }
});

test("parseCallNote: garbage text falls back to the note as summary", () => {
  const note = parseCallNote("  El cliente quiere que le llamen  ");
  assert.deepEqual(note, { summary: "El cliente quiere que le llamen", name: "", phone: "", reason: "", wantsCallback: false, recommendation: "" });
});

test("parseCallNote: empty note is all empty", () => {
  assert.deepEqual(parseCallNote(""), { summary: "", name: "", phone: "", reason: "", wantsCallback: false, recommendation: "" });
  assert.deepEqual(parseCallNote(undefined), { summary: "", name: "", phone: "", reason: "", wantsCallback: false, recommendation: "" });
});

test("parseCallNote: a 5000-char summary is cut to 1000 plus an ellipsis", () => {
  const note = parseCallNote(JSON.stringify({ summary: "x".repeat(5000) }));
  assert.equal(note.summary.length, 1001);
  assert.ok(note.summary.endsWith("…"));
});

// --- callNoteEmail ----------------------------------------------------------

test("callNoteEmail: subject says a callback is wanted", () => {
  const body = callBody();
  const { subject } = callNoteEmail({
    companyName: "Panadería",
    runId: body.run_id,
    callTime: body.call_time,
    callerNumber: body.caller_number,
    durationSeconds: body.duration_seconds,
    disposition: body.disposition,
    note: parseCallNote(body.note),
  });
  assert.equal(subject, "Llamada · Panadería · pide que le llamen");
});

test("callNoteEmail: subject without a callback, and never the caller's text", () => {
  const note = parseCallNote('{"summary":"una web","nombre":"Lucas","motivo":"presupuesto"}');
  const { subject } = callNoteEmail({ companyName: "Panadería", runId: "11", callTime: "x", callerNumber: "+34", durationSeconds: "373", disposition: "user_hangup", note });
  assert.equal(subject, "Llamada · Panadería");
  for (const pii of ["Lucas", "presupuesto", "una web", "34600000000"]) assert.ok(!subject.includes(pii), pii);
});

test("callNoteEmail: body has caller, duration and how it ended", () => {
  const body = callBody();
  const { text } = callNoteEmail({
    companyName: "Panadería",
    runId: body.run_id,
    callTime: body.call_time,
    callerNumber: body.caller_number,
    durationSeconds: body.duration_seconds,
    disposition: body.disposition,
    note: parseCallNote(body.note),
  });
  assert.ok(text.includes("Llamó desde: +34600000000"), text);
  assert.ok(text.includes("Duración: 6 min 13 s"), text);
  assert.ok(text.includes("Cómo acabó: colgó quien llamaba"), text);
  assert.ok(text.includes("¿Pide que le llamen?: Sí"), text);
  assert.ok(text.includes("Nombre: Lucas"), text);
  assert.ok(text.includes("Teléfono que dio: 575573555"), text);
  assert.ok(text.includes("Motivo: presupuesto"), text);
  assert.ok(text.includes("Resumen: Quiere una web"), text);
  assert.ok(text.includes("Le recomendamos: Llamarle por la mañana"), text);
  assert.ok(text.includes("Llamada n.º 11 en Dograh."), text);
  assert.ok(text.includes("Aviso automático del recepcionista de voz."), text);
});

test("callNoteEmail: a missing caller number is número oculto", () => {
  const { text } = callNoteEmail({ companyName: "X", runId: "1", callerNumber: "", note: parseCallNote("") });
  assert.ok(text.includes("Llamó desde: número oculto"), text);
});

test("callNoteEmail: empty fields and a non-numeric duration are omitted", () => {
  const { text } = callNoteEmail({ companyName: "X", runId: "1", callTime: "", callerNumber: "+34", durationSeconds: "unknown", disposition: "", note: parseCallNote("") });
  assert.ok(!text.includes("Duración:"), text);
  assert.ok(!text.includes("Cómo acabó:"), text);
  assert.ok(!text.includes("Hora:"), text);
  assert.ok(!text.includes("Nombre:"), text);
  assert.ok(!text.includes("Motivo:"), text);
  assert.ok(text.includes("¿Pide que le llamen?: No"), text);
});

// --- processCallEnded -------------------------------------------------------

test("processCallEnded: no header is 401", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  assert.deepEqual(await processCallEnded({ authorization: undefined, body: callBody() }), { status: 401, json: { ok: false } });
});

test("processCallEnded: a wrong secret is 401", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  assert.deepEqual(await processCallEnded({ authorization: `Bearer ${OTHER_SECRET}`, body: callBody() }), { status: 401, json: { ok: false } });
});

test("processCallEnded: a missing run_id is 400", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  const result = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody({ run_id: "  " }) });
  assert.deepEqual(result, { status: 400, json: { ok: false, error: "run_id required" } });
});

test("processCallEnded: a good call emails once; the same run is a duplicate", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  const sent = [];
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
  try {
    const first = await processCallEnded({ authorization: `bearer ${SECRET}`, body: callBody() });
    assert.deepEqual(first, { status: 200, json: { ok: true, emailed: true } });
    const second = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    assert.deepEqual(second, { status: 200, json: { ok: true, duplicate: true } });
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.equal(sent.length, 1);
  assert.equal(sent[0].to, "equipo@panaderia.example");
  assert.equal(sent[0].from, '"BigLobster" <hola@biglobster.top>');
  assert.equal(sent[0].subject, "Llamada · Panadería · pide que le llamen");
});

test("processCallEnded: a failed send is 503 and a retry still sends", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  setMailTransportForTests({ sendMail: async () => { throw new Error("smtp down"); } });
  try {
    assert.deepEqual(await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() }), { status: 503, json: { ok: false } });
  } finally {
    setMailTransportForTests(undefined);
  }
  const sent = [];
  stubTransport(sent);
  try {
    assert.deepEqual(await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() }), { status: 200, json: { ok: true, emailed: true } });
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.equal(sent.length, 1);
});

test("processCallEnded: an entry without alertEmail is 200, not emailed", async () => {
  setRegistry({ "2": account({ alertEmail: "" }) });
  resetVoiceStateForTests();
  const sent = [];
  stubTransport(sent);
  let result;
  try {
    result = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
  } finally {
    setMailTransportForTests(undefined);
  }
  assert.deepEqual(result, { status: 200, json: { ok: true, emailed: false } });
  assert.equal(sent.length, 0);
});

test("processCallEnded: a run_id that is not a plain id is 400 (never logged)", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  const result = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody({ run_id: "11\nvoice call note sent for X" }) });
  assert.equal(result.status, 400);
});

test("processCallEnded: two customers without chatwootAccountId do not share a run id", async () => {
  setRegistry({
    "a": account({ chatwootAccountId: undefined }),
    "b": account({ chatwootAccountId: undefined, companyName: "Taller", voiceWebhookSecret: OTHER_SECRET }),
  });
  resetVoiceStateForTests();
  const sent = [];
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
  try {
    const first = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    const second = await processCallEnded({ authorization: `Bearer ${OTHER_SECRET}`, body: callBody() });
    assert.deepEqual([first.json, second.json], [{ ok: true, emailed: true }, { ok: true, emailed: true }]);
    assert.equal(sent.length, 2);
  } finally {
    setMailTransportForTests(undefined);
  }
});

test("the registry example's placeholder secret never authenticates", async () => {
  const { readFileSync } = await import("node:fs");
  const example = JSON.parse(readFileSync(new URL("../registry.example.json", import.meta.url), "utf8"));
  setRegistry(example);
  for (const entry of Object.values(example)) assert.equal(findEntryByVoiceSecret(entry.voiceWebhookSecret), null);
});

test("processCallEnded: an overlapping retry of the same run emails once", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  const sent = [];
  let release;
  const gate = new Promise((r) => { release = r; });
  setMailTransportForTests({ sendMail: async (m) => { sent.push(m); await gate; } });
  try {
    const first = processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    const second = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    release();
    assert.deepEqual(second.json, { ok: true, duplicate: true });
    assert.deepEqual((await first).json, { ok: true, emailed: true });
    assert.equal(sent.length, 1);
  } finally {
    setMailTransportForTests(undefined);
  }
});

test("processCallEnded: missing SMTP credentials are 503, and the retry still sends", async () => {
  setRegistry({ "2": account() });
  resetVoiceStateForTests();
  setMailTransportForTests(null); // null = BREVO_SMTP_USER/PASSWORD not set
  try {
    const down = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    assert.deepEqual(down, { status: 503, json: { ok: false } });
    const sent = [];
    setMailTransportForTests({ sendMail: async (m) => { sent.push(m); } });
    const retry = await processCallEnded({ authorization: `Bearer ${SECRET}`, body: callBody() });
    assert.deepEqual(retry.json, { ok: true, emailed: true });
    assert.equal(sent.length, 1);
  } finally {
    setMailTransportForTests(undefined);
  }
});
