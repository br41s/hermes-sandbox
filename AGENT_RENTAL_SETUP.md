# Agent rental provisioning — runbook for Hermes

This is reference material for Hermes' own agent to follow when the CEO asks
(via Telegram) to set up agent rental for a bl-site-package client — e.g.
"set up agent rental for Francisco Nieto, gap-hunter + seo, site
https://cliente.biglobster.top, panel password X, their OpenRouter key Y".

There are now **two triggers**, both landing on the same
`scripts/provision_bl_client.py` code path:

1. **CEO-triggered (semi-automated).** For rentals sold through the manual
   flow. The CEO has already confirmed the client signed up (per
   `bl-site-package`'s own `ONBOARDING-INTERNO.md`/`FORMULARIO-CLIENTE.md`) and
   has their site URL, panel password and their own model API key in hand. If
   the client ordered `onboarding-content`, the CEO also needs their
   existing/old site URL.
2. **Payment-confirmed webhook (fully automatic).** For the *Site Launch*
   checkout product. BigLobster's Stripe side POSTs a confirmed order to
   `POST /api/bl/rental/provision` on this engine and provisioning runs with
   no human in the per-order loop. Contract in
   [Payment-confirmed provisioning webhook](#payment-confirmed-provisioning-webhook)
   below.

## What each rented agent needs, and what it doesn't

Both agents below publish through the `bl_site_publish` tool
(`tools/bl_site_publish_tool.py`) — an authenticated HTTP client for the
client's own bl-site-package panel API, **not** git. There is no per-client
repo to check out, so unlike biglobster's own agents these jobs need no
`workdir`/checkout at all. SEO/GEO On-Site additionally finds and writes
same-site 301s through `bl_site_redirect` (`tools/bl_site_redirect_tool.py`),
registered into the same `bl_site_publish` toolset — still exactly one write
path to a client's site. Website Maintenance additionally *reads* through
`bl_site_health` (`tools/bl_site_health_tool.py`), on its **own** toolset
(`bl_site_health`, explicitly added to Maintenance's `enabled_toolsets`) —
deliberately NOT shared with `bl_site_publish`, unlike `bl_site_redirect`:
a job only needs one write path, but `bl_site_health`'s deterministic crawl
has no business being schema-visible to a prompt that never asks for it.
Confirmed live on Shoroban's SEO/GEO On-Site job before this split existed —
it reached for `bl_site_health` unprompted and never got back to the
redirect work its own prompt actually documents.

| Agent | Prompt file | Publishes via | Schedule |
|---|---|---|---|
| Content Gap Hunter | `gap-hunter/bl-site-package-gap-hunter.prompt` | `create_blog_post` (goes live immediately) | `--runs-per-week` (default 2) |
| SEO/GEO On-Site | `onsite-seo/bl-site-package-seo-agent.prompt` | `update_page_text` (direct), `update_blog_post` (link repairs only), `bl_site_redirect` (verified matches auto-publish) | `--runs-per-week` (default 2) |
| Onboarding Content Agent | `onboarding-content/bl-site-package-onboarding-content.prompt` | both actions | once, 5m after provisioning |
| Product Guide Agent | `product-articles/bl-site-package-product-articles.prompt` | `create_blog_post` (one guide per run, goes live immediately, CTA to the featured product's own sheet) | `--runs-per-week` (default 2) |
| Infographic Engineer | `infographic/infographic-engineer.prompt` (shared with biglobster) | `update_blog_post` (inserts one inline SVG, or one HTML table) | `--runs-per-week` (default 2) |
| Website Maintenance | `maintenance/bl-site-package-maintenance.prompt` | `update_page_text` / `update_blog_post` (repairs only) | daily, always |
| Site Launch | `site-setup/bl-site-package-site-setup.prompt` | both actions | once, 5m after provisioning |
| Social Shorts | `shorts/bl-site-package-shorts.prompt` | `update_blog_post` (sentinel only) | `--runs-per-week` (default 2) |
| Content Updater | `content-updater/bl-site-package-content-updater.prompt` | `update_blog_post` (corrects one existing article, goes live immediately) | `--runs-per-week` (default 2) |
| Translation Reviewer | `translation/bl-site-package-translation-reviewer.prompt` | `update_blog_post` (rewrites one machine translation in place, goes live immediately) | `--runs-per-week` (default 2); job pinned to `moonshotai/kimi-k3.1-pro` |

**How often recurring agents run is the client's choice.** Every agent can run
daily, and that is what we sell, but most businesses do better with 1-2 runs a
week, so `--runs-per-week` defaults to 2 (spread across the week, e.g. Mon and
Thu; 7 = daily). Website Maintenance ignores it: its daily run is the
availability check. Decided 2026-11-01, after biglobster.top was demoted
site-wide for publishing daily on loosely related topics. To change a live
client, edit the job's schedule (`hermes -p <slug> cron edit <job_id> --schedule
"<cron>"`); `pick_stagger_schedule(slug, agent, n)` gives the expression.

**New posts have one cap per site, not per agent** (Brais, 2026-12-22;
`tools/site_adapters/writing_pace.py`). For the agents that write new posts (Gap Hunter
and Product Guide), `--runs-per-week` is the site's total: provisioning splits it between
them, at least one run each, and writes `SITE_POSTS_PER_WEEK` and `SITE_START_DATE` to the
profile's `.env`. `create_blog_post` refuses the post that goes over, on both platforms,
counting the posts its agents created in the last 7 days (`site_ledgers/published-posts.json`;
the customer's own posts never count). For the first 60 days the total is never above 2,
whatever was chosen. A writer added later adds its pace to the total.

- **To change a live client's pace, change both**: the job's schedule and `SITE_POSTS_PER_WEEK`.
- **A rental from before this has no cap** (no key in its `.env`), and adding a writer to it
  does not create one. To give it one, add `SITE_POSTS_PER_WEEK=<n>` by hand. Leave
  `SITE_START_DATE` out unless its site is new: without it there is no soft start.

**What the agents may write about, and improving before adding.** The writers call
`bl_site_publish` `action="site_focus"` first. It returns the pace, the customer's closed
topic list (`site_topics.json`, from the connect page or `--topics "a; b; c"`) and the pages
Google already shows (`google_pages.json`, left every Monday by the Search Console watch,
`BIGLOBSTER_SETUP.md`). The Gap Hunter writes only when no existing page can answer the
search; on bl-site it proposes extending that post instead (`propose_edit`, the customer
approves). The Content Updater starts with the posts Google already shows. For a rental from
before this, write `site_topics.json` in its home by hand: `{"topics": ["…", "…"]}`, owner
`hermes`. Prompt changes reach live jobs only through `scripts/sync_prompt_drift.py`.

**Search Console access**: with `GSC_CUSTOMER_SIGNIN=on` the connect page's last step has a notice
and a «Dar permiso con Google» button (read-only, their own site only; `BIGLOBSTER_SETUP.md`,
"Search Console — aviso semanal"). Off, it shows our service account's address, to add by hand as a
Restricted user. Sites the owner's own Google account already sees need neither. No key enters a rental.

**Website Maintenance also backs the site up, once a UTC day (D13).** On a bl-site-package
site (1.38.2+, `GET /api/site/backup`), `bl_site_health` downloads a tar.gz with a consistent
`app.db` snapshot and the uploads, checks its SHA-256 and length against the headers, and keeps the
last 3 in `/opt/data/bl-site-backups/<profile>/` (0700 folder, 0600 files, `last.json` = the last
attempt). That is outside every profile home on purpose: the archive holds the site's secrets, and
a tenant's terminal is confined to its own home. A site that gets no backup for 48 h raises one
incident (`incidents/site_backups.py`): an older site answers 404 (`unsupported`), and a site
without Website Maintenance has no backup at all. `/estado` lists every site's last copy. Restore
by hand: bl-site-package `RELEASE.md`, «Copias de seguridad … y cómo restaurar».

**What the daily check finds reaches BigLobster through the incident watcher.** The job delivers
`local`, so nobody reads its report: `incidents/rental_health.py` reads each profile's
`bl_site_health_history.json` and raises a customer e-mail that did not go out, and a daily test
(contact form, order, links) that keeps failing, at most once a week each.

**Content Updater needs the client's site on bl-site-package >= 1.8.0.** It is
the only agent here that rewrites prose that is already published, and what
makes that defensible is the version history that release added: every write
stores the body it replaced, and the client restores it from their panel under
Blog -> Historial. The prompt checks for `content_hash` on its first read and
refuses to edit anything on an older site rather than editing with no way back.

That history covers the other agents too, since it lives on `PUT /posts/:id`
rather than in any one agent — an infographic insert or a maintenance link
repair is just as restorable. All of them pass `author` so the client's history
says which agent wrote, and `base_hash` so the site refuses a write whose body
moved since they read it.

**Translation Reviewer is only worth selling to a multi-language site** (4,99 €
a month, Brais 2026-12-09). From bl-site-package 1.36.0 the site itself
machine-translates every agent post into its other languages; this agent is the
quality pass on top, not the translation. Each run it takes the newest translated
post it has not reviewed (`bl_site_publish list_translations`; `list_posts`
hides translation rows), compares it with the original for fidelity (missing
paragraphs, changed figures, lost links or `guide-buy` buttons, the FAQ heading
per language) and naturalness (calques, false friends, register), and rewrites
it with `update_blog_post`, `author="translation-reviewer"` and `base_hash`.
Its ledger keeps each translation's `content_hash` after review, so a post the
site re-translates (a Content Updater edit refreshes them) becomes reviewable
again. A single-language site answers `[SILENT]` every run. The job is pinned to
`moonshotai/kimi-k3.1-pro` on the client's own key (`AGENT_MODEL_PINS`,
validated at provisioning like the base model): a review on a model no better
than the site's `gpt-oss-120b` translator would add little. It reviews every
translation, newest first, with no traffic gate: rentals have no Search Console
connector.

**There is no draft step by default.** `create_blog_post` sends `"status":
"published"` (`tools/bl_site_publish_tool.py`), so everything these agents
write is live on the client's public blog the moment the call returns — no
human reads it first.

The one exception is a client who chose to review new posts:
`--publish-mode draft` at provisioning writes `SITE_PUBLISH_MODE=draft` into the
profile's `.env`, and `create_blog_post` then saves the post (and the site's
translations of it) as drafts the client publishes from their panel. The tool's
answer says `"status": "draft"` and tells the agent not to create it again or
link to it. Nothing else changes: `update_blog_post` never touches status, so
repairs and infographics still apply to what is published. A profile without the
key — every rental before 2026-12-12 — publishes live. The prompts below are
still written for live publication; that is the stricter bar, so a draft-mode
client loses nothing by it.

**The customer hears about it by e-mail** (`tools/content_mail.py`, owner's decision
2026-12-22). A rental's jobs deliver `local`, so an agent's report never reaches the customer.
`bl_site_publish` itself sends two mails, worded in code, from BigLobster's account to
`MAINT_REPORT_EMAIL`, in `CUSTOMER_LANG`:

| Mail | When | Subject (es) |
|---|---|---|
| Draft ready | A new post was saved as a draft, or as pending review on a WordPress whose user may not publish. One per article, after its translations, which it names | `Borrador listo para revisar: «título»` |
| Article updated | The Content Updater changed a **live** article, in either publish mode. It quotes before and after and says how to undo it | `Hemos actualizado un artículo de tu web: «título»` |

On bl-site, a send that could not start (no address, no SMTP account) goes through the site's
own `/api/site/notify` instead. The outcome is `customer_email` in the tool's answer, and a
failed mail never fails the write. Every other agent stays quiet on purpose: link repairs,
infographics and translation reviews do not change what an article says, and product sheets
arrive ten a day. **Still unseen by the customer:** on WordPress, the changes the Content
Updater only *proposes* (the owner's own posts and pages) live in the job's report.

**SEO/GEO On-Site has its own monthly mail** (`tools/seo_onsite.py`, 2026-12-26), worded in code:
what changed with before and after, impressions and visits from Google, how the changes measured so
far turned out, and up to 6 recommendations with the exact text to paste, each sent once. It leaves
on the agent's first run from the 5th of the month, or up to the 12th while it waits for Monday's
Google data.

- **Off until the owner says so**, on `/control/ajustes` or in the service env: `SEO_CUSTOMER_MAIL=preview` sends it to `OPERATOR_EMAIL`
  only, `on` sends it to the customer. Unset sends nothing; the record is kept either way.
- **The record** is `seo_onsite.json` in the profile home, written by `bl_site_publish` (when
  `author` is `onsite-seo`) and `bl_site_redirect`, never by the agent. The same code refuses a
  second edit of a text within 31 days, and a "link repair" that changes anything but link targets.
- **The verdicts** are `seo_results.json`, written on Mondays by `maintenance/search_console_watch.py`.
  A customer with no Search Console access gets no verdicts, and the mail offers to connect it.
- **Existing rentals** need the new prompt after the deploy:
  `hermes -p <profile> cron sync-prompt <job_id> --prompt-source /opt/hermes/onsite-seo/bl-site-package-seo-agent.prompt`
  (or `wordpress-seo-agent.prompt`). Toolsets do not change.

Every prompt that calls it says so, and ties its quality rules to it: since
nothing catches a bad article afterwards, the rules have to hold *before* the
call. The daily agents fall back to `[SILENT]`; the two one-shot agents
(`site-setup`, `onboarding-content`) cannot, so they omit the field or the
article and declare it in their final report instead. If you edit these
prompts, keep that framing — a prompt that implies a human reviewer is asking
its agent for a lower bar than the one production actually needs.

**A Site Launch run that published nothing fails** (`cron/fork_ext/site_launch_check.py`,
2026-12-21). The job reads the site through `bl_site_publish` `site_context` (the public config)
and has no terminal. Around each run the fork compares every `page_*` field and the published
posts before and after: unchanged means the run is reported as failed, with the agent's report
after the reason, instead of `ok`. A report wrapped in `[SILENT]` is delivered without the marker,
and `cache/scratch/jwt.txt` is deleted from the profile. The first real run (bl-prueba-smart) had
no `bl_site_publish`, read the site over the shell with a panel token it saved there, spent its 90
turns and ended `ok` with a silenced report.

Onboarding Content Agent is the odd one out: it's a **one-shot** job, not a
recurring daily job like the other two. It runs once, scans the client's old
site (`--old-site-url`), and bulk-populates the new site's blank pages —
existing pages already filled by the client via `/setup` are left untouched.
Order it only when the client actually has an old site to migrate content
from; there's nothing for it to do otherwise.

Product Guide Agent (key `product-articles`) is for clients who sell from their
own catalogue. Each run publishes ONE buying or usage guide ("cómo elegir…",
"X vs Y", "cómo usar…") built around real products from that catalogue, read
through the public `GET /api/products/facets` and `GET /api/products?q=&limit=`
endpoints and the products' own `/productos/{slug}` pages. The CTA button goes
to the featured product's sheet on the client's own site, and that `cta_url` is
also the dedup key: a product that already has its guide never headlines
another one. It complements the Product Sheet Writer rather than overlapping
it. Sheets answer "what is this product"; guides answer "which one do I need",
a query a product page cannot rank for. It writes no prices or stock levels,
because the sync moves both several times a day. With no catalogue it goes
quiet (`[SILENT]`) every run, so only order it for a client that has one.
Each guide compares 4–5 products, opens with two fixed picks (best overall
and best value), summarises buyer opinions in words (no scores), and shows
each product's catalogue photo by its exact `image_url`. **The photos need the
client's site on bl-site-package >= 1.19.0**, whose sanitizer keeps an exact
catalogue image URL in a post; on an older site the `<img>` is simply
stripped. The photos are linked, not uploaded: the distributor's CDN refuses
non-browser downloads. Each photo links to its product page and carries a
`guide-buy` buy button under it, which **bl-site-package >= 1.20.0** renders
at build time as «Comprar · <current price>» or «Agotado · ver alternativas»
(on an older site it stays a plain «Ver precio y comprar» link). Product
links only ever go to the client's shop: no manufacturer, brand or other-shop
product pages, and in «Fuentes» only standards, public bodies and consumer
associations are linked.
Until 2026-10 this key was a crawler of a distributor-hosted *old* store with
the CTA pointing back there. It never ran: its toolsets were `None`, so it
could not reach `bl_site_publish`.

SEO/GEO On-Site also finds and fixes same-site 404s, independent of the
5-page text review above and independent of whether the client also has
Website Maintenance. `bl_site_redirect(action="scan")` diffs the client's own
sitemap run-to-run (its own history file, `bl_site_redirect_history.json` —
kept separate from Website Maintenance's history so the two products' state
never entangles, and so a client who buys only one of the two still gets the
capability), confirming a URL dead only after it's missing on two separate
runs. It reads the whole sitemap (up to 50 MB) and skips the run when the file
arrives cut short. Each scan asks for only a few dead URLs, with a pause between requests,
and stops at the first refused connection (`SCAN_DEAD_LIMIT` and its
neighbours): from 22 to 25 Dec 2026 a client's server stopped accepting our IP
right after a scan that got 6-7 404s in a row. A confirmed URL is not asked for
again for 7 days. For each confirmed-dead catalog URL, `find_target` reads the URL's last
Wayback Machine snapshot and matches it to a live product by barcode or
manufacturer reference — structured data only, never a title-similarity
guess — and only that checksum-verified match auto-publishes through the
site's own `/api/redirects`, capped at 3/run. A dead content page (no
verifiable identifier) stays a reported line in the response, never guessed
at. This used to live inside `bl_site_health`/Website Maintenance; it moved
here because the capability belongs with the onsite SEO agent every
bl-site-package client has, not tied to a second, optional product.

bl-site-package now supports AI images: blog posts have a cover
(`image_url`/`image_alt`) and each page has an image field. `gap-hunter` and
`onboarding-content` generate them via `image_generate` and attach them with
`bl_site_publish` `action: "upload_image"`. **A rented client always pays for its
own images, only through its own OpenRouter key; FAL is dropped for rentals**
(Brais, 2026-12-16):

- Every profile gets `image_gen.provider: openrouter` (`config_pins.py` `OVERRIDES`),
  rented or not, so images go through the OpenRouter image plugin on the profile's
  own `OPENROUTER_API_KEY`, with `provider.data_collection: deny`.
- The model is the service env's `OPENROUTER_IMAGE_MODEL` (fallback
  `OPENROUTER_IMAGE_FALLBACK_MODEL`), which the plugin reads before any config key,
  inside a tenant's secret scope too. No profile carries an image model: boot drops
  `image_gen.model` and `image_gen.openrouter.model` from every `config.yaml`. With
  the env unset the plugin falls back to its own default (`openai/gpt-5.4-image-2`),
  which is not on the zero-retention list the account enforces: keep the variable set.
- Under multiplex a rental's secret scope is its own `.env` only, so a rental with no
  OpenRouter key has no image backend at all (`image_generate` is hidden, `generate`
  answers `missing_api_key`) and never reaches BigLobster's key
  (`tests/plugins/image_gen/test_openrouter_tenant_key_fork.py`).
- A `FAL_KEY` an older rental still holds (`bl-shoroban`) is left in its `.env` and
  no longer used for images; it still feeds the optional shorts hook below.

A failed or unavailable image never blocks: the agents publish the text and
report "sin imagen".

### Internal links are discovered, not hardcoded

`gap-hunter` and `onboarding-content` write the client's article bodies, so
they are the two agents that decide where the blog links to. Both build every
internal link from routes they look up at run time, against the client's own
site — there is no route allowlist in the prompt any more, and a slug the agent
did not read during that run is treated as a 404.

| What | Where it comes from | Route it builds |
|---|---|---|
| Categories | `GET /api/products/facets` → `categories[].slug` | `/productos/categoria/<slug>/` |
| Brands | `GET /api/products/facets` → `brands[].slug` | `/productos/marca/<slug>/` |
| Products | `GET /api/products?q=<words>&limit=10` → `slug` | `/productos/<slug>` |
| Other articles | `list_posts` / `GET /api/blog/posts` → `slug` | `/blog/<slug>` |
| Fixed pages | always exist | `/`, `/quienes-somos`, `/servicios`, `/contacto`, `/blog`, `/productos` |

All four endpoints are public. Two details are load-bearing and easy to break
from the `bl-site-package` side:

- **The trailing slash on category and brand routes is required.** Those pages
  are built as `.../<slug>/index.html`, so without it the link 301s.
- **`/api/products/facets` and the page builder must keep sharing one
  `toSlug`.** They both import it from `src/sync/liderpapel/parse.js`. If those
  two ever diverge, every category and brand link the agents write becomes a
  404, silently.

The prompts also skip `/servicios` and `/quienes-somos` when the client's
`page_servicios_title` / `page_quienes_title` is empty. An unconfigured page
still answers **200** with a "Página en construcción" placeholder, so a link
there is a dead end that no 404 scan — including this profile's own
`bl_site_redirect` — can ever detect.

Rules the prompts enforce on top of discovery: the anchor text decides the
route (catalogue wording may never resolve to `/servicios`), at least 2 of the
3–6 links per article must be deep ones, and at most 1 may go to `/contacto` —
the CTA button already goes there, and repeating it in every body is what
turned an earlier client's blog into the same two links on every post.

A client with no catalogue gets `{"categories":[],"brands":[]}` and falls back
to the fixed pages, so none of this is catalogue-only.

**SEO/GEO On-Site repairs what is already published.** Since blog posts go live
with no review, the two writing agents above are prevention only — they cannot
help a client whose blog already carries bad links. The onsite SEO agent now
audits published posts each run (up to 5 read, 3 modified) and rewrites link
destinations in place via `update_blog_post`, using the same discovery
endpoints.

Which 5 it reads is **derived from the run date**, not from what it did last
time: posts sorted by `id` (autoincrement, so chronological — `list_posts` does
not project `created_at`), starting at `(day-of-year × 5) mod N` and wrapping
(the UTC day, `date -u +%j`: mixing it with Bangkok time repeated 5 posts on 2026-12-27).
This agent keeps no ledger, so anything phrased as "the ones you haven't
reviewed yet" is unknowable to it and collapses into re-reading the newest few
forever — which would never reach the back catalogue where the bad links
actually are. The rotation covers every post within `ceil(N/5)` days for any N. It changes **only the route inside `[texto](RUTA)`** — never the
prose, the title, the FAQ block, or any `<svg>` / `/uploads/` image the
Infographic Engineer put in the body, and the link count is identical before and
after. One consequence worth knowing: a post that simply repeats `/contacto` is
reported, not fixed, because every available repair (dropping a link, or
repointing it so its text no longer matches) is itself the defect this agent
exists to remove. That last constraint is the sharp edge:
`update_blog_post` replaces `content` wholesale, so an agent that cannot
reproduce the body intact is told to skip the post and report it rather than
risk destroying an infographic.

Social Shorts is the only agent whose deliverable is **not** on the client's
site. Each run turns one not-yet-processed blog post into 3–5 vertical MP4s for
Instagram Reels and TikTok plus a `captions.md` of per-network copy, written to
`workspace/shorts/<post-slug>/` in the client's own profile. Its only write to
the site is the `<!-- shorts:auto -->` sentinel appended to the post it just
used, which is how it knows never to redo one — the same
mark-it-in-the-content trick the Infographic Engineer used, and the same
prose-is-immutable rule. See "Social Shorts" below.

> The Infographic Engineer no longer marks with a comment. The site's sanitizer
> strips HTML comments before render — they survive in the database, so an
> agent reading back through the API still sees them, but nothing on the page
> does. It now treats `class="article-infographic"` as the marker, which is
> visible in both places. Worth knowing for Social Shorts too: `shorts:auto`
> works only because that agent reads the API, never the rendered page.

Web research is **bundled, not BYOK — free ddgs, never the client's own key.**
Content Gap Hunter, Onboarding Content, Product Guide Agent, and Site Launch
all call `web_search`. BigLobster's own profiles use Exa (paid, via
`EXA_API_KEY`); every rented tenant is pinned to the free `ddgs` backend
instead (`web.search_backend: ddgs` in `_write_config()`, re-asserted every
boot by `docker/cont-init.d/03-biglobster-config`'s `is_rented` branch — see
"Onboarding a client" below). This is a **deliberate exception** to the BYOK
pattern once used for `PEXELS_API_KEY` (dropped 2026-12-20; Shorts now uses Mixkit's free footage): it gates an *optional* premium
SKU, so asking for one more key is proportionate to what the client is
buying. Web search underpins the *base* product across four agents — making
it BYOK would mean every single client signs up for an Exa account just to
get gap-hunter working, which is exactly the multi-key onboarding friction
BigLobster picked OpenRouter to avoid in the first place. ddgs needs no key
at all, so there is nothing to ask the client for. Trade-off: DDG's lexical
search is weaker than Exa's neural search for niche/long-tail queries —
acceptable for now, revisit if gap-hunter/product-articles output quality
measurably suffers (issue #174; found the same day the `shorts` agent's Pexels key
was made BYOK, which clarified the distinction; that key is gone now, below).

The Off-Site GEO Scout is rented as its own customer lane (`geo-scout`, below,
"Off-Site GEO Scout — the customer's weekly e-mail"). BigLobster's own scout
(`offsite-geo/geo-scout.prompt`, in the `biglobster` store, delivering to our Telegram) is a
separate job: never point a client's job at that prompt or copy its `deliver`.

Every bl-site-package customer's job for a given agent points at the *same*
prompt file above — there is no per-client copy, ever. Customer-specific
behavior (which site, which credentials) lives entirely in that customer's
Hermes profile, never in the prompt.

### A rental only sees its own profile folder

A rented agent's `terminal` runs inside a Landlock sandbox and its `file` tools refuse paths
outside the profile home (`hermes_cli/fork_ext/tenant_sandbox.py`, CLAUDE.md "A rented profile
is confined to its own folder"). In practice:

<!-- no-tmp: ok — names the path a rental must not use -->
- Scratch files go under `$TMPDIR` (the profile's own `tmp/`) or `mktemp`; a fixed `/tmp/...`
  path fails. Ledgers and state stay under `$HERMES_HOME`, as every rental prompt already does.
- Scripts under `/opt/hermes` (the validator, palette tools) can be read and run; nothing under
  `/opt/data` outside the profile can be read, listed or written.
- When writing or changing a rental prompt, never point it at another directory.

### A new rental gets no plugins it never uses, and the dashboard waits for it

Creating a rental's profile used to install upstream's default and left-core plugins into it
(the mobile app connector, QQ Bot, Weixin), and every install rebuilt the shared dependencies.
Each rebuild retires the dashboard, which serves `/conectar`, so on 2026-12-21 a Site Launch
customer saw 502s while their own setup ran. Three things now hold:

- `provision()` writes the profile's `config.yaml` with its schema stamp (`_config_version`).
  Unstamped, the file read as a home from before every core split, so the left-core migrator
  installed plugins into it and the config never migrated.
- Every rented profile lists `TENANT_DISABLED_PLUGINS` (`hermes_cli/fork_ext/config_pins.py`) in
  `plugins.disabled`, written at provisioning and re-asserted on every boot. Upstream treats that
  list as the owner's choice: neither installer adds a plugin it names. Langfuse stays enabled.
- The connect page reserves admission on upstream's retirement fence while a sign-up is active
  (any step in the last 20 minutes) and for the whole setup run (`hermes_cli/bl_connect/hold.py`).
  The dashboard still moves to a new dependency generation, just after the customer is done.

## Off-Site GEO Scout — the customer's weekly e-mail

Owner's decision, 2026-12-14: "Off-Site GEO Scout needs to deliver to the customer's email."
Agent key `geo-scout` (BigLobster SKUs `agent-offsite-geo-scout` / `-anual`), on bl-site and
WordPress alike: one prompt, `offsite-geo/customer-geo-scout.prompt`, toolsets `geo_scout` +
`web`. No terminal, no file tools, nothing that writes to the customer's site, and no site
credential beyond what the profile already has.

**What the customer receives.** Once a week (`WEEKLY_ONLY_AGENTS`, whatever `--runs-per-week`
says; the slot is hashed like every other agent's, 02:00–06:00 UTC on one weekday), one
plain-text e-mail from BigLobster's sender, in `CUSTOMER_LANG` (`es` or `en`):

- the question their buyers ask and why answering it gets them cited;
- where to answer: the platform and the exact thread or page, which the agent opened and
  confirmed open for replies, with its last-activity date, and which account they need;
- 3–6 plain steps to post it, the text to paste (in that site's language, saying they run
  the business, one link to their own page), and that site's self-promotion rule;
- once every four weeks, a community worth joining, with its rules and how to join;
- a week with nothing worth it says so honestly instead ("esta semana no hay una oportunidad
  que merezca la pena"), because a forced answer would read as an ad.

The headings, greeting and closing are fixed in `tools/geo_scout_tool.py`; the agent fills
the sections. Nothing is ever posted for the customer.

**The tool decides, not the prompt.** `geo_scout send_brief` refuses the customer's own site,
Reddit and login-walled networks (`BUILT_IN_EXCLUSIONS`), anything on the operator's list, a
page already sent, and a platform pitched in the last 21 days. It sends to the profile's report
address only: the agent never chooses or sees one.

**Delivery and the history stamp.** Exactly Website Maintenance's path: `tools/maintenance_mail.py`
(the `MAINT_SMTP_*` service env, `OPERATOR_EMAIL` blind-copied, masked address in the result,
`Auto-Submitted: auto-generated`), to `MAINT_REPORT_EMAIL`. That key is now the customer's
report address for every agent that mails them; the name predates the second agent and is
kept so no existing profile needs a change. Each send is stamped in
`<profile home>/geo_scout/history.json` (`customer_emails`, kind `geo_brief`, the local date in
`MAINT_TZ`) **before** it goes out, so a retried run never mails twice. A send that was never
attempted (no address, no SMTP account) does not count as sent and does not use up the pitch.
One the server refused or that failed mid-send (a 5xx, a timeout) does count, as in Website
Maintenance: that week's brief is lost rather than risk a second copy, and the job's one-line
output carries the `smtp_error`, so look there when a customer says a week never arrived.

**Profile files** (`<profile home>/geo_scout/`): `ledger.json` (every pitch and community, so
runs never repeat), `history.json`, and `exclusiones.md`, which the operator keeps by hand
when the customer asks never to be sent somewhere, in BigLobster's line format:

```
- quora.com | excluido | - | el cliente no quiere Quora
- forodelsector.example | pausa | 2027-03-01 | hasta que acabe su campaña
```

`excluido` and `restringido` block outright; `pausa` blocks until its date has passed (or
forever without a date). The tenant sandbox already confines the folder to the profile home.

**The env** (written by `provision()` when `geo-scout` is ordered):

| Key | From | Used for |
|---|---|---|
| `MAINT_REPORT_EMAIL` | `--report-email`, the connect link's `email`, or the questionnaire's `notify_email` | The only recipient. Without it the result says `NOT SET: the GEO Scout e-mails nobody` and no e-mail leaves |
| `CUSTOMER_NAME` | The order's client name, on one line | The e-mail's subject and wording (and the article e-mails', above) |
| `CUSTOMER_LANG` | `--customer-lang`, or the connect link's `lang` (`en` → English, else Spanish) | The e-mail's language |
| `MAINT_TZ` | `--maint-tz` (default `Europe/Madrid`) | The local day of the stamp |

On an existing profile that buys it later, set the address and name (as `hermes`, see
"The customer's address" under Website Maintenance), then add the job by hand in the
profile's store with the prompt, `--deliver local` and toolsets `geo_scout,web`.

## Which platform a profile writes to (`SITE_PLATFORM`)

Phases 0 and 1 of the platform-agnostic agents (bl-site-package
`docs/platform-agnostic-agents.md`). Every site tool (`bl_site_publish`,
`bl_site_redirect`, `bl_site_health`, `bl_site_product`, `product_enrich`) first
asks `tools/site_adapters` which platform the profile's site runs on:
`SITE_PLATFORM` in its `.env`, **unset = `bl-site`**, so no existing profile needed
a change. Adapters: `bl-site` (every tool) and `wordpress` (`bl_site_publish`,
`bl_site_redirect` and `bl_site_health` as checks only). A tool on a platform its adapter does not cover, a platform we recognise
but cannot write to yet (`shopify`, `ghost`, `webflow`, `wix`, `squarespace`), or an
unknown value is refused before any request, so a profile never sends bl-site
calls to someone else's CMS.

`bl_site_publish action="site_manifest"` returns what the site can do —
live languages, which pages are real, and capabilities (`revisions`,
`translations`, `products`, `inline_svg`, `test_mode`, `buy_buttons`…) — plus the
profile's `publish_mode`. bl-site-package >= 1.37.0 answers it itself
(`GET /api/agent/v1/manifest`); an older site gets one derived from
`/api/site/config`, `/api/site/status` and `/api/products/count`, each capability
tied to the release that shipped it (`"source": "derived"`). A WordPress site's is
built from what the connected user may do. It is the shape every adapter returns,
so prompts can move from "needs bl-site-package >= 1.8.0" to "needs `revisions`"
one at a time; none of the bl-site prompts has been changed yet.

`tools/site_adapters/detect.py` recognises a site's platform from three public
URLs; it is for the self-serve connect page and nothing calls it yet.

### WordPress profiles

`tools/site_adapters/wordpress.py` and `wordpress_publish.py`. The profile's
`.env` has `SITE_PLATFORM=wordpress`, `BL_SITE_URL` (still the tenant marker for
billing and the sandbox), `WP_USERNAME` and `WP_APP_PASSWORD`: an **Application
Password** (WordPress >= 5.6, Users → Profile), never the account password. The
user needs the Author role or higher (`edit_posts`, `upload_files`); one that may
not publish gets its posts saved *pending review*. The password goes to the site's
own host only, over HTTPS, and never across a redirect. Every request to the site, and
every redirect hop (at most three, GET only), must resolve to a public address
(`tools/site_adapters/public_net.py`): a customer controls their own DNS and redirects,
and could otherwise point our agents at the container host's private network.

What `bl_site_publish` does there:

- `create_blog_post` — same new-post checks (1,200 words, a source per
  percentage). The Markdown body is rendered by Hermes with **raw HTML escaped and
  only web links kept**: an administrator's Application Password can publish
  unfiltered HTML, so that renderer is the XSS boundary. The CTA becomes a core
  Button at the end, `badges` become tags (skipped if the user may not create
  them), the cover becomes the featured image. Live or draft by
  `SITE_PUBLISH_MODE`, as on bl-site.
- `update_blog_post` — only on posts an agent wrote (the body starts with
  `<!-- bl-agent -->`); the owner's own posts, often built with blocks or a page
  builder, are never edited, title and excerpt included. `base_hash` is checked against a fresh read (no
  server-side guard on WordPress, so it narrows the race rather than closing it).
  WordPress keeps revisions itself.
- `get_post`, `list_posts`, `upload_image` — as on bl-site.
- `site_context` and `search_products` (WooCommerce Store API, public) replace
  the bl-site API the prompts read over the shell.
- `update_page_text`, `propose_edit` — refused: pages belong to the theme or page
  builder, and WordPress has no proposal queue. `list_translations` is empty.
- `list_processed`, `mark_processed` — WordPress only: a ledger of the posts an agent
  has handled, in `<profile home>/site_ledgers/<author>.json`, for an agent that must
  remember a post without writing it. `list_processed` returns published posts not in
  it, oldest first; neither action writes to the site.
- `product_facets`, `list_products` (in stock only), `get_product`, `list_guides`
  (`wordpress_products.py`) — the WooCommerce catalogue from the public Store API,
  with the permalinks and photo URLs WooCommerce returns, and the agent posts with
  their CTA product. An agent body keeps only images served by the site itself
  (`render_markdown(image_hosts=…)`): product photos live in its media library.
- SEO (`tools/site_adapters/wordpress_seo.py`): `seo_inventory` (published pages
  and posts with title, excerpt, URL, the Yoast/Rank Math title and description,
  `written_by_agent`), `get_page` (headings and links, read-only) and `sitemap`
  (robots.txt, `wp-sitemap.xml`, Yoast or Rank Math index; public, no
  credentials). Two writes, agent posts only: `fix_link` repoints one `href` (the
  anchor text and link count cannot change; the target must be on the site and
  answer 200) and `set_meta_description` (a meta key the plugin exposes to REST,
  else Rank Math's `rankmath/v1/updateMeta`; Yoast without an exposed key, or no
  SEO plugin, is refused for the agent to recommend instead).

`bl_site_redirect` there (`wordpress_redirects.py`) works through the
**Redirection** plugin only, and only when the connected user may manage it
(`manage_options` by default: an Administrator). `site_manifest` reports it as
`capabilities.redirects: "rw"`, else `"none"` and every write is refused with a
Spanish message for the report. `scan` is bl-site's two-run confirmation over the
WordPress sitemap; `find_target` matches a live post or page by the dead URL's
exact slug; `propose` checks the old URL answers 404/410 and the target 200 and
that no redirect exists for it. Since 2026-12-13 (owner's decision) it then
**enables** the redirect itself when the tool's own `find_target` re-run gives
exactly that target (one published post or page with the same slug) and both URLs
still check out when fetched again right before the write (title `BigLobster:
aplicada automáticamente…`; a plugin that saves it disabled anyway gets a bulk
enable). Every other case is saved **disabled** (title `BigLobster: propuesta del
agente SEO…`) for the owner to enable in Tools → Redirection: no exact match, a
target the agent found another way, or a check that could not run. The agent
reports the two lists separately. `scan` switches off (never deletes) an
auto-applied redirect whose target stopped answering 200. `publish` stays refused.
`remove` deletes only an agent's own redirect (either title), never the owner's. Yoast Premium (no documented REST API) and Rank Math
(admin-ajax only) redirects are not built.

Provisioning: `--platform wordpress --wp-user … --wp-app-password …` (no
`--panel-password`). Offered there, each with its own prompt and no terminal
(`WORDPRESS_AGENT_SOURCES`):

- `gap-hunter` (`gap-hunter/wordpress-gap-hunter.prompt`); its writing rules are held
  word for word to the bl-site lane by `tests/tools/test_bl_site_gap_hunter_contract.py`.
- `shorts` (`shorts/wordpress-shorts.prompt`), Social Shorts. It only reads the blog:
  instead of the `<!-- shorts:auto -->` sentinel, which would rewrite the owner's post,
  it records each post with `mark_processed` (author `shorts`), and it takes only
  *published* posts (`list_processed`), never the owner's drafts. Toolsets
  `bl_site_publish`, `shorts`, `video_gen`, `file`, `todo`: `shorts_render` runs ffmpeg
  in-process, so no terminal is needed. No Pexels key is needed (Mixkit footage, no key),
  and delivery is the `workspace/shorts/<slug>/` folder, as on bl-site. The craft sections are held
  word for word to the bl-site prompt by `tests/tools/test_bl_site_shorts_contract.py`.
- `product-articles`, the Product Guide: WooCommerce shops only (see below).
- `infographic`, the Infographic Engineer: one sanitised SVG or table per run, through `site_infographic` (see below).
- `seo` (`onsite-seo/wordpress-seo-agent.prompt`, toolset `bl_site_publish` only),
  SEO/GEO On-Site; shared rules held to the bl-site lane by
  `tests/tools/test_bl_site_seo_contract.py`. It fixes what agents wrote (links, title,
  excerpt, meta description) and lists everything on pages and owner posts under
  *Recomendaciones para el cliente* in its report; 404 fixes need Redirection and an
  Administrator connection.
- `content-updater`, the Content Updater: rewrites only agent posts (see below).
- `maintenance`, Website Maintenance: checks only (see below).
- `geo-scout`, the Off-Site GEO Scout: the same prompt as bl-site; it never reads or writes
  the site through WordPress, only its public pages ("Off-Site GEO Scout — the customer's
  weekly e-mail").

The sign-in and the user's capabilities are checked with the keys, before the
profile exists. The payment webhook does not take WordPress orders: they go
through the connect page below.

### The connect page (`/conectar`) — the customer connects their own site

`hermes_cli/bl_connect/`. A paid order for a WordPress or bl-site-package site is
provisioned by the customer, on a page this engine serves, with nothing typed by us:

1. **Their site.** They type its address; detection runs only against public HTTPS
   hosts (every resolved address checked, at most three redirects, re-checked each
   hop). A WordPress gets the button «Autorizar en mi WordPress», which opens
   WordPress's own *authorize application* screen (BigLobster, fixed `app_id`).
   A bl-site-package site (an existing customer buying an agent online) gets
   «Autoriza a BigLobster en tu panel»: the customer types their panel password and it
   is checked live, the agents' own `POST /api/auth/login` through the same public-host
   transport (`flow.check_bl_site`; 401/403 refused, 429 rate-limited, both retryable
   within the link's 20 attempts). It sends `BL_SITE_AUTOMATION_KEY` only to a site in
   our registry (`flow.registry_automation_key`): a Site Launch pool instance
   (`bl_site_instances.json`, any status) or a host a profile's `BL_SITE_URL` already
   names. That key passes Turnstile on every client site, so any other host the customer
   typed gets the plain sign-in, and the password is checked either way. A site that
   answers anything else (Turnstile outside the registry, an error) cannot be checked:
   the page says we finish it today and the CEO hears `could not check the panel password`.
   Other platforms are told we cannot connect them yet.
   **A site that already has a profile never gets a second one: it gets the new agents**
   (`flow.profile_for_site`: any profile whose `.env` `BL_SITE_URL` names the same host,
   `www.` aside; WordPress and bl-site alike). The session is marked `add_to` that profile
   and the customer proves the site is theirs the usual way (panel password, or WordPress's
   authorize screen), then skips the OpenRouter step: the profile keeps its key, its site
   credentials and its publish mode (the settings step says so instead of asking).
   Finishing calls `scripts/provision_bl_client.add_agents`: new cron jobs only, running
   jobs untouched (their cached prompts stay valid), and only a key the new agents need and
   the `.env` lacks is appended (`MAINT_TZ`, `MAINT_REPORT_EMAIL`, `CUSTOMER_*`).
   The order is recorded `provisioned` with `added_to_existing`, and the CEO sees it
   in the next 09:00 digest (below). The same check runs again right before
   provisioning, so a profile created meanwhile gets the agents rather than a twin.
   Nothing is handed over by hand (the `existing_profile` / `🧩` hand-over is legacy only):
   the agents `add_refusal` says cannot join (already running, `site-setup` on a live site, an
   exclusive pair, one that needs the old site) are dropped and refunded, the CEO gets a `💸`
   alert listing them and the done page says that part is refunded. If a different WordPress
   user authorizes than the one the profile signs in as (`not_owner`: the agents would run on
   the owner's OpenRouter key), the customer goes back to the authorize step and is told to use
   the same user. A failure of ours (`internal`, a pinned model the stored key cannot
   call) is pending: retried every 30 minutes, refunded after 48 hours (below).
   An ordered agent the detected platform cannot run (the link is checked against both
   platforms' agents when it opens, then against the site's own) is refunded, not set up by
   hand: the rest of the order goes on, and if nothing is left the page is a full refund page.
   The CEO is alerted once per order (`notices.once`).
2. **WordPress comes back** to `/conectar/wp` with the Application Password as
   query parameters (that is how WordPress answers; uvicorn logs no request lines
   here and the handler redirects at once). It is accepted only with this
   session's one-time state and for the same host the customer typed (`www.`
   aside), then checked for real: `edit_posts` and `upload_files`, a draft created
   and deleted, a 1×1 image uploaded and deleted (`verify_write_access`). A user who
   may not publish is offered drafts only.
3. **OpenRouter** by its OAuth PKCE sign-in: the key is created in the customer's
   own account and comes back to `/conectar/openrouter`.
   OpenRouter is the only key the customer gives: there is no Pexels step (removed
   2026-12-20; Social Shorts uses Mixkit's free footage). The bar shows four steps on the
   site path, three on the Site Launch path.
4. **Choices**: publish directly or leave drafts, runs per week (1-7, the order's
   value preselected). «Poner en marcha mis agentes» runs the same
   `provision()` as the CLI, with `--platform wordpress` or, for a bl-site site, the
   default platform and the checked panel password (`BL_SITE_PANEL_PASSWORD`).

A paid order provisions once: the page claims it in the webhook's own
`bl_rental_orders.json` under the webhook's lock (`via: "connect"`), so the link
opened twice, in two browsers or after it is done, never makes a second profile.
Success and every failure reach the CEO channel. An ordered agent the site's platform
cannot run (not in `WORDPRESS_AGENT_SOURCES`, or `AGENT_SOURCES` for bl-site) is not
provisioned and is refunded (CEO alert, once per order).

**After the done page: one screen per service** (`hermes_cli/bl_connect/guides.py`, 2026-12-20).
The done page (for a Site Launch, the website: panel, password, domain) lists every service the
order set up, in `guides.ORDER`, each linked to `/conectar?g=<key>`: what it does, when and where
the first result shows, a YouTube link and «Lo que tienes que hacer» (nothing for most; the chat's
code on WordPress, the receptionist's number and test call, the GEO Scout's sign-ups). «Siguiente»
chains them and the last goes back. An order link with `&g=<key>` opens that screen directly, so an
e-mail can point at one. **Videos need no deploy:** `$HERMES_HOME/bl_connect_guide_videos.json`,
`{"gap-hunter": {"es": "https://youtu.be/…", "en": "…"}}`; only https YouTube links are shown, as a
link (the page's CSP loads nothing third-party), and a service without one shows no button.
Social Shorts has a screen, but a rental's videos still stay in its profile folder: build the
delivery before selling it.

**A provision that fails on the connect page is retried, then refunded**
(`hermes_cli/bl_connect/pending.py`). An empty Site Launch pool, an unreachable site or a
crash keeps what the customer gave in the order record (`pending`, `connect_order`,
`connect_inputs`, `pending_since`, `attempts`, `last_try_at`) and the order sweep retries it
every 30 min (`RETRY_EVERY`); the pending page refreshes itself every 30 s and moves to done
when a retry succeeds (the customer gets the e-mail). The CEO hears once on the first failure
and once on give-up. After 48 h (`GIVE_UP_AFTER`) the order becomes `refund_due`: the customer
is e-mailed that the payment is refunded, the page shows a refund page, and the CEO gets
«💸 Refund on the MoR»: refund it by hand in the MoR dashboard (code never moves money).
Session state (with the secrets between steps) lives in `bl_connect_sessions.json`,
0600, 24 hours; the secrets are dropped from it once the profile holds them.

**Paid but not finished: notices, reminders, digest** (`hermes_cli/bl_connect/notices.py`).
BigLobster posts the order's connect token to `POST /api/bl/order/notify` (`{"token": …}`)
when the customer pays; the token is its own authentication (the same `order_link.verify` as
the page) and posting it twice records the order once, in `bl_order_notices.json` (0600). The
first visit to the link records it too, so an order whose notice never arrived is still
followed from then on. The no-agent job **"Pedidos — barrido"** (default store, every 10 minutes,
`scripts/bl_order_sweep.py` through the boot-seeded `$HERMES_HOME/scripts/bl_order_sweep.sh`)
calls `POST /api/bl/order/sweep` on the dashboard, signed like the rental webhook. The
dashboard e-mails the customer a reminder at 24 h and at 72 h (Website Maintenance's SMTP
path; a script never sees that password), Spanish or English from the link's `lang`, with
the link and the date it expires. An order that is `provisioned`, `existing_profile`,
`failed`, `in_progress` or `refund_due` gets nothing. An expired link we signed shows «Enviarme un enlace nuevo»: `POST /conectar/nuevo-enlace` re-signs it for 14 days and e-mails it to the order's own address only (the link's `email`, else the shop's notice), at most once an hour per order (`notices.renewal_due`); never shown on the page.

**Telegram gets new orders and problems at once, and nothing else from the sweep**
(Brais, 2026-12-20: a message every 10 minutes was noise). `notices.record` sends «🔔 Pedido
nuevo» (customer, agents, e-mail, order id) the first time it sees an order, from the shop's
notice or from the first visit to a link whose notice never arrived. Each sweep sends its alerts,
joined in one message, the round they are due: an order open after 7 days or whose link expired,
a reminder that did not leave, the domain, chat, receptionist and pool alerts, each once until its
cause clears, and a step that raised, once until a round runs it cleanly. Both go through
`bl_rental_webhook._notify_ceo` (e-mail fallback). `scripts/bl_order_sweep.py` prints nothing to
stdout and exits 0 even when the dashboard does not answer, so the job itself never posts. The
09:00 Madrid digest of the last 24 h (paid, live, failed, still waiting) goes to `agent.log` only.
A first failure (`will be retried`), a refund (`💸`) and the rental webhook's own `✅` are sent
directly by their own code, as before. Register the job once
after the deploy that ships it:

    hermes cron create "*/10 * * * *" --no-agent --script bl_order_sweep.sh --deliver local --name "Pedidos — barrido"

It ran hourly until the customer-domain step (below) folded its DNS checks into it; the live job
(`95111db7b93c`) moves with `hermes cron edit 95111db7b93c --schedule "*/10 * * * *"`. Reminders,
the digest and the alerts are guarded by their own state, so the faster cadence repeats none. The
live job must say `--deliver local` (`hermes cron edit 95111db7b93c --deliver local`): with
`--deliver telegram` an empty stdout delivers no result, but every run still posts the
"🔄 Started" kickoff ping (`cron/fork_ext/kickoff.py`), which was the message every 10 minutes.

**The link** is `https://hermes.biglobster.top/conectar?o=<token>`, signed with the
webhook's secret (`BL_RENTAL_WEBHOOK_SECRET`) and a domain prefix so a token and a
webhook body can never stand in for each other:

    token   = b64url(payload JSON) "." b64url(HMAC-SHA256(secret, "bl-connect.v1." + b64url(payload JSON)))
    payload = {"order_id", "slug", "client_name", "agents": ["gap-hunter"], "exp": unix seconds,
               optional "email", "runs_per_week", "lang", "manual"}

`lang` ("es" default, "en") is the language of every page, step, notice and error of the
flow, `<html lang>` included; BigLobster sets it from the checkout's language. `manual`
lists the order's agents the page does not set up, as BigLobster's SKU without `agent-`
and `-anual` (`product-sheet-writer`): they are refunded, not set up by hand (the rest of the
order goes on; nothing left means a full refund page; CEO alert once per order). The Chat
Assistant left that set with Site Launch step 8: in `agents` or in `manual`, the page sets it
up (`hermes_cli/bl_connect/chat.py`): a Chatwoot account and inbox through the sites runner,
the bot's registry entry in Hermes (`hermes_cli/bl_chat_registry.py`, picked up within a
minute, no restart), and the widget (bl-site through its panel from 1.39.0; WordPress by the
snippet on the done page and by e-mail). On a bl-site site the assistant reads `/api/knowledge` with a
key of its own that the order sweep saves there through the panel and in the registry entry, existing
entries included (`hermes_cli/bl_connect/knowledge.py`, bl-site-package 1.53.2); without it every
question goes to a person, and the CEO hears it. A profile with no OpenRouter key is asked for one;
the chat alone for a site with no profile gets a profile with no agents provisioned
automatically (`provision(..., allow_no_agents=True)`), no CEO hand-over. An e-mail tells the
customer when a bl-site chat goes live by itself, and the same news waits on the overview of the
customer's own panel (`chat.post_notice`, `POST /api/site/notices`, bl-site-package 1.46.0; key
`chat-assistant`, sent once per order, an older site's 404 left alone, any other failure only
logged: the e-mail is the channel that counts); a blocked chat set-up alerts the CEO, who
refunds that part on the MoR if it is not ready 48 h after the order. The done page and the WordPress
«ready» e-mail also link the assistant's rules questionnaire (`/conectar/reglas`,
`hermes_cli/bl_connect/rules.py`, a signed link valid a year): what the business sells, orders,
payment, hand-over, what is never promised. Details and the manual fallback:
`ops/chat-assistant-wordpress.md`. The Off-Site GEO Scout left that set on
2026-12-14: BigLobster puts `geo-scout` in `agents`, and the page sets it up like any other
("Off-Site GEO Scout — the customer's weekly e-mail"). A link without either field works
as before.

**`ai-receptionist` — the phone receptionist («Ali»), self-serve (phase E2, 2026-12-18).** Like
the chat, the page sets it up itself (`hermes_cli/bl_connect/voice.py`, rendered by
`voice_page.py`); the shop does not send the key yet, so links are minted by hand with
`scripts/bl_connect_link.py --agents ai-receptionist`. The customer pays the calls on their own
OpenRouter key (model `google/gemini-3.8-live`, voice Kore) and buys their own number in Twilio
(Zadarma once its IPs are open on the voice firewall): BigLobster never buys one. «Poner en marcha» records the order in
`bl_voice_setup.json` (0600) and the 10-minute order sweep moves it through the sites runner
(`ops/sites-runner.py` + `ops/dograh_voice.py`, `ops/README.md`):
`create_voice_flow` makes the customer's Dograh credential, provider connection, tool copies and
flow «Recepción <empresa> (<order>)», cloned from `DOGRAH_TEMPLATE_WORKFLOW_ID`; a chat customer's
registry entry then gets `voiceWebhookSecret` and `voiceLive: false`, and a receptionist-only
customer gets a Chatwoot account with only the «Teléfono» inbox (`create_phone_inbox`) and a
fresh entry. The OpenRouter key leaves the record once the flow exists. While the runner works the
done page reloads itself every 30 s (`<meta http-equiv="refresh">`, since the page's CSP allows no
script; never while it shows the number form) and each load settles a runner task that already
finished (`voice.catch_up`), so the customer waits on the 5-minute runner, about 10 minutes in all,
not on the 10-minute sweep. A Site Launch link with the receptionist says so from the first page
(«tu web y tu recepcionista telefónica»), and the OpenRouter step says calls are paid per minute. The done page then asks
for the number and how it reaches us (their usual number forwarded to a new Twilio number, or a
Twilio number of their own). `set_voice_number` gives the customer a Twilio SIP user of their own
(`/opt/voz/sip_clientes.py alta <profile>` on the host, `voz/README.md`) and routes that user, never
the public digits, to their flow: Asterisk trusts Twilio by IP, so digits would let any Twilio
account reach the receptionist. The SIP password comes back once through the ops task's secrets and
stays in the voice record only until the line is live; the page shows the TwiML with it, the
forwarding codes and «Ya he hecho la llamada de prueba». A customer who loses the TwiML after that:
`sip_clientes.py clave-nueva <profile>` on the host, and give them the new TwiML by hand, keeping
the `timeout` and `action` of the page's TwiML: they are the voicemail when Ali does not answer
(`voz/README.md`, «Buzón de voz del cliente»). `check_voice_test` looks for a phone call
of 10 s or more since the number was set; one found sets `voiceLive` (call notes go to the
customer instead of BigLobster), e-mails the customer and tells the CEO. A step that fails three
times blocks and alerts; fix it, then `scripts/bl_voice_retry.py <order_id>` as hermes. An
e-mail with a freshly re-signed connect link (14 days) tells the customer when the receptionist
reaches `needs_number`. On a bl-site site both moments (`needs_number`, with that same kind of link,
then live, with the number) are also a notice in the customer's panel, under one key
(`ai-receptionist`), so «live» replaces «falta tu número»; once each, same 404 rule as the chat. A
blocked set-up alerts the CEO, who refunds that part on the MoR if it
is not ready 48 h after the order. Shoroban's
flow 4 and BigLobster's flow 2 are never touched: only orders from the connect page get a record.

**The customer's WhatsApp number: messages to the chat, calls to the receptionist (2026-12-25).**
Off until `BL_WHATSAPP_CONNECT` is set, on `/control/ajustes` (off, messages or everything) or in Coolify, a list separated by commas: `on` offers messages and
calls to every customer; `messages` offers only the messages, to those with the chat; an order id offers
both to that order, to try it on one of ours first (`messages, canary-20261215`). Before turning it on: `connect_whatsapp` in the copy of
the runner on the server (`ops/README.md`) and the voice server's one-time set-up for the calls
(`voz/README.md`, «Llamadas de WhatsApp»). Each customer uses their own Meta app and account, never one
of BigLobster's (Brais, 2026-12-25; `WHATSAPP-BOT-PLAN.md`).
The two are separate products, so each has its own block on its own screen, once the services the
customer bought are ready: «Mensajes de WhatsApp» with the chat, «Llamadas de WhatsApp» with the
receptionist, each with only its own warnings. A customer with both has one number, and connecting it
on either screen connects both. The block has the Meta steps and three fields: Phone Number ID, Messaging
account ID (Meta's new name for the WhatsApp Business Account ID) and a permanent token. Meta now splits
the number («WhatsApp accounts») from that account («Messaging accounts»), and the token's system user
needs both assigned: with only the number, it answers HTTP 400, code 100 for the account (2026-12-25). The app,
the number and Meta's bill are the customer's. The token goes to the runner once and into their Chatwoot inbox; Hermes keeps no copy, so a failed attempt
needs it pasted again. Never ask for it by e-mail or chat (`hermes_cli/bl_connect/whatsapp.py`).

- **Messages**: a WhatsApp inbox in their Chatwoot account. The bot that answers the web chat answers it
  too; a receptionist-only customer answers by hand. Last step, on the page: the webhook's address and
  verify token in their Meta app, with the `messages` field on.
- **Calls**: Meta sends them over SIP to the voice Asterisk and from there to the same Dograh flow. Without
  an ordinary number, the receptionist's test call is made over WhatsApp, and the page still offers
  to add a phone number. Meta requires a messaging limit of 2,000 a day, which
  comes with verifying the company in Meta Business (minutes to 14 working days) or with messaging
  2,000 different people in 30 days (third-party guides, 2026-12-25). Until then the messages work,
  the page says so, and the customer connects again once verified.
- A number on Meta's Cloud API stops working in the WhatsApp app: advise a new one.
- An existing customer opens a fresh link to their order (their e-mail's one may have expired).
- Bought in two orders, the services share the number: it stays in the chat's Chatwoot account. The
  other way round (connected with the receptionist, the chat bought later) ends in `number_taken`:
  delete the WhatsApp inbox of the receptionist's account in Chatwoot, and have them connect it again.
- The CEO hears what the customer cannot fix; the reason is in `/var/log/bl-sites-runner.log`.

**`site_launch: true` — the free website, self-serve.** BigLobster's pack offer (Website
Maintenance, mandatory since 2026-12-19 because it hosts the site, plus two more yearly agents,
`biglobster/src/offer.js` `isFreeWebsitePack`) sends a
link with `site_launch: true` and bl-site agent keys in `agents` (`hermes_cli/bl_connect/site_launch.py`).
The page then has no site step. **First the customer chooses the panel password** (10 to 200
characters, typed twice; `routes._action_password`, 2026-12-21). The website is set up with it
(`RentalOrder.panel_password`), Hermes keeps it in the order record as before, and the result
carries `password_chosen: true`. Neither the welcome e-mail nor the done page shows it: a password
in clear next to a login link to a brand-new pool address sent every welcome e-mail to Gmail's
spam. A session started before this step has none, so the webhook generates one, and the e-mail
and done page carry it as before. Then **the Site Launch questionnaire**
(`scripts/bl_site_setup.py`'s schema, the same `validate_answers`; company name, sector as a
select of `SECTORS`, `notify_email` prefilled from the link's `email`; then «Datos legales de tu
empresa», where `legal_name`, `legal_id` and `legal_address` are required by the page (the aviso
legal needs them, LSSI art. 10; the schema itself still requires only the first three, so a stored
retry provisions) and `legal_email` and `biz_phone` are optional; every other field optional
under «Más datos para tu web»; a logo or old-site address must be a public https
host, since this server downloads the logo), then OpenRouter, and the choices step (three
steps in all). The questionnaire asks one question per screen (`site_launch.SCREENS`): a
welcome, the company name, the sector, the site's languages (the main one and the others,
sent to the first-run `/setup` as `defaultLanguage` / `languages`, the only place the default
can be set; the site-setup agent writes in the main one and the site translates the rest), its
look (the five `site_style` layouts, each with a preview from `hermes_cli/assets/bl_connect/estilos/`,
sent as `siteStyle`), each other required field and `legal_email` / `biz_phone` alone, then
the other optional fields together. The previews are the reference content (`seed-demo.mjs`)
rendered in each style, hero game off and default accent: re-take them when a layout changes. Each screen is checked as it is answered, «Atrás» keeps what was typed, and
the whole schema check runs on the last screen.
 «Poner en marcha» calls the rental webhook's own
`bl_rental_webhook.provision_order` (one code path, not a fork): a blank instance is claimed
from the pool, a panel password generated, `provision()` runs with `site-setup` plus the
ordered agents (no first article right away: the pages are written first), the instance is
checked blank first (public `/api/setup/status`): one already set up goes out of the pool
(`status: broken`, CEO notice) and the next is claimed. On a failure the instance goes back as
free only while still blank. One this order set up stays claimed for it, its panel password kept
in the order record, and the retry reuses both. One nobody can vouch for (unreadable, or set up
although it was unreadable when claimed) goes out of the pool, password kept for whoever resets
it. A configured instance back in the pool failed every later claim (canary 2026-12-16). A
`broken` entry stays until someone resets the app in Coolify (then sets it `free`) or deletes the
entry; restock replaces it meanwhile. The order shows up in the CEO's 09:00 digest; the low-stock
warning is still immediate. The last page shows the panel URL and password, and both are
e-mailed to `notify_email` (`tools/maintenance_mail.py`; if that fails the CEO hears it, never
the password). Reopening the link shows them again.
Both also link the user guide in the order's language (`guides.user_guide_url`:
`https://biglobster.top/guia-uso.pdf` or `/user-guide.pdf`, rebuilt by biglobster's user-guides
workflow from bl-site-package; the shop's welcome e-mail links them too). From the questionnaire on, every e-mail of the order
(chat, receptionist, a pending site, the reports) goes to `notify_email`, kept on the session's
order as `contact_email` (`flow._report_email`), not to the link's `email` (2026-12-20).
**An empty pool or a failed provision is never silent:** the CEO is pinged as by the webhook,
the customer sees the pending page, and the order record keeps what they gave (`pending`,
`connect_order`, `connect_inputs`: the questionnaire and their OpenRouter key; the file is
0600, like the panel passwords it already holds). The order sweep retries it every 30 min and
refunds after 48 h (see "A provision that fails on the connect page"). To retry at once after
fixing the cause (restock the pool, or whatever the notice names), in the pod, as the hermes
user: `scripts/bl_site_launch_retry.py <order_id>` (now via `pending.retry`). It provisions the
same way, e-mails the panel and prints the outcome without the password. A bad key of the customer's own
leaves them on the last step to fix it.
`scripts/bl_connect_link.py --site-launch` mints such a link by hand (`chat-assistant` may go under
`--agents`, as the shop sends it; it refuses `site-setup` together with `onboarding-content`,
since Site Launch implies `site-setup`). Every service secret this flow reads from a request or a sweep
(`BL_SITE_AUTOMATION_KEY`, the Cloudflare Turnstile token and account) comes from the process env:
under multiplex `get_env_value` refuses a read outside a profile's scope (`UnscopedSecretError`).

**The customer's own domain** (plan §3c, step 7; `hermes_cli/bl_connect/domain.py`). The done page
and the panel e-mail carry a second signed link, `/conectar/dominio?o=<token>`: the order id,
`lang` and a year of validity, signed with the same secret under its own prefix (`bl-domain.v1.`,
`order_link.mint_domain`), so it is never a connect link and a connect link is never one. It only
opens for a `provisioned` Site Launch order still at its pool address. The customer types a
domain; the page shows the records to create, ready to copy: `A @ → 62.83.91.62` and
`CNAME www → <domain>` for a domain of their own, one `CNAME <label> → s-xxxxxx.sites.biglobster.top`
for a subdomain, and «nube en gris» when the zone's NS are Cloudflare's. The request lands in
`bl_site_domains.json` (0600, the rental webhook's lock). An order holds its domain from the
moment its DNS is right (`dns_ok`, `adding`, `added`, `live`): the page refuses that domain to
any other order («ya está conectado a otra web»), and a domain only typed, DNS unproven, blocks
nobody. When two orders reach right DNS for one domain in the same round, the first merged keeps
it and the other waits with `dns_problem: taken`.

**Ownership TXT, only in the risky case (Brais, 2026-12-15).** Pointing at this server proves
nothing, since every site here does. So a third row, `TXT _biglobster.<domain>` = `bl-verify=<token>`
(random per order, kept in the 0600 state file), is required when the domain or `www.` already
resolves to `62.83.91.62` the moment it is typed, when that lookup fails (fail closed), or when
another order has typed the same domain (then both records need it). The page shows the row
with «Tu dominio ya apunta a nuestro servidor; este registro demuestra que es tuyo.», and the
day-3 and day-10 reminders repeat it. Once set it is never lifted. A customer whose domain still
points elsewhere sees two records, as before. From there the order sweep moves it every 10
minutes:

1. **DNS** through public DoH, 1.1.1.1 and 8.8.8.8 alike: every name resolves to this server
   only, no AAAA, no CAA that leaves Let's Encrypt out, and, when required, the exact TXT value
   on both resolvers (`txt_missing` until then). A SERVFAIL or REFUSED decides nothing.
2. **`add_domain`** for the sites runner (`ops/README.md`): the domain and `www.` (which
   redirects to it) are added to the instance's Coolify app, which restarts. Three failed
   attempts leave the runner alone (`blocked`) until the customer submits the page again.
3. **Proof**: `https://<domain>/api/setup/status` answers with the same company as the pool
   address, certificate checked, no redirect followed. Nothing is switched before that.
4. **Switch**: `site_url` through the panel (the profile's panel password and
   `X-Automation-Key`, sent to the pool address), then the profile's `BL_SITE_URL`, written to
   the profile's `.env` only (never this process's `os.environ`) and read back. Then the
   `siteUrl` of the profile's Chat Assistant entry in the lead bot's registry
   (`bl_chat_registry.set_site_url`, `done.chat`); nothing to do when the chat is not set up yet,
   since its entry is written later from the new `BL_SITE_URL`. A registry it cannot read is
   retried next round and never undoes the switch.
5. **Turnstile, then the e-mail**, one domain at a time: the hostname goes on a Turnstile
   widget, the shared one while it has room (10 hostnames), else the next widget we create,
   whose keys a `set_turnstile` task gives the site's Coolify env. A placement counts only once
   the widget, read back, lists it. The file records which widget each domain uses
   (`turnstile_widget`) and the widgets we created (`widgets`, saved the moment one is created).
   That needs `CLOUDFLARE_TURNSTILE_API_TOKEN` (Account → Turnstile → Edit) and
   `CLOUDFLARE_ACCOUNT_ID` in the Hermes service env. With them, the customer's e-mail «tu web
   ya está en tu dominio» (the pool address keeps working) waits until Turnstile is done, since
   the contact form and panel login would refuse visitors before. Without them the e-mail goes
   out at once and the CEO hears «Turnstile not updated for <domain>» once.

The customer is reminded on day 3 and day 10 while DNS is still wrong; a reminder is marked sent
before it goes out, so a failed round never sends it twice. A domain whose step raises fails on
its own record, never the other domains or the rest of the order sweep. The CEO hears only a
stuck domain, once per problem and again only after it clears: DNS right but no HTTPS as the
site 2 h later, two errors in a row (any step that goes through starts the count again), not
live 14 days after the request, Turnstile not updated, or live with no e-mail address to tell.

**Site Launch sold on its own** (`agent-website-launch` with no add-on, plan step 9) is the same
link with `agents: []`: a valid order, provisioned with `site-setup` alone. The page does not
talk of agents, its last step is one «Poner en marcha mi web» button (no publish mode or
pace: no article is written), and `website-launch` in the link's `manual` is ignored on a
`site_launch` link (this page sets the website up, so it never says «Site Launch lo activamos
nosotros»). The panel e-mail and the 24 h / 72 h reminders speak of the website only
(`site_launch.alone`).

`email`, when it is one plain address, becomes the profile's `MAINT_REPORT_EMAIL`: where
Website Maintenance sends the daily report and the monthly summary, and the Off-Site GEO
Scout its weekly brief. A malformed one is left
out rather than failing a paid order; set it by hand then (below).

b64url is unpadded. Until BigLobster's checkout mints it (success page and
confirmation e-mail), mint one by hand in the container:

    scripts/bl_connect_link.py --order-id ord_123 --slug bl-tienda \
        --client-name "Tienda Ejemplo" --agents gap-hunter --runs-per-week 2 --days 14 \
        [--lang en] [--manual product-sheet-writer]

