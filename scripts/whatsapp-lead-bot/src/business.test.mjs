import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { loadBusinessRules, businessRulesFor, validateBusinessRules } from "./business.js";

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

test("businessRulesFor only loads when the entry names a file", () => {
  assert.equal(businessRulesFor({ chatwootAccountId: 1 }), null);
  assert.equal(businessRulesFor(null), null);
  assert.match(businessRulesFor({ businessRules: "biglobster" }), /#### Precios/);
  assert.throws(() => validateBusinessRules({ "1": { enabled: true, businessRules: "no-existe-zz" } }), /no-existe-zz\.md/);
});
