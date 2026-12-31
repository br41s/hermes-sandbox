import { test } from "node:test";
import assert from "node:assert/strict";
import { writeFileSync, unlinkSync } from "node:fs";
import { createHmac } from "node:crypto";
import {
  _resetHermesRegistryForTests,
  biglobsterNoticeEntry,
  getRegistryEntry,
  hermesRegistryState,
  loadRegistry,
  refreshHermesRegistry,
  refreshSeconds,
} from "./registry.js";
import { resolveBusinessRules } from "./business.js";

const SAMPLE = { "2": { chatwootAccountId: 2, siteUrl: "https://example.com", enabled: true } };

function clearEnv() {
  delete process.env.REGISTRY_JSON_BASE64;
  delete process.env.REGISTRY_JSON;
}

test("loads from REGISTRY_JSON_BASE64 when set", () => {
  clearEnv();
  process.env.REGISTRY_JSON_BASE64 = Buffer.from(JSON.stringify(SAMPLE)).toString("base64");
  const result = loadRegistry();
  assert.deepEqual(result, SAMPLE);
  clearEnv();
});

test("REGISTRY_JSON_BASE64 survives a quote-stripping-style corruption of raw JSON", () => {
  // This is the exact failure mode found live on Zeabur: its .env loader
  // strips double quotes from values, so raw REGISTRY_JSON becomes
  // invalid JSON in the running container. Base64 has no quote
  // characters for that kind of loader to touch.
  clearEnv();
  const raw = JSON.stringify(SAMPLE);
  const corrupted = raw.replace(/"/g, ""); // simulates the quote-stripping bug
  assert.throws(() => JSON.parse(corrupted)); // confirms the bug would break raw JSON
  process.env.REGISTRY_JSON_BASE64 = Buffer.from(raw).toString("base64");
  const result = loadRegistry(); // base64 form is unaffected
  assert.deepEqual(result, SAMPLE);
  clearEnv();
});

test("falls back to REGISTRY_JSON when base64 form is absent", () => {
  clearEnv();
  process.env.REGISTRY_JSON = JSON.stringify(SAMPLE);
  const result = loadRegistry();
  assert.deepEqual(result, SAMPLE);
  clearEnv();
});

test("REGISTRY_JSON_BASE64 takes priority over REGISTRY_JSON when both are set", () => {
  clearEnv();
  process.env.REGISTRY_JSON = JSON.stringify({ "9": { chatwootAccountId: 9 } });
  process.env.REGISTRY_JSON_BASE64 = Buffer.from(JSON.stringify(SAMPLE)).toString("base64");
  const result = loadRegistry();
  assert.deepEqual(result, SAMPLE);
  clearEnv();
});

test("throws a clear error when REGISTRY_JSON_BASE64 doesn't decode to valid JSON", () => {
  clearEnv();
  process.env.REGISTRY_JSON_BASE64 = Buffer.from("not json").toString("base64");
  assert.throws(() => loadRegistry(), /Failed to parse REGISTRY_JSON_BASE64/);
  clearEnv();
});

test("falls back to a file on disk when no env var is set", () => {
  clearEnv();
  const tmpPath = "./__test_registry.json";
  writeFileSync(tmpPath, JSON.stringify(SAMPLE));
  try {
    const result = loadRegistry(tmpPath);
    assert.deepEqual(result, SAMPLE);
  } finally {
    unlinkSync(tmpPath);
  }
});

// --- Hermes registry (Contract 1) --------------------------------------------

const REG_SECRET = "r".repeat(40);
const REG_URL = "https://hermes.example/api/bl/chat/registry";
const REG_ENV = { HERMES_REGISTRY_URL: REG_URL, BL_CHAT_REGISTRY_SECRET: REG_SECRET };
const SECRETS = ["sk-or-hermes-5", "bot-token-5", "hook-secret-5", "know-token-5", "sk-or-local-2", REG_SECRET];
const LOCAL = { "2": { chatwootAccountId: 2, siteUrl: "https://local.example", openrouterApiKey: "sk-or-local-2", enabled: true } };
const HERMES_BODY = {
  version: "abcd1234ef",
  entries: {
    "2": { siteUrl: "https://hermes-loses.example", openrouterApiKey: "sk-or-hermes-2", enabled: true },
    "5": {
      siteUrl: "https://cliente.example",
      openrouterApiKey: "sk-or-hermes-5",
      agentBotToken: "bot-token-5",
      webhookSecret: "hook-secret-5",
      knowledgeToken: "know-token-5",
      enabled: true,
    },
  },
};

function respond(body, status = 200) {
  return async () => ({ ok: status >= 200 && status < 300, status, json: async () => body });
}

// Every line the module logs, through the injected logger and through console.
function captureLogs() {
  const lines = [];
  const log = { log: (m) => lines.push(String(m)), warn: (m) => lines.push(String(m)), error: (m) => lines.push(String(m)) };
  const saved = { log: console.log, warn: console.warn, error: console.error };
  for (const k of Object.keys(saved)) console[k] = (...args) => lines.push(args.map(String).join(" "));
  return { lines, log, restore: () => Object.assign(console, saved) };
}

async function freshWithHermes(log) {
  clearEnv();
  process.env.REGISTRY_JSON = JSON.stringify(LOCAL);
  loadRegistry();
  _resetHermesRegistryForTests();
  return refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond(HERMES_BODY), log });
}

