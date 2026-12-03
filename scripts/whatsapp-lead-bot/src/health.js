// Last-OpenRouter-call state for /health. Lives in its own module because
// server.js imports webhook.js which imports assistant.js -- assistant.js
// importing the recorder back from server.js would be a cycle. Until
// 2026-10-13 the recorder was declared in server.js and never called, so
// /health reported lastOpenRouterCallAt: null after real calls.
let lastOpenRouterCallAt = null;
let lastOpenRouterCallOk = null;

export function recordOpenRouterOutcome(ok) {
  lastOpenRouterCallAt = new Date().toISOString();
  lastOpenRouterCallOk = Boolean(ok);
}

export function openRouterState() {
  return { lastOpenRouterCallAt, lastOpenRouterCallOk };
}

// Follow-up sweeper state, for the same reason as the OpenRouter fields:
// /health needs it, and followup.js is the only writer. `enabled`, `mode`
// and `accounts` come from the config and are composed in followup.js, so
// this module never has to import the sweeper (no health -> followup cycle).
let followUpRunning = false;
let lastFollowUpSweepAt = null;
let lastFollowUpSweepSummary = null;

export function setFollowUpRunning(value) {
  followUpRunning = Boolean(value);
}

export function recordFollowUpSweep({ at, summary }) {
  lastFollowUpSweepAt = at;
  lastFollowUpSweepSummary = summary;
}

export function followUpSweepSnapshot() {
  return {
    running: followUpRunning,
    lastSweepAt: lastFollowUpSweepAt,
    lastSweepSummary: lastFollowUpSweepSummary,
  };
}