Name a rehearsal `prueba-…` (or `test-…`, `canary-…`): Control and the 7-day alert count every
other unfinished order as a customer who paid.

`BL_CONNECT_BASE_URL` overrides the origin the page sends WordPress and OpenRouter
back to (default `https://hermes.biglobster.top`; never taken from the request).
The three paths are public on purpose (`dashboard_auth/public_paths.py`, held by
`fork_evals/checks/dashboard_gate.py`): the customer has no dashboard login. Without
the secret every link is refused. Tests: `tests/test_bl_connect.py`.

**Product Guide (`product-articles`) on WordPress** — only for a site whose
WooCommerce Store API (`wc/store/v1`) lists at least one product: provisioning
refuses it otherwise, in Spanish, before the profile exists (`_check_catalogue`,
with the keys; the manifest then says `catalogue: false`, `products: none`). Its
own prompt, `product-articles/wordpress-product-articles.prompt`, no terminal,
writing rules pinned to the bl-site lane by
`tests/tools/test_bl_site_product_articles_contract.py`. Each compared product is
Markdown — its photo linked to its permalink, then a plain «Ver precio y comprar»
link (`buy_buttons: "link"`); the theme styles both, and no price is ever written.

**Website Maintenance on WordPress is checks only** (`maintenance`,
`maintenance/wordpress-maintenance.prompt`, toolsets `bl_site_health` + `todo`: no
`bl_site_publish`, no terminal). We do not host the site, so there are no restores, no
test submissions or orders and no fixes; each notice tells the client what to do and
whom to ask. Its daily critical points (forms, orders, buttons) are checked from outside
and both customer e-mails leave from Hermes: see "The customer's e-mails" below. `bl_site_health action="check"` branches on `SITE_PLATFORM` before reading any
bl-site credential and runs `tools/site_adapters/wordpress_health.py`, read-only (GET and
HEAD, public pages without the password). It never requests a private address: redirects
are followed by hand, at most 3 hops, and each hop (and the TLS probe's host) needs https,
no userinfo and only public resolved addresses, or it reads as status 0 `blocked: private
address`. It checks:

- uptime and response time of the home page and the 5 latest posts; TLS days left;
- a sitemap that answers (`robots.txt` `Sitemap:`, then `/wp-sitemap.xml`,
  `/sitemap_index.xml`, `/sitemap.xml`); `noindex` on the home page (meta or header);
- broken internal links in those posts' bodies (flagged when the post is an agent's);
  JSON-LD on them;
