import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import {
  hasBusinessRules, loadBusinessRules, loadPanelRulesFromDisk, resolveBusinessRules, savePanelRules, setPanelRules, validateBusinessRules,
} from "./business.js";

// A private directory per test; names are unique because the cache is per
// name and lives for the whole process.
function tempDir(t) {
  const dir = mkdtempSync(join(tmpdir(), "negocio-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return { dir, url: pathToFileURL(dir + "/") };
}

test("reads a rules file from the given directory and trims it", (t) => {
  const { dir, url } = tempDir(t);
  writeFileSync(join(dir, "lectura.md"), "\n### Reglas del negocio\n\nPrecio: 10 €.\n\n");
  assert.equal(loadBusinessRules("lectura", url), "### Reglas del negocio\n\nPrecio: 10 €.");
});

test("reads a file once and caches it per name", (t) => {
  const { dir, url } = tempDir(t);
  const file = join(dir, "cache.md");
  writeFileSync(file, "primera versión");
  assert.equal(loadBusinessRules("cache", url), "primera versión");
  writeFileSync(file, "segunda versión");
  assert.equal(loadBusinessRules("cache", url), "primera versión");
});

test("rejects a name that could walk out of negocio/", () => {
  assert.throws(() => loadBusinessRules("../x"), /invalid businessRules name/);
  assert.throws(() => loadBusinessRules("Big Lobster"), /invalid businessRules name/);
});

test("throws a clear error when the file is missing", (t) => {
  const { url } = tempDir(t);
  assert.throws(() => loadBusinessRules("no-existe-xyz", url), /no-existe-xyz\.md/);
});

test("reads a rules file of the image", () => {
  assert.match(loadBusinessRules("ejemplo"), /#### Precios/);
});

test("resolveBusinessRules: the site's rules win over the negocio/ file", () => {
  const rules = resolveBusinessRules(
    { businessRules: "ejemplo" },
    { business_rules: { sells: "Sustratos de coco", takes_orders: false } },
  );
  assert.equal(rules.source, "site");
  assert.equal(rules.takesOrders, false);
  assert.match(rules.text, /^### Reglas del negocio\n/);
  assert.ok(rules.text.includes("Sustratos de coco"), rules.text);
  assert.ok(!rules.text.includes("#### Precios"), "the file never travels when the site speaks");
});

test("resolveBusinessRules: without site rules the file still rules", () => {
  const rules = resolveBusinessRules({ businessRules: "ejemplo" }, null);
  assert.equal(rules.source, "file");
  assert.equal(rules.takesOrders, true);
  assert.match(rules.text, /#### Precios/);
});

test("resolveBusinessRules: empty site rules fall back to the file", () => {
  const rules = resolveBusinessRules({ businessRules: "ejemplo" }, { business_rules: { sells: "", notes: "", takes_orders: false } });
  assert.equal(rules.source, "file");
  assert.equal(rules.takesOrders, true);
});

test("resolveBusinessRules: neither the site nor a file means no rules", () => {
  assert.equal(resolveBusinessRules({ chatwootAccountId: 1 }, null), null);
  assert.equal(resolveBusinessRules(null, null), null);
});

test("resolveBusinessRules: takes_orders false from the site is carried", () => {
  const rules = resolveBusinessRules({}, { business_rules: { takes_orders: false, sells: "Plantas" } });
  assert.equal(rules.takesOrders, false);
  assert.equal(rules.source, "site");
});

test("validateBusinessRules fails on a file missing from the image", () => {
  assert.throws(() => validateBusinessRules({ "1": { enabled: true, businessRules: "no-existe-zz" } }), /no-existe-zz\.md/);
});

test("a text Hermes served outlives a restart, and is enough without a file", (t) => {
  const { dir } = tempDir(t);
  const before = process.env.FACTS_DIR;
  process.env.FACTS_DIR = join(dir, "facts");
  t.after(() => {
    setPanelRules(null);
    if (before === undefined) delete process.env.FACTS_DIR;
    else process.env.FACTS_DIR = before;
  });
  const entries = { "2": { enabled: true, businessRules: "solo-hermes" } };
  loadPanelRulesFromDisk(); // nothing saved yet
  assert.throws(() => validateBusinessRules(entries), /solo-hermes\.md/);

  setPanelRules({ "solo-hermes": "### De Hermes" });
  savePanelRules();
  setPanelRules(null); // the restart
  loadPanelRulesFromDisk();
  validateBusinessRules(entries);
  assert.deepEqual(resolveBusinessRules(entries["2"], null), { text: "### De Hermes", takesOrders: true, source: "panel" });

  writeFileSync(join(dir, "facts", "panel-rules.json"), "{broken");
  loadPanelRulesFromDisk(); // a damaged copy changes nothing
  validateBusinessRules(entries);
});

test("hasBusinessRules: the text sent alongside, or a file; never an unusable one", () => {
  assert.equal(hasBusinessRules("nuevo", { nuevo: "### Hola" }), true);
  assert.equal(hasBusinessRules("ejemplo"), true);
  for (const bad of [{}, null, { nuevo: " " }, { nuevo: 7 }, { otro: "x" }]) assert.equal(hasBusinessRules("nuevo", bad), false);
  assert.equal(hasBusinessRules("../x", { "../x": "hola" }), false);
});