test("hermes: the local registry wins per account id; hermes fills in the rest with its account id", async () => {
  const cap = captureLogs();
  try {
    assert.equal(await freshWithHermes(cap.log), "ok");
    assert.equal(getRegistryEntry(2).siteUrl, "https://local.example");
    const five = getRegistryEntry(5);
    assert.equal(five.siteUrl, "https://cliente.example");
    assert.equal(five.chatwootAccountId, 5); // the knowledge cache is keyed on it
    assert.ok(cap.lines.includes("registry: 2 hermes entries (version abcd1234)"));
  } finally {
    cap.restore();
    clearEnv();
  }
});

test("hermes: the request is signed over <t>.GET.<path>", async () => {
  clearEnv();
  process.env.REGISTRY_JSON = JSON.stringify(LOCAL);
  loadRegistry();
  _resetHermesRegistryForTests();
  let seen;
  const fetchImpl = async (url, init) => {
    seen = { url, init };
    return respond(HERMES_BODY)();
  };
  await refreshHermesRegistry({ env: REG_ENV, fetchImpl, now: () => 1_700_000_000_123, log: captureLogs().log });
  const expected = createHmac("sha256", REG_SECRET).update("1700000000.GET./api/bl/chat/registry").digest("hex");
  assert.equal(seen.url, REG_URL);
  assert.equal(seen.init.method, "GET");
  assert.equal(seen.init.headers["X-BL-Chat-Signature"], `t=1700000000,v1=${expected}`);
  clearEnv();
});

test("hermes: a fetch error keeps the last good registry", async () => {
  const cap = captureLogs();
  try {
    await freshWithHermes(cap.log);
    const fail = async () => {
      throw Object.assign(new Error(`connect failed to ${REG_URL} with ${REG_SECRET}`), { name: "TypeError" });
    };
    assert.equal(await refreshHermesRegistry({ env: REG_ENV, fetchImpl: fail, log: cap.log }), "failed");
    assert.equal(getRegistryEntry(5).siteUrl, "https://cliente.example");
    assert.ok(cap.lines.includes("registry: hermes fetch failed (TypeError); keeping the last good registry"));
    // The same failure again is not logged again.
    await refreshHermesRegistry({ env: REG_ENV, fetchImpl: fail, log: cap.log });
    assert.equal(cap.lines.filter((l) => l.includes("fetch failed")).length, 1);
    assert.equal(hermesRegistryState(REG_ENV).lastFailure, "TypeError");
  } finally {
    cap.restore();
    clearEnv();
  }
});