- the REST sign-in, with the cause named: `authorization_header_stripped` (the host drops
  the header; the common one), `application_password_rejected`,
  `application_passwords_disabled`, `rest_api_unreachable`. A failed sign-in still reads
  the public posts, so uptime and links keep working;
- `software`: core version from the public generator tag, and plugins/themes only when
  the user's role shows them (`activate_plugins`, `switch_themes`). WordPress's REST API
  does not expose pending updates, so this is an inventory and the prompt never claims an
  update is due;
- `publish_drift`: an agent post (`<!-- bl-agent -->`) seen live on an earlier run that is
  now unpublished, trashed or deleted is reported once; one still published that stops
  answering, every run. The ledger is `wordpress_live_agent_posts` in the same history
  file, which also gives the 30-day uptime and the monthly `report_due`.

`not_checked` in the result lists what bl-site measures and WordPress cannot (test
submissions, placed orders and payments, security headers, release drift, image `alt`);
the prompt never reports those as checked. Its shared passages are held to the bl-site lane by
`tests/tools/test_maintenance_wordpress_contract.py`.

**Content Updater on WordPress** (`content-updater/wordpress-content-updater.prompt`,
`bl_site_publish web file todo`, no terminal; its sourcing bar, edit limits and ledger are
held word for word to the bl-site lane by `tests/tools/test_content_updater_wordpress_contract.py`).
The undo is WordPress's own: every update saves a revision, restored from Entradas → the
post → Revisiones. With `author="content-updater"`, `update_blog_post`
(`wordpress_publish.py` `check_undoable_edit`) writes only when all hold, and otherwise
changes nothing and the agent puts the proposed change (current text, new text, why,
source) in its report:

- the post is an agent's (`<!-- bl-agent -->`) and published. An owner's post is never
  written, not even its title (title-only edits stay open to other authors);
- a revision holds the current text. WordPress saves none when a post is created
  (`wp_save_post_revision_on_insert` skips new posts), so a never-edited agent post has
  none: the tool first sends an update with no fields, which makes WordPress save one
  and changes nothing, and refuses if the site has revisions off. bl-site's check is
  that `content_hash` exists; on WordPress the hash is computed by the adapter, so it is
  always there and proves nothing. `get_post` → `revisions` is informational;
- the profile is not in draft mode: a customer who reviews agent writing gets
  proposals, since WordPress has no queue for a pending edit of a live post;
- `content` is Markdown, and the edit changes ≤ 30% of the body's words. `get_post`
  gives it `content_markdown`, the exact Markdown of the stored HTML
  (`wordpress_markdown.py`, verified by rendering it back), or `null` when the body
  was touched in the block editor or holds anything the renderer never makes. A `null`
  body is not rewritten either.

The result carries `revision_url` (`wp-admin/revision.php`, the before/after screen with
the restore button), which the report links. Revisions are recorded under the WordPress
user the site connected with, not the agent, so the report is the attribution.
`base_hash` is checked against a fresh read: it narrows the lost-update race, it does not
close it. A body rewrite by any agent now keeps the post's closing CTA button.

