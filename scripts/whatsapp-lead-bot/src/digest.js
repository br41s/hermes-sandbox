/**
 * Weekly "what changed on your website" digest.
 *
 * Each voice customer's feed is compared against the snapshot saved the
 * previous Monday. On Sunday evening BigLobster gets a preview of what clients
 * will receive; on Monday from 9:00 (Europe/Madrid) each eligible customer
 * gets one plain-text email with the changes. The baseline is replaced every
 * Monday, whether or not an email went out.
 *
 * Pure diff/render helpers first, the tick last -- see digest.test.mjs.
 */

import fs from "node:fs";
import path from "node:path";
import { getSnapshot } from "./snapshot.js";
import { biglobsterNoticeEntry, voiceLive } from "./registry.js";
import { notifyDigest } from "./notify.js";
import { isShopMode, oneLine, productsOf } from "./facts.js";

const DEFAULT_FACTS_DIR = "/data/facts";
const MADRID = "Europe/Madrid";
const MAX_ITEMS = 40;
const FIRST_TICK_MS = 2 * 60 * 1000;
const TICK_MS = 15 * 60 * 1000;

const PRODUCT_FIELDS = [
  "name",
  "price_eur",
  "price_usd",
  "price_eur_year",
  "price_usd_year",
  "billing",
  "group",
  "in_stock",
];

const OFFER_FIELDS = [
  "name",
  "min_items",
  "billing",
  "includes",
  "refund",
  "open",
  "eligible_skus",
  "required_skus",
  "condition",
  "monthly_quota",
];

const FIELD_LABEL = {
  price_eur: "precio (€)",
  price_usd: "precio (US$)",
  price_eur_year: "precio anual (€)",
  price_usd_year: "precio anual (US$)",
  billing: "forma de pago",
  group: "grupo",
  in_stock: "disponible",
  name: "nombre",
};

// The customer reads these: a raw feed key such as `biz_hours` means nothing to them.
const BUSINESS_LABEL = {
  name: "nombre", company_name: "nombre", legal_name: "razón social", description: "descripción",
  email: "email", phone: "teléfono", biz_phone: "teléfono", whatsapp_number: "WhatsApp",
  biz_hours: "horario", biz_street: "dirección", biz_city: "ciudad", biz_postal_code: "código postal",
  biz_region: "provincia", biz_country: "país", support_sla: "tiempo de respuesta",
};

const runtime = { running: false, lastRunAt: null, lastError: null };
const store = { dir: null, state: null, baselines: new Map(), diskFailureLogged: false };

function factsDir() {
  return process.env.FACTS_DIR || DEFAULT_FACTS_DIR;
}

function currentStore() {
  const dir = factsDir();
  if (store.dir !== dir) {
    store.dir = dir;
    store.state = null;
    store.baselines = new Map();
    store.diskFailureLogged = false;
  }
  return store;
}

