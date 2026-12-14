import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { searchSite } from "./sitelookup.js";

const wordpress = JSON.parse(readFileSync(new URL("./fixtures/wordpress-knowledge.json", import.meta.url), "utf8"));

test("searchSite: an FAQ answer is found by a word in the answer", () => {
  const results = searchSite(wordpress, "sabados");
  assert.equal(results[0].fuente, "faq");
  assert.equal(results[0].titulo, "¿Abrís los sábados?");
  assert.equal(results[0].url, null);
  assert.ok(results[0].texto.includes("10:00 a 14:00"), results[0].texto);
});

test("searchSite: an FAQ answer is found by a word only its answer has", () => {
  const [result] = searchSite(wordpress, "españa");
  assert.equal(result.fuente, "faq");
  assert.equal(result.titulo, "¿Hacéis envíos?");
  assert.ok(result.texto.includes("A toda España en 48 h."), result.texto);
});

test("searchSite: matching is accent-insensitive both ways", () => {
  const feed = {
    faq: {
      es: [{ q: "¿Cómo hago una devolución?", a: "Tienes 30 días para devolverlo." }],
    },
  };
  const results = searchSite(feed, "devolucion");
  assert.equal(results.length, 1);
  assert.equal(results[0].titulo, "¿Cómo hago una devolución?");
});

test("searchSite: a page paragraph is found with its path as url", () => {
  const results = searchSite(wordpress, "ortodoncia");
  assert.equal(results.length, 1);
  assert.equal(results[0].fuente, "pagina");
  assert.equal(results[0].titulo, "Servicios");
  assert.equal(results[0].url, "https://tienda.example/servicios/");
  assert.ok(results[0].texto.includes("Implantes y ortodoncia"), results[0].texto);
});

test("searchSite: an article matches on its excerpt or body", () => {
  const feed = {
    articles: [{ title: "Cómo elegir una pluma", url: "/blog/elegir-pluma", excerpt: "Plumín, carga y agarre.", body: "La tinta importa." }],
  };
  const results = searchSite(feed, "tinta");
  assert.deepEqual(results, [
    { fuente: "articulo", titulo: "Cómo elegir una pluma", texto: "Plumín, carga y agarre. La tinta importa.", url: "/blog/elegir-pluma" },
  ]);
});

test("searchSite: stop words and short terms alone find nothing", () => {
  assert.deepEqual(searchSite(wordpress, "para como sobre"), []);
  assert.deepEqual(searchSite(wordpress, "de la"), []);
  assert.deepEqual(searchSite(wordpress, ""), []);
});

test("searchSite: malformed feed parts are ignored, never thrown on", () => {
  assert.deepEqual(searchSite(null, "hola"), []);
  assert.deepEqual(searchSite({}, "hola"), []);
  assert.deepEqual(
    searchSite(
      { faq: { es: [null, 5, { q: 7 }] }, pages: { "/a": null, "/b": { text: 5 } }, articles: [null, "x"] },
      "hola",
    ),
    [],
  );
});

test("searchSite: Dograh template braces are stripped from texto", () => {
  const feed = { faq: { es: [{ q: "¿Cómo te llamas?", a: "Usa {{nombre}} aquí y {{otro}}." }] } };
  const [result] = searchSite(feed, "nombre");
  assert.ok(result.texto.includes("Usa nombre aquí y otro."), result.texto);
  assert.ok(!result.texto.includes("{{"), result.texto);
});

test("searchSite: texto is cut to 500 characters at a word boundary", () => {
  const feed = {
    articles: [{ title: "Largo", url: "/l", body: `${"palabra ".repeat(400)}final` }],
  };
  const [result] = searchSite(feed, "palabra");
  assert.ok(result.texto.length <= 501, `${result.texto.length}`);
  assert.ok(result.texto.endsWith("…"), result.texto.slice(-20));
});

test("searchSite: keeps at most limit results and prefers FAQ answers", () => {
  const feed = {
    faq: {
      es: [
        { q: "¿Hacéis envíos?", a: "Sí, a toda España." },
        { q: "¿Envíos gratis?", a: "Desde 50 €." },
        { q: "¿Envíos a Canarias?", a: "Sí, con aduana." },
        { q: "¿Envíos urgentes?", a: "En 24 h." },
      ],
    },
    pages: { "/envios": { title: "Envíos", text: "Enviamos a toda España en 48 h." } },
  };
  const results = searchSite(feed, "envios");
  assert.equal(results.length, 3);
  assert.ok(results.every((r) => r.fuente === "faq"), JSON.stringify(results.map((r) => r.fuente)));
  assert.equal(searchSite(feed, "envios", { limit: 1 }).length, 1);
});

test("searchSite ranks a rare word above one found everywhere", async () => {
  const { searchSite } = await import("./sitelookup.js");
  const faq = { es: [
    { q: "¿Qué es un agente?", a: "Un agente trabaja en tu web." },
    { q: "¿Qué agentes hay?", a: "Hay nueve agentes de suscripción." },
    { q: "¿Necesito saber programar?", a: "No: el agente lo activamos nosotros." },
  ] };
  const [first] = searchSite({ faq }, "agente programar");
  assert.equal(first.titulo, "¿Necesito saber programar?");
});
