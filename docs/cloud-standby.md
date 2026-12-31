# HomeOS in the cloud (Cloudflare + Anthropic API)

Status: **live in stub mode on the free plan, behind Cloudflare Access** (2026-12-28). See "Deployed state" and "Access gate".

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

- D1 `homeos`, R2 `homeos-images`, Worker `homeos-cloud` (no public URL; reached only through the failover's service binding), `MODEL_MODE="stub"`.
- Failover Worker `homeos-failover` on https://os.andrewb.site. Header `x-homeos-origin` shows `home` or `cloud`; `?force=cloud` simulates home down. Verified both.
- Real Anthropic calls stay off until Andy says so (set `MODEL_MODE = "anthropic"`, redeploy).

## Access gate (live 2026-12-28)

The Worker password login was dropped before deploy. `os.andrewb.site` is behind the **Cloudflare Access** app "HomeOS cloud (os)", using the reusable onboarding email policy (same rule as the per-app "Andy" policies, which cannot be reused). Verified without a login: `/`, `/demo?force=cloud`, `/api/history` and `POST /api/ask` all redirect to the Access login. `homeos.andrewb.site` (the home origin) is not covered by Access; it shows its own HomeOS username/password form, which is not in this repo. The failover passes that page through, so expect it after the Access login while home is up. `MODEL_MODE` stays "stub" until Andy approves real calls.

## Real model switch (built, tested with a mock, OFF in production)

- `MODEL_MODE="anthropic"` + secret `ANTHROPIC_API_KEY` calls the Messages API; `ANTHROPIC_BASE_URL` overrides the endpoint (used by tests).
- Spend guard: `MAX_REAL_CALLS_PER_DAY` (default 50) caps real replies per 24 h, counted in D1; over the cap `/api/ask` returns 429.
- Tests (`cloud/`): `bash test/real-mode.test.sh` (mock Anthropic server, no key, no network) and `bash test/failover.test.sh` (fake home origin, kill it, expect `x-homeos-origin: cloud`). Both pass.
- Go-live checklist, in order: Access verified on `os.andrewb.site` (unauthenticated request redirects to the Access login) -> workers.dev disabled -> Anthropic console spend limit set -> Andy says yes -> set `MODEL_MODE`, redeploy -> one real call.

## Closing the workers.dev bypass (deployed 2026-12-28)

Access covers only `os.andrewb.site`, so `homeos-cloud.*.workers.dev` would have been a public, unguarded route to `/api/*`. The config now has the `CLOUD` service binding in `failover/wrangler.toml` and `workers_dev = false`, `preview_urls = false` in `wrangler.toml`. `test/failover.test.sh` proves the binding is used (the public cloud URL is a dead port there). Deploy the failover first, then the cloud Worker, from `cloud/`:

1. `npx wrangler deploy -c failover/wrangler.toml`
2. `npx wrangler deploy`
3. Check: the workers.dev and version preview URLs return 404 (verified), and `https://os.andrewb.site/api/health` answers `{"ok":true}` once logged in (not yet checked).

## Data replication and lease plan (design, nothing built)

Principle: one writer per dataset at any time; the cloud never silently diverges.

1. **Cloud-native data** (chat history, uploaded images): D1/R2 are the only copy. Home does not write them. No sync needed.
2. **Home-owned data** (apps added later, e.g. mediaOS): replicate one way, home -> cloud, by a small job on the home server (cron, every 5-15 min): export changed rows (by `updated_at`/id) to a D1 import, copy new files to R2. Cloud treats these tables as read-only.
3. **Lease (who may write)**: a single D1 row `lease(holder, expires_at)`. Home renews it every minute through an authenticated call. If it lapses (home down 3+ min), cloud may accept writes for apps that allow it, tagged `origin=cloud`. While the lease is live, cloud writes are rejected.
4. **Failback**: when home returns, it pulls cloud-origin rows (one-way cloud -> home, append-only tables first), applies them, then re-takes the lease. Conflicts: append-only data merges; edits to the same row use last-write-wins by `updated_at`, with the loser kept in a `conflicts` table.
5. **Free-plan limits**: D1 5 GB / 100k writes a day, R2 10 GB; replicate only what a standby needs. Auth for the sync calls: a Cloudflare Access service token, kept out of the repo.
6. **Build order**: read-only replication for one app first; lease only when an app needs cloud writes.
