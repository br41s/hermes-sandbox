# Chat Assistant on WordPress (and any non-bl-site site)

Owner's decision, 2026-12-13: the Chat Assistant (WhatsApp / web-chat lead bot,
`scripts/whatsapp-lead-bot`) gets its knowledge **from the customer's own site**, whatever the
platform, with our rules unchanged. bl-site-package customers keep the bl-site-package
onboarding (`ONBOARDING-WHATSAPP.md` in that repo). This page is the equivalent for a WordPress
customer.

## How it works

```
visitor ─► Chatwoot ─► lead bot ──GET knowledgeUrl (Bearer)──► Hermes /api/bl/knowledge?client=<profile>
                                                                  │  built from the site, read-only:
                                                                  ▼  REST pages/posts, WooCommerce Store API
                                                               customer's WordPress
```

- **One contract.** Hermes builds the exact payload a bl-site site serves at `/api/knowledge`
  (`tools/site_adapters/knowledge/`): `business` (site title, tagline, home URL), `pages`
  (published pages as plain text), `articles` (newest posts), `faq` (Details, Yoast and Rank Math
  FAQ blocks), `products` / `categories` / `catalogue` (WooCommerce, when the shop lists a
  product), `operational_facts` (only what the home page's JSON-LD states: phone, email, address,
  hours, payment), `etag`.
- **Search.** `/api/bl/knowledge/search?client=<profile>&q=` answers products (Store API),
  matching categories, and matching pages and posts. It is advertised in the payload only when
  the site has a shop; the bot runs no search otherwise.
- **The bot's rules do not change**: never answer ungrounded, escalate with no knowledge, strip
  any link that is not the site's own (`siteUrl`). A site that is down is served from the last
  good payload (5 min cache); with none, the bot escalates.
- **Read-only.** Every request to the site is a GET. Drafts and password-protected pages are
  never read. Logs name the profile and the error class, never site content.
- A new platform (Shopify, …) is one module in `tools/site_adapters/knowledge/` and one row in
  its `sources.py`. bl-site needs no row: its site serves the payload itself.

## Per customer: automatic from the connect page

Since Site Launch step 8, an order whose connect link names `chat-assistant` (in `agents` or in
`manual`) sets itself up, on WordPress and on bl-site (`hermes_cli/bl_connect/chat.py`). Once the
order's profile exists, the order sweep ("Pedidos — barrido", every 10 minutes; the connect page
starts it at once):

1. queues `create_chat_inbox` for the sites runner (`ops/README.md` "Sites runner"): the customer's
   Chatwoot account, the Agent Bot pointed at the lead bot with a webhook secret of its own, the
   website inbox, and the customer invited as administrator (Chatwoot e-mails the invite);
2. writes the bot's registry entry (step 2 below) with the profile's OpenRouter key (the page asks
   for one when the profile has none), and on WordPress `CHAT_KNOWLEDGE_TOKEN` in the profile's
   `.env` with `knowledgeUrl` / `knowledgeToken`;
3. installs the widget. **bl-site**: through the site's panel API (`POST /api/site/texts`, from
   bl-site-package 1.39.0; an older site waits, retried every round, and the CEO hears it once).
   **WordPress**: the done page and one e-mail give the customer the snippet and the WPCode steps
   below, with reminders on day 3 and day 10 while the home page lacks it;
4. marks it live once the site's home page carries the inbox's website token.

State per order: `bl_chat_setup.json` (0600). Three failed runner tasks leave the order `blocked`
(the CEO hears it); after the fix, `scripts/bl_chat_retry.py <order_id>` in the pod as `hermes`.
Any step failing twice in a row alerts once; a chat not live 14 days after the order alerts once.
An order of the Chat Assistant alone, for a site with no profile yet, gets a profile with no
agents provisioned automatically (`provision(..., allow_no_agents=True)`); there is no CEO hand-over.
If the set-up is blocked, the CEO alert says to refund that part on the MoR when it is not ready
48 h after the order.

## The customer's business rules (phase E1, 2026-12-18)

What the site does not say (what the business sells, whether the assistant takes orders and how,
how customers pay, when to hand over to a person, what is never promised, free notes) the customer
writes themselves. They travel as `business_rules` in the knowledge payload, next to `business`,
and the lead bot turns them into its rules text with one template
(`scripts/whatsapp-lead-bot/src/rules.js`); the phone receptionist gets the same text in its
pre-call (`initial_context.reglas`, `voz/README.md`).

- **WordPress:** the questionnaire at `/conectar/reglas?o=<signed token>`
  (`hermes_cli/bl_connect/rules.py`). The done page links it once the chat is set up, and so does
  the «ready» e-mail; the link is valid a year and the customer comes back to it to change the
  rules. Answers go to `bl_business_rules.json` under HERMES_HOME (0600, one record per profile,
  `hermes_cli/bl_business_rules.py`; an all-empty form clears it), and `/api/bl/knowledge` adds
  them to every answer outside its 5-minute cache, so a change shows on the bot's next fetch.
- **bl-site:** the same page writes them to the site's panel (`POST /api/site/texts`, keys
  `rules_*`, bl-site-package 1.43.0 or newer, logged in with the profile's panel password); the
  customer can also edit them in Mi sitio → Asistente de IA. Hermes keeps no copy: the site is
  the source of truth. A site too old, or a refused save, tells the customer and pings the CEO.
