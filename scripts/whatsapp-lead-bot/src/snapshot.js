/**
 * Last good copy of each customer's /api/knowledge payload (the "feed").
 *
 * The voice receptionist needs business facts at pre-call time and during a
 * call, and a live site fetch is too slow and too fragile for both: keep the
 * last accepted feed in memory, mirror it to disk so a restart starts warm, and
 * refresh it in the background every 6 h. A site that is down, half-deployed or
 * momentarily empty must not replace a good copy -- hence the shrink rule in
 * validateFeed, and the alert when two refreshes in a row fail.
 *
 * Never logs feed contents, the token or the full URL (only the host).
 */

import fs from "node:fs";
import path from "node:path";
import { fetchFeed, knowledgeEndpoint } from "./knowledge.js";
import { notifyFactsFailure } from "./notify.js";
import { voiceNoticeTarget } from "./registry.js";

const DEFAULT_FACTS_DIR = "/data/facts";
const DEFAULT_REFRESH_MS = 6 * 60 * 60 * 1000;
const FIRST_PASS_MS = 5000;
const MIN_SAMPLE = 4;

const snapshots = new Map(); // accountId -> { feed, fetchedAt, source, json, failures, alerted, lastFailure, lastGoodAt }
const refreshed = { running: false };

let alertSender = notifyFactsFailure;
let diskFailureLogged = false;

export function setFactsAlertSenderForTests(fn) {
  alertSender = fn ?? notifyFactsFailure;
}

export function resetSnapshotsForTests() {
  snapshots.clear();
  diskFailureLogged = false;
}

function factsDir() {
  return process.env.FACTS_DIR || DEFAULT_FACTS_DIR;
}

function keyOf(entry) {
  return String(entry?.chatwootAccountId ?? "");
}

function fileFor(entry) {
  return path.join(factsDir(), `account-${entry?.chatwootAccountId}.json`);
}

function recordFor(entry) {
  const key = keyOf(entry);
  let record = snapshots.get(key);
  if (!record) {
    record = { feed: null, fetchedAt: null, source: "fetch", json: null, failures: 0, alerted: false, lastFailure: "", lastGoodAt: null };
    snapshots.set(key, record);
  }
  return record;
}

// Synchronous and memory-only: a pre-call never waits on the network or disk.
export function getSnapshot(entry) {
  const record = snapshots.get(keyOf(entry));
  if (!record || !record.feed) return null;
  return { feed: record.feed, fetchedAt: record.fetchedAt };
}

function productCount(feed) {
  return Array.isArray(feed?.products) ? feed.products.length : 0;
}

function pageCount(feed) {
  const pages = feed?.pages;
  return pages && typeof pages === "object" && !Array.isArray(pages) ? Object.keys(pages).length : 0;
}

// Null when the new feed may replace the old one, else why it may not.
export function validateFeed(previousFeed, nextFeed) {
  if (!nextFeed || typeof nextFeed !== "object" || Array.isArray(nextFeed)) return "feed is not an object";
  const name = nextFeed.business?.name || nextFeed.business?.company_name;
  if (typeof name !== "string" || !name.trim()) return "business.name is empty";
  if (!previousFeed || typeof previousFeed !== "object") return null;

  // A half-deployed site answers with an almost empty payload, not an error.
  const shrinks = [
    ["products", productCount(previousFeed), productCount(nextFeed)],
    ["pages", pageCount(previousFeed), pageCount(nextFeed)],
  ];
  for (const [label, before, after] of shrinks) {
    if (before >= MIN_SAMPLE && after * 2 < before) return `${label} shrank from ${before} to ${after}`;
  }
  return null;
}

