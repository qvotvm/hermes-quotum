# quotum for Hermes Agent

A model provider for [Hermes Agent](https://github.com/NousResearch/hermes-agent) with seat, prepaid Pay as you go (PAYG) and sponsored tester modes. A seat is a Venice API key with a daily dollar cap. In seat mode, Hermes uses the key for private and anonymized Venice models, and `/usage` shows what the seat has spent this session, what is left and when the 20:00 UTC bell resets it.

This is a community plugin, not affiliated with Nous Research.

## Install

Requires Hermes 0.21.5 or later with `agent.secret_scope.get_secret`. Hosts without that API can load the plugin, but provider actions refuse credentials and the dashboard asks you to upgrade Hermes and restart it and its gateway. No Hermes yet? Install it first with the [Hermes Agent installation guide](https://hermes-agent.nousresearch.com/docs/getting-started/installation).

Then the plugin:

```
hermes plugins install qvotvm/hermes-quotum --enable
```

The `quotum_usage` tool (free Officina quota left on the seat) is a second plugin, `quotum-usage`, in the repo's `usage` folder. The provider plugin does not register tools, so install it separately:

```
hermes plugins install qvotvm/hermes-quotum/usage --enable
```

Put the key from [quotum.org/seat](https://quotum.org/seat) in `~/.hermes/.env`:

```
QUOTUM_SEAT_KEY=...
```

Then pick the provider for a run, or make it the default:

```
hermes --provider quotum -m kimi-k3
hermes config set model.provider quotum
hermes config set model.default kimi-k3
```

If you run the gateway, restart it after installing: `hermes gateway restart`.

On a Hermes profile, run each command with `hermes -p <name>` and put the key in `~/.hermes/profiles/<name>/.env` instead of `~/.hermes/.env`. Plugins are installed and turned on for each profile separately.

The key can be a seat key, the seat's agent key or a day key. An agent key is cut from your seat on [quotum.org/seat](https://quotum.org/seat) with its own amount per session, so a busy agent can't spend the rest of the seat. Each session it gets that amount again; what it leaves unspent burns at the bell with the rest of the seat.

## PAYG (prepaid project keys)

Prepaid project-key intake is open in the 6 November capture. Enroll with an invite or an eligible funding wallet at [quotum.org/payg](https://quotum.org/payg), fund your project and create a project API key. Check the live intake status there before funding; per-request x402 intake remains closed. Put it in `~/.hermes/.env` (or your profile's `.env`):

```
QUOTUM_PAYG_KEY=...
```

The PAYG key takes precedence over sponsored and seat keys. Run `hermes --provider quotum -m openai-gpt-oss-120b`, choosing a text model allowed by your project key from the [PAYG catalog](https://quotum.org/api/payg/v1/models). Remove `QUOTUM_PAYG_KEY` to return to seat mode. Restart Hermes and the gateway after changing modes.

PAYG chat goes to `https://quotum.org/api/payg/v1/chat/completions` with your project bearer. `/usage` shows available balance, holds and spending; the dashboard's **Seals** tab shows balance and the latest 100 project receipts, including final price, refunds and the reported burn share of settled net margin. Use **Refresh balance and receipts** to update them. Pending prices stay pending. PAYG balance does not reset at the seat bell. Text chat asks for each model's catalog default output limit (8192 tokens when the catalog has not loaded yet), within project/model limits; larger explicit output limits are rejected by the gateway. `QUOTUM_X_SEARCH` applies only to seat mode.

Manage wallet enrollment, funding and withdrawals on `/payg`. SDK retries are disabled for PAYG, and each chat request carries an idempotency key.

## sponsored testers

A tester key (qt_…) goes in the same field.

get a tester key at [quotum.org/try](https://quotum.org/try). paste it as `QUOTUM_SPONSORED_KEY` in `~/.hermes/.env` (or Hermes desktop Settings → Keys → quotum), then run:

```
hermes --provider quotum -m openai-gpt-oss-120b
```

choose a model from the authenticated `/api/payg/v1/sponsored/models` list. key precedence is PAYG > sponsored > seat. remove the higher-priority key to change modes, then restart Hermes and the gateway.

chat, models and account reads use `https://quotum.org/api/payg/v1/sponsored` with the tester bearer. quotum processes prompts and replies. `/usage` shows the on-chain USDG balance, expiry in UTC and daily limit. Seals shows the same balance and expiry plus the latest 50 tester receipts. the daily limit resets next UTC day. `QUOTUM_X_SEARCH` and `QUOTUM_PREFLIGHT` stay seat-only; sponsored keeps the requested model without seat health routing.

tester calls have no SDK retries. invalid keys may also mean the tester window ended; get a new key at `/try`. a daily-limit error asks you to wait for the next UTC day. a model error points to the tester list. other errors preserve the server message and its `/try#help-<code>` help link, including errors received after streaming begins. the plugin never substitutes another key and disables Hermes credential-rotation and provider-fallback hints. current Hermes honors these hints; older hosts may not enforce them.

## What goes where

| request | host | what it carries |
|---|---|---|
| seat chat completions | api.venice.ai | your prompts, the model's replies and the key, straight from your machine to Venice |
| seat chat completions for `officina-*` models | api.quotum.org/v1/chat/completions | your prompts and the seat key; quotum's Officina servers run these open models and return the reply |
| the `quotum_usage` tool (the separate `quotum-usage` plugin from `usage`) | api.quotum.org/v1/meter | the seat key; the seat's free Officina quota per model, returned to you and never shown to the model |
| model list and optional preflight prices | quotum.org/api/seat/models | nothing of yours: the public catalog of the seat's models |
| `/usage`, 402 reset guidance and optional preflight | quotum.org/api/meter/&lt;h&gt; | h, the first 16 hex characters of the key's sha256, and the plugin version in a header. The key itself is never sent to quotum.org; only `officina-*` chat and `quotum_usage` send it, to api.quotum.org |
| model health (unless `QUOTUM_MODEL_HEALTH=off`) | metrics.venice.ai/v1/index.json and checked model details | no key; public uptime and latency metrics |
| X search model list (only with `QUOTUM_X_SEARCH=1`) | api.venice.ai/api/v1/models | nothing of yours: Venice's public model catalog, read once to see which models support X search |
| the Seals tab in `hermes dashboard` | quotum.org/api/meter/&lt;h&gt;, then quotum.org/api/record?seat=N | the same h as `/usage`, which answers the seat number; then the seat's public record by its number. The tab never sends the seat key |
| PAYG chat completions | quotum.org/api/payg/v1/chat/completions | your prompts and project bearer; quotum relays the request to its provider and returns the reply and billing receipt |
| PAYG model list and intake status; context windows in every mode | quotum.org/api/payg/v1/models, /status | no key; public catalog and intake status, read once per mode for model context windows |
| the Hermes Desktop page (only when turned on in Settings → Plugins) | quotum.org/api/meter/&lt;h&gt;, api.quotum.org/v1/meter, quotum.org/api/record?seat=N, and quotum.org/api/payg/v1/meter with a PAYG key | the same h as `/usage`; the seat key to api.quotum.org only, for the free Officina quota per model; the PAYG bearer to the PAYG meter. Read every 60 seconds while the page or its status-bar chip is shown. The page receives the redacted results, never a key |
| PAYG `/usage` and the dashboard | quotum.org/api/payg/v1/meter | the project bearer; balance and recent receipts. Individual receipts are available from `/api/payg/v1/receipts/<id>` with that bearer. The dashboard browser receives balance and receipt metadata, never the bearer |

In seat mode, quotum sees prompts and replies only for `officina-*` models, which it runs itself; Venice models go straight to Venice. The keeper reads only the dollar amount Venice reports for each key and publishes it per seat in the daily receipt. In PAYG mode, quotum's gateway processes prompts and replies; receipts contain billing metadata, not prompt or reply text.

There is no telemetry, no wallet code and no self-update. The seat meter is read for `/usage`, after a 402, before inference only when preflight is enabled, and every 60 seconds by the Hermes Desktop page when it is turned on. Those provider reads share a cache per key hash, including failures, for five minutes by default. Seat catalog prices use the same interval. Dashboard seat records retain their separate 120-second cache; PAYG balance and receipts are fetched fresh on usage or dashboard refresh. Metadata requests do not follow redirects. Both inference clients restrict destinations to their mode's HTTPS host, disable environment proxy routing and ignore supplied custom HTTP clients. Credentials come only through Hermes's active profile scope via `agent.secret_scope.get_secret`. There is no process environment fallback. If the API or its accessor is absent, imports still succeed, provider actions raise a clear upgrade error before making a request, and the dashboard returns the same local guidance. Failures inside the API remain errors. Hermes reads the setup files described above; the plugin never reads credential files.

## Seals in Hermes

From 0.2.0 the plugin adds a **Seals** tab to `hermes dashboard`, next to Analytics. It shows your seat's record: seals from
Copper to Olympian for holding through bells, using the seat, sealed calls and burns, each counted from chain logs and bell
receipts. Secret seals show a lock and `???` until held. The record of every wallet is rebuilt and put on chain as one merkle root
after each bell (a 0-value transaction whose input is the text `quotum-record v1 <session> <root> <wallets>`; it emits no logs), and anyone can recompute it (`node verify.mjs --record <address>`, see quotum.org/docs). Set `QUOTUM_WALLET`
in `~/.hermes/.env` to read another wallet's record instead of your seat's.

Hermes' bundled Achievements page currently has no hook for outside achievements, so seals remain in the **Seals** tab.
The cards use its Copper → Silver → Gold → Diamond → Olympian ladder and visual language, keeping quotum's own seal names
and awarded tiers, with engraved tier icons (unheld seals are dimmed, secrets stay locked). Enabling `quotum` also enables the Seals tab;
there is no separate dashboard plugin to enable. Each card explains its count and links to `quotum.org/record?w=<wallet>` to verify against the record
root on Robinhood Chain. This is compatibility with that record, not a rename or a local Hermes unlock. Successful records
are cached in memory for 120 seconds per selected identity; errors are retried on the next request. Nothing is written on chain.

## Hermes Desktop page

From 0.5.3 the plugin also ships a page for Hermes Desktop, in the repo's `desktop` folder. Hermes installs it with the plugin, but Desktop keeps the page of a plugin package off until you turn it on: open **Settings → Plugins**, find **quotum** and switch it on. A **quotum** entry then appears in the sidebar.

The page shows the seat's dollar cap for the session and the time to the next bell, the free Officina tokens left per model, the PAYG balance when a PAYG key is set, and the seat's seals with how many wallets in the latest record hold each one. It reads the same local plugin routes as the dashboard (`/api/plugins/quotum/desk` and `/api/plugins/quotum/seal-art`), so the seat key stays in Hermes's backend and never reaches the page.

Desktop reads the key of the profile it runs on. If Desktop is connected to a remote or SSH host, the page shows that host's key, or nothing if the plugin is not installed there.

## Models

The list is the seat's catalog: private models and anonymized models, as Venice marks them. With a PAYG key set, it comes from the separate PAYG text-chat catalog. Sponsored mode uses its authenticated tester catalog. Model access and availability are enforced by the gateway and your project key.

- **Private:** Venice keeps no prompt or reply.
- **Anonymized:** these are third-party models (for example Claude, GPT or Gemini). The provider behind the model sees the prompt but not who sent it.

Each model's class is shown on [quotum.org/models](https://quotum.org/models). If you only want private models, pick from that list. Seat requests turn off Venice's own system prompt; the PAYG gateway controls its own provider parameters.

## Model health

`QUOTUM_MODEL_HEALTH=warn` is the default. Before chat, the provider reads public, keyless metrics from `https://metrics.venice.ai/v1/index.json` and checked model details, keeping your model and logging a down, degraded or unknown model once per cache window. Set `route` and `QUOTUM_HEALTH_FALLBACK=model-one,model-two` to try healthy fallbacks in order. Each must also be in the seat's private/anonymized catalog, in either seat or PAYG mode; PAYG still enforces your project key's access. Without a healthy fallback, your model stays selected. Set `off` for no metrics reads.

A model is unknown when absent from the index, its 24h uptime is null, or both last detail buckets have null uptime, even with status `up`. It is unhealthy below 97.0% uptime, when the latest bucket is not `up`, or when 1h time to first token p90 exceeds 15,000 ms. Missing 1h latency alone is allowed, with unknown latency in the reason.

`QUOTUM_METRICS_CACHE_SECONDS` sets the cache interval (default 300, positive seconds). Fetches time out after 2 seconds, send no key or authorization and refuse redirects. Failed or unreadable metrics keep chat unchanged, log only at DEBUG and pause metrics reads for 60 seconds. Routes log from/to/reason at INFO and expose local `x-quotum-model-from`, `x-quotum-model-to`, `x-quotum-model-reason` headers and `extensions["quotum_model_health"]` on raw HTTP responses. The dashboard and `/usage` do not display health yet.

## Live X search (optional)

Set `QUOTUM_X_SEARCH=1` in `~/.hermes/.env` and Grok models (grok-4-7 and the rest of the family) search the live web and X while they answer. On those requests Hermes' own web_search tool is left out, so the model searches through Venice instead (with it in, Venice refuses the request). Venice charges this per search, about $0.01 each, on top of the model's price, and it comes out of the same seat cap. Other models ignore the setting. It is off by default.

## Low cap warning (optional)

Set these in your Hermes profile's `.env`:

```
QUOTUM_PREFLIGHT=1
QUOTUM_PREFLIGHT_MINUTES=5
```

set `QUOTUM_METER_HANDLE` in the active Hermes profile to exactly 16 lowercase hex characters (the first 16 of your seat key's sha256) behind a secrets proxy; invalid values are ignored with one process-wide warning, and a proxy key without a valid handle leaves inference running with local meter setup guidance.

Preflight is off by default and applies only to seat mode. In PAYG mode it performs no seat meter or price reads and never blocks chat. Before a chat request, it compares the meter's `leftUsd` with the chosen model's catalog price for a defined turn: 10,000 input tokens plus 1,000 output tokens. If less is left, it logs one warning per Hermes session and names the cheapest available private model with a lower price for that same turn. It keeps your chosen model.

The comparison is an estimate, not a quote or a reservation. It excludes search charges and does not read your prompt to estimate tokens. Missing prices, an unavailable meter or catalog, or no cheaper private model leave the request running without a warning. Calls without a Hermes session ID skip preflight. The warning record and caches live in memory; restarting Hermes clears them.

`QUOTUM_PREFLIGHT_MINUTES` controls the shared meter and catalog cache interval even when preflight is off. The default is 5 minutes, the minimum is 1; invalid values use 5. Preflight hashes the key on the actual inference request, including a pooled key, rather than assuming the environment key is the one in use. Session IDs, model choices and prompts never go to the meter.

## Errors

Hermes retries at its own level; the provider defaults to no SDK retries so it does not replay a failed call and risk billing it twice. Explicit seat `max_retries` values are preserved.

An empty answer ending with `length`, including a reasoning-only stream, raises a non-retried provider error: raise `max_tokens` within your mode's limits or pick a non-reasoning model. The error includes the requested output limit when known; a truncated answer with content is unchanged.

In PAYG mode, errors give one action at [quotum.org/payg](https://quotum.org/payg):

- **401:** the project key is missing, invalid, expired or revoked; create a new project key.
- **402 session limit:** raise the session limit. Other 402 balance errors ask you to top up the project.
- **403 access:** check project access or redeem an invite. Model-scope restrictions ask you to choose an allowed model.
- **503 paused intake:** check status and wait for intake to reopen.

PAYG 401, 402, 403 and 503 verdicts are non-retryable with credential rotation and fallback hints off. The PAYG SDK makes no automatic retries.

In seat mode:

- **402:** the key's cap is spent. The error gives the next 20:00 UTC bell's date and time, from the cached meter when available, otherwise computed in UTC. The verdict is non-retryable with credential rotation and fallback hints off. The OpenAI client refuses SDK retries of this response.
- **401:** the key was rotated or ended, or its seat was freed. The error links to [quotum.org/seat](https://quotum.org/seat) to get the key again, with the same terminal hints and SDK retry refusal.

Other seat errors return a fixed message with the HTTP status. Redirects, HTTP and stream error bodies, and diagnostic response headers are sanitized before the SDK handles them. Transport and body-read failures use fixed diagnostic text. A request-local trace keeps HTTP trace event names while removing raw headers and exception details; caller-supplied trace callbacks are replaced. Successful chat responses use an explicit field schema for messages, tool calls, token usage and the supported `quotum_billing` receipt fields. Unknown extensions and SSE control fields are discarded. Malformed responses use a local error envelope. Streaming text and tool arguments hold only a possible credential prefix until the next fragment resolves it. Usage and dashboard responses use typed field allowlists; model labels accept bounded identifiers without control characters. The actual request key and all three keys from the active profile are redacted before output. Decoder and close failures use local diagnostics while preserving known HTTP statuses. Current Hermes respects the profile hook’s explicit credential-rotation and fallback opt-outs. Older hosts may run a credential pool or configured fallback before terminal checks. An ordinary single-key run stops on the first 402. The plugin does not install a timer, block a later user request, or change Hermes's pool cooldown to the bell. Older builds without the provider classification hook cannot guarantee the Hermes-level stop.

All three modes supply their own clients through `create_client` and require `plugins.isolation: in_process` (the default). Host isolation is unsupported.

## About quotum

Seats are paid for by the trading tax of the QUOTUM token on Robinhood Chain. What a seat leaves unspent at the bell buys QUOTUM and burns it. You don't need the token to read this code; you need a seat's key to use it. Nothing in this plugin buys, sells or signs anything.

## Local verification

Use an existing Python environment with Hermes, OpenAI SDK 2.24.0, httpx 0.28.1 and FastAPI. Run from this folder:

```
PYTHONDONTWRITEBYTECODE=1 python -B -m unittest discover -s tests -v
node tests/dashboard-smoke.cjs
```

Set `HERMES_SOURCE` if the read-only Hermes source is elsewhere. Tests use the real Hermes provider API, mocked HTTP transports and synthetic keys. No paid calls or live credentials are needed. Test dependencies are listed in `tests/requirements.txt`.

## License

MIT
