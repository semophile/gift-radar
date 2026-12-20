# Mini App final deployment — 2026-10-20

MINI_APP_TELEGRAM_READY

## Final verification (supersedes preparation notes below)

- Published dedicated Mini App: https://app8743278001.tgcloud.ai/ ; bot @sdfsdfasdfabot.
- Account-assigned persistent ngrok URL: https://lullaby-unplowed-hurled.ngrok-free.dev . Only upstream is http://127.0.0.1:8010 with Host rewrite. No core/database ports are tunneled.
- Direct browser-to-bridge signed Telegram authentication is active. No Serverless shared secret or endpoint is required. Production Ed25519 key, dedicated bot ID, configured owner ID, maximum auth age 3600 seconds and future skew at most 30 seconds are enforced. Generic 403 precedes data access; 60 authenticated reads/minute per process. Exact frontend-origin CORS; GET-only UI paths. Reopen Mini App when auth expires.
- ngrok request inspection and local inspection database are disabled; remote agent management disabled. No access logs. Dedicated credentials stay in ignored local configuration; final frontend dedicated-secret scan passed.
- Installed independent current-user Startup shortcut `Gift Radar Mini App.lnk`, targeting pythonw and `scripts/mini-app-supervisor.py`. It starts only presentation and ngrok, with a Windows single-instance lock and 15-second child restart loop. Terminal closure does not terminate it. Actual reboot was not tested; startup occurs after user login, not before login.
- Verified duplicate supervisor invocation exits without duplication. Terminating its owned tunnel recovered automatically using the same pinned public URL while presentation PID stayed unchanged. Public missing-auth/forged-user/static requests returned 403.
- Dedicated bot menu configured through its own Bot API; user confirmed Main Mini App configuration in BotFather. Only static files were published with `tgcloud push dist`; no handlers/schema/migrations or production bot configuration deployed.
- Real Telegram client checks were **user-confirmed**, not agent-captured: owner opens app/History; exact deep link opens real RESEARCH / PROVIDER SOLD card; Getgems button opens gift; second Telegram account gets FORBIDDEN with no data.
- Fixed live-discovered deep-link routing bug caused by Telegram's service URL fragment. SDK start_param and query fallback now navigate to candidate once; Back remains functional. Added `presentation/links.py` helper without altering alerts.
- Final Python tests: **10 passed**, including explicit PostgreSQL read-only integration. Ruff and Mypy PASS for changed presentation scope; TypeScript/Vite build PASS. Published UI Chrome regression: **1 passed** with isolated API responses, covering Telegram fragment, query fallback, exact CTA, Back and backend outage. Earlier local UI suite had 4 passes before authenticated cutover; it was not rerun as an unauthenticated client against protected 8010.
- Missing/invalid auth was checked live; expired/wrong-bot/non-owner signature and rate-limit behavior were tested with synthetic keys. These unit tests are not described as authentic Telegram signatures.
- Core health endpoints 8000/8001/8002 return 200; Getgems/evidence/liquidity workers report OK, paper mode, live_execution=false. Four protected core SHA256 hashes match prior baseline. No production restarts, core/schema/history/backup/WAL/autostart changes were performed. Only presentation preview and this task's discovery tunnel were replaced. Production Bot API webhook/update configuration was never mutated. Health checks do not prove every polling iteration.
- Sanitized runtime evidence: `docs/evidence/mini-app-final-runtime-2026-10-20.json`.

### Operational limits

PC/internet/user login are required. Actual reboot behavior remains untested. ngrok free quotas at inspection: 20,000 requests/month and 1 GB egress/month. Supervisor checks process liveness, not every database query; query failures show unavailable. Presentation-only dependency is in `presentation/requirements.txt`; reinstall it after an environment rebuild. Full repository suite was not run for this presentation-only change.

Automatic policy rejected a separate test server on 8020; it was not started. The published UI was instead verified with isolated API responses. A shell-based full report rewrite was also rejected; this narrow final-verification patch preserves the existing report and preparation record.

The sections below record the earlier preparation stage; their pending-state descriptions are superseded by this final verification.

## Identity and architecture

