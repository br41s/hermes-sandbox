/**
 * Fetches and caches GET /api/knowledge from a customer's bl-site-package
 * deployment. Short TTL cache (KNOWLEDGE_CACHE_TTL_MS) because site
 * content changes rarely but a webhook-driven conversation can have
 * several turns in a row -- no reason to re-fetch every turn.
 *
 * A customer whose site is not bl-site (WordPress, ...) has `knowledgeUrl`
 * in its registry entry: the same payload, built by Hermes from the
 * customer's site (`hermes_cli/bl_knowledge`). Everything after the fetch is
 * the same code path; `siteUrl` stays the customer's site, the only one a
 * reply may link to.
 */

import { acceptFeed, getSnapshot } from "./snapshot.js";

const cache = new Map(); // chatwootAccountId -> { data, fetchedAt }

function ttlMs() {
  return Number(process.env.KNOWLEDGE_CACHE_TTL_MS || 300000);
}

// One fetch with a timeout, shared with the snapshot refresher. Throws on any
// failure; callers decide what a failure means.
export async function fetchFeed(entry) {
  const res = await fetch(knowledgeEndpoint(entry), {
    headers: { Authorization: `Bearer ${entry.knowledgeToken}` },
    signal: AbortSignal.timeout(Number(process.env.KNOWLEDGE_FETCH_TIMEOUT_MS || 5000)),
  });
  if (!res.ok) throw new Error(`knowledge fetch failed: ${res.status}`);
  return res.json();
}

// Returns the knowledge payload, or null if the fetch failed and no
// usable cache existed. Never throws -- callers (policy.js, via the
// webhook handler) treat a null return as "no_knowledge_available" and
// escalate, per the never-answer-ungrounded rule.
export async function fetchKnowledge(entry) {
  const cached = cache.get(entry.chatwootAccountId);
  const fresh = cached && Date.now() - cached.fetchedAt < ttlMs();
  if (fresh) return cached.data;

  try {
    const data = await fetchFeed(entry);
    const { accepted } = acceptFeed(entry, data);
    if (accepted) {
      cache.set(entry.chatwootAccountId, { data, fetchedAt: Date.now() });
      return data;
    }
    // A rejected feed never replaces the last good copy; a first-ever feed
    // that fails validation is still better than nothing for a chat reply.
    return getSnapshot(entry)?.feed ?? data;
  } catch (err) {
    // Stale-but-present cache beats no knowledge at all -- a site that's
    // briefly unreachable shouldn't force every in-flight conversation to
    // escalate if we fetched successfully a few minutes ago. After a restart
    // the memory cache is empty, so the disk-backed snapshot takes its place.
    if (cached) return cached.data;
    const snapshot = getSnapshot(entry)?.feed;
    if (snapshot) return snapshot;
    console.error(
      `knowledge fetch failed for account ${entry.chatwootAccountId}: ${err.message}`,
    );
    return null;
  }
}

// Where the payload lives: Hermes's URL for this customer when the registry
// names one, the bl-site site's own /api/knowledge otherwise.
export function knowledgeEndpoint(entry) {
  if (entry.knowledgeUrl) return entry.knowledgeUrl;
  return `${entry.siteUrl.replace(/\/+$/, "")}/api/knowledge`;
}

// The search URL. On a bl-site site, search_path is a path on the site
// itself; served by Hermes, it is a path on Hermes and already carries
// `?client=`, so the query is appended with "&".
export function searchEndpoint(entry, path, query, limit) {
  const q = `q=${encodeURIComponent(String(query).slice(0, 300))}&limit=${limit}`;
  if (!entry.knowledgeUrl) return `${entry.siteUrl.replace(/\/+$/, "")}${path}?${q}`;
  const url = new URL(path, entry.knowledgeUrl);
  // The token goes with the request: never to a host other than the one the
  // registry names, whatever the payload says.
  if (url.origin !== new URL(entry.knowledgeUrl).origin) return null;
  return `${url.href}${url.search ? "&" : "?"}${q}`;
}

export function clearKnowledgeCache() {
  cache.clear();
}

export function knowledgeCacheState() {
  return Object.fromEntries(
    [...cache.entries()].map(([accountId, { fetchedAt }]) => [
      accountId,
      { ageMs: Date.now() - fetchedAt },
    ]),
  );
}

// Per-turn catalogue lookup, when the site offers one (`catalogue.search_path`
// in the payload). The payload carries a 60-product sample of a 20,000-product
// catalogue; without this the model guessed products, prices and URLs for a
// "pluma de buena calidad" (Shoroban, 2026-10-15). Never throws: null means
// "no matches available", and the model falls back to the sample + categories.
export async function searchCatalogue(entry, knowledge, query, { limit = 8, timeoutMs } = {}) {
  const path = knowledge?.catalogue?.search_path;
  if (!path || !query) return null;
  const url = searchEndpoint(entry, path, query, limit);
  if (!url) return null;
  try {
    const res = await fetch(url, {
      headers: { Authorization: `Bearer ${entry.knowledgeToken}` },
      signal: AbortSignal.timeout(timeoutMs !== undefined ? timeoutMs : Number(process.env.KNOWLEDGE_SEARCH_TIMEOUT_MS || 6000)),
    });
    if (!res.ok) throw new Error(`catalogue search failed: ${res.status}`);
    const data = await res.json();
    const found = { products: Array.isArray(data.products) ? data.products : [], categories: Array.isArray(data.categories) ? data.categories : [] };
    // Pages and posts that match, from a source that searches them too
    // (Hermes on WordPress). bl-site's search sends none, so its matches keep
    // exactly the two keys they always had.
    if (Array.isArray(data.articles) && data.articles.length) found.articles = data.articles;
    return found;
  } catch (err) {
    console.error(`catalogue search failed for account ${entry.chatwootAccountId}: ${err.message}`);
    return null;
  }
}