**Infographic Engineer** (`infographic`): its own prompt
(`infographic/wordpress-infographic-engineer.prompt`, no terminal, no file tools),
drawing rules held word for word to the shared prompt by
`tests/tools/test_wordpress_infographic_contract.py`. Every step is a
`site_infographic` action (`tools/site_adapters/wordpress_infographic.py`), a tool
of its own so `bl_site_publish`'s schema is unchanged for bl-site rentals:
`candidates`, `plate` (palettize + plate check, the committed scripts), `check`,
`insert`, `skip`.

- The agent's `<svg>` or `<table>` goes through `svg_sanitize.py`: an allowlist
  **rebuild** (the validator's element set, no `style`, `href`, `on*`, `url()` or
  `var()`); anything removed refuses the figure. The tool builds the figure around
  it and splices it before one h2/h3 above the FAQ, refusing any write that changes
  another character of the body; it re-reads the post first, and if WordPress
  alters the figure on save it writes the old body back.
- Delivery by the user's `unfiltered_html`: with it the inline SVG; without it the
  SVG is rasterised in Hermes (resvg-py, with the Inter font the validator measures
  — `fonts-inter` in the Dockerfile) over the artwork, uploaded as one WebP with alt
  text and the data as a list. A table ships to any author.
- Only agent-written posts (`ALLOW_OWNER_POSTS = False`; the owner's are counted,
  never touched). Done = the ledger `infographic/wordpress-ledger.json` in the profile
  home, which also records skipped posts and the last schematic/archetype. No repair
  of an earlier figure on WordPress.
- Palette from the theme's own CSS variables on the home page (`--wp--preset--color--accent`,
  `--primary`, Astra, Kadence, Elementor…); none found means neutral slate, never
  another site's colour.

## Website Maintenance — the bounded product

`maintenance` is the agent behind BigLobster's *"mantenimiento web"*
subscription SKU. It sits at a much higher price point than the single-purpose
content agents, so the substance has to be real; and, like Site Launch, it has
to be deliverable **without a human deciding per client what "maintenance"
means this month**. Both constraints point the same way: the *checking* is
deterministic code, and the *fixing* is a closed list.

**The check is code, not a prompt.** `tools/bl_site_health_tool.py` —
`bl_site_health(action="check")` — fetches the fixed five pages, the catalog,
the three legal pages, `robots.txt`, `sitemap.xml` and every published post,
then returns one JSON report:

| Measured | Why it is boundable |
|---|---|
| HTTP status + response time + byte weight per route | The route list is fixed by the product, at the default language's paths (`/kontakt` on a German site); a client cannot add a sixth page |
| Broken links, internal and outbound | Internal targets are a closed set (`valid_internal_routes` + real post slugs); everything else is checked by fetching it |
| **Publish drift** — posts the API calls `published` that 404 on the built site | Two lists compared; a mismatch means `src/build/rebuild.js` didn't run |
| TLS certificate days remaining | Socket read, fixed 21-day warning threshold |
| Security headers vs. the set `src/server.js` sets | Fixed expected list; a missing HSTS means the instance isn't running `NODE_ENV=production` |
| Sitemap `<loc>` count vs. the `site_url` config key | Eleventy emits an empty sitemap when `site_url` is blank — silently uncrawlable |
| Images with no `alt`, or hotlinked from another host | Attribute presence, not taste |
| Empty page-text / legal / business config fields | Fixed field lists, reported never filled |
| **Contact endpoints** — WhatsApp/phone digit count, e-mail syntax, `biz_facebook`/`biz_instagram` still resolving | Format arithmetic (E.164 bounds, one regex) plus an HTTP fetch. Only status 0/404/410 counts as dead — Meta and LinkedIn answer 403/429/999 to a datacenter IP, and calling that dead would be a monthly false positive |
| **Duplicate / thin content** — near-identical `<title>` or meta description across the fixed pages + posts | `difflib` character ratio against a fixed 0.90 threshold, and a fixed 50-char floor for descriptions. String similarity, never meaning |
| **JSON-LD validity** — parse every block, required schema.org fields present and correctly typed | The required-field table comes from what `src/content/structured-data.js` itself emits; "does this parse / is `datePublished` there / is `acceptedAnswer.text` non-empty" has one answer |
| **Old-site paths that now dead-end** (only with `OLD_SITE_URL`) | The old site's own sitemap, or one level of homepage links, capped at 40 — then a fetch each. No crawling heuristics, no depth |
| **Daily live tests** — uptime, WhatsApp/phone links, a test contact submission and a test order, optional extra URLs | Authenticated test mode on the client's own endpoints (panel JWT + `test: true`); the site sends the owner its real notification with a `TEST:` subject, sends nothing to the customer and keeps no row. Pass/fail per check, never judgment |
| **Release drift** — the instance's deployed version vs the latest released on `main` | `GET /api/site/status` version against `package.json` on GitHub; **any** mismatch counts (ahead of main = deployed outside the release flow), and either side degrades to `null` instead of failing the run |
| 30-day uptime rollup and `report_due` | From `$HERMES_HOME/bl_site_health_history.json`, per profile |

The checks in bold were added after the first version shipped. All of them are
**report-only**: none extends the fix list. That is deliberate in each
case — the social/contact fields are `biz_*`/`whatsapp_number` (already
forbidden to the agent), rewriting a duplicate title is content work, hand-
authoring correct JSON-LD for a broken page is judgment rather than a mechanical
edit, a redirect is web-server configuration the panel API cannot write, and an
outdated instance is a redeploy BigLobster performs — the drift notice routes to
BigLobster through the cron's delivery channel, and the client is never told
"your site is old".

**The fix list is closed — five items, max five applications per run:** rewrite
a broken internal link to a valid route (or unlink it), unlink a dead outbound
link, write missing image `alt` text, re-host a hotlinked image through
`upload_image` (the site re-encodes to WebP), and set `site_url` when the
sitemap is empty. Everything else is a *notice*, not a fix. The prompt states
that explicitly, so "my site should also do X" surfaces as a line in the report
instead of quietly becoming bespoke work — the same boundary Site Launch draws.

**What it deliberately does not promise**, because it cannot deliver it:

- **Not 24/7 uptime monitoring.** One cron run per day is one sample per day.
  The report says "availability across the checks performed", never "99.9%
  uptime". Real minute-level monitoring would be an external pinger, not an
  LLM job. Sales copy must match this.
- **Not dependency or security patching.** Every client shares one
  bl-site-package codebase; updating is a redeploy BigLobster performs, not a
  per-instance operation. The agent cannot patch and must not claim to — it
  *detects* an outdated instance (the release-drift check) and notifies
  BigLobster, never the client.