Dedicated identity: @sdfsdfasdfabot, app8743278001. CLI login completed in the preceding pass. No polling worker or echo handler is configured for this bot. Cloud publication has not been performed.

Prepared direct architecture: tgcloud-hosted frontend → HTTPS presentation bridge → read-only PostgreSQL DTO. The browser forwards original `Telegram.WebApp.initData` in `X-Telegram-Init-Data`; it never sends a bot token. Serverless endpoints and a shared secret are unnecessary for this architecture.

## Authentication

`presentation/telegram_auth.py` implements Telegram's documented third-party Ed25519 verification with the production public key. The expected dedicated bot ID is included in the signed check string; owner ID is read from server-side configuration. Signatures bind every field except hash/signature. Duplicate query fields, invalid encoding, malformed signatures, forged identity and wrong bot signatures are rejected.

Auth age: maximum 3600 seconds; up to 30 seconds of future clock skew. After expiry the owner must reopen the Mini App. Failures return generic 403 before database reads. No acceptance based on initDataUnsafe, query user IDs or Origin. Requests are bounded to 16 KiB and 64 fields. Owner-facing reads are limited to 60/minute per bridge process.

Reference: https://core.telegram.org/bots/webapps#validating-data-for-third-party-use

`presentation.bridge:app` now requires bot ID, owner ID and exact HTTPS origins; it does not require or accept the former shared bridge secret instead of Telegram validation. Existing unauthenticated loopback preview process was not replaced during preparation. A future tunnel must be attached only after the authenticated entrypoint replaces the presentation listener.

## Connectivity

No existing suitable tunnel executable/config was found in the bounded inspection. User has registered with ngrok. ngrok 3.39.11 was downloaded from the official documented distribution; Windows Authenticode signature status is Valid, signer ngrok, Inc.

`scripts/configure-mini-app-ngrok.py` opens a local hidden-input prompt and writes only the dedicated ignored `.local-runtime/mini-app-tools/ngrok.yml`. No token is passed as a subprocess argument or printed. Waiting for this user action.

The intended provider is ngrok's account-assigned dev domain, not a random Quick Tunnel. Official free-plan limits at inspection: 20,000 HTTP requests/month and 1 GB egress/month, one assigned dev domain, no endpoint timeout. Account domain and actual plan have not yet been inspected. Persistence is **not configured**. No Windows service/task/autostart change was made. No port or router exposure was added.

References: https://ngrok.com/docs/pricing-limits/free-plan-limits and https://ngrok.com/download/windows

## Frontend and verification

- Frontend adapter prepared for an explicit public HTTPS API base, raw signed initData header, 12-second timeout and clear backend-unavailable behavior. Missing authentication is forbidden; failures never become empty market results.
- Exact-origin CORS and GET-only bridge routing implemented. No wildcard CORS. Static frontend paths and mutations are forbidden in authenticated bridge mode.
- Python: **10 passed**, including explicit PostgreSQL read-only integration, signed owner/non-owner, wrong bot, stale/future/forged/duplicate data, CORS and rate-limit checks. Signature tests use synthetic test keys and are not claimed as real Telegram proof.
- Ruff PASS; Mypy PASS for presentation; frontend build PASS.
- Real Chrome UI regression: **4 passed** against local preview with real research/provider-SOLD records and stored Getgems CTA, including start-parameter routing. Real Telegram smoke **NOT DONE**.
- Prior observed production listener PIDs remain 25948 (8000), 26828 (8001), 30968 (8002); presentation 23816 (8010). No production API/Bot API configuration writes, core edits, PostgreSQL mutations or service restarts were performed by this task.

## Next required work after authorization

Discover and pin the assigned HTTPS domain; disable request inspection/header capture; configure loopback origin/Host rewrite; set bot ID and exact frontend CORS origin; switch only presentation to signed mode; configure reliable independent Windows startup; build frontend with the public API URL; scan bundle for known secrets; deploy only dedicated app static; configure dedicated Main Mini App; test live owner/non-owner, candidate deep links, exact Getgems and outage behavior in real Telegram; recheck production isolation.

PAPER ONLY. No marketplace writes, wallet operations or trading.
