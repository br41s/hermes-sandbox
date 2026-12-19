/**
 * Deterministic escalation and lead-qualification policy.
 *
 * The server decides handoff -- never the model. `decideHandoff` combines
 * several independent signals, most of them checkable without any AI
 * call at all (turn cap, missing knowledge, unsupported media, invalid
 * model output). The model's own `handoff.required` is one input among
 * several, honoured but never authoritative on its own: it can trigger an
 * escalation this function wouldn't otherwise have found (e.g. the
 * visitor asked something sensitive in a way our keyword backstop
 * missed), but it can never *prevent* one of the deterministic triggers
 * below from firing.
 *
 * Pure functions, no I/O -- see policy.test.mjs.
 */

// Lightweight, deliberately narrow backstop for topics the brief calls
// out as always-escalate even if the model doesn't flag them itself:
// pricing, availability, commitments, complaints, legal matters. This is
// NOT a substitute for the model's own judgement (a keyword list can't
// understand a paraphrase) -- it exists only to catch the cases where the
// model answers confidently on a topic it should never answer from
// website content alone.
//
// Spanish + English -- at least one live account (BigLobster's own
// biglobster.top dogfood instance) is bilingual, and this backstop must
// not silently go blind just because the visitor happens to write in
// English. Extend with more languages only when a real account needs it.
// Pricing is its own group: on a site that publishes its prices (BigLobster's
// own, any catalogue client) the knowledge payload carries them and the model
// may quote them, so these patterns are skipped when the registry entry says
// `answersPricing: true`. Quotes-per-job businesses keep the backstop.
const PRICING_PATTERNS = [
  /\bprecio\b/i,
  /\bpresupuesto\b/i,
  /\bcu[aá]nto (cuesta|vale)\b/i,
  /\bprice\b/i,
  /\bpricing\b/i,
  /\bquote\b/i,
  /\bhow much (does|is|would)\b/i,
];

const SENSITIVE_TOPIC_PATTERNS = [
  /\bdisponibilidad\b/i,
  /\bcompromiso\b/i,
  /\bqueja\b/i,
  /\breclamaci[oó]n\b/i,
  /\bdenuncia\b/i,
  /\bdemanda\b/i,
  /\babogad[oa]\b/i,
  /\blegal\b/i,
  /\bavailability\b/i,
  /\bcommitment\b/i,
  /\bcomplaint\b/i,
  /\blawyer\b/i,
  /\battorney\b/i,
];

export function messageTouchesSensitiveTopic(text, { pricingIsPublic = false } = {}) {
  if (typeof text !== "string" || !text) return false;
  if (SENSITIVE_TOPIC_PATTERNS.some((re) => re.test(text))) return true;
  return !pricingIsPublic && PRICING_PATTERNS.some((re) => re.test(text));
}

// Same bilingual-backstop reasoning as SENSITIVE_TOPIC_PATTERNS above.
// Loose on purpose: "talk with an human" (seen live, 2026-10-13) slipped past
// the first version, the model was called instead and happened to fail, so
// the visitor reached a person by accident rather than by rule.
const HUMAN_REQUEST_PATTERNS = {
  es: [
    /\b(hablar|habla|chatear|contactar)\s+con\s+(una?\s+|el\s+|la\s+|alg[uú]n\s+)?(persona|humano|agente|operador|alguien|comercial|responsable)\b/i,
    /\b(agente humano|persona real|operador|asesor humano)\b/i,
  ],
  en: [
    /\b(talk|speak|chat)\s+(to|with)\s+(an?\s+|the\s+)?(person|human|agent|someone|representative|rep|support|sales)\b/i,
    /\b(human agent|real person|real human|live agent|customer service)\b/i,
  ],
};

// "es" | "en" | null: which language's pattern matched. The caller skips the
// model on a human request, so this is also the only language signal left
// for the reply when the channel carries none (WhatsApp).
export function requestedHumanLanguage(text) {
  if (typeof text !== "string" || !text) return null;
  for (const [lang, patterns] of Object.entries(HUMAN_REQUEST_PATTERNS)) {
    if (patterns.some((re) => re.test(text))) return lang;
  }
  return null;
}

export function messageRequestsHuman(text) {
  return requestedHumanLanguage(text) !== null;
}

// A message that only greets, thanks or says goodbye asks nothing, so there is
// nothing for a person to pick up. The whole message must match: "hola, ¿tenéis
// plumas?" is a question and "hola, soy Marta" carries a lead. "Vale", "ok" and
// "sí" are left out on purpose: they can be the answer to "¿te paso con el
// equipo?". Same two languages as the backstops above.
const SMALL_TALK_PATTERNS = {
  es: /^(?:(?:hola+|holi|buenas(?: tardes| noches)?|buenos dias|buen dia|que tal(?: estas)?|como estas|(?:muchas )?gracias|adios|hasta luego|hasta pronto|un saludo|saludos|chao)(?: |$))+$/,
  en: /^(?:(?:hi+(?: there)?|hey+|hello+|good (?:morning|afternoon|evening|night)|how are you|thanks(?: a lot)?|thank you(?: very much)?|bye|goodbye|see you|cheers)(?: |$))+$/,
};

