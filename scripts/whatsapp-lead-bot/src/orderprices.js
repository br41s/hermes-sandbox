/**
 * Prices for order lines that carry no reference.
 *
 * A subscription business has no catalogue search, so its orders arrive with
 * names only. The site's own feed still has every product and price: a line
 * whose name is exactly one product's name takes that product's data, never
 * anything the caller or the model said. No exact match, no price.
 *
 * Pure: no network, no clock.
 */

import { hasNet } from "./facts.js";

const FREE_WEBSITE_OFFER = "web-gratis";
const FREE_WEBSITE_NAME = /^(web gratis|free website)\b/;

function plain(text) {
  return String(text ?? "")
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

// The feed says «Agente X»; on the phone the product is just «X».
function productKey(name) {
  return plain(name).replace(/^(agente|agent) /, "");
}

function periodOf(nota) {
  const text = plain(nota);
  const year = /\b(anual|annual|yearly|al ano)\b/.test(text);
  const month = /\b(mensual|monthly|al mes)\b/.test(text);
  return year === month ? null : year ? "year" : "month";
}

const UNPRICED = { precio_eur: null, precio_sin_iva_eur: null, periodo: null };

function priceOf(product, nota) {
  const recurring = product.billing === "month" || product.billing === "year";
  let period = recurring ? product.billing : null;
  // Two published prices: the note says which plan, and without it there is no telling.
  if (product.billing === "month" && Number.isFinite(product.price_eur_year)) period = periodOf(nota);
  else if (recurring && periodOf(nota) && periodOf(nota) !== period) return UNPRICED;
  if (recurring && !period) return UNPRICED;
  const yearly = period === "year" && product.billing === "month";
  const eur = yearly ? product.price_eur_year : product.price_eur;
  const net = yearly ? product.price_eur_year_net : product.price_eur_net;
  if (!Number.isFinite(eur)) return UNPRICED;
  return { precio_eur: eur, precio_sin_iva_eur: hasNet(net, eur) ? net : null, periodo: period };
}

// The free-website line costs nothing only when the rest of the order meets the
// offer the site publishes right now.
function meetsFreeWebsiteOffer(feed, matches) {
  const offer = (Array.isArray(feed?.offers) ? feed.offers : []).find((o) => o?.id === FREE_WEBSITE_OFFER);
  if (!offer || offer.open === false || offer.billing !== "year" || !Number.isInteger(offer.min_items)) return false;
  const eligible = Array.isArray(offer.eligible_skus) ? offer.eligible_skus : [];
  const required = Array.isArray(offer.required_skus) ? offer.required_skus : [];
  const skus = new Set(matches.filter((m) => m?.periodo === "year" && eligible.includes(m.sku)).map((m) => m.sku));
  return skus.size >= offer.min_items && required.every((sku) => skus.has(sku));
}

// One result per line, in order: what the site says about it, or null.
export function matchFeedLines(feed, lines) {
  const byName = new Map();
  for (const product of Array.isArray(feed?.products) ? feed.products : []) {
    const keys = new Set([productKey(product?.name)]);
    // A service named «X — what it is» is just «X» on the phone.
    if (product?.billing) keys.add(productKey(String(product.name ?? "").split(" — ")[0]));
    for (const key of keys) {
      if (key) byName.set(key, byName.has(key) ? null : product); // two with one name: neither
    }
  }
  const matches = lines.map((line) => {
    const product = line.ref ? null : byName.get(productKey(line.nombre));
    if (!product) return null;
    return { sku: product.sku ?? null, nombre: product.name, disponible: product.in_stock === true, ...priceOf(product, line.nota) };
  });
  const free = meetsFreeWebsiteOffer(feed, matches);
  return matches.map((match, i) => {
    if (match || !free || lines[i].ref || lines[i].unidades !== 1 || !FREE_WEBSITE_NAME.test(plain(lines[i].nombre))) return match;
    return { sku: null, nombre: lines[i].nombre, disponible: true, precio_eur: 0, precio_sin_iva_eur: 0, periodo: null };
  });
}

// The total of `field`, to the cent. null when a line has no price, or when the
// order mixes monthly and yearly prices: no total is invented.
export function sumLines(lines, field) {
  const paid = lines.filter((line) => line[field] !== 0);
  if (!lines.every((line) => Number.isFinite(line[field]))) return null;
  if (new Set(paid.map((line) => line.periodo ?? null)).size > 1) return null;
  return Math.round(lines.reduce((sum, line) => sum + line[field] * line.unidades, 0) * 100) / 100;
}

// « al año», « al mes» or "": what follows a price, or a total, of these lines.
export function periodLabel(lines) {
  const periods = new Set(lines.filter((line) => line.precio_eur !== 0).map((line) => line.periodo ?? null));
  if (periods.size !== 1) return "";
  return { year: " al año", month: " al mes" }[[...periods][0]] ?? "";
}
