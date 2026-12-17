import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { diffFeeds, renderDigest, runDigestTick, startDigestScheduler } from "./digest.js";

function tempFactsDir(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "digest-"));
  const previous = process.env.FACTS_DIR;
  process.env.FACTS_DIR = dir;
  t.after(() => {
    if (previous === undefined) delete process.env.FACTS_DIR;
    else process.env.FACTS_DIR = previous;
  });
  return dir;
}

function baseFeed(overrides = {}) {
  return {
    business: { name: "Tienda", phone: "+34 600 000 000", description: "Una tienda" },
    operational_facts: ["Envío en 24 h", "Devolución en 30 días"],
    products: [
      {
        sku: "X",
        name: "Agente X",
        price_eur: 19.99,
        price_usd: 21.99,
        price_eur_year: 199.97,
        price_usd_year: 219.97,
        billing: "month",
        group: "Agentes",
        in_stock: true,
      },
      {
        sku: "Y",
        name: "Agente Y",
        price_eur: 29.99,
        billing: "month",
        group: "Agentes",
        in_stock: true,
      },
    ],
    offers: [
      { id: "o1", name: "Pack anual", min_items: 3, billing: "year", includes: "Dominio", refund: "30 días", open: true },
      { id: "o2", name: "Pack pareja", min_items: 2, billing: "year", eligible_skus: ["X", "Y"] },
    ],
    catalogue: { product_count: 2 },
    generated_at: "2026-12-01T00:00:00Z",
    etag: "abc",
    articles: [{ title: "Noticia" }],
    pages: { "/": {} },
    faq: [{ q: "?", a: "!" }],
    categories: [{ name: "General" }],
    ...overrides,
  };
}

const clone = (value) => JSON.parse(JSON.stringify(value));

test("diffFeeds: identical or ignored-key changes return null", () => {
  const feed = baseFeed();
  assert.equal(diffFeeds(feed, clone(feed)), null);
  const ignored = clone(feed);
  ignored.generated_at = "2026-12-10T00:00:00Z";
  ignored.etag = "other";
  ignored.articles = [];
  ignored.pages = {};
  ignored.faq = [];
  ignored.categories = [];
  assert.equal(diffFeeds(feed, ignored), null);
});

test("diffFeeds: price change, new product and removed product", () => {
  const oldFeed = baseFeed();
  const newFeed = clone(oldFeed);
  newFeed.products = [
    { ...newFeed.products[0], price_eur: 24.99 },
    { sku: "Z", name: "Agente Z", price_eur: 39.99 },
  ];
  const diff = diffFeeds(oldFeed, newFeed);
  assert.deepEqual(diff.products.added, ["Agente Z"]);
  assert.deepEqual(diff.products.removed, ["Agente Y"]);
  assert.deepEqual(diff.products.changed, [
    { name: "Agente X", field: "price_eur", from: 19.99, to: 24.99 },
  ]);
});

test("diffFeeds: shop mode ignores rotating sample but reports changes in common products", () => {
  const oldFeed = baseFeed({
    catalogue: { product_count: 19735 },
    products: [
      { sku: "A", name: "A", price_eur: 10 },
      { sku: "B", name: "B", price_eur: 20 },
      { sku: "C", name: "C", price_eur: 30 },
    ],
    offers: [],
  });
  const newFeed = clone(oldFeed);
  newFeed.products = [
    { sku: "B", name: "B", price_eur: 25 },
    { sku: "C", name: "C", price_eur: 30 },
    { sku: "D", name: "D", price_eur: 40 },
  ];
  const diff = diffFeeds(oldFeed, newFeed);
  assert.deepEqual(diff.products.added, []);
  assert.deepEqual(diff.products.removed, []);
  assert.deepEqual(diff.products.changed, [{ name: "B", field: "price_eur", from: 20, to: 25 }]);
});

