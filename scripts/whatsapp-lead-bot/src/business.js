/**
 * Business rules shared with the voice receptionist, one markdown file per
 * account: the registry entry names the file stem (`businessRules`, e.g.
 * "biglobster") and `negocio/<name>.md` travels at the top of every prompt of
 * that account. The same file feeds Ali, so prices, offers and what is never
 * promised are written and changed once.
 *
 * Read once per process and cached: the files ship with the image, so a
 * change is a deploy, not a hot reload (same as registry.js).
 */

import { readFileSync } from "node:fs";

const cache = new Map();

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

export function businessRulesFor(entry) {
  return entry?.businessRules ? loadBusinessRules(entry.businessRules) : null;
}

// Called once at boot: an enabled account that names a file missing from the
// image fails the container start, loudly, instead of on a visitor's first
// message.
export function validateBusinessRules(entries) {
  for (const entry of Object.values(entries || {})) {
    if (entry && entry.enabled !== false && entry.businessRules) {
      loadBusinessRules(entry.businessRules);
    }
  }
}
