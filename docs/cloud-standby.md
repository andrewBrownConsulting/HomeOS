# HomeOS in the cloud (Cloudflare + Anthropic API)

Status: **direction chosen, local prototype only.** Nothing deployed; no Cloudflare resource created; no DNS or plan changes.

## Direction (chosen by Andy)

- **Cloudflare Pages** for the site, **Workers** for server-side calls, **D1** for the database, **R2** for images.
- **Anthropic API models** instead of local ones (alfred-brain/Ollama), for cost, convenience and speed. The key stays in a Worker secret; the browser never sees it.
- Home server stays the home for LAN-bound things (Home Assistant, blinds, Immich library, music). Those are out of scope for the cloud copy.

## Shape

One Worker + static assets (`cloud/`):

- `GET /` static site (the landing page).
- `POST /api/ask` -> Anthropic Messages API (server-side), last 10 turns kept in D1.
- `POST /api/images`, `GET /api/images/:key` -> R2, metadata in D1.
- Optional later: a tiny failover Worker on `homeos.andrewb.site` that tries the home tunnel first (2 s timeout) and falls back to this Worker. Free, no Load Balancer needed.

## Data

D1 (SQLite) is the source of truth for cloud-native data; R2 holds image bytes. Home-only data stays home and is not replicated. If home apps later need cloud copies, replicate one way (home -> R2/D1) and keep the cloud read-only for them until a merge story exists.

## Secrets

`ANTHROPIC_API_KEY` as a Worker secret (`wrangler secret put`), set by Andy himself. Locally it goes in `cloud/.dev.vars` (gitignored). Put the site behind Cloudflare Access before real use (the API spends money per call).

## Cost (estimate, to verify against current pricing)

- Pages/Workers/D1/R2 free tiers cover this prototype's expected use: **$0** (Workers Paid is $5/mo if limits are hit).
- Anthropic API: pay per token; a small model (Haiku) for personal use is typically cents to a few dollars a month. Set a spend limit in the Anthropic console.

## Local prototype (done)

`cd cloud && npm install && npm run migrate && npm run dev` (wrangler dev, local D1/R2 under `.wrangler/`). Verified: health, static page, D1 migration, R2 upload/download. **Not verified:** the Anthropic call (needs a key in `.dev.vars`).

## What Andy must do himself

1. Approve moving to real Cloudflare resources (wrangler login, create D1/R2, deploy).
2. Set `ANTHROPIC_API_KEY` (`.dev.vars` locally; `wrangler secret put` in the cloud). Never paste it into chat.
3. Approve any DNS/hostname (e.g. `homeos.andrewb.site`) and any paid plan.

## Deploy runbook (free plan only; paid plans are NOT approved)

Hostnames: the home tunnel `ubuntu-server-dash` is locally managed and already routes `homeos.andrewb.site` -> `http://127.0.0.1:3500`. That stays the **home origin**, untouched. The failover Worker gets a **new** user-facing hostname, `os.andrewb.site` (Worker custom domain), so it never fetches itself (no loop). One new DNS record total; no tunnel change.

Failover Worker is written (`cloud/failover/`), not deployed. Andy's steps:

1. `cd cloud && npx wrangler login` (his Cloudflare login on the Mac).
2. Tell Claude "logged in"; Claude creates D1 + R2, runs migrations and deploys `homeos-cloud` on the free workers.dev URL.
3. `npx wrangler secret put ANTHROPIC_API_KEY`, then set `MODEL_MODE = "anthropic"`.
4. Claude deploys `homeos-failover` on `os.andrewb.site` (new record only; `site/` and existing hostnames untouched), then tests by blocking the origin.

Open check: confirm on first deploy that `x-homeos-origin: home` is returned with home up, and `cloud` with the origin blocked.

## Deployed state (2026-12-28, free plan, stub mode)

- D1 `homeos`, R2 `homeos-images`, Worker `homeos-cloud` (https://homeos-cloud.andrewbrownconsult.workers.dev), `MODEL_MODE="stub"`.
- Failover Worker `homeos-failover` on https://os.andrewb.site. Header `x-homeos-origin` shows `home` or `cloud`; `?force=cloud` simulates home down. Verified both.
- Real Anthropic calls stay off until Andy says so (set `MODEL_MODE = "anthropic"`, redeploy).

## Login (added, not yet deployed)

`os.andrewb.site` and the cloud Worker are behind a username/password login: `/login`, `/logout`, signed session cookie (HMAC-SHA256, HttpOnly, Secure, SameSite=Lax, 7 days), constant-time compare, 5 failed logins per IP per 15 min (D1 table `login_failures`). The failover Worker issues the cookie; the cloud Worker also checks it, so its workers.dev URL is gated too.

Credentials are Worker secrets only (public repo): `HOMEOS_USER`, `HOMEOS_PASSWORD` on the failover Worker; the same `SESSION_SECRET` on both Workers.

**Gate for real Anthropic calls:** a weak password is not enough in front of a paid API. Keep `MODEL_MODE="stub"` until Cloudflare Access or a strong password is in place.
Caveat: the old home origin `homeos.andrewb.site` is not behind this login.
