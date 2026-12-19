import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { loadBusinessRules, resolveBusinessRules, validateBusinessRules } from "./business.js";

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

test("the real biglobster rules carry the published prices", () => {
  assert.match(loadBusinessRules("biglobster"), /#### Precios/);
});

test("resolveBusinessRules: the site's rules win over the negocio/ file", () => {
  const rules = resolveBusinessRules(
    { businessRules: "biglobster" },
    { business_rules: { sells: "Sustratos de coco", takes_orders: false } },
  );
  assert.equal(rules.source, "site");
  assert.equal(rules.takesOrders, false);
  assert.match(rules.text, /^### Reglas del negocio\n/);
  assert.ok(rules.text.includes("Sustratos de coco"), rules.text);
  assert.ok(!rules.text.includes("#### Precios"), "the file never travels when the site speaks");
});

test("resolveBusinessRules: without site rules the file still rules", () => {
  const rules = resolveBusinessRules({ businessRules: "biglobster" }, null);
  assert.equal(rules.source, "file");
  assert.equal(rules.takesOrders, true);
  assert.match(rules.text, /#### Precios/);
});

test("resolveBusinessRules: empty site rules fall back to the file", () => {
  const rules = resolveBusinessRules({ businessRules: "biglobster" }, { business_rules: { sells: "", notes: "", takes_orders: false } });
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