- **No image compression work of its own** beyond re-hosting: uploads are
  already re-encoded to WebP server-side by `optimizeToWebp`.

**The monthly report is not a second cron job.** `bl_site_health` returns
`report_due: true` once per calendar month; the same daily run produces the
report and then calls `action="record_report"` to stamp it. Two jobs would race
for that state and could double-send.

### Daily live tests and the 06:00 TEST e-mails

The client asked for daily proof that the contact form works, not a monthly
one, and the old monthly probe failed on every Turnstile-protected site: it
posted anonymously to the public endpoint, so a site that verifies the token
never accepted it. The replacement is a **test mode on the client's own
endpoints**, called authenticated (panel JWT + `test: true`). The site does the
real work — validates, stores and e-mails the owner its normal notification
with a `TEST:` subject — so **the site's own e-mails are the proof**: nothing
goes to the customer and no row is kept. On any failure the tool e-mails the
owner `TEST FALLIDO: <checks> — <empresa>` through the instance's
`/api/site/notify`, with `operator_copy` → BCC `OPERATOR_EMAIL`, right after the
tests. The all-clear that used to go out here (`TEST: la web y los enlaces de
contacto funcionan`) is now the daily report, sent at the end of the run with
the warnings (see "The customer's e-mails" below).

The tests run **once per local day**, stamped before the e-mails are sent, so a
crash can cost one day's result but never send the client a second e-mail. The
job runs at **05:30–05:44 in `MAINT_TZ`** (default `Europe/Madrid`) via its own
`timezone`, so the mail is in the inbox before 06:00 local; provisioning picks
the minute deterministically from the slug and writes `MAINT_TZ` into the
profile's `.env`.

| Env var | Meaning |
|---|---|
| `MAINT_TZ` | IANA zone of the client; the job's schedule is pinned to the same zone |
| `MAINT_CHECKS` | Which checks run: `uptime`, `links`, `form`, `order` |
| `MAINT_EXTRA_URLS` | Extra URLs to fetch for sites not on bl-site-package |

Recipients are the instance's own `notify_email` plus `OPERATOR_EMAIL` (the
BigLobster BCC on failure).

| Check | What it proves | What it does not prove |
|---|---|---|
| Uptime | The fixed pages answered 200 at that moment | Continuous monitoring — it is one check per day |
| Links | The configured WhatsApp number and phone appear as well-formed `wa.me` / `tel:` links on the pages | That WhatsApp or the phone is answered |
| Form | The form validated, stored and e-mailed a test lead, the mail server accepted it, and the e-mail arriving in the inbox is the delivery proof | Zoho or any CRM webhook — only the `TEST:` mark travels; Turnstile itself is skipped for the authenticated test |
| Order | Validation, server-side prices, the shipping zone and the owner e-mail all ran | Card payment, bank-transfer receipt, stock |
| Extra URLs | The URL answered 200 | Anything behind it (an Astro/Netlify form, for example) |

The known gap: if the client's SMTP is the broken piece, neither the `TEST:`
nor the `TEST FALLIDO:` e-mail can leave the instance. The client's signal is
the missing 06:00 e-mail; BigLobster's is the job's run output in the Hermes
panel, where `notify_failed` is `true`. Rental jobs deliver `local` only, which
is why the BigLobster copy rides the site's own notify instead of the cron
delivery. Sites not on bl-site-package still get uptime and link checks for
free through `MAINT_EXTRA_URLS`; a form test on such a site needs a test mode
in its own form handler (for an Astro/Netlify site, a Netlify function that
accepts an HMAC-signed test header and forwards the lead with a `TEST` mark),
billed as hourly work.

### The customer's e-mails — every platform, every day

Owner's decision, 2026-12-13: Website Maintenance reports the **critical points daily and a
monthly summary, all by e-mail**, on every platform. `bl_site_health action="check"` sends
both itself (`tools/maintenance_report.py`); the agent never writes or sends them, and the
wording is fixed in code, so what the owner approved is what goes out.

| E-mail | When | What the customer reads |
|---|---|---|
| Daily report, `Revisión diaria de tu web — <sitio> — <dd/mm/aaaa>: <estado>` | Every local day (`MAINT_TZ`), once, at the maintenance run | **Puntos críticos** first (the site answering; forms; the order path; buttons and contact links; a certificate under 7 days), then **Avisos** (broken links, slow pages, sitemap, certificate under 21 days, withdrawn agent posts…), then **Lo que hemos comprobado y funciona** |
| Monthly summary, `Resumen mensual del mantenimiento de tu web — <sitio> — <mes año>` | The first run of a local month, about the month before (none for a month with no runs) | Checks made and availability over them, incidents, each critical point day by day (how many days it failed and the last one), and what is pending today |

Each is stamped in the profile's `bl_site_health_history.json` (`customer_emails`) before it
is sent, so a retried run never mails twice; a run that dies mid-send loses that e-mail. A
send that could not even start (`no_recipient`, `invalid_recipient`, `smtp_not_configured`)
is not stamped, so fixing the setting lets the next run that day send it. The result is
`customer_emails` in the check (`{"daily": …, "monthly": …}`, `null` when not due), and the
prompt makes `sent: false` the first line of the job's report.

**How they leave: the same way on every platform.** From BigLobster's own account (Brevo,
through `tools/maintenance_mail.py`): one plain-text message to the profile's
`MAINT_REPORT_EMAIL` only, from the BigLobster sender, `OPERATOR_EMAIL` as a blind copy when
set, `Auto-Submitted: auto-generated`. It never raises; the result says whether it went
(`error`: `no_recipient`, `invalid_recipient`, `smtp_not_configured`, `smtp_error`), with
the address masked and never the password. The customer sets nothing up.