// Atomic write: a crash mid-write leaves the previous copy, never half JSON.
function writeSnapshot(entry, record) {
  const file = fileFor(entry);
  try {
    fs.mkdirSync(factsDir(), { recursive: true });
    const tmp = `${file}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify({ fetchedAt: record.fetchedAt, feed: record.feed }));
    fs.renameSync(tmp, file);
  } catch (err) {
    // No volume yet or a read-only FS: memory-only is still a working receptionist.
    if (!diskFailureLogged) {
      diskFailureLogged = true;
      console.error(`facts: disk unavailable (${factsDir()}): ${err.message}; keeping snapshots in memory only`);
    }
  }
}

export function acceptFeed(entry, feed) {
  const key = keyOf(entry);
  const record = recordFor(entry);
  const reason = validateFeed(record.feed, feed);
  if (reason) {
    console.warn(`facts: rejected feed for account ${key}: ${reason}`);
    return { accepted: false, reason };
  }

  const json = JSON.stringify(feed);
  const fetchedAt = Date.now();
  if (record.json !== json) writeSnapshot(entry, { feed, fetchedAt });
  // Rewritten in memory even when identical: fetchedAt is the age /health shows.
  record.feed = feed;
  record.fetchedAt = fetchedAt;
  record.source = "fetch";
  record.json = json;
  record.failures = 0;
  record.alerted = false;
  record.lastFailure = "";
  record.lastGoodAt = record.fetchedAt;
  return { accepted: true };
}

export function loadSnapshotsFromDisk(entries) {
  for (const entry of Array.isArray(entries) ? entries : []) {
    const key = keyOf(entry);
    if (snapshots.get(key)?.feed) continue;
    const file = fileFor(entry);
    let raw;
    try {
      raw = fs.readFileSync(file, "utf8");
    } catch (err) {
      if (err.code !== "ENOENT") console.warn(`facts: cannot read ${file}: ${err.message}`);
      continue;
    }
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (err) {
      console.warn(`facts: cannot read ${file}: ${err.message}`);
      continue;
    }
    if (!parsed || typeof parsed !== "object" || !parsed.feed || typeof parsed.feed !== "object") {
      console.warn(`facts: cannot read ${file}: no feed`);
      continue;
    }
    const fetchedAt = Number.isFinite(parsed.fetchedAt) ? parsed.fetchedAt : Date.now();
    snapshots.set(key, {
      feed: parsed.feed,
      fetchedAt,
      source: "disk",
      json: JSON.stringify(parsed.feed),
      failures: 0,
      alerted: false,
      lastFailure: "",
      lastGoodAt: fetchedAt,
    });
  }
}

function utcStamp(ms) {
  const date = new Date(ms);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(date.getUTCDate())}/${pad(date.getUTCMonth() + 1)}/${date.getUTCFullYear()} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())} UTC`;
}

function endpointHost(entry) {
  try {
    return new URL(knowledgeEndpoint(entry)).host;
  } catch {
    return String(entry?.siteUrl ?? "");
  }
}

// One email per failure streak; cleared by the next accepted feed.
async function markFailure(entry, reason) {
  const record = recordFor(entry);
  record.failures += 1;
  record.lastFailure = reason;
  if (record.failures < 2 || record.alerted) return;
  record.alerted = true;
  const key = keyOf(entry);
  const since = record.lastGoodAt ? `, del ${utcStamp(record.lastGoodAt)}` : "";
  const subject = `[${entry.companyName}] No se pueden leer los datos de la web`;
  const text = `Desde hace dos comprobaciones seguidas (cada 6 h) no se puede leer ${endpointHost(entry)}: ${reason}. Ali y el chat siguen usando la última copia buena${since}.`;
  try {
    // Before the receptionist has a number, BigLobster gets this alert, not the customer.
    await alertSender(voiceNoticeTarget(entry), { subject, text });
    console.log(`facts: refresh alert sent for account ${key}`);
  } catch (err) {
    console.error(`facts: refresh alert failed for account ${key}: ${err.message}`);
  }
}

// Never throws; true only when a feed was accepted.
export async function refreshSnapshot(entry) {
  if (!entry || typeof entry.knowledgeToken !== "string" || !entry.knowledgeToken) return false;
  let feed;
  try {
    feed = await fetchFeed(entry);
  } catch (err) {
    const message = err?.message ?? String(err);
    console.error(`facts: refresh failed for account ${keyOf(entry)}: ${message}`);
    await markFailure(entry, message);
    return false;
  }
  const result = acceptFeed(entry, feed);
  if (!result.accepted) {
    await markFailure(entry, result.reason);
    return false;
  }
  return true;
}

// Sequential on purpose: a handful of customers, one request at a time.
async function runRefreshPass(entries) {
  let accepted = 0;
  for (const entry of Array.isArray(entries) ? entries : []) {
    if (await refreshSnapshot(entry)) accepted += 1;
  }
  return accepted;
}

export function runRefreshPassForTests(entries) {
  return runRefreshPass(entries);
}

export function startFactsRefresher(getEntries) {
  const intervalMs = Number(process.env.FACTS_REFRESH_MS || DEFAULT_REFRESH_MS);
  const run = async () => {
    if (refreshed.running) return; // a slow pass must not overlap the next
    refreshed.running = true;
    try {
      await runRefreshPass(getEntries());
    } finally {
      refreshed.running = false;
    }
  };
  setTimeout(run, FIRST_PASS_MS).unref();
  setInterval(run, intervalMs).unref();
}

export function snapshotState() {
  const now = Date.now();
  return Object.fromEntries(
    [...snapshots.entries()]
      .filter(([, record]) => record.feed && Number.isFinite(record.fetchedAt))
      .map(([key, record]) => [key, { ageMs: now - record.fetchedAt, source: record.source }]),
  );
}
