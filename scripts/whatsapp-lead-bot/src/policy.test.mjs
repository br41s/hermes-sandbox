import { test } from "node:test";
import assert from "node:assert/strict";
import {
  decideHandoff,
  isLeadQualified,
  messageTouchesSensitiveTopic,
  messageRequestsHuman,
  requestedHumanLanguage,
  smallTalkLanguage,
} from "./policy.js";

const baseInput = {
  visitorMessage: "Hola, ¿tenéis servicio de reformas?",
  modelOutput: {
    reply: "Sí, ofrecemos reformas integrales.",
    answer_status: "answered",
    lead: { name: null, email: null, need: null },
    handoff: { required: false, reason: null },
  },
  turnCount: 1,
  turnCap: 6,
  knowledgeAvailable: true,
  hasUnsupportedMedia: false,
  visitorRequestedHuman: false,
  repeatedUnresolvedQuestion: false,
};

test("no escalation when everything is normal and unqualified", () => {
  const result = decideHandoff(baseInput);
  assert.equal(result.required, false);
});

test("escalates on unsupported media regardless of anything else", () => {
  const result = decideHandoff({ ...baseInput, hasUnsupportedMedia: true, modelOutput: null });
  assert.deepEqual(result, { required: true, reason: "unsupported_media" });
});

test("escalates when visitor explicitly asks for a human", () => {
  const result = decideHandoff({ ...baseInput, visitorRequestedHuman: true });
  assert.equal(result.required, true);
  assert.equal(result.reason, "visitor_requested_human");
});

test("escalates when knowledge fetch failed", () => {
  const result = decideHandoff({ ...baseInput, knowledgeAvailable: false });
  assert.equal(result.reason, "no_knowledge_available");
});

test("escalates at the turn cap even with a valid, unqualified model output", () => {
  const result = decideHandoff({ ...baseInput, turnCount: 6, turnCap: 6 });
  assert.equal(result.reason, "turn_cap_reached");
});

test("escalates when model output is null (invalid/failed call)", () => {
  const result = decideHandoff({ ...baseInput, modelOutput: null });
  assert.equal(result.reason, "invalid_model_output");
});

test("escalates when the model reports it cannot answer", () => {
  const result = decideHandoff({
    ...baseInput,
    modelOutput: { ...baseInput.modelOutput, answer_status: "cannot_answer" },
  });
  assert.equal(result.reason, "model_cannot_answer");
});

test("escalates on a sensitive-topic keyword even if the model didn't flag handoff", () => {
  const result = decideHandoff({
    ...baseInput,
    visitorMessage: "¿Cuánto cuesta una reforma integral de 80m2?",
  });
  assert.equal(result.reason, "sensitive_topic");
});

test("escalates once a lead is qualified (need present, not the first turn)", () => {
  const result = decideHandoff({
    ...baseInput,
    turnCount: 1,
    modelOutput: {
      ...baseInput.modelOutput,
      lead: { name: "Marta", email: null, need: "Reformar un baño de 4m2" },
    },
  });
  assert.equal(result.reason, "lead_qualified");
});

test("a need alone does not qualify on the first bot turn (paraphrased question)", () => {
  // Seen live: "what services do you offer?" became need = "services for
  // small business" and the real answer was replaced by the safe reply.
  const result = decideHandoff({
    ...baseInput,
    turnCount: 0,
    modelOutput: {
      ...baseInput.modelOutput,
      lead: { name: null, email: null, need: "services for small business" },
    },
  });
  assert.equal(result.required, false);
});

test("on the first turn a need qualifies only with the model's explicit handoff signal", () => {
  const result = decideHandoff({
    ...baseInput,
    turnCount: 0,
    modelOutput: {
      ...baseInput.modelOutput,
      lead: { name: "Marta", email: null, need: "Quiero contratar la web para mi panadería" },
      handoff: { required: true, reason: "ready to buy" },
    },
  });
  assert.equal(result.reason, "lead_qualified");
});

test("respects the model's own handoff.required as a last-resort signal", () => {
  const result = decideHandoff({
    ...baseInput,
    modelOutput: {
      ...baseInput.modelOutput,
      handoff: { required: true, reason: "visitor sounds frustrated" },
    },
  });
  assert.deepEqual(result, { required: true, reason: "visitor sounds frustrated" });
});