test("hermes: a 401 (bad signature) or a malformed body keeps the last good registry", async () => {
  const cap = captureLogs();
  try {
    await freshWithHermes(cap.log);
    assert.equal(await refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond({ status: "refused" }, 401), log: cap.log }), "failed");
    assert.equal(getRegistryEntry(5).siteUrl, "https://cliente.example");
    assert.ok(cap.lines.some((l) => l.includes("(HTTP 401)")));
    for (const body of [{ entries: {} }, { version: "x", entries: [] }, { version: "x", entries: { abc: {} } }, null]) {
      assert.equal(await refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond(body), log: cap.log }), "failed");
      assert.equal(getRegistryEntry(5).siteUrl, "https://cliente.example");
    }
    assert.ok(cap.lines.some((l) => l.includes("(InvalidRegistryBody)")));
    // Recovery replaces it with what Hermes serves now.
    const next = { version: "ffff0000", entries: { "6": { siteUrl: "https://seis.example", openrouterApiKey: "sk-or-6" } } };
    assert.equal(await refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond(next), log: cap.log }), "ok");
    assert.equal(getRegistryEntry(5), null);
    assert.equal(getRegistryEntry(6).chatwootAccountId, 6);
    assert.ok(cap.lines.includes("registry: hermes fetch recovered"));
  } finally {
    cap.restore();
    clearEnv();
  }
});

test("hermes: an entry whose businessRules text nobody has is left out", async () => {
  const cap = captureLogs();
  try {
    clearEnv();
    process.env.REGISTRY_JSON = JSON.stringify(LOCAL);
    loadRegistry();
    _resetHermesRegistryForTests();
    const body = { version: "bb", entries: {
      "8": { siteUrl: "https://ocho.example", openrouterApiKey: "k", businessRules: "ejemplo" },
      "7": { siteUrl: "https://siete.example", openrouterApiKey: "k", businessRules: "solo-hermes" },
      "9": { siteUrl: "https://nueve.example", openrouterApiKey: "k", businessRules: "no-such-file" },
    }, rules: { "solo-hermes": "### Suyas" } };
    await refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond(body), log: cap.log });
    assert.ok(getRegistryEntry(8));
    assert.ok(getRegistryEntry(7), "its text came with it");
    assert.equal(getRegistryEntry(9), null);
    assert.ok(cap.lines.some((l) => l.includes("hermes entry 9 skipped")));
  } finally {
    cap.restore();
    clearEnv();
  }
});

test("hermes: no key, token or the signing secret ever reaches a log line", async () => {
  const cap = captureLogs();
  try {
    await freshWithHermes(cap.log);
    const leaky = async () => {
      throw Object.assign(new Error(`boom sk-or-hermes-5 ${REG_SECRET}`), { name: "SyntaxError" });
    };
    await refreshHermesRegistry({ env: REG_ENV, fetchImpl: leaky, log: cap.log });
    await refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond({ status: "refused" }, 401), log: cap.log });
    await refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond({ version: 1 }), log: cap.log });
    await refreshHermesRegistry({ env: { ...REG_ENV, BL_CHAT_REGISTRY_SECRET: "short" }, fetchImpl: respond(HERMES_BODY), log: cap.log });
    await refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond({ ...HERMES_BODY, version: "changed1" }), log: cap.log });
    assert.ok(cap.lines.length >= 4);
    const all = cap.lines.join("\n");
    for (const secret of SECRETS) assert.ok(!all.includes(secret), "a secret reached the logs");
    assert.ok(!JSON.stringify(hermesRegistryState(REG_ENV)).includes("sk-or"));
  } finally {
    cap.restore();
    clearEnv();
  }
});

