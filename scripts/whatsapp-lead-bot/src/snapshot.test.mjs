import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  acceptFeed,
  getSnapshot,
  loadSnapshotsFromDisk,
  refreshSnapshot,
  resetSnapshotsForTests,
  runRefreshPassForTests,
  setFactsAlertSenderForTests,
  snapshotState,
} from "./snapshot.js";
import { loadRegistry } from "./registry.js";

function tempFactsDir(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "facts-"));
  const previous = process.env.FACTS_DIR;
  process.env.FACTS_DIR = dir;
  t.after(() => {
    if (previous === undefined) delete process.env.FACTS_DIR;
    else process.env.FACTS_DIR = previous;
  });
  return dir;
}

function shopEntry(overrides = {}) {
  return {
    chatwootAccountId: 9,
    companyName: "Panadería",
    siteUrl: "https://shop.example",
    knowledgeToken: "tok",
    alertEmail: "equipo@panaderia.example",
    ...overrides,
  };
}

function feedWith(products, name = "Panadería") {
  return { business: { name }, products: Array.from({ length: products }, (_, i) => ({ name: `P${i}` })) };
}

function fileFor(dir, entry) {
  return path.join(dir, `account-${entry.chatwootAccountId}.json`);
}

const realFetch = globalThis.fetch;

test("acceptFeed: a valid feed goes to memory and disk, atomically", (t) => {
  const dir = tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  const feed = feedWith(5);

  assert.deepEqual(acceptFeed(entry, feed), { accepted: true });

  const snapshot = getSnapshot(entry);
  assert.equal(snapshot.feed, feed);
  assert.ok(Number.isFinite(snapshot.fetchedAt));
  const stored = JSON.parse(fs.readFileSync(fileFor(dir, entry), "utf8"));
  assert.deepEqual(stored.feed, feed);
  assert.equal(stored.fetchedAt, snapshot.fetchedAt);
  assert.deepEqual(fs.readdirSync(dir), ["account-9.json"], "no .tmp left behind");
});

test("acceptFeed: an identical feed is not rewritten to disk", (t) => {
  const dir = tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  const feed = feedWith(5);
  acceptFeed(entry, feed);

  const file = fileFor(dir, entry);
  const past = new Date(2000, 0, 1);
  fs.utimesSync(file, past, past);
  const before = fs.statSync(file).mtimeMs;

  assert.equal(acceptFeed(entry, JSON.parse(JSON.stringify(feed))).accepted, true);
  assert.equal(fs.statSync(file).mtimeMs, before);
});

test("acceptFeed: a shrink of more than half is rejected and the old copy stays", (t) => {
  const dir = tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  const big = feedWith(10);
  acceptFeed(entry, big);

  const result = acceptFeed(entry, feedWith(3));
  assert.equal(result.accepted, false);
  assert.match(result.reason, /products/);
  assert.equal(getSnapshot(entry).feed, big);
  assert.equal(JSON.parse(fs.readFileSync(fileFor(dir, entry), "utf8")).feed.products.length, 10);
});

test("acceptFeed: a feed without a business name is rejected", (t) => {
  tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  assert.equal(acceptFeed(entry, { business: { name: "  " } }).accepted, false);
  assert.equal(acceptFeed(entry, { business: {} }).accepted, false);
  assert.equal(acceptFeed(entry, null).accepted, false);
  assert.equal(getSnapshot(entry), null);
});

test("loadSnapshotsFromDisk: restores the stored feed and date as source disk", (t) => {
  const dir = tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  const feed = feedWith(5);
  fs.writeFileSync(fileFor(dir, entry), JSON.stringify({ fetchedAt: 1700000000000, feed }));

  loadSnapshotsFromDisk([entry]);

  assert.deepEqual(getSnapshot(entry), { feed, fetchedAt: 1700000000000 });
  assert.equal(snapshotState()["9"].source, "disk");
  assert.ok(snapshotState()["9"].ageMs >= 0);
});

test("loadSnapshotsFromDisk: a missing file is silent, an unreadable one warns once", (t) => {
  const dir = tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  loadSnapshotsFromDisk([entry]);
  assert.equal(getSnapshot(entry), null, "ENOENT is not a warning");

  fs.writeFileSync(fileFor(dir, entry), "{not json");
  const warnings = [];
  const realWarn = console.warn;
  console.warn = (...args) => warnings.push(args.join(" "));
  try {
    loadSnapshotsFromDisk([entry]);
  } finally {
    console.warn = realWarn;
  }
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /cannot read/);
  assert.equal(getSnapshot(entry), null);
});

test("acceptFeed: an unwritable facts dir logs once and keeps memory working", (t) => {
  const dir = tempFactsDir(t);
  const blocker = path.join(dir, "blocker");
  fs.writeFileSync(blocker, "");
  process.env.FACTS_DIR = path.join(blocker, "facts");
  resetSnapshotsForTests();
  const entry = shopEntry();

  const errors = [];
  const realError = console.error;
  console.error = (...args) => errors.push(args.join(" "));
  try {
    acceptFeed(entry, feedWith(5));
    acceptFeed(entry, feedWith(6));
  } finally {
    console.error = realError;
  }

  assert.equal(errors.filter((line) => line.includes("facts: disk unavailable")).length, 1);
  assert.equal(getSnapshot(entry).feed.products.length, 6);
});