function writeJsonAtomic(file, value) {
  const s = currentStore();
  try {
    fs.mkdirSync(s.dir, { recursive: true });
    const tmp = `${file}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(value));
    fs.renameSync(tmp, file);
  } catch (err) {
    // No volume yet or a read-only FS: memory-only still keeps the digest state.
    if (!s.diskFailureLogged) {
      s.diskFailureLogged = true;
      console.error(`digest: disk unavailable (${s.dir}): ${err.message}; keeping digest state in memory only`);
    }
  }
}

function readState() {
  const s = currentStore();
  if (s.state) return s.state;
  let state = { previewWeek: null, sendWeek: null };
  const file = path.join(s.dir, "digest-state.json");
  try {
    const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
    if (parsed && typeof parsed === "object") {
      state = {
        previewWeek: typeof parsed.previewWeek === "string" ? parsed.previewWeek : null,
        sendWeek: typeof parsed.sendWeek === "string" ? parsed.sendWeek : null,
      };
    }
  } catch (err) {
    if (err.code !== "ENOENT") console.warn(`digest: cannot read ${file}: ${err.message}`);
  }
  s.state = state;
  return state;
}

function writeState() {
  const s = currentStore();
  writeJsonAtomic(path.join(s.dir, "digest-state.json"), readState());
}

function baselineFile(entry) {
  return path.join(currentStore().dir, `account-${entry?.chatwootAccountId}.digest.json`);
}

function readBaseline(entry) {
  const s = currentStore();
  const key = String(entry?.chatwootAccountId ?? "");
  if (s.baselines.has(key)) return s.baselines.get(key);
  const file = baselineFile(entry);
  let baseline = null;
  try {
    const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
    if (parsed && typeof parsed === "object" && parsed.feed && typeof parsed.feed === "object") {
      baseline = { baselineAt: parsed.baselineAt ?? null, feed: parsed.feed };
    } else {
      console.warn(`digest: cannot read ${file}: no feed`);
    }
  } catch (err) {
    if (err.code !== "ENOENT") console.warn(`digest: cannot read ${file}: ${err.message}`);
  }
  s.baselines.set(key, baseline);
  return baseline;
}

function writeBaseline(entry, baseline) {
  const s = currentStore();
  const key = String(entry?.chatwootAccountId ?? "");
  s.baselines.set(key, baseline);
  writeJsonAtomic(baselineFile(entry), baseline);
}

function sameValue(a, b) {
  const an = a === undefined ? null : a;
  const bn = b === undefined ? null : b;
  if (an === bn) return true;
  if (typeof an === "number" && typeof bn === "number") return an === bn;
  return false;
}

function productKey(product) {
  if ((typeof product.sku === "string" && product.sku) || Number.isFinite(product.sku)) return `sku:${product.sku}`;
  return `name:${product.name ?? ""}`;
}

function offerKey(offer) {
  if (offer.id !== undefined && offer.id !== null && offer.id !== "") return `id:${offer.id}`;
  return `name:${offer.name ?? ""}`;
}

function indexBy(items, keyOf) {
  const map = new Map();
  for (const item of items) map.set(keyOf(item), item);
  return map;
}

function cleanProductValue(value) {
  return value === undefined ? null : value;
}

function offerFieldDiffers(field, oldOffer, newOffer) {
  return JSON.stringify(oldOffer[field]) !== JSON.stringify(newOffer[field]);
}

function isPrimitive(value) {
  return typeof value === "string" || typeof value === "number" || typeof value === "boolean";
}

function factList(feed) {
  return Array.isArray(feed?.operational_facts) ? feed.operational_facts.map(oneLine).filter(Boolean) : [];
}

export function diffFeeds(oldFeed, newFeed) {
  const oldProducts = productsOf(oldFeed);
  const newProducts = productsOf(newFeed);
  const oldProductsByKey = indexBy(oldProducts, productKey);
  const newProductsByKey = indexBy(newProducts, productKey);

  const productAdded = [];
  const productRemoved = [];
  const productChanged = [];
  const shopMode = isShopMode(newFeed);

  for (const product of newProducts) {
    const key = productKey(product);
    const before = oldProductsByKey.get(key);
    if (!before) {
      if (!shopMode) productAdded.push(product.name);
      continue;
    }
    for (const field of PRODUCT_FIELDS) {
      if (!sameValue(before[field], product[field])) {
        productChanged.push({
          name: product.name ?? before.name,
          field,
          from: cleanProductValue(before[field]),
          to: cleanProductValue(product[field]),
        });
      }
    }
  }
  if (!shopMode) {
    for (const product of oldProducts) {
      if (!newProductsByKey.has(productKey(product))) productRemoved.push(product.name);
    }
  }

  const oldOffers = (Array.isArray(oldFeed?.offers) ? oldFeed.offers : []).filter((o) => o && typeof o === "object");
  const newOffers = (Array.isArray(newFeed?.offers) ? newFeed.offers : []).filter((o) => o && typeof o === "object");
  const oldOffersByKey = indexBy(oldOffers, offerKey);
  const newOffersByKey = indexBy(newOffers, offerKey);
  const offerAdded = [];
  const offerRemoved = [];
  const offerChanged = [];
  for (const offer of newOffers) {
    const before = oldOffersByKey.get(offerKey(offer));
    if (!before) {
      offerAdded.push(offer.name);
      continue;
    }
    const fields = OFFER_FIELDS.filter((field) => offerFieldDiffers(field, before, offer));
    if (fields.length) offerChanged.push({ name: offer.name ?? before.name, fields });
  }
  for (const offer of oldOffers) {
    if (!newOffersByKey.has(offerKey(offer))) offerRemoved.push(offer.name);
  }

  const oldFacts = factList(oldFeed);
  const newFacts = factList(newFeed);
  const oldFactSet = new Set(oldFacts);
  const newFactSet = new Set(newFacts);
  const factsAdded = newFacts.filter((fact) => !oldFactSet.has(fact));
  const factsRemoved = oldFacts.filter((fact) => !newFactSet.has(fact));

  const oldBusiness = oldFeed?.business && typeof oldFeed.business === "object" ? oldFeed.business : {};
  const newBusiness = newFeed?.business && typeof newFeed.business === "object" ? newFeed.business : {};
  const business = [];
  const seenBusiness = new Set();
  for (const field of Object.keys(newBusiness)) {
    if (!isPrimitive(newBusiness[field])) continue;
    seenBusiness.add(field);
    const before = oldBusiness[field];
    const after = newBusiness[field];
    if (isPrimitive(before)) {
      if (!sameValue(before, after)) business.push({ field, from: before, to: after });
    } else {
      business.push({ field, from: null, to: after });
    }
  }
  for (const field of Object.keys(oldBusiness)) {
    if (seenBusiness.has(field) || !isPrimitive(oldBusiness[field])) continue;
    if (!isPrimitive(newBusiness[field])) business.push({ field, from: oldBusiness[field], to: null });
  }

  const oldCount = oldFeed?.catalogue?.product_count;
  const newCount = newFeed?.catalogue?.product_count;
  const catalogue = sameValue(oldCount, newCount)
    ? null
    : { from: oldCount ?? null, to: newCount ?? null };

  const changed =
    productAdded.length > 0 ||
    productRemoved.length > 0 ||
    productChanged.length > 0 ||
    offerAdded.length > 0 ||
    offerRemoved.length > 0 ||
    offerChanged.length > 0 ||
    factsAdded.length > 0 ||
    factsRemoved.length > 0 ||
    business.length > 0 ||
    catalogue !== null;
  if (!changed) return null;

  return {
    products: { added: productAdded, removed: productRemoved, changed: productChanged },
    offers: { added: offerAdded, removed: offerRemoved, changed: offerChanged },
    facts: { added: factsAdded, removed: factsRemoved },
    business,
    catalogue,
  };
}

function madridParts(date) {
  const fmt = new Intl.DateTimeFormat("en-US", {
    timeZone: MADRID,
    weekday: "long",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  const parts = {};
  for (const part of fmt.formatToParts(date)) parts[part.type] = part.value;
  return {
    weekday: parts.weekday,
    day: parts.day,
    month: parts.month,
    year: parts.year,
    hour: Number(parts.hour),
    dateKey: `${parts.year}-${parts.month}-${parts.day}`,
  };
}

function weekKeyFor(now) {
  const parts = madridParts(now);
  const day = new Date(Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day)));
  if (parts.weekday === "Sunday") day.setUTCDate(day.getUTCDate() + 1);
  return day.toISOString().slice(0, 10);
}

function madridDateText(value) {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return String(value ?? "");
  const parts = madridParts(date);
  return `${parts.day}/${parts.month}/${parts.year}`;
}

function siteHost(entry) {
  try {
    return new URL(entry.siteUrl).host;
  } catch {
    return String(entry?.siteUrl ?? "");
  }
}

function displayValue(value) {
  if (value === null || value === undefined) return "(vacío)";
  if (value === true) return "sí";
  if (value === false) return "no";
  return String(value);
}

export function renderDigest(entry, changes, { since, until }) {
  if (!changes) return null;
  const host = siteHost(entry);

  const productItems = [];
  for (const name of changes.products?.added ?? []) productItems.push(`- Nuevo: ${name}`);
  for (const name of changes.products?.removed ?? []) productItems.push(`- Ya no está: ${name}`);
  for (const change of changes.products?.changed ?? []) {
    const label = FIELD_LABEL[change.field] ?? change.field;
    productItems.push(
      `- ${change.name}: ${label} pasa de ${displayValue(change.from)} a ${displayValue(change.to)}`,
    );
  }

  const offerItems = [];
  for (const name of changes.offers?.added ?? []) offerItems.push(`- Nueva: ${name}`);
  for (const name of changes.offers?.removed ?? []) offerItems.push(`- Ya no está: ${name}`);
  for (const change of changes.offers?.changed ?? []) {
    offerItems.push(`- ${change.name}: cambia ${(change.fields ?? []).join(", ")}`);
  }

  const businessItems = [];
  for (const fact of changes.facts?.added ?? []) businessItems.push(`- Nuevo: ${fact}`);
  for (const fact of changes.facts?.removed ?? []) businessItems.push(`- Quitado: ${fact}`);
  for (const change of changes.business ?? []) {
    businessItems.push(
      `- ${BUSINESS_LABEL[change.field] ?? change.field}: pasa de ${displayValue(change.from)} a ${displayValue(change.to)}`,
    );
  }
  if (changes.catalogue) {
    businessItems.push(
      `- Productos en el catálogo: pasa de ${displayValue(changes.catalogue.from)} a ${displayValue(changes.catalogue.to)}`,
    );
  }

  const sections = [
    { title: "Productos y precios:", items: productItems },
    { title: "Ofertas:", items: offerItems },
    { title: "Datos del negocio:", items: businessItems },
  ].filter((section) => section.items.length > 0);

  const total = sections.reduce((sum, section) => sum + section.items.length, 0);
  let kept = sections;
  let overflow = null;
  if (total > MAX_ITEMS) {
    let budget = MAX_ITEMS;
    kept = [];
    for (const section of sections) {
      if (budget <= 0) break;
      const items = section.items.slice(0, budget);
      budget -= items.length;
      if (items.length) kept.push({ ...section, items });
    }
    overflow = `- … y ${total - MAX_ITEMS} cambios más`;
    if (kept.length) kept[kept.length - 1].items.push(overflow);
  }

  const lines = [
    `Del ${madridDateText(since)} al ${madridDateText(until)}, la web ${host} cambió esto en los datos que usan tus asistentes de IA:`,
  ];
  for (const section of kept) {
    lines.push("", section.title, ...section.items);
  }
  lines.push(
    "",
    "Si algo no es correcto, corrígelo en tu web: tu asistente lo leerá en unas horas. Si no quieres recibir este resumen, contesta a este correo.",
  );

  return {
    subject: `Cambios en los datos de tu web (${host}) esta semana`,
    text: lines.join("\n"),
  };
}

const PREVIEW_SUBJECT = "Resumen semanal de cambios: lo que reciben mañana los clientes";
const PREVIEW_CLOSING =
  'Se envía mañana lunes a partir de las 9:00 (hora de Madrid). Para que un cliente no lo reciba, pon "weeklyDigest": false en su entrada del registro.';

function logAdapter(deps) {
  const log = deps?.log ?? console;
  if (typeof log === "function") return { info: log, error: log };
  return {
    info: (...args) => (log.log ?? console.log)(...args),
    error: (...args) => (log.error ?? console.error)(...args),
  };
}

function entryKey(entry) {
  return String(entry?.chatwootAccountId ?? "");
}

function previewBlock(entry, snapshot, now) {
  const header = `== ${entry.companyName ?? ""} (${siteHost(entry)}) ==`;
  const baseline = readBaseline(entry);
  let body;
  if (!baseline) {
    body = "Primera semana: se guarda la referencia, no recibe correo.";
  } else if (!voiceLive(entry)) {
    body = "No recibe correo: su recepcionista aún no tiene número (voiceLive: false).";
  } else if (entry.weeklyDigest === false) {
    body = "No recibe correo: weeklyDigest está desactivado.";
  } else if (!entry.alertEmail) {
    body = "No recibe correo: falta alertEmail.";
  } else {
    const changes = diffFeeds(baseline.feed, snapshot.feed);
    if (!changes) {
      body = "Sin cambios: no recibe correo.";
    } else {
      const email = renderDigest(entry, changes, { since: baseline.baselineAt, until: now });
      body = email ? email.text : "Sin cambios: no recibe correo.";
    }
  }
  return `${header}\n${body}`;
}

async function runPreview({ now, entries, deps, log }) {
  const state = readState();
  const weekKey = weekKeyFor(now);
  const blocks = entries.map(({ entry, snapshot }) => previewBlock(entry, snapshot, now));
  const text = [...blocks, "", PREVIEW_CLOSING].join("\n\n");
  const previewEntry = deps.previewEntry;
  if (!previewEntry || !previewEntry.alertEmail) {
    log.error("digest: preview skipped: no preview account with alertEmail");
  } else {
    try {
      const ok = await deps.sendPreview(previewEntry, { subject: PREVIEW_SUBJECT, text });
      if (ok === false) log.error("digest: preview send returned false");
    } catch (err) {
      log.error(`digest: preview send failed: ${err.message}`);
      runtime.lastError = err.message;
    }
  }
  state.previewWeek = weekKey;
  writeState();
  log.info(`digest: preview sent (${entries.length} customers)`);
}

async function runMonday({ now, entries, deps, log }) {
  const state = readState();
  const weekKey = weekKeyFor(now);
  let sent = 0;
  for (const { entry, snapshot } of entries) {
    const baseline = readBaseline(entry);
    if (baseline) {
      const changes = diffFeeds(baseline.feed, snapshot.feed);
      const eligible =
        changes !== null && voiceLive(entry) && entry.weeklyDigest !== false && Boolean(entry.alertEmail);
      if (eligible) {
        const email = renderDigest(entry, changes, { since: baseline.baselineAt, until: now });
        if (email) {
          try {
            const ok = await deps.sendCustomer(entry, email);
            if (ok === false) throw new Error("sender returned false");
            sent += 1;
          } catch (err) {
            runtime.lastError = err.message;
            log.error(`digest: send failed for account ${entryKey(entry)}`);
          }
        }
      }
    }
    writeBaseline(entry, { baselineAt: now, feed: snapshot.feed });
  }
  state.sendWeek = weekKey;
  writeState();
  log.info(`digest: sent ${sent} of ${entries.length}`);
}

function mergedDeps(deps) {
  return {
    getSnapshot: deps.getSnapshot ?? getSnapshot,
    sendCustomer: deps.sendCustomer ?? notifyDigest,
    sendPreview: deps.sendPreview ?? notifyDigest,
    previewEntry: deps.previewEntry,
    hasPreviewEntry: "previewEntry" in deps,
    log: deps.log ?? console,
  };
}

export async function runDigestTick({ now, entries, deps = {} } = {}) {
  const merged = mergedDeps(deps);
  const log = logAdapter(merged);
  runtime.lastRunAt = now.toISOString();
  runtime.lastError = null;

  const parts = madridParts(now);
  const list = [];
  for (const entry of Array.isArray(entries) ? entries : []) {
    const snapshot = merged.getSnapshot(entry);
    if (snapshot?.feed) list.push({ entry, snapshot });
  }

  if (parts.weekday === "Sunday" && parts.hour >= 18) {
    const state = readState();
    if (state.previewWeek === weekKeyFor(now)) return;
    if (!merged.hasPreviewEntry) {
      merged.previewEntry = biglobsterNoticeEntry();
    }
    await runPreview({ now, entries: list, deps: merged, log });
    return;
  }
  if (parts.weekday === "Monday" && parts.hour >= 9) {
    const state = readState();
    if (state.sendWeek === weekKeyFor(now)) return;
    await runMonday({ now, entries: list, deps: merged, log });
  }
}

export function startDigestScheduler(getEntries) {
  if (process.env.WEEKLY_DIGEST === "off") {
    console.log("digest: off");
    return null;
  }
  const run = () => {
    if (runtime.running) return;
    runtime.running = true;
    Promise.resolve()
      .then(() => runDigestTick({ now: new Date(), entries: getEntries() }))
      .catch((err) => console.error(`digest tick failed: ${err.message}`))
      .finally(() => {
        runtime.running = false;
      });
  };
  const interval = setInterval(run, TICK_MS);
  interval.unref?.();
  const first = setTimeout(run, FIRST_TICK_MS);
  first.unref?.();
  return interval;
}

export function digestState() {
  const state = readState();
  return {
    previewWeek: state.previewWeek,
    sendWeek: state.sendWeek,
    lastRunAt: runtime.lastRunAt,
    lastError: runtime.lastError,
  };
}