test("deterministic triggers take priority over a model output that claims answered", () => {
  // Model says everything is fine, but the turn cap was already reached --
  // the model cannot talk its way past a deterministic override.
  const result = decideHandoff({ ...baseInput, turnCount: 10, turnCap: 6 });
  assert.equal(result.required, true);
  assert.equal(result.reason, "turn_cap_reached");
});

test("isLeadQualified requires a real need, not just a truthy value", () => {
  assert.equal(isLeadQualified({ need: "" }), false);
  assert.equal(isLeadQualified({ need: "hi" }), false); // too short to be useful
  assert.equal(isLeadQualified({ need: "Necesito presupuesto para tejado" }), true);
  assert.equal(isLeadQualified(null), false);
  assert.equal(isLeadQualified({}), false);
});

test("messageTouchesSensitiveTopic matches Spanish pricing/legal/complaint terms", () => {
  assert.equal(messageTouchesSensitiveTopic("¿Cuál es el precio?"), true);
  assert.equal(messageTouchesSensitiveTopic("Quiero poner una reclamación"), true);
  assert.equal(messageTouchesSensitiveTopic("Hola, buenos días"), false);
});

test("messageTouchesSensitiveTopic also matches English pricing/legal/complaint terms", () => {
  assert.equal(messageTouchesSensitiveTopic("What's the price for this?"), true);
  assert.equal(messageTouchesSensitiveTopic("How much does it cost?"), true);
  assert.equal(messageTouchesSensitiveTopic("I want to file a complaint"), true);
  assert.equal(messageTouchesSensitiveTopic("Hi, good morning"), false);
});

test("messageRequestsHuman matches Spanish and English phrasing", () => {
  assert.equal(messageRequestsHuman("Quiero hablar con una persona"), true);
  assert.equal(messageRequestsHuman("I'd like to talk to a human"), true);
  assert.equal(messageRequestsHuman("Can I speak with a representative?"), true);
  assert.equal(messageRequestsHuman("¿Tenéis servicio de reformas?"), false);
});

test("messageRequestsHuman tolerates loose phrasing (seen live: 'talk with an human')", () => {
  assert.equal(messageRequestsHuman("talk with an human"), true);
  assert.equal(messageRequestsHuman("can I chat with someone?"), true);
  assert.equal(messageRequestsHuman("I want a real person"), true);
  assert.equal(messageRequestsHuman("quiero hablar con alguien"), true);
  assert.equal(messageRequestsHuman("¿puedo hablar con un comercial?"), true);
  assert.equal(messageRequestsHuman("I talk to my team about automation"), false);
  assert.equal(messageRequestsHuman("hablar con vosotros es fácil"), false);
});

test("requestedHumanLanguage says which language asked (the reply's only clue on WhatsApp)", () => {
  assert.equal(requestedHumanLanguage("talk with an human"), "en");
  assert.equal(requestedHumanLanguage("quiero hablar con alguien"), "es");
  assert.equal(requestedHumanLanguage("¿Tenéis servicio de reformas?"), null);
  assert.equal(requestedHumanLanguage(""), null);
});

test("a pricing question escalates by default (quotes-per-job business)", () => {
  const result = decideHandoff({ ...baseInput, visitorMessage: "What's the price of the SEO agent?" });
  assert.equal(result.reason, "sensitive_topic");
});

test("a pricing question is answered when the site publishes its prices (answersPricing)", () => {
  const result = decideHandoff({
    ...baseInput,
    visitorMessage: "What's the price of the SEO agent?",
    pricingIsPublic: true,
  });
  assert.equal(result.required, false);
  assert.equal(decideHandoff({ ...baseInput, visitorMessage: "¿cuánto cuesta el agente de contenidos?", pricingIsPublic: true }).required, false);
});

test("answersPricing never relaxes complaints or legal matters", () => {
  for (const msg of ["I want to file a complaint about the price", "mi abogado dice que el precio es ilegal"]) {
    const result = decideHandoff({ ...baseInput, visitorMessage: msg, pricingIsPublic: true });
    assert.equal(result.reason, "sensitive_topic", msg);
  }
  assert.equal(messageTouchesSensitiveTopic("how much does it cost?", { pricingIsPublic: true }), false);
  assert.equal(messageTouchesSensitiveTopic("how much does it cost?"), true);
});