test("refreshSnapshot: 500, timeout and bad JSON return false and never throw", async (t) => {
  tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  setFactsAlertSenderForTests(async () => {});

  try {
    globalThis.fetch = async () => ({ ok: false, status: 500, json: async () => ({}) });
    assert.equal(await refreshSnapshot(entry), false);

    globalThis.fetch = async () => {
      throw new Error("The operation was aborted due to timeout");
    };
    assert.equal(await refreshSnapshot(entry), false);

    globalThis.fetch = async () => ({
      ok: true,
      json: async () => {
        throw new SyntaxError("bad json");
      },
    });
    assert.equal(await refreshSnapshot(entry), false);
  } finally {
    globalThis.fetch = realFetch;
    setFactsAlertSenderForTests(undefined);
  }

  assert.equal(getSnapshot(entry), null, "a failed fetch never stores anything");
  assert.equal(await refreshSnapshot({ chatwootAccountId: 1, siteUrl: "https://x.example" }), false, "no token: skipped");
});

test("refreshSnapshot: a fetch failure after a good copy keeps the good copy", async (t) => {
  tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  const feed = feedWith(5);
  acceptFeed(entry, feed);

  try {
    globalThis.fetch = async () => {
      throw new Error("ECONNREFUSED");
    };
    assert.equal(await refreshSnapshot(entry), false);
  } finally {
    globalThis.fetch = realFetch;
  }
  assert.equal(getSnapshot(entry).feed, feed);
});

test("refresher pass: two consecutive failures alert once until a good pass", async (t) => {
  tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  const alerts = [];
  setFactsAlertSenderForTests(async (target, mail) => {
    alerts.push({ to: target.alertEmail, ...mail });
  });

  try {
    globalThis.fetch = async () => {
      throw new Error("connect ECONNREFUSED 127.0.0.1:443");
    };
    await runRefreshPassForTests([entry]);
    assert.equal(alerts.length, 0, "one failure is not a streak");
    await runRefreshPassForTests([entry]);
    assert.equal(alerts.length, 1);
    await runRefreshPassForTests([entry]);
    assert.equal(alerts.length, 1, "no second email while it keeps failing");

    globalThis.fetch = async () => ({ ok: true, json: async () => feedWith(5) });
    await runRefreshPassForTests([entry]);
    assert.ok(getSnapshot(entry), "the good pass restores the copy");

    globalThis.fetch = async () => {
      throw new Error("connect ECONNREFUSED 127.0.0.1:443");
    };
    await runRefreshPassForTests([entry]);
    await runRefreshPassForTests([entry]);
    assert.equal(alerts.length, 2, "a new streak alerts again");
  } finally {
    globalThis.fetch = realFetch;
    setFactsAlertSenderForTests(undefined);
  }

  assert.equal(alerts[0].to, "equipo@panaderia.example");
  assert.equal(alerts[0].subject, "[Panadería] No se pueden leer los datos de la web");
  assert.match(alerts[0].text, /no se puede leer shop\.example: connect ECONNREFUSED/);
  assert.ok(alerts[0].text.includes("Ali y el chat siguen usando la última copia buena."));
  assert.ok(!alerts[0].text.includes("tok"), "never the token");
  assert.ok(!alerts[0].text.includes("/api/"), "never the full URL");
  assert.match(alerts[1].text, /última copia buena, del \d{2}\/\d{2}\/\d{4} \d{2}:\d{2} UTC\./);
});

test("refresher pass: a rejected feed counts as a failed pass", async (t) => {
  tempFactsDir(t);
  resetSnapshotsForTests();
  const entry = shopEntry();
  const big = feedWith(10);
  acceptFeed(entry, big);
  const alerts = [];
  setFactsAlertSenderForTests(async (target, mail) => alerts.push(mail));

  try {
    globalThis.fetch = async () => ({ ok: true, json: async () => feedWith(3) });
    await runRefreshPassForTests([entry]);
    assert.equal(alerts.length, 0);
    await runRefreshPassForTests([entry]);
    assert.equal(alerts.length, 1);
  } finally {
    globalThis.fetch = realFetch;
    setFactsAlertSenderForTests(undefined);
  }

  assert.equal(getSnapshot(entry).feed, big);
  assert.match(alerts[0].text, /products shrank from 10 to 3/);
});

test("refresher pass: a customer whose receptionist has no number never gets the alert; BigLobster does", async (t) => {
  tempFactsDir(t);
  resetSnapshotsForTests();
  const savedJson = process.env.REGISTRY_JSON;
  const savedB64 = process.env.REGISTRY_JSON_BASE64;
  delete process.env.REGISTRY_JSON_BASE64;
  process.env.REGISTRY_JSON = JSON.stringify({ 2: { chatwootAccountId: 2, companyName: "BigLobster", alertEmail: "equipo@biglobster.example" } });
  loadRegistry();
  const entry = shopEntry({ voiceLive: false });
  const alerts = [];
  setFactsAlertSenderForTests(async (target, mail) => alerts.push({ to: target.alertEmail, ...mail }));
  try {
    globalThis.fetch = async () => {
      throw new Error("connect ECONNREFUSED 127.0.0.1:443");
    };
    await runRefreshPassForTests([entry]);
    await runRefreshPassForTests([entry]);
    assert.equal(alerts.length, 1);
    assert.equal(alerts[0].to, "equipo@biglobster.example");
    assert.equal(alerts[0].subject, "[Panadería] No se pueden leer los datos de la web");
  } finally {
    globalThis.fetch = realFetch;
    setFactsAlertSenderForTests(undefined);
    process.env.REGISTRY_JSON = savedJson ?? "{}";
    loadRegistry();
    if (savedJson === undefined) delete process.env.REGISTRY_JSON;
    if (savedB64 !== undefined) process.env.REGISTRY_JSON_BASE64 = savedB64;
  }
});