- **bl-site-package:** a client whose site mail breaks still gets the report that says so.
  A profile without `MAINT_REPORT_EMAIL`, or a Hermes without the SMTP account, falls back
  to the site's own `POST /api/site/notify` (to its `notify_email`; `operator_copy` on a day
  with critical points and on every monthly summary). A send that was attempted and failed
  is reported, never retried through notify, so the customer never gets it twice. The
  daily report replaces the old `TEST: la web y los enlaces de contacto funcionan` notify;
  the site's own `TEST:` receipts for the form and the order, and the immediate `TEST
  FALLIDO` alert, stay on the site's mail server: they exist to prove it works.
- **WordPress:** no notify route, so without `MAINT_REPORT_EMAIL` or the SMTP account the
  customer gets nothing (`no_recipient` / `smtp_not_configured` in the job's report).

**Hermes env (Coolify app, service env).** Read from the process environment only, never a
profile `.env`, so a tenant cannot point our mail elsewhere; not in `INJECT`.

| Env var | Meaning |
|---|---|
| `MAINT_SMTP_HOST` | SMTP server: `smtp-relay.brevo.com`. Unset → WordPress customers get no e-mail (`smtp_not_configured`), bl-site falls back to notify |
| `MAINT_SMTP_PORT` | Default `587` |
| `MAINT_SMTP_SECURITY` | `starttls` (default) or `ssl` (default when the port is 465). No plain-text option |
| `MAINT_SMTP_USER` / `MAINT_SMTP_PASSWORD` | Brevo's SMTP login (`…@smtp-brevo.com`) and an SMTP key (not the API key). The password is in `_ALWAYS_STRIP_KEYS`, so no child process (a tenant's terminal included) inherits it |
| `MAINT_SMTP_FROM` | The sender, e.g. `BigLobster <mantenimiento@biglobster.top>`. `biglobster.top` must be authenticated in Brevo (DKIM/DMARC records), or the reports land in spam |
| `OPERATOR_EMAIL` | Optional BCC of every WordPress e-mail (same name as on the bl-site instances) |

**The customer's address (`MAINT_REPORT_EMAIL`, per profile).** Also the Off-Site GEO Scout's
recipient (one report address per customer). Written at provisioning from
`--report-email`, else the connect link's `email` (WordPress) or the questionnaire's
`notify_email` (bl-site); the provision result says `maintenance_report_email: NOT SET` when
a maintenance rental has none. On an
existing profile, in the container as `hermes`:

```bash
W='/usr/bin/env PATH=/command:/usr/local/bin:/usr/bin:/bin /command/with-contenv s6-setuidgid hermes env HOME=/opt/data'
$W hermes -p <slug> config set MAINT_REPORT_EMAIL cliente@dominio.es
```

It takes effect on the next run, no restart. Set it on existing bl-site maintenance profiles
too (the address the site's `notify_email` uses), or they keep the notify fallback.

**WordPress's daily critical points** (`tools/site_adapters/wordpress_critical.py`, in the
check as `daily_critical`). Key pages: the home page, the contact page (a home-page link
whose last path segment is `contacto`, `contact`, …) and the shop (WooCommerce's shop page
when the connected user may read its settings, else a `tienda`/`shop` link).

| Point | How | Writes to the site |
|---|---|---|
| Forms | Contact forms found on the home and contact pages (Contact Form 7, WPForms, Gravity Forms, Elementor, Fluent Forms, Ninja Forms, Jetpack, plain post forms with an e-mail field and a textarea). Each one's endpoint must answer: CF7's REST route listed in the index, and its form id (`feedback/schema`); `admin-ajax.php` (400 `0` = alive) for the AJAX builders; the page itself otherwise. A form seen before and now gone is reported once | Nothing: **no test submission**. On WordPress it would mail every recipient, autoresponder and CRM hook the owner set up, plugins store it as an entry, and nothing marks it as a test that reaches the owner only (bl-site's `test: true` has no equivalent) |
| Orders (WooCommerce only) | Store API: one purchasable product into a throwaway cart session of our own (`Cart-Token`), at least one payment method offered, the cart and checkout pages answering, the item removed again | That cart session only, expired by WooCommerce itself. **Never an order**: the checkout route is never called, and no name, e-mail or address is sent |
| Buttons and links | On the key pages: internal links and buttons must not answer 404/410/5xx/no answer (another site's 403/429 is a bot wall, not a dead button); `tel:`, `mailto:` and WhatsApp links must be well formed. At most 60 probes | Nothing |

### Moving a live client

To change the client's timezone or slot, edit the job and its profile env:

```bash
hermes -p <slug> cron edit <job_id> --schedule "35 5 * * *" --timezone Europe/Madrid
```

and add `MAINT_TZ=Europe/Madrid` to `profiles/<slug>/.env`. The client's
instance must first run the bl-site-package release with test mode and have
`OPERATOR_EMAIL` set in its Coolify env; without them the tests report
`not_available` and never submit.

### Prerequisites in bl-site-package — (1) and (2) shipped and consumed; (4) not built

Four things the SKU would be better with. (1) and (2) have shipped and the daily
tests consume both; (3) is half-closed by the same endpoint. The rest stay
blocked on a bl-site-package change: ship them there first, then the agent can
use them.

1. **`POST /api/site/notify`** (authenticated), body
   `{"subject": "...", "body_markdown": "..."}` → sends through the instance's
   already-configured SMTP to its `notify_email`, returns
   `{"success": true}` or `{"error": "smtp_not_configured"}`. **Shipped and
   consumed** by the daily tests, which use it to send the owner the `TEST:`
   summary and, on failure, `TEST FALLIDO:` with a BCC to `OPERATOR_EMAIL`.
   Must be rate-limited (a handful per day) so a leaked panel password can't
   turn a client's site into a mailer.
2. **`GET /api/site/status`** (authenticated) — **shipped (bl-site-package
   PR #32) and consumed.** Returns `{version, built_at, last_build_ok,
   smtp_configured, notify_email_configured, posts, last_contact_email}` —
   **presence booleans only, never the credentials**. Of the three checks it
   was scoped to unlock, two are live in `bl_site_health`: release drift
   (the `release` section — deployed version vs `main`'s `package.json`, an
   instance so old it 404s the endpoint reported as `deployed: null`) and the
   `test_mode` flag the daily tests require before they submit anything (the
   mail-configuration booleans are no longer echoed: the test mode answers
   `smtp_not_configured` itself). `last_build_ok` /
   `built_at` are not consumed yet — a failed background rebuild is still
   inferred from publish drift.

3. **Contact-form delivery confirmation — half-closed by (2).** The daily form
   test (above) proves the form persists a lead; it cannot prove the
   notification e-mail arrived, because `src/api/contact.js` swallows every
   SMTP error into `console.error` and still answers `{success: true}`. Two
   fields close it, cheapest first:
   - the `smtp_configured` / `notify_email_configured` booleans of
     `GET /api/site/status` — **shipped**; superseded by the test mode, which
     answers `owner_email.error: "smtp_not_configured"` for the same case and
     fails the daily form/order test with it.
   - the `last_contact_email` field on that same endpoint —
     `{"at": "...", "ok": false, "error": "EAUTH"}`, written by the existing
     `catch` block. **Presence and an error *class* only, never the SMTP
     credentials or the recipient.** Shipped in the endpoint but **not
     consumed yet**: reading it after the daily test would need care with send
     timing (the mail is sent asynchronously, so an immediate read can race
     it). This is the version that actually answers the question.

   The daily test mode reports `owner_email.sent` for the test lead, so "the
   mail server accepted it" is now observed every day; inbox delivery is shown
   by the e-mail itself arriving. `last_contact_email` is still not consumed,
   and the monthly report asks the client to check spam or the «TEST:» subject
   filter if they did not see it.

4. **Backup verification — no mechanism exists to verify.** This was scoped as
   a check and turned out not to be buildable: bl-site-package has **no backup
   subsystem at all**. There is no scheduled dump, no snapshot API, no
   `GET /api/site/backup`, and nothing in the schema records a backup ever
   having run. The only backup that exists anywhere in the product is a manual
   human step in `RELEASE.md` §2 — *"copy `data/` outside the document root
   before pulling"* — performed once, by hand, during a Plesk deploy. On the
   server the DB is a SQLite file on a volume at `/app/data`; the nightly copy
   to Cloudflare R2 made by `ops/backup-volumes.sh` covers only the reference site's
   data, and a client instance cannot query it.

   So there is nothing to verify and nothing to restore-test, and an agent
   "confirming backups" today would be reporting on a mechanism that does not
   exist. What has to ship first, in bl-site-package, is the backup itself:
   a scheduled dump of `data/app.db` (SQLite `VACUUM INTO`, which is
   consistent under WAL) plus `data/uploads/` to storage outside the instance,
   writing a `backups` row — `{at, size_bytes, sha256, destination, ok}` — and
   exposing the last N through the authenticated `GET /api/site/status` in (2).
   Only then does the check become the mechanical thing it was scoped as:
   *did a backup run inside the expected window, is it non-empty, and does its
   checksum match*. Restore-testing is a further step again and probably never
   belongs to a per-client agent — restoring into the live instance to prove a
   backup works is exactly the operation you do not want automated.

None of the four is required to run the SKU as specified above. (1) and (2)
have shipped and made the SKU materially better; (4) still would. (1) is what
lets the client receive the TEST e-mails directly rather than the CEO relaying
them, and (3) is now observed daily: the site reports whether the mail server
accepted the test lead's notification, while inbox delivery is still shown by
the e-mail itself.

## Site Launch — the bounded product

`site-setup` is the agent behind BigLobster's *"crea o moderniza tu web"*
one-shot checkout SKU. It exists because a fixed-price checkout item may not be
custom-scoped project work — a merchant-of-record can only be seller-of-record
for a **product delivered without a human negotiating scope**. The old
"Proyecto puntual" SKU was pulled for exactly that reason. So the boundary has
to be real, not a relabel of manual work. Where it is drawn:

**What the buyer chooses:** the values in a fixed questionnaire. Nothing else.
The schema is `scripts/bl_site_setup.py` — `company_name`, `sector` (one of
seven enum options, never free text), `notify_email`, optional `logo_url`,
`whatsapp_number`, the `legal_*` and `biz_*` identity fields, and an optional
`old_site_url` to draw source material from. An unknown key is a hard failure,
not a silent drop: an extra field means BigLobster's form and this schema
drifted, and the buyer paid for data that would otherwise be discarded.

**What the buyer does not choose:** everything else. bl-site-package has a
**fixed five-page structure** (inicio, quiénes somos, servicios, contacto,
blog), a fixed theme, fixed typography, and — checked in the source — no brand
colour tokens at all. There is no page menu to pick from, because there is no
mechanism for a sixth page. Two buyers get byte-identical structure; only the
values differ. That is what makes it a template product rather than a brief.

**Where the human would have been, and what replaced them:**

| Step | Who does it | How it stays judgment-free |
|---|---|---|
| Deploy a blank instance | nobody, per order | claimed from a pre-deployed pool — see below |
| Complete `/setup` | `scripts/bl_site_setup.py` | form field → config key, deterministic code |
| Identity / legal / business data | `scripts/bl_site_setup.py` | copied **verbatim**; no model in the path |
| Logo | `scripts/bl_site_setup.py` | fetched from the buyer's URL, signature-checked |
| Page copy + one launch post | the `site-setup` cron job | may write **only** the fixed `page_*` field list |

The split matters: the site *build* is 100% deterministic code, and the model
is confined to prose inside a field list it cannot extend. The prompt states
that explicitly — if source material implies a new page, a custom section or a
design change, the agent must refuse and log it as "fuera del alcance del
producto" in its report, so an out-of-scope request surfaces as a line in the
CEO's report instead of quietly becoming bespoke work.

`site-setup` and `onboarding-content` are **mutually exclusive** — both do the
initial page fill and ordering both would have two one-shot jobs racing to
write the same fields. `site-setup` needs no `--old-site-url`: a buyer with no
previous site is the normal case, and the prompt covers it by writing from the
buyer's real data plus sector context, never invented facts.

### The blank-instance pool

A paid checkout cannot wait for someone to deploy an instance by hand, so blank
bl-site-package instances are deployed **ahead of demand** and claimed per
order.

> **Default host for self-serve sites** (Brais, 2026-12-15, replacing the 2026-11-05 "no default
> host"): the Netcup Coolify, project `sites`, at `s-<6 chars>.sites.biglobster.top`; 3 free, at most
> 10 instances on that server.

**Deploy every blank instance with `RENTAL_AUTOMATION_KEY`** set to the value of Hermes's
`BL_SITE_AUTOMATION_KEY` (copy it server-side, never print it). Since bl-site-package 1.38.0 an
unconfigured instance with that variable refuses `/api/setup/complete` without the key, so
whoever finds the blank URL first (Certificate Transparency logs publish it with its
certificate) cannot claim it. `scripts/bl_site_setup.py` sends the key on setup only to a URL
listed in this file, never to one an order or a customer supplied; an instance missing from the
file, or a pool instance deployed without the variable, is refused by its own setup.

The inventory lives in `~/.hermes/bl_site_instances.json`:

```json
{"instances": [
  {"site_url": "https://bl-blank-01.example.com", "status": "free"},
  {"site_url": "https://bl-blank-02.example.com", "status": "free"}
]}
```

`status` is `free`, `claimed` (an order's), `updating` (a free instance waiting on its release
redeploy, below), `broken` (a real fault, out of the pool, with `broken_reason`, for a person to look
at) or `retired` (it worked, and its order was deleted). `bl_site_ops.cleanup_sweep` (same
"Pedidos — barrido" job) has the runner delete a purged rehearsal's app, and drops any `broken` or
`retired` entry once Coolify's snapshot no longer lists its app, so deleting the app by hand is
enough. Neither is probed as a live site. Until 2026-12-27 rehearsals were marked `broken` and
their entries stayed for good, counting towards the cap of 10 and reported down every day.

The webhook, and the connect page's Site Launch through the same function
(`provision_order`), claims the first `free` entry, marks it `claimed` with the order
id, and releases it again if provisioning fails (so a transient failure cannot
drain the pool one retry at a time). An empty pool bounces the order with
`503 no_instance_available` and pings the CEO — the buyer has paid, so this
must never be silent.

**Restock is automatic once the sites runner is installed** (`ops/README.md` "Sites runner"):
below 3 free and under 10 in all, Hermes hands the root-only host runner one `create_instance`
task (`hermes_cli/bl_site_ops.py`), and registers the new instance as `free` only from the
runner's signed report on that task, at an `s-<6>.sites.biglobster.top` address. Hermes never
holds the Coolify token. The CEO then hears problems only, once each, from the
"Pedidos — barrido" job (every 10 minutes): runner silent 30 min, restock failed twice, pool empty over an hour,
cap reached (upgrade the server or rent one for customers, D5).

**Free instances follow each bl-site-package release on their own** (since 2026-12-16): their
auto-deploy is off, so an instance kept the version it was built on, and a customer who claimed one
on 1.38.1 could not get the chat widget (1.39.0). Once the reference (`https://cliente.biglobster.top`,
Coolify app `s-he6wun`) runs `main`'s version and answers set up, the same sweep queues one
`redeploy_app` per outdated `free` instance, once per version and one at a time (`bl_site_ops.redeploy_sweep`, the
runner's `redeploy_app`, `ops/README.md` "Sites runner"). While it rebuilds an instance is
`updating`: never claimed, counted as free for restock. A failed redeploy takes it out of the pool
(`broken`) and restock replaces it. `claimed` instances, which are customer sites, are never
redeployed automatically: they follow bl-site-package's release process.

**Every pool instance boots with Turnstile on** (panel login and contact form): one shared widget,
hostnames `sites.biglobster.top` (covers every `s-<6>` instance) and `cliente.biglobster.top` (the
reference), because Cloudflare's free plan allows 20 widgets per account and 10 hostnames per
widget. The runner sets its keys as env vars, which win over the panel, so a customer cannot switch
it off. Agents are not locked out: bl-site skips Turnstile for a request with the automation key, and
maintenance test submissions skip it too. A customer's own domain must be added to the widget's
hostnames when it is connected, or the widget refuses on that domain. Until `BL_OPS_RUNNER_SECRET` is
set on the Hermes app, the old low-stock warning at ≤2 free stays on and restock is by hand. Custom
domain setup (the buyer pointing their own DNS at the instance) also stays
manual and remains **outside** the SKU: the product delivers a working site on
its own URL.

## Social Shorts — the bounded product

`shorts` is the agent behind BigLobster's short-form video subscription. The
thing that makes it sellable is that **the marginal cost of a video is zero**,
so the margin does not erode with volume:

| Piece | Where it comes from | Cost |
|---|---|---|
| Script | the client's own blog post, via `bl_site_publish` | tokens only |
| Voiceover | `text_to_speech`, default provider Edge TTS | free, no key |
| B-roll | Mixkit free stock footage, no key (Pexels only if the profile holds its own `PEXELS_API_KEY`) | free |
| Assembly, captions, loudness | `shorts_render` → ffmpeg, in-container | free |
| *Optional* 4s AI opening hook | existing `video_generate`, fal provider | client's own `FAL_KEY` (only rentals provisioned before 2026-12-16; no new one is taken) |

Two licence facts are load-bearing here and should not be quietly changed.
**Edge TTS or Kokoro (Apache-2.0) only** — XTTS-v2 ships under Coqui's CPML and
F5-TTS's published weights are CC-BY-NC-4.0, so both are non-commercial and
cannot legally voice a customer deliverable. And **stock clips (Pexels, Mixkit) are used only as
raw material** — its licence permits commercial use and modification but not
redistributing footage unaltered, which is why the renderer never hands a clip
through untouched.

**No Pexels key is needed (2026-12-20).** `shorts` uses Mixkit's free footage with no key
(`plugins/shorts/studio/sources.py` `mixkit_video_candidates`); the customer gives one key
only, OpenRouter. `AGENTS_REQUIRING_PEXELS` is gone and `--pexels-key` is optional: when
given, `PEXELS_API_KEY` is the client's own (BYOK, validated live first), searched before
Mixkit (`_handle_stock_search` in `plugins/shorts/__init__.py`).

Free does not mean shareable. Pexels issues **one key per account, capped at 200
requests/hour and 20,000/month**, against roughly three `stock_search` calls per
video. One BigLobster key across the fleet would cap every client at once and let
one heavy tenant throttle the rest into background-only videos. Per client that
ceiling is unreachable; shared it is a matter of time.

The key is therefore in the rented-tenant exclude list in
`docker/cont-init.d/03-biglobster-config`, alongside `OPENROUTER_API_KEY` — a
boot sync must never overwrite a tenant's key with BigLobster's. That guard
exists because injecting our OpenRouter key into rented profiles did exactly that
on bl-shoroban (2026-07-31), silently billing tenant runs to us. It stays in the
`inject` list so BigLobster's *own* profiles, running shorts against
biglobster.top on BigLobster's own key, keep the rotation repair.


What keeps the SKU bounded:

| Bound | Enforced by |
|---|---|
| One blog post per run, 3–5 videos | the prompt; the `<!-- shorts:auto -->` sentinel makes it idempotent |
| 60 seconds and 12 scenes per video | `plugins/shorts/render.py`, as a hard error rather than a silent trim |
| 1080x1920, 30fps, −14 LUFS | fixed in the renderer; not a per-client decision |
| Never posts to a social network | no credentials exist, and the prompt forbids seeking them |
| Claims come from the post only | the prompt; no invented facts, no medical/legal/financial promises |

The agent goes `[SILENT]` once every post carries the sentinel, so it is safe to
leave scheduled daily on a small blog. Its report is Spanish like the rest of
the fleet, but the **videos and their captions are English** — that was a
deliberate reach for an international Reels/TikTok audience, not an oversight.

Delivery is the folder. A rented profile's `.env` holds only that client's site
credentials — no bot token — so the prompt's `send_message` media hand-off is
conditional and silently skipped there; it is what makes the same prompt useful
when the CEO runs it against BigLobster's own profile, which does have Telegram.

## Onboarding a client

Run `scripts/provision_bl_client.py` from the repo root, using the repo's
venv Python (the bare `python3` on PATH won't have PyYAML and other deps
this pulls in via `cron/jobs.py`):

```bash
.venv/bin/python3 scripts/provision_bl_client.py \
  --slug bl-cliente-nieto \
  --client-name "Francisco Nieto" \
  --site-url https://cliente.biglobster.top \
  --panel-password '<their panel password>' \
  --openrouter-key sk-or-v1-... \
  --agents gap-hunter,seo,onboarding-content,product-articles \
  --old-site-url https://their-old-site.example.com
```

`--agents` is a comma-separated list from `gap-hunter`, `seo`,
`onboarding-content`, `product-articles`, `product-sheets`, `infographic`,
`maintenance`, `site-setup`, `shorts`. `shorts` (the Social Shorts subscription) needs no
Pexels key; `--pexels-key` is optional — the client's own, BYOK like `--openrouter-key`, free at
<https://www.pexels.com/api/>. It deliberately does not fall back to
`PEXELS_API_KEY` in the environment, which would bill the client's stock searches
to BigLobster's quota. An older rental that still holds a `FAL_KEY` also gets the
optional AI opening hook. `product-sheets` (the Product Sheet Writer) is **only useful to a client whose
catalogue comes from a distributor feed**. It writes the product sheets the
distributor never wrote, working from that feed's own specifications, barcode,
manufacturer reference and documents — not from a web search, which is what
makes it safe to run unattended on thousands of products nobody has checked.
Sold to a client with no feed it would go quiet on every run, having nothing to
read. It needs no extra key. It starts with the products Google already shows, most
seen first: the Monday Search Console watch leaves their codes in the profile home
(`google_products.json`) and `next_product` sends them to the site as its priority list
(`PUT /api/product-content/priority`, bl-site-package 1.51.0+), so a list saved there by
hand lasts only until the next run. Without that file the site's own order stands: by
price. `maintenance` (the Website Maintenance subscription) requires no
extra flags. It *optionally* uses `--old-site-url`: when the profile carries
`OLD_SITE_URL`, the daily check also sweeps the old site's published paths and
reports the ones that now dead-end on the new site. Omit it and that one
section of the report reads "no aplica"; nothing else changes.
`site-setup` (the Site Launch product) additionally requires
`--questionnaire path/to/answers.json` — the buyer's structured form answers,
schema in `scripts/bl_site_setup.py` — and applies the fixed site template
deterministically before any job is scheduled. It cannot be combined with
`onboarding-content`. `--old-site-url` is required if
`onboarding-content` is ordered — omit it if the client has no existing site.
`product-articles` (the Product Guide Agent) needs no extra flags, but only
does anything for a client with a catalogue. `--model` sets the profile's base/orchestrator
model (defaults to the fleet's `HERMES_DEFAULT_MODEL`, the one boot stamps on every profile,
else `deepseek/deepseek-v4.1-flash`; billed to the client's own key); override it only if a
client wants a different model.
Blog covers and page images go through the OpenRouter image plugin on the
client's own `--openrouter-key` (see the AI images paragraph under the onsite SEO
section); there is no `--fal-key` or `--image-model` any more (2026-12-16). What
the script does, in order:

1. Validates the slug and checks a profile with that name doesn't already exist.
2. Calls the live OpenRouter API to confirm the client's key works **and** that the chosen `--model` is callable on it — both *before* the profile/jobs exist, so a broken key or bad model id fails here instead of every cron run failing silently. (The one-shot `onboarding-content` job auto-removes after its single run, so a first run that 400s can't be re-run by id — validating up front is the only safe order.)
2b. If `site-setup` was ordered: validates the questionnaire against the fixed schema, then applies the site template to the instance (`scripts/bl_site_setup.py`) — completes `/setup`, writes the identity/legal/business fields verbatim, uploads the logo. This runs *before* the profile is created so a failure here (unreachable instance, instance already claimed under another password) leaves no half-built profile behind; it is idempotent, so a retry converges.
3. `hermes profile create <slug> --no-skills` — an isolated `~/.hermes/profiles/<slug>/` (empty, no clone — this client needs none of BigLobster's own skills/config).
4. Writes that profile's `SOUL.md`, matching the terse style of `docker/profiles/grow-shop/SOUL.md` — scope, working boundaries, nothing more.
5. Writes that profile's `config.yaml` with `model.default`/`model.provider: openrouter`, plus `web.search_backend: ddgs` (always — see "Web research is bundled, not BYOK" above; this is what stops the client's web_search calls landing on BigLobster's own Exa account) — **without the base model the profile has no model and every cron run 400s with `No models provided`** (the Shoroban bug). The file then goes through the boot's own per-profile reconcile (`config_pins.reconcile_profile_cfg`, the service env) before it is written, so the first job runs with every key the next boot would write: `provider_routing.data_collection: deny`, the Langfuse plugin, `agent.max_turns`, `skills.write_approval`, and the image backend (`image_gen.provider: openrouter`, no model: the service env names it). Until 2026-12-16 the first job ran on the bare file: the canary's Site Launch run (`bl-canario`) had no image backend, sent no `deny` and left no Langfuse trace. A test holds the file equal to what the next boot writes. Everything else is deep-merged from defaults at runtime.
6. Writes that profile's `.env` (mode `0600`): `BL_SITE_URL`, `BL_SITE_PANEL_PASSWORD`, `OPENROUTER_API_KEY` (BYOK — never BigLobster's own key), plus `OLD_SITE_URL` if `--old-site-url` was, and `SITE_PUBLISH_MODE=draft` only with `--publish-mode draft`. With an agent that writes new posts, also `SITE_POSTS_PER_WEEK` and `SITE_START_DATE`; `--topics` goes to `site_topics.json` in the profile home.
   **Not written by the script:** `BL_SITE_ACCESS_USER` / `BL_SITE_ACCESS_PASSWORD`. Add them by hand when the client's site has bl-site-package's access gate on (`SITE_ACCESS_USER` / `SITE_ACCESS_PASSWORD`: a site shown before its DNS moves, or our test instance). Without them `bl_site_health` and the redirect scan (`bl_site_redirect`) see a 401 on every public page; the scan then stops without touching its history. It sends them only to `BL_SITE_URL`'s own scheme and host, and drops them on a redirect to another host. The publish tools need nothing: they only talk to `/api/*`, which the gate leaves out. Remove them at go-live together with the site's variables.
