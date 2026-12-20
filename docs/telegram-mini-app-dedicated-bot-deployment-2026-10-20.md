# Dedicated Mini App deployment — 2026-10-20

MINI_APP_DEDICATED_BOT_PARTIAL: dedicated tgcloud login completed; persistent public HTTPS connectivity and supported Serverless secret provisioning remain unresolved. Hosting and authenticated Serverless adapter are not deployed.

## Completed

- Verified the supplied token with Telegram `getMe`: dedicated bot `@sdfsdfasdfabot`, ID 8743278001, distinct from the production alert bot.
- Saved dedicated credentials and owner configuration in local `.env.mini-app`. `git check-ignore .env.mini-app` confirms exclusion. No secret is included in this report or frontend.
- No deployment, webhook changes, polling changes, service restarts, PostgreSQL changes or decision-code edits were made.
- Existing loopback health endpoints on 8000, 8001, 8002 and presentation status on 8010 returned HTTP 200 after setup. This establishes endpoint availability, not a full polling/ingestion audit. Production PID continuity and webhook state were not independently sampled; no production Bot API configuration calls were made.

## Dedicated CLI authentication completed

The user supplied a dedicated CLI credential. `tgcloud login` successfully linked app8743278001 and synchronized an empty project, revision 0. The credential was passed through the CLI hidden input and stored by the CLI; it was not printed or added to source files. No production credential was used. No new project scaffold was created over the existing UI.

## Bridge preparation

- Added optional constant-time header authentication to the presentation app, before routing/database reads. Authenticated bridge mode allows only GET `/ui/*`, including denial of static files and mutation methods. Existing local preview remains unchanged unless explicitly configured in bridge mode.
- Added fail-closed `presentation.bridge:app` entrypoint: requires a dedicated secret of at least 32 characters loaded from ignored `.env.mini-app`. Generated a high-entropy secret locally without outputting it.
- This entrypoint was not started and no existing process was restarted. A future tunnel must connect to this authenticated entrypoint, not the existing unauthenticated local preview process. Keep the origin bound to loopback and preserve the origin Host header.
- Focused tests: **8 passed**, including the explicitly enabled read-only PostgreSQL test (`RADAR_UI_LIVE_READONLY_TEST=1`). Ruff and Mypy passed for the changed presentation scope.

## Connectivity and secret provisioning blockers

User confirmed there is no Cloudflare domain. No named public HTTPS tunnel was provisioned. A temporary random tunnel is not being presented as permanent hosting. A persistent connector/public hostname requires choosing and authorizing its provider/account.

The installed CLI, SDK reference, live public capabilities descriptor and official `https://core.telegram.org/bots/serverless` page (retrieved directly using Python HTTPS after browser-tool retrieval failed) do not document an environment/secret provisioning interface. The official page mentions outbound service secrets but does not describe provisioning them. A supported mechanism for the bridge secret in Serverless must be established before implementation/deployment; no unsupported `process.env`/`ctx.env` contract or frontend secret embedding was invented. This is a bounded documentation finding, not proof the platform cannot support secrets.

## Credential contract

Installed tgcloud 0.2.0 accepts CLI credentials matching `app<id>:<secret>`. See `flipmaxxingbot/node_modules/@tgcloud/cli/src/core/credentials.js`: token format validation and `loginInteractive()` instructions. An ordinary Bot API token cannot authenticate deployment. Do not prefix/transform it or reuse the production bot's Serverless credential.

No further CLI token is needed. The CLI stores its own ignored credentials; do not manually edit `.tgcloud/`.

## Pending, not claimed as passed

- Telegram hosting URL/Main Mini App registration and dedicated webhook ownership.
- Platform-supported server-side secret mechanism, owner authorization, five bounded Serverless endpoints.
- Constant-time authenticated presentation bridge and named outbound HTTPS tunnel. No port exposure was added.
- Candidate deep-link helper, deployment security tests and real Telegram client smoke test, including non-owner denial and exact Getgems CTA.
- Production isolation measurements before/after actual deployment. No actual deployment occurred in this pass.

PAPER ONLY. No marketplace writes, synthetic alerts, wallet operations or trading.
