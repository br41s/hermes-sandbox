import express from "express";
import webhookRouter from "./webhook.js";
import voiceRouter from "./voice.js";
import { hermesRegistryState, loadRegistry, refreshHermesRegistry, registrySize, startRegistryRefresher, voiceEntries } from "./registry.js";
import { loadPanelRulesFromDisk, validateBusinessRules } from "./business.js";
import { sweepExpired } from "./memory.js";
import { knowledgeCacheState } from "./knowledge.js";
import { loadSnapshotsFromDisk, snapshotState, startFactsRefresher } from "./snapshot.js";
import { openRouterState } from "./health.js";
import { startStatsReporter } from "./stats.js";
import { followUpState, startFollowUpSweeper } from "./followup.js";
import { digestState, startDigestScheduler } from "./digest.js";

const localEntries = loadRegistry();
loadPanelRulesFromDisk();
// Hermes's customers before the first webhook (one fetch, at most 10 s; on any
// failure the local registry alone serves until the next refresh).
await refreshHermesRegistry();
// Fail the container at boot, not on a visitor's first message, when an
// account names a business-rules text that nobody has.
validateBusinessRules(localEntries);

// Warm from disk before the first call arrives; the refresher then keeps the
// copies current in the background.
loadSnapshotsFromDisk(voiceEntries());

const app = express();

app.get("/health", (req, res) => {
  res.json({
    ok: true,
    registrySize: registrySize(),
    hermesRegistry: hermesRegistryState(),
    knowledgeCacheState: knowledgeCacheState(),
    facts: snapshotState(),
    digest: digestState(),
    ...openRouterState(),
    followUps: followUpState(),
  });
});

app.use("/webhook", webhookRouter);
app.use("/voice", voiceRouter);

const port = Number(process.env.PORT || 8090);
app.listen(port, () => {
  console.log(`whatsapp-lead-bot listening on :${port}`);
  startRegistryRefresher();
  startFollowUpSweeper();
  startFactsRefresher(voiceEntries);
  startDigestScheduler(voiceEntries);
  startStatsReporter();
  // Voice memory: notes past 12 months go once a day (first run 10 min in).
  const sweep = () => sweepExpired(voiceEntries()).catch((err) => console.error(`voice memory sweep: ${err.message}`));
  setTimeout(sweep, 10 * 60 * 1000).unref();
  setInterval(sweep, 24 * 60 * 60 * 1000).unref();
});