test("smallTalkLanguage recognises a message that only greets, thanks or says goodbye", () => {
  for (const msg of ["hola", "Hola!", " ¡HOLA! ", "holaaa", "buenas", "Buenos días", "buenas tardes", "hola, buenas tardes", "¿Qué tal?", "hola qué tal", "gracias", "Muchas gracias!", "adiós", "hola 👋"]) {
    assert.equal(smallTalkLanguage(msg), "es", msg);
  }
  for (const msg of ["hi", "Hi there!", "hello", "Hey", "good morning", "how are you?", "hi, how are you?", "thanks!", "thank you very much", "bye"]) {
    assert.equal(smallTalkLanguage(msg), "en", msg);
  }
});

test("smallTalkLanguage rejects anything that says more than hello", () => {
  for (const msg of [
    "Hola, ¿tenéis plumas?",
    "hola soy Marta",
    "gracias, pero quiero poner una queja",
    "hi, what do you sell?",
    "hello I need a website",
    "¿cuánto cuesta?",
    // These can accept an offer to hand over: they stay with the model and policy.
    "vale",
    "ok",
    "sí",
    "yes please",
    "",
    "👋",
    null,
    undefined,
  ]) {
    assert.equal(smallTalkLanguage(msg), null, String(msg));
  }
});

test("small talk never hands off, whatever else this turn looks like", () => {
  const giveUp = { ...baseInput.modelOutput, answer_status: "cannot_answer", handoff: { required: true, reason: "no info" } };
  for (const input of [
    { modelOutput: giveUp },
    { modelOutput: { ...baseInput.modelOutput, answer_status: "unsupported", handoff: { required: true, reason: null } } },
    { modelOutput: null },
    { knowledgeAvailable: false },
    { turnCount: 6, turnCap: 6 },
    { modelOutput: { ...baseInput.modelOutput, lead: { name: null, email: null, need: "Reformar un baño de 4m2" } } },
  ]) {
    assert.deepEqual(decideHandoff({ ...baseInput, visitorMessage: "hola", ...input }), { required: false, reason: null });
  }
});

test("with business rules a qualified lead does not hand off by itself", () => {
  const result = decideHandoff({
    ...baseInput,
    turnCount: 2,
    followsBusinessRules: true,
    modelOutput: {
      ...baseInput.modelOutput,
      lead: { name: "Marta", email: null, need: "Reformar un baño de 4m2" },
    },
  });
  assert.deepEqual(result, { required: false, reason: null });
});

test("with business rules the model's own handoff.required still hands off", () => {
  const result = decideHandoff({
    ...baseInput,
    turnCount: 2,
    followsBusinessRules: true,
    modelOutput: {
      ...baseInput.modelOutput,
      lead: { name: null, email: null, need: "Reformar un baño de 4m2" },
      handoff: { required: true, reason: "visitor wants a quote" },
    },
  });
  assert.deepEqual(result, { required: true, reason: "visitor wants a quote" });
});

test("with business rules a sensitive topic and a human request still hand off", () => {
  const rules = { ...baseInput, turnCount: 2, followsBusinessRules: true };
  assert.equal(decideHandoff({ ...rules, visitorMessage: "¿Cuánto cuesta?" }).reason, "sensitive_topic");
  assert.equal(decideHandoff({ ...rules, visitorRequestedHuman: true }).reason, "visitor_requested_human");
});

test("the same signals still hand off when the greeting comes with a real question", () => {
  const visitorMessage = "Hola, ¿hacéis envíos a Canarias?";
  const giveUp = { ...baseInput.modelOutput, answer_status: "cannot_answer", handoff: { required: true, reason: "no info" } };
  assert.equal(decideHandoff({ ...baseInput, visitorMessage, modelOutput: giveUp }).reason, "model_cannot_answer");
  assert.equal(decideHandoff({ ...baseInput, visitorMessage, modelOutput: null }).reason, "invalid_model_output");
  assert.equal(decideHandoff({ ...baseInput, visitorMessage, knowledgeAvailable: false }).reason, "no_knowledge_available");
  assert.equal(decideHandoff({ ...baseInput, visitorMessage, turnCount: 6 }).reason, "turn_cap_reached");
});