test("hermes: off unless both the URL and the secret are set; refresh interval defaults to 60 s", async () => {
  assert.equal(await refreshHermesRegistry({ env: { HERMES_REGISTRY_URL: REG_URL }, fetchImpl: respond(HERMES_BODY) }), "off");
  assert.equal(await refreshHermesRegistry({ env: { BL_CHAT_REGISTRY_SECRET: REG_SECRET }, fetchImpl: respond(HERMES_BODY) }), "off");
  assert.equal(refreshSeconds({}), 60);
  assert.equal(refreshSeconds({ REGISTRY_REFRESH_SECONDS: "120" }), 120);
  assert.equal(refreshSeconds({ REGISTRY_REFRESH_SECONDS: "1" }), 60);
  assert.equal(refreshSeconds({ REGISTRY_REFRESH_SECONDS: "abc" }), 60);
});

test("biglobsterNoticeEntry: only the local registry; a Hermes entry with that id never gets BigLobster's notices", async () => {
  const cap = captureLogs();
  const saved = process.env.DIGEST_PREVIEW_ACCOUNT;
  try {
    await freshWithHermes(cap.log);
    process.env.DIGEST_PREVIEW_ACCOUNT = "5"; // held only by Hermes
    assert.ok(getRegistryEntry("5"), "Hermes's 5 is in the merged view");
    assert.equal(biglobsterNoticeEntry(), null);
    process.env.DIGEST_PREVIEW_ACCOUNT = "2"; // held locally
    assert.equal(biglobsterNoticeEntry().siteUrl, "https://local.example");
  } finally {
    cap.restore();
    if (saved === undefined) delete process.env.DIGEST_PREVIEW_ACCOUNT;
    else process.env.DIGEST_PREVIEW_ACCOUNT = saved;
    _resetHermesRegistryForTests();
  }
});

test("hermes: the rules edited on /reglas win over the file, and leave with them", async () => {
  const cap = captureLogs();
  const text = () => resolveBusinessRules({ businessRules: "ejemplo" }, null);
  const fetchBody = (body) => refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond(body), log: cap.log });
  try {
    await freshWithHermes(cap.log);
    assert.equal(text().source, "file");
    await fetchBody({ ...HERMES_BODY, version: "v2", rules: { ejemplo: "\n### Del panel\n" } });
    assert.deepEqual(text(), { text: "### Del panel", takesOrders: true, source: "panel" });
    // The site's own rules still come first, and another customer's name is untouched.
    assert.equal(resolveBusinessRules({ businessRules: "ejemplo" }, { business_rules: { sells: "Coco" } }).source, "site");
    assert.throws(() => resolveBusinessRules({ businessRules: "otro-ejemplo" }, null), /otro-ejemplo\.md/);
    // A failed fetch keeps them; a body without them brings the file back.
    await refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond({}, 503), log: cap.log });
    assert.equal(text().source, "panel");
    await fetchBody({ ...HERMES_BODY, version: "v3" });
    assert.equal(text().source, "file");
  } finally {
    cap.restore();
    _resetHermesRegistryForTests();
    clearEnv();
  }
});

test("hermes: rules that cannot be used are ignored without losing the customers", async () => {
  const cap = captureLogs();
  try {
    await freshWithHermes(cap.log);
    for (const [i, bad] of [{ ejemplo: "" }, { ejemplo: 7 }, { ejemplo: "x".repeat(20_001) }, { "../x": "hola" }, []].entries()) {
      const body = { ...HERMES_BODY, version: `bad${i}`, rules: bad };
      assert.equal(await refreshHermesRegistry({ env: REG_ENV, fetchImpl: respond(body), log: cap.log }), "ok");
      assert.equal(resolveBusinessRules({ businessRules: "ejemplo" }, null).source, "file");
      assert.equal(getRegistryEntry(5).siteUrl, "https://cliente.example");
    }
    assert.ok(!cap.lines.some((l) => l.includes("hola")), "a rule text is never logged");
  } finally {
    cap.restore();
    _resetHermesRegistryForTests();
    clearEnv();
  }
});