// "es" | "en" | null: which language's small talk this message is.
export function smallTalkLanguage(text) {
  if (typeof text !== "string") return null;
  const normalized = text
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
  for (const [lang, pattern] of Object.entries(SMALL_TALK_PATTERNS)) {
    if (pattern.test(normalized)) return lang;
  }
  return null;
}

/**
 * @param {object} input
 * @param {string} input.visitorMessage - latest inbound text
 * @param {object|null} input.modelOutput - validated assistant output, or
 *   null if the model call failed / output failed validation
 * @param {number} input.turnCount - bot turns already used in this
 *   conversation, BEFORE this turn
 * @param {number} input.turnCap - configured max bot turns
 * @param {boolean} input.knowledgeAvailable - false if the knowledge
 *   fetch for this account failed and no cached copy existed either
 * @param {boolean} input.hasUnsupportedMedia - true if the inbound
 *   message wasn't plain text
 * @param {boolean} input.visitorRequestedHuman - visitor explicitly asked
 *   for a person (checked by the caller against the raw text; kept as an
 *   input here rather than a regex so callers can use a better heuristic
 *   later without touching this function's contract)
 * @param {boolean} input.repeatedUnresolvedQuestion - visitor repeated a
 *   question after a clarification attempt already failed
 * @param {boolean} [input.pricingIsPublic] - the site publishes its prices
 *   and the knowledge payload carries them (registry `answersPricing`), so
 *   a pricing question is answerable and does not escalate by itself
 * @param {boolean} [input.followsBusinessRules] - the account has business
 *   rules (its site's, or the `negocio/` file named by `businessRules`), and
 *   those written rules say when a person takes over and that orders are
 *   taken in the chat: a qualified lead is not a handoff by itself there,
 *   only the model's own signal or the deterministic triggers above still are
 * @returns {{ required: boolean, reason: string|null }}
 */
export function decideHandoff({
  visitorMessage,
  modelOutput,
  turnCount,
  turnCap,
  knowledgeAvailable,
  hasUnsupportedMedia,
  visitorRequestedHuman,
  repeatedUnresolvedQuestion,
  pricingIsPublic = false,
  followsBusinessRules = false,
}) {
  // Deterministic triggers, checked in a fixed order so the reason
  // recorded on the conversation is always the most specific one, not
  // whichever happened to be checked last.
  if (hasUnsupportedMedia) {
    return { required: true, reason: "unsupported_media" };
  }
  if (visitorRequestedHuman) {
    return { required: true, reason: "visitor_requested_human" };
  }
  // Ahead of everything that follows, the model's signals included: on
  // 2026-11-04 a model that gave up on "hola" sent a customer a Telegram alert.
  // The webhook handler guarantees a reply exists on this path.
  if (smallTalkLanguage(visitorMessage)) {
    return { required: false, reason: null };
  }
  if (!knowledgeAvailable) {
    return { required: true, reason: "no_knowledge_available" };
  }
  if (turnCount >= turnCap) {
    return { required: true, reason: "turn_cap_reached" };
  }
  if (!modelOutput) {
    return { required: true, reason: "invalid_model_output" };
  }
  if (modelOutput.answer_status === "cannot_answer") {
    return { required: true, reason: "model_cannot_answer" };
  }
  if (repeatedUnresolvedQuestion) {
    return { required: true, reason: "repeated_question" };
  }
  if (messageTouchesSensitiveTopic(visitorMessage, { pricingIsPublic })) {
    return { required: true, reason: "sensitive_topic" };
  }
  // A useful `need` alone is not enough on the first bot turn: the model
  // fills it from a paraphrase of the visitor's question ("services for
  // small business" from "what services do you offer?"), and qualifying on
  // that threw the real answer away on the very first live conversation
  // (2026-10-13). From the second turn on the bot has asked its one
  // qualification question, so a need is the visitor's own; on the first
  // turn only the model's explicit handoff signal counts.
  // With the account's written business rules the lead rule is skipped
  // entirely: those rules say when a person takes over, and taking an order
  // is not a reason to hand the conversation over.
  if (!followsBusinessRules && isLeadQualified(modelOutput.lead) && (turnCount >= 1 || modelOutput.handoff?.required)) {
    return { required: true, reason: "lead_qualified" };
  }
  // The model's own signal, honoured last -- everything above is a
  // deterministic override the model can't talk its way out of, but if
  // none of them fired, a model-reported handoff is still respected.
  if (modelOutput.handoff?.required) {
    return {
      required: true,
      reason: modelOutput.handoff.reason || "model_requested_handoff",
    };
  }
  return { required: false, reason: null };
}

// A lead is qualified once we hold a phone (always true once the channel
// is WhatsApp -- the caller supplies it separately, not from `lead`) plus
// a useful description of the need. Name/email are nice-to-haves, never
// required. Deliberately does not look at phone here: phone comes from
// the WhatsApp channel itself, never from the model, so qualification is
// purely about whether the *need* has been captured.
export function isLeadQualified(lead) {
  if (!lead || typeof lead !== "object") return false;
  const need = typeof lead.need === "string" ? lead.need.trim() : "";
  return need.length >= 5;
}
