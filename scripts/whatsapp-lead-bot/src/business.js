/**
 * Business rules shared by the chat and Ali, the voice receptionist. The account's own
 * site publishes them (`knowledge.business_rules`) and `src/rules.js` turns
 * them into the one text every prompt carries. An account without them can
 * name a text in its registry entry's `businessRules`: Hermes serves it with the
 * registry (page /reglas), and a `negocio/<name>.md` file in this image is the
 * last resort. The text is written and changed once.
 *
 * Hermes's texts are kept on disk too (FACTS_DIR), so a restart while Hermes is
 * down still has them. The files are read once per process and cached.
 */

import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { normalizeBusinessRules, renderBusinessRules } from "./rules.js";

const cache = new Map();

// The texts Hermes serves from its page /reglas, by name.
let panelRules = new Map();
// The same limit as MAX_CHARS in hermes_cli/bl_house_rules.py.
const MAX_PANEL_RULES = 20_000;

function usableText(name, text) {
  return /^[a-z0-9-]+$/.test(name) && typeof text === "string" && Boolean(text.trim()) && text.length <= MAX_PANEL_RULES;
}

function panelFile() {
  return join(process.env.FACTS_DIR || "/data/facts", "panel-rules.json");
}

// The last texts Hermes served, for a start while it does not answer. Best effort both ways:
// without a disk they live in memory only, as before.
export function savePanelRules() {
  const file = panelFile();
  try {
    mkdirSync(join(file, ".."), { recursive: true });
    writeFileSync(`${file}.tmp`, JSON.stringify(Object.fromEntries(panelRules)));
    renameSync(`${file}.tmp`, file);
  } catch (err) {
    console.error(`rules: not saved to disk (${err.code || err.name})`);
  }
}

export function loadPanelRulesFromDisk() {
  try {
    setPanelRules(JSON.parse(readFileSync(panelFile(), "utf8")));
  } catch (err) {
    if (err.code !== "ENOENT") console.error(`rules: the copy on disk was not read (${err.code || err.name})`);
  }
}

// Whether an entry naming `name` would have a text, with the `rules` Hermes sent alongside it.
export function hasBusinessRules(name, rules = {}) {
  if (usableText(name, rules?.[name])) return true;
  try {
    return Boolean(loadBusinessRules(name));
  } catch {
    return false;
  }
}

// Called with the `rules` of every new registry version (src/registry.js). None at all means the
// files rule again. Returns the names it left out, for the log.
export function setPanelRules(rules) {
  const next = new Map();
  const refused = [];
  const given = rules !== null && typeof rules === "object" && !Array.isArray(rules) ? rules : {};
  for (const [name, text] of Object.entries(given)) {
    if (usableText(name, text)) next.set(name, text.trim());
    else refused.push(name);
  }
  panelRules = next;
  return refused;
}

export function loadBusinessRules(name, dir = new URL("../negocio/", import.meta.url)) {
  if (typeof name !== "string" || !/^[a-z0-9-]+$/.test(name)) {
    throw new Error(`invalid businessRules name: ${JSON.stringify(name)}`);
  }
  const cached = cache.get(name);
  if (cached !== undefined) return cached;
  let text;
  try {
    text = readFileSync(new URL(`${name}.md`, dir), "utf8");
  } catch (err) {
    throw new Error(`cannot read business rules for "${name}" (negocio/${name}.md): ${err.message}`);
  }
  const rules = text.trim();
  cache.set(name, rules);
  return rules;
}

// The site's own rules first; then what Hermes's page /reglas says for the name
// in the entry's `businessRules`; the `negocio/` file only when neither does.
export function resolveBusinessRules(entry, knowledge) {
  const site = normalizeBusinessRules(knowledge?.business_rules);
  if (site) {
    return {
      text: renderBusinessRules(site, { companyName: entry?.companyName || knowledge?.business?.company_name || "" }),
      takesOrders: site.takes_orders,
      source: "site",
    };
  }
  const panel = entry?.businessRules ? panelRules.get(entry.businessRules) : undefined;
  if (panel) return { text: panel, takesOrders: true, source: "panel" };
  if (entry?.businessRules) {
    return { text: loadBusinessRules(entry.businessRules), takesOrders: true, source: "file" };
  }
  return null;
}

// Called once at boot, after the first fetch from Hermes: an enabled account
// that names a text nobody has fails the container start, loudly, instead of on
// a visitor's first message.
export function validateBusinessRules(entries) {
  for (const entry of Object.values(entries || {})) {
    if (entry && entry.enabled !== false && entry.businessRules && !panelRules.has(entry.businessRules)) {
      loadBusinessRules(entry.businessRules);
    }
  }
}
