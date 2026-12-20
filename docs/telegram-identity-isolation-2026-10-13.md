# Telegram collector: identity conflict isolation

## Cause and before/after measurements

Repeated Telegram runs failed at persistence, rather than authentication or transport.
The first ten collections committed 400 observations; collection
`6001473264306619020` then raised `Conflicting Telegram identity`, preventing the
remaining collections from running. Safe stage diagnostics established this cause.

The affected public collectible is `jinglebells-40108`. Its stored native unique
ID is `5967806527501763382`; the incoming native ID is `5940714616827939372`.
The slug matches. This is a contradiction, not verified evidence that either ID
should replace the other. No automatic reconciliation was performed.

After deployment, the normal scheduled run started at 23:40:25 MSK and finished
at 23:41:26 MSK. It committed 558 observations across all 14 configured Telegram
collections. Two observations for the conflicting gift (TON/XTR) were rejected.
Run status is PARTIAL, with `telegram_identity_conflict` retained explicitly.
No sales or execution evidence is inferred from rejection or absence.

Evidence: [live verification](evidence/telegram-isolation-live-20261013T204221.json).

## Implementation and integrity

The repository raises a typed identity conflict carrying only public normalized
collectible identifiers. Existing strict identity checks remain in place.
The collector rolls back the conflicting batch transaction, records an append-only
`collector_identity_rejection` event, removes every currency observation for that
native gift, and retries the remaining batch. Each retry removes at least one
observation, so the retry loop is bounded by batch size. Later collections continue.

The affected scan is explicitly incomplete. Rejected observations are counted in
scan quality and the rejection event; they do not enter listing snapshots or sales
labels. Existing identities and observations are not overwritten. Error messages,
request bodies, credentials and owner data are not recorded.

The existing API supervisor recovered a replacement worker with exactly one API
listener. PostgreSQL and autostart were untouched; no second collector was launched.
The learning worker, monitor and other source collectors continued running.

## Validation

Focused checks: 36 tests passed, 1 Redis integration test skipped; Ruff PASS;
Mypy PASS (89 source files). Tests used migrated dedicated PostgreSQL
`gift_radar_test`, never the live database. The regression covers rejection of both
currencies, batch rollback, continued collection, preserved identity, absence of a
conflicting alias, incomplete scan semantics, retained active listing, and no sales.

Full suite: **1298 passed, 1 skipped** (optional Redis integration); Ruff PASS;
Mypy PASS (89 source files). The existing Pyrogram deprecation warning remains.
Result: [full validation](evidence/telegram-fix-full-validation.json).

At 23:44 MSK all eleven checked health/read endpoints returned HTTP 200, including
every monitor read endpoint. All four source workers were alive, without worker
errors or stale data. The dataset contained 881322 observations. The latest learning
cycle completed without scope errors; validated dimensions remain zero because
history/quality requirements are not satisfied. Its advisory connection was idle
with no open transaction. RPC use remained 20/20; no budget change was made.
Evidence: [runtime status](evidence/current-state-20261013T204424.json).

## Remaining limitation

Jingle Bells #40108 remains quarantined until independent identity evidence explains
the native-ID contradiction. This fix restores collection continuity; it does not
claim complete marketplace coverage or validate the learning model.
