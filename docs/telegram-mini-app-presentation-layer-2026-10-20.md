# Telegram Mini App presentation layer — 2026-10-20

**MINI_APP_PRESENTATION_PARTIAL: local real-data UI is ready; authenticated public HTTPS API and Telegram hosting are not configured.**

## Local preview

Open http://127.0.0.1:8010/#history . The independent preview process is running.

Frontend: `flipmaxxingbot/`, created with the requested `npm create @tgcloud/bot@0.1.1 flipmaxxingbot`, then React/Vite/TypeScript. Dependency versions are locked.

Backend: `presentation/`, independent FastAPI preview using the existing dedicated read-only PostgreSQL pool. Radar workers never import this package. No migration, production worker restart, or new collector.

From the project root:

```powershell
npm.cmd --prefix flipmaxxingbot run build
powershell.exe -ExecutionPolicy Bypass -File scripts\start-mini-app.ps1
```

The launcher checks the port before starting. Closing the preview stops only the UI. `npm.cmd --prefix flipmaxxingbot run dev` starts Vite with a local `/ui` proxy.

## Real data and semantics

- CURRENT uses native Getgems WATCH/HOT_FLOW artifacts only. Current display requires fresh matching fixed-price quote evidence and no known later SOLD/cancel lifecycle. No current qualifying candidate exists in the inspected data; the empty state is intentional.
- HISTORY currently has **7** unique real frozen research observations from the existing policy-coverage export, not arbitrary SKIP decisions or synthetic seeds. Equivalent asset/collection/cutoff records across variants are deduplicated. These are always RESEARCH, research_only=true, paper_only=true.
- **2** observations have provider SOLD evidence, checked against stored evidence IDs, source, native NFT/collection and knowledge clocks. Their reported price equals the observed ask: 5.4 TON. This is not realized profit or independent execution proof.
- Offline research records remain frozen at their original evidence cutoff. Projection-file availability is tracked separately; historical cursors cannot see an export before its creation.
- Native follow-ups reuse recorded selected-group artifacts. Control outcomes never become candidate outcomes. A verified stored cancellation is projected separately.
- Names/model/backdrop/media come only from matching persisted metadata known at decision time. Missing serial, image, flow, timestamp or price stays null/UNKNOWN. Gift number is not guessed from display name.
- Supported persisted media is unavailable for the inspected records, so the UI shows “No image”; no artwork or media URL is invented. Missing reprice/offer-change evidence does not generate timeline events.
- Exact Getgems links must already be stored and contain both matching native identities. Unsafe/missing URLs omit the button. Links only open pages.

## Stable read-only API

DTO: `presentation/models.py`; frontend adapter: `flipmaxxingbot/src/api.ts`.

- GET `/ui/candidates?limit=20&cursor=...`
- GET `/ui/candidates/{id}`
- GET `/ui/history?limit=20&filter=ALL|RESEARCH|WATCH|SOLD|REPRICED|CANCELLED&cursor=...`
- GET `/ui/collections?limit=100&cursor=...`
- GET `/ui/status`

Candidate/history page size is 1–50, with fixed-as-of keyset cursors. Native pagination follows the existing eligible ingestion-stream index; the initial small-page timeout was fixed in the UI query only. Filters apply to bounded scanned pages, so an empty filtered page can still have next_cursor. Registry reading is bounded and paginated.

No raw debug payload, actor identity, wallet, database connection information, credentials or private logs enter the DTO. Decimal prices are strings. Missing values are never replaced with zero. `fixtureAdapter(seed)` is explicit opt-in test support, never a fallback for a failed real API.

## UI and deep links

Mobile-first dark Current/History screens, candidate detail, research warning, evidence fields, available-event timeline, provider outcome and open-only Getgems CTA. Telegram theme parameters and safe-area padding are supported. There is no buy/sell/wallet control.

Internal route: `#candidate/<id>`. Telegram Mini App start parameter `candidate_<id>` resolves once to that view; Back and Current remain usable afterward. No bot messages, menu buttons, alert filters or eligibility were changed.

## Local security and cloud boundary

The preview binds 127.0.0.1, rejects remote clients and unknown Host headers, has no permissive CORS, uses default_transaction_read_only=on plus explicit READ ONLY transactions, and bounds statement timeouts. It is **not** a public authenticated deployment. Do not expose this preview directly through an unauthenticated tunnel.

The tgcloud static configuration is prepared, but **login/push/migrate were not performed**. The provided Serverless token was not stored, printed or embedded into the build. It is not a Radar read-API credential. The generated echo handler was moved to `examples/message.js.example`, outside active deployed handlers.

Public Telegram use still requires an authenticated HTTPS presentation bridge with server-side verified Telegram initData/owner authorization and a hosted frontend connected to it. A cloud frontend cannot read the PC's loopback API. Deployment/webhook ownership for this existing production bot must be resolved before push; current bot behavior was explicitly protected by this task.

No public URL or native Telegram-client end-to-end success is claimed. Sources consulted: [Telegram Mini Apps](https://core.telegram.org/bots/webapps), [tgcloud CLI](https://github.com/justwasm/tgcloud), and generated SDK documentation.

## Verification

- `pytest -q tests/test_mini_app_presentation.py`: **7 passed**, including explicit live PostgreSQL READ ONLY smoke. SQL instrumentation allows SELECT/SET only and verifies connection read-only state. No production test writes or truncation.
- `ruff check presentation tests/test_mini_app_presentation.py`: **PASS**.
- `mypy presentation --follow-imports=silent`: **PASS**, 4 files.
- Frontend TypeScript check and Vite production build: **PASS**.
- Playwright with installed Chrome: **4 passed**. Browser plugin/skill was unavailable, so the documented Playwright fallback was used.
- Verified real list/detail, exact Getgems popup URL, provider-SOLD wording, UNKNOWN values, research warning, filters, keyset pagination, invalid cursors/IDs, bounds, GET-only access, unavailable-API retry, desktop/mobile layout, reload routing, simulated Telegram SDK start-param/Back, and missing-URL omission.
- Native Telegram client/public authentication/cloud deployment remain untested and unconfigured. SDK routing uses an isolated mock script.
- Final core health: collector OK (getgems/getgems_evidence), liquidity OK (getgems_liquidity), private bot ONLINE (getgems_liquidity). No production restart or duplicate collector.
- Core decision/calibration/alert source mtimes predate this task; their recorded SHA256 values remained unchanged during final verification. Evidence: `docs/evidence/mini-app-presentation-runtime-2026-10-20.json`.
- Full repository pytest was not rerun because changes are isolated to presentation/frontend/launcher/tests, with no decision-engine or schema changes.

## Visual QA

Generated three-screen concept and rendered mobile views were inspected. Dark navy/mint palette, active segmented navigation, compact research/provider labels, evidence rows and open-only CTA were checked. Active navigation was corrected to mint. Typography, spacing, long identifiers, missing-media state and mobile overflow were reviewed. Real records replace illustrative concept data. Missing media remains a compact explicit placeholder, not invented art.

Automatic safety review rejected the command containing temporary QA cleanup. No alternate deletion was attempted. Screenshots remain in ignored `.local-runtime/mini-app-*.png`; Playwright output remains in ignored `flipmaxxingbot/test-results/`.

PAPER ONLY. NO BUY/SELL. NO WALLET SIGNING. NO AUTOBUY. NO LIVE TRADING.
