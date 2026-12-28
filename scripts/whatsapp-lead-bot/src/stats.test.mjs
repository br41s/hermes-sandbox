import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash, createHmac } from "node:crypto";
import { countDays, dayOf, reportStats, statsUrl } from "./stats.js";

const NOW = Date.parse("2026-12-28T12:00:00Z");
const DAY = 24 * 60 * 60 * 1000;
const at = (daysAgo, id, inbox = 1) => ({ id, inbox_id: inbox, created_at: Math.floor((NOW - daysAgo * DAY) / 1000), meta: { sender: { name: "Ana" } } });
const inboxes = [
  { id: 1, channel_type: "Channel::WebWidget" },
  { id: 2, channel_type: "Channel::TwilioSms", medium: "whatsapp" },
  { id: 3, channel_type: "Channel::Api" },
];
const quiet = { log() {}, error() {} };

function chatwoot(all, size = 2) {
  const asked = [];
  return {
    asked,
    listInboxes: async () => inboxes,
    listConversations: async (_id, query) => {
      asked.push(query);
      return all.slice((query.page - 1) * size, query.page * size);
    },
  };
}

test("each conversation counts once, on its day and channel, and quiet days are there", async () => {
  const deps = chatwoot([at(0, 9), at(0, 8, 2), at(2, 7, 3), at(40, 1)]);
  const days = await countDays(5, { now: NOW, deps });
  assert.equal(Object.keys(days).length, 30);
  assert.deepEqual(days["2026-12-28"], { web: 1, whatsapp: 1 });
  assert.deepEqual(days["2026-12-27"], {});
  assert.deepEqual(days["2026-12-26"], { other: 1 });
  assert.deepEqual(deps.asked[0], { status: "all", page: 1, sortBy: "created_at_desc" });
});

test("nothing is claimed about the days before the first conversation", async () => {
  assert.deepEqual(Object.keys(await countDays(5, { now: NOW, deps: chatwoot([at(1, 2), at(3, 1)]) })),
    ["2026-12-25", "2026-12-26", "2026-12-27", "2026-12-28"]);
  assert.deepEqual(await countDays(5, { now: NOW, deps: chatwoot([]) }), { "2026-12-28": {} });
});

test("out of pages, the day cut short is left out", async () => {
  const days = await countDays(5, { now: NOW, maxPages: 1, deps: chatwoot([at(0, 4), at(1, 3), at(1, 2), at(2, 1)]) });
  assert.deepEqual(Object.keys(days), ["2026-12-28"]);
});

test("a conversation seen on two pages counts once", async () => {
  const twice = at(1, 3);
  const days = await countDays(5, { now: NOW, deps: chatwoot([at(0, 4), twice, twice, at(2, 1)]) });
  assert.deepEqual(days["2026-12-27"], { web: 1 });
});

test("another order fails instead of counting short", async () => {
  await assert.rejects(countDays(5, { now: NOW, deps: chatwoot([at(3, 1), at(0, 2)]) }), /order/);
});

test("the day is Madrid's", () => {
  assert.equal(dayOf(Date.parse("2026-12-27T23:30:00Z")), "2026-12-28");
});

test("the report is signed over its body, carries no visitor, and a broken account is left out", async () => {
  const env = { HERMES_REGISTRY_URL: "https://h.example/api/bl/chat/registry", BL_CHAT_REGISTRY_SECRET: "s".repeat(40) };
  const good = chatwoot([at(0, 1)]);
  const deps = { ...good, listInboxes: async (id) => { if (id === 6) throw new Error("401"); return inboxes; } };
  const entries = [{ siteUrl: "https://a.example", chatwootAccountId: 5 }, { siteUrl: "https://b.example", chatwootAccountId: 6 }, { chatwootAccountId: 7 }];
  let sent;
  const fetchImpl = async (url, options) => { sent = { url, ...options }; return { ok: true }; };
  assert.equal(await reportStats({ env, fetchImpl, now: () => NOW, log: quiet, entries, deps }), "ok");
  assert.equal(sent.url, "https://h.example/api/bl/chat/stats");
  assert.deepEqual(JSON.parse(sent.body), { accounts: [{ site: "https://a.example", days: { "2026-12-28": { web: 1 } } }] });
  const t = NOW / 1000;
  const message = `${t}.POST./api/bl/chat/stats.${createHash("sha256").update(sent.body).digest("hex")}`;
  assert.equal(sent.headers["X-BL-Chat-Signature"], `t=${t},v1=${createHmac("sha256", env.BL_CHAT_REGISTRY_SECRET).update(message).digest("hex")}`);
});

test("off without the Hermes registry, and a refusal never throws", async () => {
  assert.equal(statsUrl({}), null);
  assert.equal(await reportStats({ env: {}, entries: [] }), "off");
  const env = { HERMES_REGISTRY_URL: "https://h.example/api/bl/chat/registry", BL_CHAT_REGISTRY_SECRET: "s".repeat(40) };
  const entries = [{ siteUrl: "https://a.example", chatwootAccountId: 5 }];
  assert.equal(await reportStats({ env, fetchImpl: async () => ({ ok: false, status: 404 }), now: () => NOW, log: quiet, entries, deps: chatwoot([]) }), "failed");
});
