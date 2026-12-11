/**
 * Voice receptionist (Dograh) call-ended webhook.
 *
 * Dograh is a separate service: when a call finishes it POSTs one JSON
 * webhook per call, authenticated with a per-customer Bearer secret
 * (`voiceWebhookSecret` in the registry). There is no signature, so the
 * secret is the only authentication and the customer is whoever owns it.
 *
 * Everything here is best-effort after the secret check: a note is emailed to
 * the customer's `alertEmail` (Brevo, like the handoff alert) and the call is
 * logged by result only -- never the number, the note or the email address.
 * Dograh retries with backoff, so a failed email must NOT be marked done.
 */

import { createHash } from "node:crypto";
import { Router, json } from "express";
import { findEntryByVoiceSecret } from "./registry.js";
import { parseCallNote, notifyCallEnded } from "./notify.js";

const router = Router();

// Bounded so a long-running process cannot grow without limit; insertion order
// is completion order, so the oldest key is the first to go.
const MAX_DONE = 1000;
const RUN_ID = /^[A-Za-z0-9_-]{1,64}$/;
const doneKeys = new Map();

export function resetVoiceStateForTests() {
  doneKeys.clear();
}

// "bearer <secret>" in any case; anything else presents nothing.
function bearerSecret(authorization) {
  const header = String(authorization ?? "").trim();
  const match = /^bearer\s+/i.exec(header);
  return match ? header.slice(match[0].length).trim() : "";
}

// Pure, exported for tests: takes the header and the parsed body, returns the
// status and JSON the route replies with. No Express request needed.
export async function processCallEnded({ authorization, body } = {}) {
  const entry = findEntryByVoiceSecret(bearerSecret(authorization));
  if (!entry) return { status: 401, json: { ok: false } };

  const runId = String(body?.run_id ?? "").trim();
  // Dograh run ids are integers; anything else is refused before it is logged.
  if (!RUN_ID.test(runId)) return { status: 400, json: { ok: false, error: "run_id required" } };

  // Keyed by a digest of the secret that identified the customer: unique per
  // customer by contract, present on every entry that got this far, and never
  // the raw secret.
  const key = `${createHash("sha256").update(entry.voiceWebhookSecret).digest("hex").slice(0, 32)}:${runId}`;
  if (doneKeys.has(key)) return { status: 200, json: { ok: true, duplicate: true } };
  // Claimed before the send, so a retry overlapping a slow send is a duplicate.
  doneKeys.set(key, true);
  if (doneKeys.size > MAX_DONE) doneKeys.delete(doneKeys.keys().next().value);

  const note = parseCallNote(body?.note);
  const result = await notifyCallEnded(entry, {
    runId,
    callTime: body?.call_time,
    callerNumber: body?.caller_number,
    durationSeconds: body?.duration_seconds,
    disposition: body?.disposition,
    note,
  });
  console.log(`voice call note ${result} for ${entry.companyName} (run ${runId})`);

  if (result === "failed") {
    doneKeys.delete(key); // released, so Dograh's retry can still send
    return { status: 503, json: { ok: false } };
  }
  return { status: 200, json: { ok: true, emailed: result === "sent" } };
}

router.post("/call-ended", json({ limit: "64kb" }), async (req, res) => {
  const { status, json: reply } = await processCallEnded({
    authorization: req.get("authorization"),
    body: req.body,
  });
  res.status(status).json(reply);
});

export default router;