test("diffFeeds: offers added, removed and changed", () => {
  const oldFeed = baseFeed();
  const newFeed = clone(oldFeed);
  newFeed.offers = [
    { ...newFeed.offers[0], min_items: 4 },
    { id: "o3", name: "Pack nuevo", min_items: 1 },
  ];
  const diff = diffFeeds(oldFeed, newFeed);
  assert.deepEqual(diff.offers.added, ["Pack nuevo"]);
  assert.deepEqual(diff.offers.removed, ["Pack pareja"]);
  assert.deepEqual(diff.offers.changed, [{ name: "Pack anual", fields: ["min_items"] }]);
});

test("diffFeeds: operational facts, business phone and catalogue count", () => {
  const oldFeed = baseFeed();
  const newFeed = clone(oldFeed);
  newFeed.operational_facts = ["Envío en 24 h", "Atención telefónica"];
  newFeed.business.phone = "+34 600 111 111";
  newFeed.catalogue.product_count = 3;
  const diff = diffFeeds(oldFeed, newFeed);
  assert.deepEqual(diff.facts.added, ["Atención telefónica"]);
  assert.deepEqual(diff.facts.removed, ["Devolución en 30 días"]);
  assert.deepEqual(diff.business, [
    { field: "phone", from: "+34 600 000 000", to: "+34 600 111 111" },
  ]);
  assert.deepEqual(diff.catalogue, { from: 2, to: 3 });
});

test("renderDigest: null for null, subject host, exact price line and overflow marker", () => {
  const entry = { siteUrl: "https://tienda.example", companyName: "Tienda" };
  assert.equal(renderDigest(entry, null, { since: "2026-12-21", until: "2026-12-28" }), null);

  const changes = {
    products: {
      added: [],
      removed: [],
      changed: [{ name: "Agente X", field: "price_eur_year", from: 199.97, to: 209.97 }],
    },
    offers: { added: [], removed: [], changed: [] },
    facts: { added: [], removed: [] },
    business: [],
    catalogue: null,
  };
  const mail = renderDigest(entry, changes, { since: "2026-12-21", until: "2026-12-28" });
  assert.equal(mail.subject, "Cambios en los datos de tu web (tienda.example) esta semana");
  assert.ok(mail.text.includes("Del 21/12/2026 al 28/12/2026, la web tienda.example"), mail.text);
  assert.ok(mail.text.includes("- Agente X: precio anual (€) pasa de 199.97 a 209.97"), mail.text);
  assert.ok(mail.text.includes("Si algo no es correcto, corrígelo en tu web"), mail.text);

  const many = {
    products: {
      added: Array.from({ length: 45 }, (_, i) => `Producto ${i}`),
      removed: [],
      changed: [],
    },
    offers: { added: [], removed: [], changed: [] },
    facts: { added: [], removed: [] },
    business: [],
    catalogue: null,
  };
  const longMail = renderDigest(entry, many, { since: "2026-12-21", until: "2026-12-28" });
  assert.ok(longMail.text.includes("- … y 5 cambios más"), longMail.text);
  assert.equal((longMail.text.match(/^- Nuevo:/gm) || []).length, 40);
});

