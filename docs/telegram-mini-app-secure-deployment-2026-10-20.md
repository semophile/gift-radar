# Telegram Mini App secure deployment — 2026-10-20

## Verdict

MINI_APP_TELEGRAM_BLOCKED: tgcloud documents webhook refresh on push; coexistence of endpoint deployment with the existing production polling bot is not established. Deployment stopped before any cloud mutation, as required by section 9 of the deployment request.

## Evidence and limits

- `flipmaxxingbot/AGENTS.md:151–154` explicitly states that the platform manages the webhook from deployed handlers and refreshes it on `push`.
- Installed `@tgcloud/cli` 0.2.0, `src/commands/deploy.js`, supports targeted code/static deployment, but exposes no documented preserve-webhook/no-webhook option.
- `src/api/endpoints.js` sends deployments to POST `/deploy`. Targeted deployment preserves unrelated modules; this does **not** establish preservation of webhook state. The server implementation was not inspected. We do not claim that an endpoint-only deployment was proven to replace the webhook.
- No push, webhook sync, handler registration, migration, login, tunnel installation or service restart was performed during this audit. The local handlers directory remains empty.

## Deployment state

- Intended Telegram identity: existing flipmaxxingbot project. No public hosting URL was provisioned or verified.
- Intended architecture: Mini App → authenticated Telegram Serverless endpoint → owner authorization → authenticated HTTPS bridge → loopback presentation service → read-only PostgreSQL projection.
- Owner ID was supplied by the user. It has not been placed in frontend JavaScript. Server-side `RADAR_OWNER_TELEGRAM_ID` configuration remains pending.
- Bridge authentication and Serverless adapter are not implemented/deployed by this pass. `RADAR_PRESENTATION_BRIDGE_TOKEN` and `RADAR_PRESENTATION_API_BASE_URL` remain pending; no bridge secret was generated or exposed.
- No active tunnel process or executable was found among cloudflared/ngrok/tailscale in the bounded PATH/process inspection. No named tunnel was configured.
- Presentation remains local on 127.0.0.1:8010. No router/firewall exposure of PostgreSQL or ports 8000/8001/8002 was added.
- No real Telegram client smoke test was performed. Owner/non-owner and bridge security checks cannot be claimed as passed for an undeployed system.
- No core, collector, policy, alert worker, database, backup or autostart files were edited by this audit. Runtime and core hash invariance across other concurrent work is not asserted.

## Required resolution

Obtain an authoritative platform contract confirming that endpoint/static-only deployment with no update handlers preserves the existing bot's polling and webhook state. Alternatively, use a separate Mini App bot/project, subject to a separate user decision. Do not test webhook ownership by deploying to the production bot.

Once that blocker is resolved, implement the server-side secret configuration, owner checks, constant-time bridge authentication, named HTTPS tunnel, Serverless adapter, security tests and real Telegram smoke test. Existing local preview success does not establish secure Telegram deployment readiness.

PAPER ONLY. No marketplace writes, wallet operations or trading.
