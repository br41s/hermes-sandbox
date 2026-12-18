/**
 * Business rules shared by the chat and Ali, the voice receptionist. The account's own
 * site publishes them (`knowledge.business_rules`) and `src/rules.js` turns
 * them into the one text every prompt carries. The hand-written
 * `negocio/<name>.md` file, named by the registry entry's `businessRules`, is
 * only the fallback while BigLobster and Shoroban move to their panels: prices,
 * offers and what is never promised are written and changed once.
 *
 * Read once per process and cached: the files ship with the image, so a
 * change is a deploy, not a hot reload (same as registry.js).
 */

import { readFileSync } from "node:fs";
import { normalizeBusinessRules, renderBusinessRules } from "./rules.js";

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

// The site's own rules first; the `negocio/` file only when the site sends
// none (while BigLobster and Shoroban move to their panels).
export function resolveBusinessRules(entry, knowledge) {
  const site = normalizeBusinessRules(knowledge?.business_rules);
  if (site) {
    return {
      text: renderBusinessRules(site, { companyName: entry?.companyName || knowledge?.business?.company_name || "" }),
      takesOrders: site.takes_orders,
      source: "site",
    };
  }
  if (entry?.businessRules) {
    return { text: loadBusinessRules(entry.businessRules), takesOrders: true, source: "file" };
  }
  return null;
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