test("runDigestTick: preview Sunday, send Monday, skip repeat ticks and honor weeklyDigest", async (t) => {
  const dir = tempFactsDir(t);
  const entryA = {
    chatwootAccountId: 1,
    companyName: "Tienda A",
    siteUrl: "https://a.example",
    alertEmail: "a@example.com",
  };
  const entryB = {
    chatwootAccountId: 2,
    companyName: "Tienda B",
    siteUrl: "https://b.example",
    alertEmail: "b@example.com",
    weeklyDigest: false,
  };
  const previewEntry = { alertEmail: "biglobster@example.com" };
  const feeds = { 1: baseFeed(), 2: baseFeed({ products: [{ sku: "B", name: "Producto B" }] }) };
  const sent = [];
  const previews = [];
  const deps = {
    getSnapshot: (entry) => ({ feed: feeds[entry.chatwootAccountId], fetchedAt: 1 }),
    sendCustomer: async (entry, mail) => {
      sent.push({ entry, mail });
      return true;
    },
    sendPreview: async (entry, mail) => {
      previews.push({ entry, mail });
      return true;
    },
    previewEntry,
    log: { log() {}, warn() {}, error() {} },
  };
  const entries = [entryA, entryB];

  // Sunday 2026-12-20 18:30 Madrid: first preview, no baselines yet.
  await runDigestTick({ now: new Date("2026-12-20T17:30:00Z"), entries, deps });
  assert.equal(previews.length, 1);
  assert.equal(previews[0].entry, previewEntry);
  assert.equal(previews[0].mail.subject, "Resumen semanal de cambios: lo que reciben mañana los clientes");
  assert.ok(previews[0].mail.text.includes("== Tienda A (a.example) =="));
  assert.ok(previews[0].mail.text.includes("== Tienda B (b.example) =="));
  assert.equal((previews[0].mail.text.match(/Primera semana: se guarda la referencia/g) || []).length, 2);
  assert.ok(previews[0].mail.text.includes('"weeklyDigest": false'));

  // 18:45 Madrid: same week, nothing more.
  await runDigestTick({ now: new Date("2026-12-20T17:45:00Z"), entries, deps });
  assert.equal(previews.length, 1);

  // Monday 2026-12-21 09:10 Madrid: first week writes baselines, sends no customer mail.
  await runDigestTick({ now: new Date("2026-12-21T08:10:00Z"), entries, deps });
  assert.equal(sent.length, 0);
  for (const entry of entries) {
    const baseline = JSON.parse(fs.readFileSync(path.join(dir, `account-${entry.chatwootAccountId}.digest.json`), "utf8"));
    assert.deepEqual(baseline.feed, feeds[entry.chatwootAccountId]);
  }
  const stateAfterFirstMonday = JSON.parse(fs.readFileSync(path.join(dir, "digest-state.json"), "utf8"));
  assert.equal(stateAfterFirstMonday.sendWeek, "2026-12-21");

  // Change A's price; Sunday 2026-12-27 preview shows A's line, B disabled.
  const changedFeed = clone(feeds[1]);
  changedFeed.products[0].price_eur_year = 209.97;
  feeds[1] = changedFeed;
  await runDigestTick({ now: new Date("2026-12-27T17:30:00Z"), entries, deps });
  assert.equal(previews.length, 2);
  assert.ok(previews[1].mail.text.includes("- Agente X: precio anual (€) pasa de 199.97 a 209.97"), previews[1].mail.text);
  assert.ok(previews[1].mail.text.includes("No recibe correo: weeklyDigest está desactivado."), previews[1].mail.text);

  // Monday 2026-12-28 09:10 Madrid: exactly one customer mail, to A; B none.
  await runDigestTick({ now: new Date("2026-12-28T08:10:00Z"), entries, deps });
  assert.equal(sent.length, 1);
  assert.equal(sent[0].entry, entryA);
  assert.equal(sent[0].mail.subject, "Cambios en los datos de tu web (a.example) esta semana");
  for (const entry of entries) {
    const baseline = JSON.parse(fs.readFileSync(path.join(dir, `account-${entry.chatwootAccountId}.digest.json`), "utf8"));
    assert.deepEqual(baseline.feed, feeds[entry.chatwootAccountId]);
  }

  // A second Monday tick sends nothing.
  await runDigestTick({ now: new Date("2026-12-28T09:10:00Z"), entries, deps });
  assert.equal(sent.length, 1);

  // Tuesday and Monday 08:59 do nothing.
  await runDigestTick({ now: new Date("2026-12-29T10:00:00Z"), entries, deps });
  await runDigestTick({ now: new Date("2027-01-04T07:59:00Z"), entries, deps });
  assert.equal(sent.length, 1);
  assert.equal(previews.length, 2);
});

