# Changelog

## 0.5.3 (2026-12-10)

- a Hermes Desktop page (`desktop/plugin.js`): seat cap and next bell, free Officina tokens per model, PAYG balance and seals in one view. Desktop ships package pages off; turn it on in Settings → Plugins → quotum.
- seals say how many wallets of the latest record hold them (`held by 1 of 695 wallets`) instead of a percentage, and name the next tier (`26 so far · Diamond at 40`); the record's wallet count now passes the response allowlist.
- the seat's free Officina quota resets at the bell (20:00Z) in messages, or at the reset time the gateway sends.
- context windows come from the catalog once per mode; a 503 `paused-soft` is retried, while reconciliation and model-unavailable stay terminal.

## 0.5.2 (2026-12-09)

- a stock model id named by a catalog row's `alias_of` (officina `-uncensored` aliases) gets that row's context window and output budget, without joining the model list; a listed stock row keeps its own values, and several aliases of one stock id give it the smallest.
- officina models come first in the model picker; the rest keep the catalog order.
- /usage no longer prints `session None` when the meter has no session; the officina quota block says officina models run on the free quota, not the seat's dollars.

## 0.5.1 (2026-12-09)

- the `quotum_usage` tool stays a separate standalone plugin, `quotum-usage`, installed from the `usage` folder (`hermes plugins install qvotvm/hermes-quotum/usage --enable`): Hermes does not call `register(ctx)` on a model-provider plugin. README now says so; a discovery test checks the provider loads without tools and `quotum-usage` registers exactly one tool.
- officina models stay in the model list whatever privacy label the catalog gives them (PAYG rows with `upstream: officina`, seat rows with `source: officina`); other models still need a private or anonymized label.

## 0.5.0 (2026-12-09)

- route officina models through the quotum gateway with the seat key, also in PAYG mode. send reasoning on/off to the gateway for officina and PAYG.
- add the quotum_usage tool and per-model officina quota from /v1/meter; a seat key in the PAYG slot shows officina quota and seat dollars instead of an unsupported unit.
- seat quota 402s classify as a rate limit, not billing, and name the real quota code; paid-officina 402s name the bucket and reset time when the gateway sends them. 503 model-unavailable, 403 model-not-in-key and reconciliation errors get their own lines. the model picker shows one name, quotum.
- compress chats that exceed project input caps or return upstream context_length_exceeded, including the seat officina input-limit 400. bound context hints by the catalog window and the Hermes minimum.
- keep the plugin importable on a multiplexed gateway without a profile scope; mode falls back to seat until a scoped hook resolves it.
- bind runtime credentials and saved pool rows to the active quotum mode, and redact pinned tester keys after profile switches.
- PAYG chat asks for each model's catalog default output limit instead of a fixed 2048 tokens, so reasoning models keep room for the answer; fall back to 8192 before the catalog loads.
- add profile-scoped sponsored tester keys, after PAYG and before seats, in the existing Hermes Keys card.
- use authenticated tester models, chat and account endpoints within the existing destination guard. disable SDK retries and credential fallback hints; preserve tester error guidance in JSON and SSE.
- show USDG balance, UTC expiry and day limit in usage, plus the latest 50 tester receipts in Seals. keep X search and preflight seat-only.
- add offline mode, transport, catalog, usage, error and dashboard regressions.

## 0.4.0 (2026-11-22)

- add public, keyless Venice model health before seat and PAYG chat. warn by default, optionally route to the first healthy configured fallback in the seat catalog, or disable metrics reads. cache metrics for 300 seconds and failures for 60 seconds; keep chat unchanged when metrics are unavailable.
- treat null recent uptime as unknown, check 97% uptime and 15-second p90 latency, and expose each route through an INFO log, local response headers and a structured response extension. preserve other request bytes and use the final seat model for X search.
- report empty answers ending with `length`, including reasoning-only streams, as terminal output-budget errors. include the requested limit when known and preserve replies with answer output.
- default seat clients to zero SDK retries so failed calls are not automatically replayed by the provider. preserve explicit caller retry settings, keep PAYG retries at zero, and leave Hermes's own recovery in control.

## 0.3.2 (2026-11-12)

- add QUOTUM_METER_HANDLE for seat keys behind a secrets proxy, shared by usage, cap guidance, preflight and the dashboard. ignore invalid handles with one warning; missing proxy handles leave inference running and explain setup.
- resolve the meter handle through the active profile, bind dashboard cache entries to the key and handle, and serialize the invalid-handle warning across threads.

## 0.3.1 (2026-11-06)

- README links to the Hermes installation guide instead of a piped shell installer, so `hermes plugins install` no longer blocks the plugin on the community-source scan.

## 0.3.0 (2026-11-06)

- Add prepaid PAYG project-key mode with precedence over the seat key, a separate text-chat catalog, 2048-token default output limit, authenticated balance and receipts in usage and the existing dashboard tab. Preserve JSON and SSE billing metadata, unique or caller-supplied idempotency keys, and zero PAYG SDK retries.
- Make seat 401/402 errors non-retryable with credential rotation and fallback hints off. Explain key recovery or the next 20:00 UTC bell using the actual inference key's hash and safe UTC fallback. Preserve transient seat SDK retries.
- Use PAYG-specific key, session-limit and balance guidance at quotum.org/payg. Support the captured nested error envelope and invalid-key 401 response. Keep PAYG balance separate from the seat bell.
- Add opt-in seat preflight warnings for a defined 10k input plus 1k output turn, once per session, suggesting a cheaper available private model without switching or blocking. PAYG skips seat preflight.
- Share seat meter successes and failures across usage, 402 guidance and preflight, plus cached catalog prices. QUOTUM_PREFLIGHT_MINUTES defaults to 5, minimum 1.
- Refuse metadata redirects and restrict inference to each mode's HTTPS host; disable environment proxies and supplied custom clients. Resolve credentials only through Hermes's active profile scope, without process environment or credential-file fallbacks. Keep imports safe when the API is absent; provider actions and the dashboard report a clear upgrade error.
- Document either/or key setup, prepaid intake, data routing, in-process isolation, and limits of Hermes credential-pool and fallback hints. Add offline merge and captured-contract regressions.
- Sanitize upstream HTTP and stream errors, diagnostic headers and dashboard error payloads. Preserve retry controls for transient seat failures. Fail closed when the credential-scope module cannot initialize.
- Cover redirects, successful-response headers, HTTP trace diagnostics, error envelopes with HTTP 200 and streams with missing content types. Keep PAYG 401/402 terminal when their body cannot be read. Redact the active credential from usage and dashboard metadata and preflight warnings; validate PAYG presentation fields.
- Restrict successful chat, seat metadata and model labels to explicit output schemas. Preserve supported chat text, tools, usage and receipts; discard unknown diagnostic fields. Redact both profile keys and the actual request key, including streamed text split across deltas. Keep decoder and close failures private and dashboard fetch failures readable.
