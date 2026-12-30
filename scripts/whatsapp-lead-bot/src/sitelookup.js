/**
 * In-call search over the saved /api/knowledge copy: FAQ answers, page text and
 * blog articles. Pure and synchronous (the voice agent has no time for a site
 * round-trip mid-sentence), so it never touches the network: snapshot.js keeps
 * the last good feed and this module only ranks what is in it.
 *
 * Ranking is deliberately dull -- how many distinct query words a candidate
 * contains, FAQ answers slightly ahead -- because the agent reads the winner
 * aloud and a wrong-but-confident match costs more than a miss.
 */

// Terms are accent-stripped before matching, so these are the bare forms.
const STOP_WORDS = new Set([
  "para",
  "como",
  "cuanto",
  "tiene",
  "teneis",
  "sobre",
  "este",
  "esta",
  "with",
  "what",
  "that",
  "have",
  "your",
  "does",
]);

const MAX_TEXT = 500;
const MIN_TERM = 4;
const MIN_CHUNK = 200;

function normalize(text) {
  return String(text ?? "")
    .toLowerCase()
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "");
}

function terms(query) {
  return [...new Set(normalize(query).split(/[^\p{L}\p{N}]+/u))].filter(
    (term) => term.length >= MIN_TERM && !STOP_WORDS.has(term),
  );
}

// Feed text is data: Dograh would render {{…}}, and controls are noise.
function sanitize(value) {
  return String(value ?? "")
    .replace(/\{\{|\}\}/g, "")
    .replace(/[\u0000-\u0009\u000b-\u001f\u007f]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function cutText(value) {
  const text = sanitize(value);
  if (text.length <= MAX_TEXT) return text;
  const cut = text.slice(0, MAX_TEXT);
  const space = cut.lastIndexOf(" ");
  return `${space > 0 ? cut.slice(0, space) : cut}…`;
}

// Paragraphs, merged while short so one sentence is not a whole answer.
function pageChunks(text) {
  const paragraphs = String(text ?? "")
    .split(/\n\s*\n|\n/)
    .map((part) => part.trim())
    .filter(Boolean);
  const chunks = [];
  let current = "";
  for (const paragraph of paragraphs) {
    current = current ? `${current} ${paragraph}` : paragraph;
    if (current.length >= MIN_CHUNK) {
      chunks.push(current);
      current = "";
    }
  }
  if (current) chunks.push(current);
  return chunks;
}

function faqCandidates(feed, add) {
  const faq = feed?.faq;
  if (!faq || typeof faq !== "object") return;
  for (const entries of Object.values(faq)) {
    if (!Array.isArray(entries)) continue;
    for (const item of entries) {
      if (!item || typeof item !== "object") continue;
      const q = sanitize(item.q);
      const a = sanitize(item.a);
      if (!q) continue;
      add({ fuente: "faq", titulo: q, text: `P: ${q}${a ? ` R: ${a}` : ""}`, url: null, bonus: 0.5 });
    }
  }
}

function pageCandidates(feed, add) {
  const pages = feed?.pages;
  if (!pages || typeof pages !== "object") return;
  for (const [path, page] of Object.entries(pages)) {
    if (!page || typeof page !== "object") continue;
    const title = sanitize(page.title) || path;
    for (const chunk of pageChunks(page.text)) {
      // bl-site keys its pages by name and gives the address in `url`.
      add({ fuente: "pagina", titulo: title, text: chunk, url: typeof page.url === "string" && page.url ? page.url : path });
    }
  }
}

function articleCandidates(feed, add) {
  const articles = feed?.articles;
  if (!Array.isArray(articles)) return;
  for (const article of articles) {
    if (!article || typeof article !== "object") continue;
    const excerpt = sanitize(article.excerpt);
    const body = sanitize(article.body);
    const text = [excerpt, body].filter(Boolean).join(" ");
    if (!text) continue;
    add({
      fuente: "articulo",
      titulo: sanitize(article.title),
      text,
      url: typeof article.url === "string" ? article.url : null,
    });
  }
}

export function searchSite(feed, query, { limit = 3 } = {}) {
  if (!feed || typeof feed !== "object") return [];
  const wanted = terms(query);
  if (!wanted.length) return [];

  const candidates = [];
  const add = (candidate) => candidates.push(candidate);
  try {
    faqCandidates(feed, add);
    pageCandidates(feed, add);
    articleCandidates(feed, add);
  } catch {
    // A feed is remote data; a malformed part must not break a live call.
    return [];
  }

  // A word found in every candidate ("agente" on BigLobster's site) says
  // nothing about which one answers: weight each term by how rare it is.
  const haystacks = candidates.map((candidate) => normalize(candidate.text));
  const weight = new Map(
    wanted.map((term) => {
      const df = haystacks.filter((h) => h.includes(term)).length;
      return [term, df ? Math.log(1 + candidates.length / df) : 0];
    }),
  );
  const scored = candidates.map((candidate, index) => {
    const matched = wanted.filter((term) => haystacks[index].includes(term));
    const score = matched.length
      ? matched.reduce((n, term) => n + weight.get(term), 0) + (candidate.bonus ?? 0)
      : 0;
    return { candidate, index, score };
  });

  return scored
    .filter(({ score }) => score > 0)
    .sort((a, b) => b.score - a.score || a.index - b.index)
    .slice(0, Number.isFinite(limit) && limit > 0 ? Math.floor(limit) : 3)
    .map(({ candidate }) => ({
      fuente: candidate.fuente,
      titulo: candidate.titulo,
      texto: cutText(candidate.text),
      url: candidate.url,
    }));
}
