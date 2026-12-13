import express from "express";
import webhookRouter from "./webhook.js";
import voiceRouter from "./voice.js";
import { loadRegistry, registrySize, voiceEntries } from "./registry.js";
import { validateBusinessRules } from "./business.js";
import { sweepExpired } from "./memory.js";
import { knowledgeCacheState } from "./knowledge.js";
import { openRouterState } from "./health.js";
import { followUpState, startFollowUpSweeper } from "./followup.js";

// Fail the container at boot, not on a visitor's first message, when an
// account names a business-rules file that is not in the image.
validateBusinessRules(loadRegistry());

const app = express();

app.get("/health", (req, res) => {
  res.json({
    ok: true,
    registrySize: registrySize(),
    knowledgeCacheState: knowledgeCacheState(),
    ...openRouterState(),
    followUps: followUpState(),
  });
});

app.use("/webhook", webhookRouter);
app.use("/voice", voiceRouter);

const port = Number(process.env.PORT || 8090);
app.listen(port, () => {
  console.log(`whatsapp-lead-bot listening on :${port}`);
  startFollowUpSweeper();
  // Voice memory: notes past 12 months go once a day (first run 10 min in).
  const sweep = () => sweepExpired(voiceEntries()).catch((err) => console.error(`voice memory sweep: ${err.message}`));
  setTimeout(sweep, 10 * 60 * 1000).unref();
  setInterval(sweep, 24 * 60 * 60 * 1000).unref();
});