6b. Applies the boot's per-rental `.env` sync to it straight away: the shared `INJECT` keys minus `TENANT_EXCLUDE` (so the client's own keys stay and BigLobster's research and Langfuse keys never arrive), the `HERMES_CRON_*` tuning, and the rental's own Langfuse pin. Before provisioning, create a Langfuse project for the client and set its keys on the Hermes app in Coolify as `HERMES_RENTAL_LANGFUSE_<PROFILE>_PUBLIC_KEY` / `_SECRET_KEY` (`bl-dani` is `BL_DANI`). Never reuse another client's project: a pair reads every trace in it. Without a pair the client's runs leave no trace. `BL_SITE_AUTOMATION_KEY` and `TYPESAFE_API_KEY` are ours and fleet-wide, so they never go into a rental's `.env` (its terminal can read it): the tools read them from the service env. The jobs below read that `.env` alone, and the first one fires in 5 minutes, long before the next boot would sync it.
7. Creates one cron job per ordered agent **in the profile's own cron store** (`profiles/<slug>/cron/jobs.json`), with no `profile` field, and `prompt_source=<the shared prompt file above>`. recurring agents get a deterministic off-peak time staggered by client+agent, on `--runs-per-week` days (default 2; maintenance always daily); `onboarding-content` and `site-setup` get a one-shot run 5 minutes out instead. Every per-job command for them needs `hermes -p <slug> cron …`. `--deliver` must stay `local`: a rental has no Telegram route, so from its own store any other target would fail on every run, and the script refuses it. Rentals provisioned before 2026-10-01 were `profile=<slug>` jobs in BigLobster's store; stage 3 moved them all (`hermes cron move`, `ops/multiplex-stage3-plan.md`), and a default-store record still carrying `profile` is refused at run time. A rental's jobs run one at a time on its own pool, side by side with every other profile's.

Confirm back to the CEO: profile slug, job IDs created (the script prints them as JSON), and which agents are now active for this client.

If the script isn't available and a step needs doing by hand, the underlying primitives are `hermes profile create`, setting the base model with `hermes -p <slug> config set model.default deepseek/deepseek-v4-flash` + `config set model.provider openrouter` (**don't skip this — a profile with no `config.yaml` has no model and every cron run 400s**), writing `.env`/`SOUL.md` directly under the profile dir, and `hermes -p <slug> cron create ...` (the profile's own store; the old `cron create --profile` flag is gone since stage 3 step 2). Always set `prompt_source` (not just `prompt`) so the job stays covered by the prompt-drift detector (`incidents/sweep.py`).

## Catalogue sync — a job the client's own site cannot run

Only for clients whose catalogue comes from a distributor feed, and it is **not** an agent:
no model, no tokens, one authenticated POST.

bl-site-package schedules its own sync in-process with `node-cron` at 06:00. That holds in a
container, where the Node process is long-lived. It does **not** hold on Passenger, which shuts
application processes down when no request has arrived for a few minutes — so on a
low-traffic client site the timer is never alive when its window comes round. Shoroban ran
that way from go-live: catalogue seeded once, never refreshed, while upstream published
prices every 12 h and stock every 10 minutes. The shop quoted a frozen snapshot and
**nothing about the site looked wrong**.

So the schedule lives here instead:

```bash
hermes -p bl-<client> cron create \
  --no-agent \
  --script scripts/bl_site_liderpapel_sync.py \
  --schedule "0 8 * * *" \
  --name "Sincronización de catálogo — <Client>"
```

08:00 rather than 06:00: the distributor starts delivering from 07:00, so anything earlier
pulls yesterday's files.

It is silent when the sync succeeds — Hermes delivers a `no_agent` job's stdout, and empty
stdout is no delivery. It reports on an unreachable site, a client with no feed configured,
a sync that errors, one still running after 30 minutes, and the case that would otherwise
pass for healthy: a sync returning `ok` **without advancing `lastSyncAt`**, which means the
reply describes the previous run.

**Prerequisite the job cannot fix.** The connection to the distributor's sFTP is made by
the *client's own server*, not by Hermes. If their hosting blocks outbound port 22, this
job faithfully presses a button that fails and mails you the failure every morning. Verify
before selling a feed-backed site, and see `ONBOARDING-INTERNO.md` in bl-site-package for
the panel-only way to tell a hosting block apart from a distributor block.

## Editing a shared agent prompt

Edit the `.prompt` file once (e.g. `gap-hunter/bl-site-package-gap-hunter.prompt`).
That edit does **not** reach any customer's running job by itself — each cron
job stores its own frozen copy of the prompt text from creation time, and
`incidents/sweep.py` only *flags* the drift, it doesn't fix it. Propagate the
edit to every customer job built from that file in one pass, after the deploy that
ships the edit. Run it in the container as `hermes`, never as root (a root write
leaves root-owned lock files the gateway cannot take):

```bash
W='/usr/bin/env PATH=/command:/usr/local/bin:/usr/bin:/bin /command/with-contenv s6-setuidgid hermes env HOME=/opt/data'
$W /opt/hermes/.venv/bin/python /opt/hermes/scripts/sync_prompt_drift.py --source gap-hunter/bl-site-package-gap-hunter.prompt --dry-run   # preview
$W /opt/hermes/.venv/bin/python /opt/hermes/scripts/sync_prompt_drift.py --source gap-hunter/bl-site-package-gap-hunter.prompt --yes       # apply
```

One run covers the default store **and every profile's own store** (since stage 3 a
rented client's jobs live in `/opt/data/profiles/<slug>/cron/jobs.json`). It reads
the same profile set the incident watcher's drift flag does
(`profiles_to_serve(multiplex=True)`, so a parked profile is skipped by both), and
labels each line with its store, e.g. `~ [bl-shoroban] 23a354bf884c …`. Each store
is written through the cron API under that profile's home and its own jobs lock.
The clobber guard is per job: a job whose live prompt was edited since its last
sync is reported `x … BLOCKED` and left alone while the rest still sync; `--force`
overrides it after you have diffed both sides. Until 2026-12-10 the script read
only the default store, so a profile's job had to be synced by hand with
`HERMES_HOME=/opt/data/profiles/<slug>`.

**Never name one customer in a shared prompt.** Every `*/bl-site-package-*.prompt`
is package-wide — one frozen copy per rented client — so a customer's name,
domain or distributor written into one is that customer's identity leaking into
the next client's agent run. Use `OLD_SITE_URL` / `BL_SITE_URL` and generic
examples instead. `tests/scripts/test_bl_prompts_no_customer_names.py` fails on
a customer identifier or a domain-shaped token in any of these files; **add the
client to its `CUSTOMER_IDENTIFIERS` list when you onboard them**, since there
is no machine-readable customer registry to derive that list from.

## Removing a client

Decided by the owner on 2026-12-23: agents off at cancellation, data kept 30 days, and **nothing
deleted without the owner's confirmation**. The code is `hermes_cli/bl_offboarding.py` (the case and
its steps), `bl_offboarding_page.py` (`https://hermes.biglobster.top/bajas`, behind the panel login)
and `bl_purge.py` (what goes inside Hermes); the state is `bl_offboarding.json`.

1. **Cancelled.** When Stripe ends a subscription, biglobster.top posts `{"order_id"}` to
   `/api/bl/order/cancelled` (HMAC with `BL_RENTAL_WEBHOOK_SECRET`). Hermes pauses the profile's
   jobs, disables its entry in the lead bot's registry and has the runner switch the receptionist
   off, and says so on Telegram. A customer with no order here is started by hand on `/bajas`. One
   with another live order only loses the cancelled order's jobs, and no deletion is planned.
2. **30 days.** The website stays up, as the terms promise, and `/bajas` offers its newest backup, to
   send to the customer. Undoing resumes exactly the jobs paused here. On the day, one Telegram
   message asks; if nobody answers, nothing happens.
3. **Confirmed.** The owner types the profile's name on `/bajas`. Hermes deletes the profile, the
   order's records, the site backups and the Google data; the runner deletes the hosted site, the
   Chatwoot account and the receptionist (`ops/README.md`). Each part is retried three times, then
   the owner is told and can retry what is left. A customer with a new order cannot be deleted.
   The log keeps one line with no personal data, and the text to confirm it to the customer.

Left by hand, and listed on the page: a site outside our pool, a Chatwoot account made by hand, the
domain in the Turnstile widget, copies of the site saved by hand under another name, and the rentals'
traces in Langfuse. Invoices stay in Stripe. General backups (host 14 days, Coolify's 30 days, the last
three encrypted copies in R2) expire on their own.

Rehearsed in production on 2026-12-23 with the test order `prueba-smart-servicios-2`: 14 minutes from the
confirmation to the closed case, nothing of other customers touched. It left the hand-made copies in
`/root/backups/` and the app's Docker images, which the runner has deleted since.

Do not delete a client with `hermes profile delete` alone: everything outside the profile would stay.
A rehearsal order goes with `scripts/bl_purge_order.py`; its hosted site is deleted by the runner after it.

## Payment-confirmed provisioning webhook

`hermes_cli/bl_rental_webhook.py`, mounted on the Hermes dashboard server
(`hermes.biglobster.top`). This is the trigger this document used to defer until
a payment gate existed.

**BigLobster owns the Stripe integration.** Stripe never calls this endpoint;
BigLobster's own Node side does, after it has confirmed the order. So the auth
here is a shared secret, not a Stripe signature.

### Endpoint

```
POST https://hermes.biglobster.top/api/bl/rental/provision
Content-Type: application/json
X-BL-Timestamp: <unix seconds>
X-BL-Signature: sha256=<hex>
```

`X-BL-Signature` is `HMAC-SHA256(BL_RENTAL_WEBHOOK_SECRET, "<X-BL-Timestamp>." + <raw request body>)`,
hex-encoded. Sign the **raw bytes you send** — re-serialising the JSON on
either side changes the digest. Requests more than **300 s** away from the
signed timestamp are rejected, so the signature cannot be replayed later.

The secret is a credential: it lives in the Hermes `.env` as
`BL_RENTAL_WEBHOOK_SECRET`, and in BigLobster's own env. **With no secret set
the endpoint refuses every request** rather than running open — it can never
fail into an unauthenticated provisioning API.

Node reference for the caller:

```js
const raw = JSON.stringify(order);
const ts = Math.floor(Date.now() / 1000).toString();
const sig = crypto.createHmac("sha256", process.env.BL_RENTAL_WEBHOOK_SECRET)
                  .update(ts + "." + raw).digest("hex");
await fetch(url, { method: "POST", body: raw, headers: {
  "Content-Type": "application/json",
  "X-BL-Timestamp": ts,
  "X-BL-Signature": `sha256=${sig}`,
}});
```

### Request body

```json
{
  "order_id": "cs_live_a1b2c3",
  "slug": "bl-cliente-garcia",
  "client_name": "Fontanería García",
  "openrouter_key": "sk-or-v1-...",
  "agents": ["site-setup", "gap-hunter"],
  "questionnaire": {
    "company_name": "Fontanería García",
    "sector": "Instalaciones",
    "notify_email": "hola@garcia.example",
    "logo_url": "https://.../logo.png",
    "legal_name": "García e Hijos SL",
    "legal_id": "B12345678",
    "biz_city": "Vigo"
  },
  "site_url": null,
  "panel_password": null,
  "old_site_url": null
}
```

| Field | Required | Notes |
|---|---|---|
| `order_id` | yes | The idempotency key. Use the Stripe checkout session id. |
| `slug` | yes | Hermes profile name. Must be unused. |
| `client_name` | yes | Display name only. |
| `openrouter_key` | yes | The buyer's own key (BYOK). Validated live before anything is created. |
| `agents` | yes | Any of `site-setup`, `gap-hunter`, `seo`, `onboarding-content`, `product-articles`, `product-sheets`, `infographic`, `maintenance`, `shorts`. `site-setup` and `onboarding-content` are mutually exclusive. `product-sheets` only does anything for a client whose catalogue comes from a distributor feed. |
| `questionnaire` | with `site-setup` | Fixed schema — see `scripts/bl_site_setup.py`. Unknown keys are rejected. |
| `site_url` | no | Omit to claim a blank instance from the pool. Pass one only when BigLobster already knows the instance. |
| `panel_password` | no | Omit and one is generated and **returned** — email it to the buyer. |
| `pexels_key` | no | Optional since 2026-12-20: `shorts` uses Mixkit's free footage with no key. When given, the buyer's own Pexels key (BYOK, free at pexels.com/api), billed to their quota, never BigLobster's. |
| `old_site_url` | required for `onboarding-content` | The buyer's existing site. |
| `topics` | no | List of 3-5 things the customer sells: the writers' closed topic list. |
| `runs_per_week`, `publish_mode`, `customer_lang` | no | `provision()`'s defaults when omitted (2, `live`, `es`). The connect page's Site Launch sends what the customer chose; BigLobster need not. |

Images are paid on `openrouter_key`. A body that still sends `fal_key` or `image_model`
is accepted and both are ignored (2026-12-16).

The body has no e-mail field of its own: a maintenance order's report address
(`MAINT_REPORT_EMAIL`) comes from `questionnaire.notify_email` when there is one; without it
the reports fall back to the instance's own notify.

### Responses

`200` — provisioned:

```json
{
  "status": "provisioned",
  "order_id": "cs_live_a1b2c3",
  "profile": "bl-cliente-garcia",
  "site_url": "https://bl-blank-01.example.com",
  "panel_url": "https://bl-blank-01.example.com/panel",
  "panel_password": "generated-or-echoed",
  "jobs": [{"job_id": "...", "name": "...", "schedule": "...", "source": "..."}],
  "site_setup": {"setup_completed": true, "fields_written": ["..."], "logo": "/uploads/logo.png"}
}
```

A **retried webhook for an already-provisioned `order_id` returns the exact
same body** with `"idempotent_replay": true` — same profile, same panel
password (a fresh one would lock out a buyer who was already emailed the
first). Nothing is created twice.

Failures are `{"status": "failed", "code": ..., "detail": ..., "order_id": ...}`.
The status code tells the caller whether to retry:

| Code | HTTP | Meaning | Retry? |
|---|---|---|---|
| `unauthorized` | 401 | Bad/missing/stale signature | no — fix the signing |
| `not_configured` | 503 | `BL_RENTAL_WEBHOOK_SECRET` unset on the engine | after the CEO sets it |
| `invalid_order` | 400 | Malformed payload, unknown agent, missing `old_site_url` | no |
| `invalid_questionnaire` | 400 | Schema violation — unknown field, free-text sector, missing required | no |
| `invalid_api_key` | 400 | The buyer's OpenRouter key (or an optional Pexels key, when given) is rejected, or the model isn't callable on it | after the buyer supplies a new key |
| `slug_collision` | 409 | A profile with that slug already exists (different order) | no — pick another slug |
| `site_already_claimed` | 409 | The instance is already configured under a different password | no |
| `no_instance_available` | 503 | The blank-instance pool is empty | yes, once restocked |
| `site_unreachable` / `site_setup_failed` | 502 | The instance didn't answer, or a write failed | yes |
| `internal` | 500 | Unexpected | yes, then check the CEO's Telegram |
| *(in flight)* | 409 | `{"status": "in_progress"}` — a concurrent duplicate of the same order | yes, later |

**Every terminal outcome pings the CEO on Telegram** (success, failure, and a
low-stock warning at ≤2 free instances). A paid order that fails must never be
silent, and the HTTP response alone doesn't reach a human. When Telegram does not deliver
(an error in `send_message_tool`'s reply, not only an exception), the same text goes by
e-mail to `OPERATOR_EMAIL` through Website Maintenance's SMTP account (`MAINT_SMTP_*`);
only both failing leaves the notice in `agent.log` alone (`CEO notice lost`).

Order state is durable at `~/.hermes/bl_rental_orders.json` (mode `0600` — it
holds panel passwords). A previously *failed* order is allowed to retry from
scratch; a *provisioned* one never re-runs.

### Wiring checklist for the BigLobster side

1. Generate a secret, set `BL_RENTAL_WEBHOOK_SECRET` in **both** the Hermes
   Coolify app's env and BigLobster's.
2. Deploy blank bl-site-package instances and register them in
   `~/.hermes/bl_site_instances.json`.
3. On `checkout.session.completed` for the Site Launch SKU, POST the body
   above with the buyer's questionnaire answers.
4. On `200`, email the buyer `panel_url` + `panel_password`.
5. On a `4xx`, do **not** retry the same body — the code says what to fix.
6. On a `5xx`, retry with the same `order_id`; idempotency makes that safe.
