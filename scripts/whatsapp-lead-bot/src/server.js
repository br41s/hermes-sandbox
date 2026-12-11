import express from "express";
import webhookRouter from "./webhook.js";
import voiceRouter from "./voice.js";
import { registrySize } from "./registry.js";
import { knowledgeCacheState } from "./knowledge.js";
import { openRouterState } from "./health.js";
import { followUpState, startFollowUpSweeper } from "./followup.js";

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
});
