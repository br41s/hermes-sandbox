# The monthly review of every agent

Asked for by Brais on 2026-12-26, after the on-site SEO agent turned out to grade itself on
invented data for months while every run read `ok`. A scheduled Claude Code task runs it once a
month. It covers every cron job of every profile, plus the receptionist, the chatbot and the SEO
agent, which have their own docs: read those, and do not change them while another thread is.

This repo is public. **Findings, customer names, figures and copied answers go in the project (a
Claude Doc and its memory), never here.** Only the method and the fixes are committed.

## 1. Collect the facts (read-only, no model call)

In the Hermes container, as `hermes`:

```bash
/usr/bin/env PATH=/command:/usr/local/bin:/usr/bin:/bin /command/with-contenv s6-setuidgid hermes \
  env HOME=/opt/data PYTHONPATH=/opt/hermes /opt/hermes/.venv/bin/python -m agent_review.collect --days 30
```

`--digest` prints a page per job instead of JSON. Read `problems` first: a store it could not read,
or runs with no agent session, is a hole in the data and not a quiet agent. Three limits:

- The default store keeps only a few days of executions (the ten-minute sweeps push the rest out),
  so for its jobs count agent runs and archived answers, not `runs`.
- Cost is Hermes's own estimate. The auditor's judge and the image and video calls are not in it.
- `tool_errors` for `tool_call` is always 100 %: only a call that never reached a tool keeps that name.

## 2. Ask the same questions of each agent

1. **Is it useful?** What changed for a customer or for Brais this month because it ran? A job that
   only said `[SILENT]` or «nothing new» for a month is a candidate to pause.
2. **Is what it says true?** Take two or three claims from its last answers and check them at the
   source (the live page, the API, the file). Do not check them against its own report.
3. **Who grades it?** A success the agent decides for itself is not evidence. Look for a number that
   someone else measures: Search Console, the site, replies, orders.
4. **Does its report reach whoever has to act?** Rentals deliver `local`: nobody reads those.
5. **What fails, and what did it cost?** Failed runs, runs cut at the cap, tools that always fail,
   the prompt's drift from its file, the cost against last month.
6. **Do two agents undo each other?** Compare what they write on the same pages.

What an agent did is in Langfuse and `state.db`, not in `agent.log` (CLAUDE.md, "Diagnosing an agent
run").

## 3. Compare, fix, report

- Read last month's findings first and say of each whether it is gone, is still there or came back.
  A fix counts as working when the data shows it, not when its PR merged.
- Confirmed faults: one PR, one commit per change, with a test when it is code. Prompt changes reach
  live jobs only after a deploy and `scripts/sync_prompt_drift.py`.
- Money, pausing or removing an agent, and anything a customer sees are Brais's decisions: ask,
  with a recommendation.
- Never spend to find out. No agent is run and no paid voice, image or judge call is made for the
  review; if a fix needs a paid test, look at the key's remaining limit first.
- The report leads with what changed and what Brais has to decide.