test("runDigestTick: a throwing sender still sends the other customer and replaces both baselines", async (t) => {
  const dir = tempFactsDir(t);
  const entryA = { chatwootAccountId: 1, companyName: "A", siteUrl: "https://a.example", alertEmail: "a@example.com" };
  const entryB = { chatwootAccountId: 2, companyName: "B", siteUrl: "https://b.example", alertEmail: "b@example.com" };
  const feeds = { 1: baseFeed(), 2: baseFeed() };
  const sent = [];
  const deps = {
    getSnapshot: (entry) => ({ feed: feeds[entry.chatwootAccountId], fetchedAt: 1 }),
    sendCustomer: async (entry) => {
      if (entry.chatwootAccountId === 1) throw new Error("smtp down");
      sent.push(entry.chatwootAccountId);
      return true;
    },
    sendPreview: async () => true,
    previewEntry: { alertEmail: "biglobster@example.com" },
    log: { log() {}, warn() {}, error() {} },
  };
  await runDigestTick({ now: new Date("2026-12-21T08:10:00Z"), entries: [entryA, entryB], deps });

  feeds[1] = baseFeed({ operational_facts: ["Envío en 24 h", "Nuevo hecho"] });
  feeds[2] = baseFeed({ operational_facts: ["Envío en 24 h", "Otro hecho"] });
  await runDigestTick({ now: new Date("2026-12-28T08:10:00Z"), entries: [entryA, entryB], deps });

  assert.deepEqual(sent, [2]);
  for (const entry of [entryA, entryB]) {
    const baseline = JSON.parse(fs.readFileSync(path.join(dir, `account-${entry.chatwootAccountId}.digest.json`), "utf8"));
    assert.deepEqual(baseline.feed, feeds[entry.chatwootAccountId]);
  }
});

test("startDigestScheduler: WEEKLY_DIGEST=off returns null", (t) => {
  const previous = process.env.WEEKLY_DIGEST;
  process.env.WEEKLY_DIGEST = "off";
  t.after(() => {
    if (previous === undefined) delete process.env.WEEKLY_DIGEST;
    else process.env.WEEKLY_DIGEST = previous;
  });
  assert.equal(startDigestScheduler(() => []), null);
});

test("renderDigest: business fields reach the customer with a readable label, numeric skus match", () => {
  const changes = diffFeeds(
    { business: { biz_hours: "Mo-Fr 9:30-14:00" }, products: [{ sku: 7, name: "Papel", price_eur: 3 }] },
    { business: { biz_hours: "Mo-Fr 9:00-14:00" }, products: [{ sku: 7, name: "Papel A4", price_eur: 3 }] },
  );
  assert.deepEqual(changes.products.changed, [{ name: "Papel A4", field: "name", from: "Papel", to: "Papel A4" }]);
  const email = renderDigest({ siteUrl: "https://tienda.example" }, changes, {
    since: "2026-12-21T08:10:00Z",
    until: "2026-12-28T08:10:00Z",
  });
  assert.match(email.text, /^- horario: pasa de Mo-Fr 9:30-14:00 a Mo-Fr 9:00-14:00$/m);
});

test("runDigestTick: a customer whose receptionist has no number gets no digest, only a preview line", async (t) => {
  tempFactsDir(t);
  const entry = { chatwootAccountId: 3, companyName: "Tienda C", siteUrl: "https://c.example", alertEmail: "c@example.com", voiceLive: false };
  const feeds = { 3: baseFeed() };
  const sent = [];
  const previews = [];
  const deps = {
    getSnapshot: (e) => ({ feed: feeds[e.chatwootAccountId], fetchedAt: 1 }),
    sendCustomer: async (e, mail) => (sent.push({ e, mail }), true),
    sendPreview: async (e, mail) => (previews.push(mail), true),
    previewEntry: { alertEmail: "biglobster@example.com" },
    log: { log() {}, warn() {}, error() {} },
  };
  await runDigestTick({ now: new Date("2026-12-21T08:10:00Z"), entries: [entry], deps }); // first Monday: baseline
  const changed = clone(feeds[3]);
  changed.products[0].price_eur_year = 209.97;
  feeds[3] = changed;
  await runDigestTick({ now: new Date("2026-12-27T17:30:00Z"), entries: [entry], deps });
  assert.ok(previews[0].text.includes("No recibe correo: su recepcionista aún no tiene número (voiceLive: false)."), previews[0].text);
  await runDigestTick({ now: new Date("2026-12-28T08:10:00Z"), entries: [entry], deps });
  assert.equal(sent.length, 0);
});
