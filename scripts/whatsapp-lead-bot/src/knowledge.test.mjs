import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

test("searchCatalogue asks the site with the visitor's message and never throws", async () => {
  const { searchCatalogue } = await import("./knowledge.js");
  const entry = { chatwootAccountId: 3, siteUrl: "https://shoroban.com/", knowledgeToken: "tok" };
  let seen = null;
  globalThis.fetch = async (url, opts) => { seen = { url, auth: opts.headers.Authorization }; return { ok: true, json: async () => ({ products: [{ sku: "P1" }], categories: [] }) }; };
  const r = await searchCatalogue(entry, { catalogue: { search_path: "/api/knowledge/search" } }, "necesito una pluma");
  assert.equal(seen.url, "https://shoroban.com/api/knowledge/search?q=necesito%20una%20pluma&limit=8");
  assert.equal(seen.auth, "Bearer tok");
  assert.deepEqual(r, { products: [{ sku: "P1" }], categories: [] });
  assert.equal(await searchCatalogue(entry, { catalogue: {} }, "x"), null, "no search_path: no call");
  globalThis.fetch = async () => { throw new Error("ECONNRESET"); };
  assert.equal(await searchCatalogue(entry, { catalogue: { search_path: "/api/knowledge/search" } }, "x"), null);
});

// --- fetchKnowledge: snapshot fallbacks -------------------------------------

function tempFactsDir() {
  const dir = mkdtempSync(join(tmpdir(), "facts-"));
  process.env.FACTS_DIR = dir;
  return dir;
}

function shopEntry() {
  return { chatwootAccountId: 4, siteUrl: "https://shop.example/", knowledgeToken: "tok" };
}

test("fetchKnowledge: a failing site falls back to the saved snapshot", async () => {
  const { fetchKnowledge, clearKnowledgeCache } = await import("./knowledge.js");
  const { acceptFeed, resetSnapshotsForTests } = await import("./snapshot.js");
  tempFactsDir();
  resetSnapshotsForTests();
  clearKnowledgeCache();
  const entry = shopEntry();
  const feed = { business: { name: "Panadería" }, products: [] };
  acceptFeed(entry, feed);

  const previousFetch = globalThis.fetch;
  globalThis.fetch = async () => { throw new Error("ECONNREFUSED"); };
  try {
    assert.equal(await fetchKnowledge(entry), feed);
  } finally {
    globalThis.fetch = previousFetch;
    delete process.env.FACTS_DIR;
  }
});

test("fetchKnowledge: a rejected feed returns the previous snapshot", async () => {
  const { fetchKnowledge, clearKnowledgeCache } = await import("./knowledge.js");
  const { acceptFeed, resetSnapshotsForTests } = await import("./snapshot.js");
  tempFactsDir();
  resetSnapshotsForTests();
  clearKnowledgeCache();
  const entry = shopEntry();
  const good = { business: { name: "Panadería" }, products: Array.from({ length: 10 }, (_, i) => ({ name: `P${i}` })) };
  acceptFeed(entry, good);

  const previousFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ business: { name: "Panadería" }, products: [] }) });
  try {
    assert.equal(await fetchKnowledge(entry), good);
  } finally {
    globalThis.fetch = previousFetch;
    delete process.env.FACTS_DIR;
  }
});

test("fetchKnowledge: a first-ever rejected feed is still better than nothing", async () => {
  const { fetchKnowledge, clearKnowledgeCache } = await import("./knowledge.js");
  const { resetSnapshotsForTests } = await import("./snapshot.js");
  tempFactsDir();
  resetSnapshotsForTests();
  clearKnowledgeCache();
  const entry = shopEntry();

  const previousFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ business: {} }) });
  try {
    assert.deepEqual(await fetchKnowledge(entry), { business: {} });
  } finally {
    globalThis.fetch = previousFetch;
    delete process.env.FACTS_DIR;
  }
});

test("fetchKnowledge: the fetch carries an AbortSignal timeout", async () => {
  const { fetchKnowledge, clearKnowledgeCache } = await import("./knowledge.js");
  const { resetSnapshotsForTests } = await import("./snapshot.js");
  tempFactsDir();
  resetSnapshotsForTests();
  clearKnowledgeCache();
  const entry = shopEntry();

  const previousFetch = globalThis.fetch;
  let signal = null;
  globalThis.fetch = async (url, opts) => {
    signal = opts.signal;
    return { ok: true, status: 200, json: async () => ({ business: { name: "Panadería" } }) };
  };
  try {
    const data = await fetchKnowledge(entry);
    assert.equal(data.business.name, "Panadería");
    assert.ok(signal instanceof AbortSignal);
    assert.equal(signal.aborted, false);
  } finally {
    globalThis.fetch = previousFetch;
    delete process.env.FACTS_DIR;
  }
});
