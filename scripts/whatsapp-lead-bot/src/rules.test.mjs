import { test } from "node:test";
import assert from "node:assert/strict";
import { RULES_LIMITS, normalizeBusinessRules, renderBusinessRules } from "./rules.js";

test("normalize: anything that is not a plain object is null", () => {
  for (const raw of [null, undefined, [], "texto", 42, true]) {
    assert.equal(normalizeBusinessRules(raw), null);
  }
});

test("normalize: all-empty text and takes_orders false is null", () => {
  assert.equal(normalizeBusinessRules({}), null);
  assert.equal(normalizeBusinessRules({ sells: "", orders_how: 42, takes_orders: false }), null);
});

test("normalize: takes_orders true alone is not null", () => {
  const rules = normalizeBusinessRules({ takes_orders: true });
  assert.ok(rules);
  assert.equal(rules.takes_orders, true);
  assert.equal(rules.sells, "");
});

test("normalize: a field of the wrong type becomes empty", () => {
  const rules = normalizeBusinessRules({ notes: "algo", sells: 42, orders_how: null, payment: ["x"], handoff: true, never_promise: {} });
  assert.equal(rules.sells, "");
  assert.equal(rules.orders_how, "");
  assert.equal(rules.payment, "");
  assert.equal(rules.handoff, "");
  assert.equal(rules.never_promise, "");
  assert.equal(rules.notes, "algo");
});

test("normalize: cuts to the limit counted in code points", () => {
  const rules = normalizeBusinessRules({ sells: "á".repeat(600) });
  assert.equal(rules.sells.length, RULES_LIMITS.sells);
  assert.equal([...rules.sells].length, RULES_LIMITS.sells);
});

test("normalize: Dograh variables are removed", () => {
  assert.equal(normalizeBusinessRules({ sells: "Hola {{nombre}}, }}fin{{" }).sells, "Hola nombre, fin");
});

test("normalize: a line that opens a heading loses its hashes", () => {
  assert.equal(normalizeBusinessRules({ sells: "## Hack\n# Uno\nok # dos" }).sells, "Hack\nUno\nok # dos");
});

test("normalize: a line that closes our markers loses the equals signs", () => {
  assert.equal(normalizeBusinessRules({ handoff: "=== FIN ===\ntexto" }).handoff, "FIN ===\ntexto");
});

test("normalize: five newlines collapse to two", () => {
  assert.equal(normalizeBusinessRules({ notes: "a\n\n\n\n\nb" }).notes, "a\n\nb");
});

test("normalize: CRLF, CR and control characters are cleaned", () => {
  assert.equal(normalizeBusinessRules({ notes: "a\r\nb\rc\u0007d\te" }).notes, "a\nb\ncde");
});

const fullRules = {
  sells: "Sustratos y abonos",
  takes_orders: true,
  orders_how: "Por WhatsApp o en la tienda",
  payment: "Efectivo o tarjeta",
  handoff: "De lunes a viernes",
  never_promise: "No hay envíos",
  notes: "Cierra en agosto",
};

test("render: optional sections appear only with text", () => {
  const bare = renderBusinessRules({ sells: "", takes_orders: true, orders_how: "", payment: "", handoff: "", never_promise: "", notes: "" });
  assert.match(bare, /^### Reglas del negocio\n/);
  assert.ok(bare.includes("#### Pedidos"));
  assert.ok(bare.includes("#### Cuándo lo lleva una persona"));
  assert.ok(bare.includes("#### Lo que no haces"));
  assert.ok(!bare.includes("#### Qué vende"));
  assert.ok(!bare.includes("#### Cómo se paga"));
  assert.ok(!bare.includes("#### Notas de la empresa"));

  const full = renderBusinessRules(fullRules);
  for (const heading of [
    "#### Qué vende",
    "#### Pedidos",
    "#### Cómo se paga",
    "#### Cuándo lo lleva una persona",
    "#### Lo que no haces",
    "#### Notas de la empresa",
  ]) {
    assert.ok(full.includes(heading), heading);
  }
  assert.ok(full.includes("Sustratos y abonos"), "customer text travels as-is");
  assert.ok(full.includes("Cierra en agosto"));
});

test("render: takes_orders true and false say different things", () => {
  const yes = renderBusinessRules({ ...fullRules, takes_orders: true });
  const no = renderBusinessRules({ ...fullRules, takes_orders: false });
  assert.ok(yes.includes("Se toman pedidos en la conversación"));
  assert.ok(no.includes("En la conversación no se toman pedidos"));
  assert.ok(!no.includes("Se toman pedidos en la conversación"));
});

test("render: the company name goes in the title when it is known", () => {
  assert.match(renderBusinessRules(fullRules, { companyName: " Panadería " }), /^### Reglas del negocio de Panadería\n/);
  assert.match(renderBusinessRules(fullRules, { companyName: "   " }), /^### Reglas del negocio\n/);
});

test("render: no line opens with two hashes, one blank line between sections", () => {
  for (const out of [renderBusinessRules(fullRules), renderBusinessRules({ ...fullRules, takes_orders: false })]) {
    assert.doesNotMatch(out, /^## /m);
    assert.doesNotMatch(out, /\n\n\n/);
    assert.ok(!out.endsWith("\n"), "no trailing newline");
  }
});

test("render: null rules render nothing", () => {
  assert.equal(renderBusinessRules(null), null);
});