- Limits (characters): sells 500, orders_how 500, payment 300, handoff 500, never_promise 300,
  notes 1500. Rule text is never logged.
- Precedence in the bot: the site's rules → the `negocio/<name>.md` file its registry entry names
  (`businessRules`, kept only for BigLobster and Shoroban until they move to their panels) → none
  (the chat then hands over at the first qualified lead).

## Per customer: by hand (fallback)

For a customer outside the connect page, or one the automatic path handed over. The customer is
already a WordPress rental profile (`SITE_PLATFORM=wordpress`, `BL_SITE_URL`, `WP_USERNAME`,
`WP_APP_PASSWORD`, from the connect page). Then:

1. **Profile `.env`** (`/opt/data/profiles/<profile>/.env`): add
   `CHAT_KNOWLEDGE_TOKEN=<64 random hex>` (`openssl rand -hex 32`; at least 32 characters, or
   the route refuses every request). No restart: the route reads the file per request.
2. **Bot registry entry**, kept by Hermes (`hermes_cli/bl_chat_registry.py`, state file
   `bl_chat_registry.json`, 0600). The connect flow writes it with
   `await bl_chat_registry.upsert(<profile>, <chatwoot account id>, entry)`; by hand, run the
   same call in the pod as `hermes` (never edit the file). `upsert` refuses unknown keys and
   `telegram`, needs an https `siteUrl` and a non-empty `openrouterApiKey`. The bot fetches
   `GET /api/bl/chat/registry` every minute (HMAC on `BL_CHAT_REGISTRY_SECRET`) and merges it
   under its own `REGISTRY_JSON_BASE64`, which wins for any account id it holds: that one stays
   for BigLobster's own account and hand-made entries. The entry, for the customer's Chatwoot
   account:
   - `siteUrl`: the site's home exactly as WordPress reports it (Settings → General → Site
     Address, `www.` included or not). Replies may only link under it.
   - `knowledgeUrl`: `https://hermes.biglobster.top/api/bl/knowledge?client=<profile>`
   - `knowledgeToken`: the same value as `CHAT_KNOWLEDGE_TOKEN`.
   - `answersPricing`: leave it out. Hermes serves it as `true`, and a site whose data has no price
     still hands a price question to a person. `false` only if the customer does not want them quoted.
   - The rest as for any customer (`openrouterApiKey`, `alertEmail`, `companyName`…).
3. **Check it** before turning the bot on:
   `curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $TOKEN" 'https://hermes.biglobster.top/api/bl/knowledge?client=<profile>'`
   must print `200`. `401` = token or profile name wrong; `409` = the profile is not WordPress
   or lacks its WordPress credentials; `502` = the site could not be read.
4. No restart. Within `REGISTRY_REFRESH_SECONDS` (60 by default) the bot logs
   `registry: N hermes entries (version abcd1234)` and its `/health` shows
   `hermesRegistry.entries` grow. `hermesRegistry.lastFailure` names what went wrong otherwise
   (`HTTP 401`: the two `BL_CHAT_REGISTRY_SECRET` values differ or a clock is off by more than
   5 minutes; `HTTP 503`: Hermes cannot read its state file). The bot keeps its last good
   registry through any failure.

The customer sees nothing new on WordPress: Hermes reads with the Application Password they
already approved.

## The web-chat widget on WordPress

Chatwoot gives the snippet under *Settings → Inboxes → <the customer's website inbox> →
Configuration*. It looks like this (the customer pastes theirs, not this one):

```html
<script>
  (function(d,t) {
    var BASE_URL="https://<our Chatwoot host>";
    var g=d.createElement(t),s=d.getElementsByTagName(t)[0];
    g.src=BASE_URL+"/packs/js/sdk.js"; g.defer=true; g.async=true;
    s.parentNode.insertBefore(g,s);
    g.onload=function(){ window.chatwootSDK.run({ websiteToken: '<inbox token>', baseUrl: BASE_URL }) }
  })(document,"script");
</script>
```

Two ways for the customer to add it, either is fine:

- **A code-snippet plugin (recommended: survives theme updates).** Install *WPCode* (or
  *Insert Headers and Footers*), *Code Snippets → Header & Footer → Footer*, paste the snippet,
  save. With *Code Snippets*: new snippet, type *HTML*, location *Site wide footer*, activate.
- **The theme footer.** *Appearance → Theme File Editor → footer.php* (a child theme, or it is
  lost on the next theme update), paste the snippet just before `</body>`. On a block theme:
  *Appearance → Editor → Patterns → Footer*, add a *Custom HTML* block with the snippet.

Then open the site in a private window: the bubble appears bottom right, and a test message
reaches the Chatwoot inbox and gets a bot answer.

A cache plugin (WP Rocket, LiteSpeed) that combines or delays JavaScript can hold the widget
back: exclude `sdk.js` from its JS optimisation.

## WhatsApp

The same bot answers the customer's WhatsApp number, with the same knowledge and rules: the customer
connects it from their order's page (`AGENT_RENTAL_SETUP.md`, "The customer's WhatsApp number"). It is
one more inbox in their Chatwoot account with the same Agent Bot; nothing changes in the registry.

## Follow-ups (out of scope here)

- Other platforms: one module per platform under `tools/site_adapters/knowledge/`.
